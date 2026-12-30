"""Local web UI for per-move game analysis.

The watcher serves it at http://localhost:UI_PORT while it runs. To run it on
its own (e.g. with the watcher stopped):

    python -m chesspipe.ui          # serves and opens the browser
"""
import argparse
import io
import json
import mimetypes
import re
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import chess
import chess.pgn

from . import config, db

STATIC = config.ROOT / "chesspipe" / "ui_static"
GAME_ID = re.compile(r"^[0-9a-f-]{36}$")


def list_games(conn):
    rows = conn.execute("""
        SELECT g.game_id, g.url, g.end_time, g.time_class, g.time_control, g.my_color,
               g.my_rating, g.opp_rating, g.opponent, g.outcome, g.termination,
               g.opening_family, a.my_accuracy, a.opp_accuracy, a.my_grades, a.plies,
               r.game_id IS NOT NULL AS requested
        FROM games g LEFT JOIN analyses a USING (game_id)
                     LEFT JOIN analysis_requests r USING (game_id)
        ORDER BY g.end_time DESC""").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["my_grades"] = json.loads(d["my_grades"]) if d["my_grades"] else None
        d["requested"] = bool(d["requested"])
        out.append(d)
    return out


def _line_steps(fen, line):
    """SAN line from a FEN -> [{san, uci, fen}] after each move."""
    board, steps = chess.Board(fen), []
    for san in (line or "").split():
        try:
            mv = board.parse_san(san)
        except ValueError:
            break
        steps.append({"san": san, "uci": mv.uci()})
        board.push(mv)
        steps[-1]["fen"] = board.fen()
    return steps


def game_detail(conn, game_id):
    g = db.game(conn, game_id)
    if g is None:
        return None
    a = conn.execute("SELECT * FROM analyses WHERE game_id = ?", (game_id,)).fetchone()
    requested = conn.execute("SELECT 1 FROM analysis_requests WHERE game_id = ?",
                             (game_id,)).fetchone() is not None
    game = {k: g[k] for k in g.keys() if k != "pgn"}
    moves = []
    if a is not None and a["plies"]:
        for r in conn.execute("SELECT * FROM moves WHERE game_id = ? ORDER BY ply", (game_id,)):
            m = dict(r)
            board = chess.Board(m["fen_before"])
            board.push_uci(m["uci"])
            m["fen_after"] = board.fen()
            m["lines"] = [dict(l, steps=_line_steps(m["fen_before"], l["line"]))
                          for l in json.loads(m["lines"] or "[]")]
            moves.append(m)
        start = moves[0]["fen_before"] if moves else chess.STARTING_FEN
    else:
        # not analysed yet: still let the game be stepped through
        pgn = chess.pgn.read_game(io.StringIO(g["pgn"]))
        board = pgn.board()
        start = board.fen()
        for i, node in enumerate(pgn.mainline(), 1):
            color = "white" if board.turn == chess.WHITE else "black"
            m = {"ply": i, "move_number": board.fullmove_number, "color": color,
                 "is_mine": int(color == g["my_color"]), "san": board.san(node.move),
                 "uci": node.move.uci(), "clock": node.clock(), "fen_before": board.fen()}
            board.push(node.move)
            m["fen_after"] = board.fen()
            moves.append(m)
    summary = None
    if a is not None:
        summary = {k: a[k] for k in a.keys()}
        summary["my_grades"] = json.loads(summary["my_grades"] or "{}")
        summary["opp_grades"] = json.loads(summary["opp_grades"] or "{}")
    return {"game": game, "analysis": summary, "requested": requested, "me": config.USERNAME,
            "start_fen": start, "moves": moves}


class Handler(BaseHTTPRequestHandler):
    server_version = "chesspipe-ui"

    def log_message(self, *args):  # keep the watcher log quiet
        pass

    def _send(self, status, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _static(self, name):
        path = (STATIC / name).resolve()
        if STATIC.resolve() not in path.parents or not path.is_file():
            return self._send(404, {"error": "not found"})
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self._send(200, path.read_bytes(), ctype)

    def do_GET(self):
        p = self.path.split("?", 1)[0]
        if p == "/":
            return self._static("index.html")
        if p.startswith("/static/"):
            return self._static(p[len("/static/"):])
        conn = db.connect()
        try:
            if p == "/api/games":
                return self._send(200, list_games(conn))
            m = re.match(r"^/api/games/([^/]+)$", p)
            if m and GAME_ID.match(m.group(1)):
                d = game_detail(conn, m.group(1))
                return self._send(200, d) if d else self._send(404, {"error": "no such game"})
        finally:
            conn.close()
        self._send(404, {"error": "not found"})

    def do_POST(self):
        m = re.match(r"^/api/games/([^/]+)/analyse$", self.path)
        if not (m and GAME_ID.match(m.group(1))):
            return self._send(404, {"error": "not found"})
        conn = db.connect()
        try:
            if db.game(conn, m.group(1)) is None:
                return self._send(404, {"error": "no such game"})
            db.request_analysis(conn, m.group(1))
        finally:
            conn.close()
        self._send(202, {"queued": True})


def make_server(port=config.UI_PORT):
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def serve_in_background(log=print, port=config.UI_PORT):
    try:
        srv = make_server(port)
    except OSError as e:
        log(f"UI not started on port {port}: {e}")
        return None
    threading.Thread(target=srv.serve_forever, name="ui", daemon=True).start()
    log(f"UI at http://localhost:{port}")
    return srv


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=config.UI_PORT)
    p.add_argument("--no-open", action="store_true")
    a = p.parse_args()
    srv = make_server(a.port)
    url = f"http://localhost:{a.port}"
    print(f"serving {url} (Ctrl+C to stop)")
    if not a.no_open:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
