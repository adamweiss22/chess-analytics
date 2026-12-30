# Chess play-style pipeline

Pulls every game from a chess.com account, analyses every move with
Stockfish (best move, best line, top alternatives, a grade for the move
played), and renders a self-contained HTML report on openings, clock use,
sessions and blunders.

Two paths share one store:

```
                     ┌──────────── real-time path (watcher) ────────────┐
chess.com API ─poll─>│ new game ─> Stockfish, all cores ─> SQLite ─> macOS │
  (every 20s, ETag)  │             (best line + 2 alternatives,  data/   notification
                     │              grade per move)              chess.db │
                     └──────────────────────────────────────────────┬────┘
                                                                    │
                     ┌──────────── batch path (run.py) ─────────────┴────┐
bronze/games ─PySpark─> silver/games, silver/moves ─Spark SQL─> gold/* ─> report.html
(raw monthly JSON)                                  (joins evals from SQLite)
```

## Setup

Needs Python 3.10+, Java 17 (for Spark) and a Stockfish binary.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
brew install stockfish        # or put a binary at .engine/stockfish, or set STOCKFISH_PATH
```

## Real-time analysis

```bash
.venv/bin/python -m chesspipe.watch --install   # run in the background from login
.venv/bin/python -m chesspipe.watch --status
.venv/bin/python -m chesspipe.watch --uninstall
```

chess.com has no push API, so the watcher polls the current month's archive
every 20 seconds with an ETag; an unchanged archive is a bodiless 304. When a
game appears it is analysed with every core (about 10-25 s for a typical game)
and a notification shows your accuracy, error counts and worst move. When idle,
the watcher re-analyses older games at full depth on two cores, and stops the
moment a new game arrives. Logs go to `data/watcher.log`.

To look at one game's analysis in the terminal:

```bash
.venv/bin/python -m chesspipe.analyze <game_id>
```

`--once` runs a single poll and exits; `--replay <game_id>` forgets a game so
the next poll treats it as new (for testing).

## Review UI

While the watcher runs, open **http://localhost:8800** for a move-by-move
review of any game:

- a board you can step through (← →, Home/End, **N** for your next mistake,
  **F** to flip), with a green arrow for the move you should have played
- an evaluation bar, and a graph of White's winning chances with your
  mistakes and blunders marked; click it to jump
- for each move: its grade, your winning chances before and after, think
  time, and the engine's top 3 moves. Click any move in a line to see that
  line on the board
- the move list colour-coded by grade, and both sides' accuracy and grade counts

Games without the deep analysis get an **Analyse this game** button; the
watcher picks the request up within a second and the page fills itself in.
To run the UI without the watcher: `.venv/bin/python -m chesspipe.ui`.

The board is [chessground](https://github.com/lichess-org/chessground)
(GPL-3.0), loaded from the jsDelivr CDN rather than copied into this repo.

## Blunder-risk model (ML)

Predicts, before a move is played, the probability that it will be a blunder
(a move that costs 30+ points of winning probability). Results, ablations,
calibration and caveats: **[docs/blunder_model.md](docs/blunder_model.md)**.

```bash
.venv/bin/python -m chesspipe.ml.lichess --max-games 100000   # stream a capped sample of the Lichess open database
.venv/bin/python -m chesspipe.ml.dataset                      # Spark: games -> 6.6M labelled positions, split by game
.venv/bin/python -m chesspipe.ml.baseline                     # train + evaluate baselines, write the results doc
.venv/bin/python -m chesspipe.ml.neural --variant nn-full     # residual CNN over the board + features (PyTorch, Apple GPU)
```

- **Data:** the [Lichess open database](https://database.lichess.org) (CC0).
  The downloader streams and decompresses the monthly file on the fly, keeping
  rated blitz/rapid games that carry Stockfish evaluations and clocks on every
  move (about 1 game in 14), so a 30 GB file costs only the few hundred MB read.
- **Features** (`chesspipe/ml/features.py`) use only what is known before the
  move: ratings, both clocks, recent think times, board structure (legal moves,
  captures/checks available, material, hanging and pinned pieces, king-zone
  attacks) and the engine's evaluation of the current position. The same code
  will score live positions, so training and serving cannot drift apart.
- **Splits** are by game, so positions from one game never leak across train
  and test.
- **Neural model** (`chesspipe/ml/neural.py`): boards are stored as 12 bitboards
  (96 bytes a position, so 5.3M positions fit in ~500 MB of RAM) and expanded to
  12×8×8 planes on the GPU per batch, then fed to a 6-block residual CNN joined
  with an MLP over the tabular features. `nn-board` sees only the board, ratings
  and clocks, to test whether the network learns board features on its own.

Results on 661k held-out positions (3.3% blunder rate; full tables in
[docs/blunder_model.md](docs/blunder_model.md)):

| Model | PR-AUC | Precision, riskiest 5% | Lift |
|---|---:|---:|---:|
| low-clock rule | 0.043 | 4.6% | 1.4× |
| gbm-no-engine | 0.116 | 15.0% | 4.5× |
| nn-board (raw board, no hand-built features) | 0.119 | 15.2% | 4.6× |
| gbm-full | 0.234 | 25.6% | 7.7× |
| nn-full | 0.237 | 26.2% | 7.9× |
| ensemble: gbm-full + nn-full | **0.245** | **26.6%** | **8.0×** |

## Batch report

```bash
.venv/bin/python run.py --user <chess.com username>
```

Then open `report.html`. The engine stage here only analyses games that have
no analysis at all; the watcher handles the rest.

| Flag | Effect |
|---|---|
| `--engine-limit 200` | analyse at most 200 games this run |
| `--engine-nodes N` | nodes per position (default 1,500,000) |
| `--skip-engine` | no Stockfish stage |
| `--skip-ingest` | reuse what is already downloaded |
| `--refresh-all` | re-download every month |

## How moves are graded

Every position is searched to 1.5M nodes with the top 3 lines kept, and the
evaluation is turned into a win probability (Lichess's model). Each move is
graded by how much it cost the mover:

| Grade | Rule |
|---|---|
| Only move | the engine's choice, when the 2nd-best move was 20+ points worse (recaptures excluded) |
| Best | the engine's choice |
| Excellent | lost < 2 points of win probability |
| Good | lost < 5 |
| *(none)* | lost 5-10 |
| Inaccuracy | lost 10+ |
| Mistake | lost 20+ |
| Blunder | lost 30+ |

## Data model (`data/chess.db`)

- `games` – one row per game from your side: result, ratings, opening, PGN,
  and `discovered_at` (when the watcher first saw it).
- `moves` – one row per move: position before it (FEN), move played, clock and
  think time, evaluation before and after, the engine's best move and line,
  the top 3 lines as JSON, win probability before/after, accuracy and grade.
- `analyses` – one row per analysed game: engine settings, time taken, both
  sides' accuracy and grade counts.
- `analysis_requests` – games the UI asked to have analysed now.
- `poll_state` – ETags for the watcher.

## Layout

- `chesspipe/watch.py` – poller, notifications, launchd install
- `chesspipe/ui.py`, `ui_static/` – the review UI and its JSON API
- `chesspipe/analyze.py` – deep per-game Stockfish analysis and grading
- `chesspipe/db.py`, `model.py` – SQLite schema and game normalisation
- `chesspipe/ingest.py` – bulk download to the raw layer
- `chesspipe/transform.py` – Spark job: raw layer to silver games and moves
- `chesspipe/gold.py` – Spark SQL aggregates
- `chesspipe/report.py`, `report_template.html` – the HTML report
- `chesspipe/ml/` – blunder-risk model: Lichess ingest, features, Spark dataset job, baselines, neural model
- `run.py` – the batch pipeline
