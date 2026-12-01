"""Deep per-game analysis: for every move, Stockfish's best move and line, the
top alternatives, and a grade for the move actually played. Writes to SQLite.

    python -m chesspipe.analyze <game_id>      analyse one game and print it
    python -m chesspipe.analyze --backfill N   analyse the N newest unanalysed games
"""
import argparse
import io
import json
import math
import os
import shutil
import time
from collections import Counter

import chess
import chess.engine
import chess.pgn

from . import config, db

CAP = 1000          # centipawn cap: beyond +/-10 pawns the game is decided
MATE = 100000


def find_stockfish():
    for c in [os.environ.get("STOCKFISH_PATH"), str(config.ROOT / ".engine" / "stockfish"),
              shutil.which("stockfish"), "/opt/homebrew/bin/stockfish", "/usr/local/bin/stockfish"]:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    raise FileNotFoundError("Stockfish not found: put it at .engine/stockfish or set STOCKFISH_PATH")


def win_pct(cp):
    """Centipawns (for the side to judge) -> chance of winning, 0-100 (Lichess model)."""
    return 50 + 50 * (2 / (1 + math.exp(-0.00368208 * cp)) - 1)


def move_accuracy(drop):
    return max(0.0, min(100.0, 103.1668 * math.exp(-0.04354 * drop) - 3.1669))


def _score(pov_score):
    """PovScore -> (capped centipawns, mate-in-N or None), both from White's view."""
    s = pov_score.white()
    cp = s.score(mate_score=MATE)
    return max(-CAP, min(CAP, cp)), s.mate()


def _terminal(board):
    res = board.result(claim_draw=True)
    if res == "1-0":
        return CAP, 0
    if res == "0-1":
        return -CAP, 0
    return 0, None


def grade(drop, is_best, only_move):
    if is_best:
        return "Only move" if only_move else "Best"
    if drop >= config.BLUNDER:
        return "Blunder"
    if drop >= config.MISTAKE:
        return "Mistake"
    if drop >= config.INACCURACY:
        return "Inaccuracy"
    if drop < config.EXCELLENT:
        return "Excellent"
    if drop < config.GOOD:
        return "Good"
    return None


