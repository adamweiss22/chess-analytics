# Chess play-style pipeline

Pulls every game from a chess.com account, runs it through a small
bronze / silver / gold pipeline (PySpark + Stockfish), and renders a
self-contained HTML report on openings, clock use, sessions and blunders.

```
chess.com API ──> bronze/games      raw monthly JSON, incremental
                    │  PySpark
                    ├─> silver/games   one row per game, from my side
                    ├─> silver/moves   one row per ply, with clock times
                    │  Stockfish (one engine per core, incremental)
                    ├─> silver/evals   one row per ply: eval, win-chance drop, label
                    │  Spark SQL
                    └─> gold/*         ~22 aggregate tables + report_data.json
                                         └─> report.html
```

## Setup

Needs Python 3.10+, Java 17 (for Spark) and a Stockfish binary.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
brew install stockfish        # or set STOCKFISH_PATH to a binary
```

## Run

```bash
.venv/bin/python run.py --user <chess.com username>
```

Then open `report.html`. Useful flags:

| Flag | Effect |
|---|---|
| `--engine-limit 200` | analyse only the 200 newest unanalysed games |
| `--engine-nodes 150000` | deeper search per position (default 60000) |
| `--skip-engine` | no Stockfish stage |
| `--skip-ingest` | reuse what is already downloaded |
| `--refresh-all` | re-download every month |

Re-runs are incremental: finished months are not downloaded again and
games that already have evaluations are not re-analysed.

## How moves are graded

Each position is evaluated by Stockfish and converted to a win probability.
A move that drops the mover's win probability by 30+ points is a blunder,
20+ a mistake, 10+ an inaccuracy (the same scheme Lichess uses).

## Layout

- `chesspipe/ingest.py` – chess.com API to bronze
- `chesspipe/transform.py` – Spark job: bronze to silver games and moves
- `chesspipe/engine.py` – Stockfish evaluation of every ply
- `chesspipe/gold.py` – Spark SQL aggregates
- `chesspipe/report.py`, `report_template.html` – the HTML report
- `run.py` – runs all stages in order
