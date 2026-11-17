"""Silver: Stockfish evaluation of every position, one row per ply.

Incremental: games already present in silver/evals are skipped. Runs one
single-threaded engine per CPU core. Skips cleanly if Stockfish is missing.
"""
import io
import math
import os
import shutil
import time
from multiprocessing import Pool

import chess
import chess.engine
import chess.pgn
import pandas as pd

from . import config

_ENGINE = None
_NODES = config.ENGINE_NODES


def find_stockfish():
    candidates = [os.environ.get("STOCKFISH_PATH"), shutil.which("stockfish"),
                  str(config.ROOT / ".engine" / "stockfish"),
                  "/opt/homebrew/bin/stockfish", "/usr/local/bin/stockfish"]
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


def _init(path, nodes):
    global _ENGINE, _NODES
    _ENGINE = chess.engine.SimpleEngine.popen_uci(path)
    _ENGINE.configure({"Threads": 1, "Hash": 64})
    _NODES = nodes


def win_pct(cp):
    """Centipawns -> win probability (0-100) for the side the score is for."""
    return 50 + 50 * (2 / (1 + math.exp(-0.00368208 * cp)) - 1)


def _analyse_game(args):
    game_id, pgn = args
    try:
        game = chess.pgn.read_game(io.StringIO(pgn))
        board = game.board()
        moves = list(game.mainline_moves())
        evals, bests = [], []           # white-POV centipawns for each position
        for i in range(len(moves) + 1):
            if board.is_game_over():
                res = board.result()
                evals.append(1000 if res == "1-0" else -1000 if res == "0-1" else 0)
                bests.append(None)
            else:
                info = _ENGINE.analyse(board, chess.engine.Limit(nodes=_NODES))
                cp = info["score"].white().score(mate_score=100000)
                evals.append(max(-1000, min(1000, cp)))
                pv = info.get("pv")
                bests.append(board.san(pv[0]) if pv else None)
            if i < len(moves):
                board.push(moves[i])
        rows = []
        for i in range(len(moves)):
            sign = 1 if i % 2 == 0 else -1          # white moves on even index
            before, after = sign * evals[i], sign * evals[i + 1]
            drop = max(0.0, win_pct(before) - win_pct(after))
            label = ("blunder" if drop >= config.BLUNDER else
                     "mistake" if drop >= config.MISTAKE else
                     "inaccuracy" if drop >= config.INACCURACY else "ok")
            rows.append({
                "game_id": game_id, "ply": i + 1,
                "eval_before": evals[i], "eval_after": evals[i + 1],
                "cp_loss": max(0, before - after), "win_drop": drop,
                "accuracy": max(0.0, min(100.0, 103.1668 * math.exp(-0.04354 * drop) - 3.1669)),
                "label": label, "best_move": bests[i],
            })
        return rows
    except Exception as e:  # one bad PGN must not sink the batch
        print(f"[engine] skipped {game_id}: {e}")
        return []


def analyse(limit=None, nodes=config.ENGINE_NODES, workers=None):
    path = find_stockfish()
    if not path:
        print("[engine] Stockfish not found - skipping blunder analysis. "
              "Install it or set STOCKFISH_PATH, then re-run.")
        return False
    games = pd.read_parquet(config.SILVER_GAMES, columns=["game_id", "pgn", "end_ts"])
    done = set()
    if config.SILVER_EVALS.exists() and any(config.SILVER_EVALS.glob("*.parquet")):
        done = set(pd.read_parquet(config.SILVER_EVALS, columns=["game_id"])["game_id"])
    todo = games[~games["game_id"].isin(done)].sort_values("end_ts", ascending=False)
    if limit:
        todo = todo.head(limit)
    if todo.empty:
        print(f"[engine] nothing new to analyse ({len(done)} games already done)")
        return True

    workers = workers or max(1, (os.cpu_count() or 2) - 1)
    print(f"[engine] analysing {len(todo)} games with {workers} engines "
          f"({nodes} nodes/position)...")
    config.SILVER_EVALS.mkdir(parents=True, exist_ok=True)
    t0, rows, n = time.time(), [], 0

    def flush():
        nonlocal rows
        if rows:
            out = config.SILVER_EVALS / f"evals-{int(time.time() * 1000)}.parquet"
            pd.DataFrame(rows).to_parquet(out, index=False)
            rows = []

    with Pool(workers, initializer=_init, initargs=(path, nodes)) as pool:
        jobs = list(zip(todo["game_id"], todo["pgn"]))
        for result in pool.imap_unordered(_analyse_game, jobs):
            rows.extend(result)
            n += 1
            if n % 100 == 0:        # checkpoint so an interrupted run keeps its work
                flush()
                rate = n / (time.time() - t0)
                print(f"[engine]   {n}/{len(jobs)} games, "
                      f"~{(len(jobs) - n) / rate / 60:.1f} min left")
        flush()
    print(f"[engine] done: {n} games in {(time.time() - t0) / 60:.1f} min")
    return True