class Analyzer:
    def __init__(self, nodes=config.DEEP_NODES, multipv=config.MULTIPV):
        self.path = find_stockfish()
        self.nodes, self.multipv = nodes, multipv
        self.engine = None
        self.restart()

    def restart(self):
        """(Re)start the engine process, e.g. after a stalled search."""
        if self.engine is not None:
            self.close()
        self.engine = chess.engine.SimpleEngine.popen_uci(self.path)
        self.engine.configure({"Hash": 256})
        self.name = self.engine.id.get("name", "Stockfish")
        self._threads = None

    def close(self):
        try:
            self.engine.quit()
        except Exception:
            try:
                self.engine.close()
            except Exception:
                pass

    def _set_threads(self, n):
        if n != self._threads:
            self.engine.configure({"Threads": n})
            self._threads = n

    def _lines(self, board):
        """Top lines for one position: [{san, uci, eval, mate, line}], best first."""
        k = min(self.multipv, board.legal_moves.count())
        infos = self.engine.analyse(board, chess.engine.Limit(nodes=self.nodes, time=config.POSITION_TIME_CAP), multipv=k)
        out = []
        for info in infos:
            pv = info.get("pv") or []
            if not pv:
                continue
            b, sans = board.copy(stack=False), []
            for mv in pv[:config.LINE_PLIES]:
                sans.append(b.san(mv))
                b.push(mv)
            cp, mate = _score(info["score"])
            out.append({"san": sans[0], "uci": pv[0].uci(), "eval": cp, "mate": mate,
                        "line": " ".join(sans)})
        return out

    def analyse(self, conn, game_id, threads=config.REALTIME_THREADS, should_abort=None):
        """Analyse one stored game and save it. Returns the summary dict, or None
        if `should_abort()` returned True part-way (nothing is saved then)."""
        g = db.game(conn, game_id)
        t0 = time.time()
        self._set_threads(threads)
        pgn = chess.pgn.read_game(io.StringIO(g["pgn"]))
        board = pgn.board()
        nodes = list(pgn.mainline())

        # 1. evaluate every position (before each move, and the final one)
        evals, lines = [], []
        for i in range(len(nodes) + 1):
            if should_abort and should_abort():
                return None
            if board.is_game_over(claim_draw=True):
                evals.append(_terminal(board))
                lines.append([])
            else:
                ls = self._lines(board)
                lines.append(ls)
                evals.append((ls[0]["eval"], ls[0]["mate"]) if ls else (0, None))
            if i < len(nodes):
                board.push(nodes[i].move)

        # 2. grade every move
        board = pgn.board()
        daily = g["time_class"] == "daily"
        last_clock = {chess.WHITE: g["base_seconds"], chess.BLACK: g["base_seconds"]}
        prev = None
        rows = []
        for i, node in enumerate(nodes):
            mv, mover = node.move, board.turn
            sign = 1 if mover == chess.WHITE else -1
            ls = lines[i]
            wb = win_pct(sign * evals[i][0])
            wa = win_pct(sign * evals[i + 1][0])
            drop = max(0.0, wb - wa)
            is_best = bool(ls) and mv.uci() == ls[0]["uci"]
            recapture = (prev is not None and prev[1] and board.is_capture(mv)
                         and mv.to_square == prev[0].to_square)
            only = (is_best and len(ls) > 1 and not recapture and wb >= 20
                    and win_pct(sign * ls[0]["eval"]) - win_pct(sign * ls[1]["eval"])
                    >= config.ONLY_MOVE_GAP)
            clock = node.clock()
            spent = None
            if not daily and clock is not None and last_clock[mover] is not None:
                spent = max(0.0, last_clock[mover] - clock + (g["increment"] or 0))
            if clock is not None:
                last_clock[mover] = clock
            color = "white" if mover == chess.WHITE else "black"
            rows.append({
                "game_id": game_id, "ply": i + 1, "move_number": board.fullmove_number,
                "color": color, "is_mine": int(color == g["my_color"]),
                "fen_before": board.fen(), "san": board.san(mv), "uci": mv.uci(),
                "clock": clock, "time_spent": spent,
                "eval_before": evals[i][0], "mate_before": evals[i][1],
                "eval_after": evals[i + 1][0], "mate_after": evals[i + 1][1],
                "best_uci": ls[0]["uci"] if ls else None,
                "best_san": ls[0]["san"] if ls else None,
                "best_line": ls[0]["line"] if ls else None,
                "lines": json.dumps(ls),
                "win_before": round(wb, 2), "win_after": round(wa, 2),
                "win_drop": round(drop, 2), "accuracy": round(move_accuracy(drop), 2),
                "grade": grade(drop, is_best, only),
            })
            prev = (mv, board.is_capture(mv))
            board.push(mv)

        def side(mine):
            rs = [r for r in rows if r["is_mine"] == mine]
            acc = round(sum(r["accuracy"] for r in rs) / len(rs), 1) if rs else None
            return acc, json.dumps(Counter(r["grade"] or "Ungraded" for r in rs))

        my_acc, my_grades = side(1)
        opp_acc, opp_grades = side(0)
        summary = {"game_id": game_id, "engine": self.name, "nodes": self.nodes,
                   "multipv": self.multipv, "analysed_at": time.time(),
                   "seconds": round(time.time() - t0, 1), "plies": len(rows),
                   "my_accuracy": my_acc, "opp_accuracy": opp_acc,
                   "my_grades": my_grades, "opp_grades": opp_grades}
        db.save_analysis(conn, game_id, rows, summary)
        return summary


def _legacy_ids():
    """Games covered by the older shallow batch analysis (parquet)."""
    if not (config.SILVER_EVALS.exists() and any(config.SILVER_EVALS.glob("*.parquet"))):
        return set()
    import pandas as pd
    return set(pd.read_parquet(config.SILVER_EVALS, columns=["game_id"])["game_id"])


ENGINE_ERRORS = (chess.engine.EngineError, chess.engine.EngineTerminatedError,
                 TimeoutError, OSError)


def analyse_safely(analyzer, conn, game_id, log=print, **kw):
    """analyse() with one engine restart + retry. Returns the summary, None if
    aborted, or raises the last error after the retry also fails."""
    for attempt in (1, 2):
        try:
            return analyzer.analyse(conn, game_id, **kw)
        except ENGINE_ERRORS as e:
            log(f"engine error on {game_id} ({type(e).__name__}: {e}); restarting engine")
            analyzer.restart()
            if attempt == 2:
                raise


def backfill(limit=None, nodes=config.DEEP_NODES, threads=config.REALTIME_THREADS,
             missing_only=False):
    """Batch entry point: analyse games that have no (or a shallower) analysis.
    missing_only skips games that already have any analysis, old or new."""
    conn = db.connect()
    db.seed_from_bronze(conn)
    todo = db.backfill_queue(conn, nodes)
    if missing_only:
        done = _legacy_ids() | {r[0] for r in conn.execute("SELECT game_id FROM analyses")}
        todo = [g for g in todo if g not in done]
    todo = todo[:limit] if limit else todo
    if not todo:
        print("[analyze] nothing to analyse")
        return
    a = Analyzer(nodes=nodes)
    print(f"[analyze] {len(todo)} games, {nodes:,} nodes/position, {threads} threads")
    t0 = time.time()
    try:
        for i, gid in enumerate(todo, 1):
            try:
                analyse_safely(a, conn, gid, threads=threads)
            except ENGINE_ERRORS:
                print(f"[analyze] skipped {gid} after repeated engine errors")
            if i % 25 == 0 or i == len(todo):
                rate = (time.time() - t0) / i
                print(f"[analyze]   {i}/{len(todo)}  {rate:.1f}s/game, "
                      f"~{(len(todo) - i) * rate / 60:.0f} min left")
    finally:
        a.close()


def print_game(conn, game_id):
    g = db.game(conn, game_id)
    a = conn.execute("SELECT * FROM analyses WHERE game_id = ?", (game_id,)).fetchone()
    print(f"{g['url']}  you: {g['my_color']}, {g['outcome']} vs {g['opponent']}  "
          f"accuracy {a['my_accuracy']} vs {a['opp_accuracy']}  ({a['seconds']}s)")
    for r in conn.execute("SELECT * FROM moves WHERE game_id = ? ORDER BY ply", (game_id,)):
        ev = f"#{r['mate_after']}" if r["mate_after"] not in (None, 0) else f"{r['eval_after'] / 100:+.2f}"
        mark = "*" if r["is_mine"] else " "
        best = "" if r["uci"] == r["best_uci"] else f"best {r['best_san']:<6} ({r['best_line']})"
        print(f"{mark}{r['move_number']:>3}{'.' if r['color'] == 'white' else '...':<4}"
              f"{r['san']:<7} {ev:>7}  {(r['grade'] or ''):<10} {best}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("game_id", nargs="?")
    p.add_argument("--backfill", type=int, metavar="N")
    p.add_argument("--nodes", type=int, default=config.DEEP_NODES)
    p.add_argument("--threads", type=int, default=config.REALTIME_THREADS)
    a = p.parse_args()
    if a.backfill:
        backfill(a.backfill, a.nodes, a.threads)
    elif a.game_id:
        conn = db.connect()
        db.seed_from_bronze(conn)
        an = Analyzer(nodes=a.nodes)
        try:
            print(an.analyse(conn, a.game_id, threads=a.threads))
        finally:
            an.close()
        print_game(conn, a.game_id)
