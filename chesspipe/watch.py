"""Watch chess.com for finished games and analyse each one as soon as it appears.

chess.com has no push API, so this polls the current month's archive every
POLL_SECONDS with an ETag (an unchanged archive costs a bodiless 304). A new
game is stored, analysed with the whole machine, and announced with a macOS
notification. When idle, older games are re-analysed at full depth in the
background; that work is interrupted the moment a new game shows up.

    python -m chesspipe.watch                 run forever (what launchd runs)
    python -m chesspipe.watch --once          one poll, analyse anything new, exit
    python -m chesspipe.watch --replay ID     forget a game, then pick it up as if new
    python -m chesspipe.watch --install       run in the background at login (launchd);
                                              add --no-backfill to skip re-analysing old games
    python -m chesspipe.watch --uninstall
    python -m chesspipe.watch --status
"""
import argparse
import datetime as dt
import json
import os
import plistlib
import subprocess
import sys
import time

import requests

from . import config, db
from .analyze import ENGINE_ERRORS, Analyzer, analyse_safely

PLIST = os.path.expanduser(f"~/Library/LaunchAgents/{config.LAUNCHD_LABEL}.plist")


def log(msg):
    print(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


def month_urls(user):
    now = dt.datetime.now(dt.timezone.utc)
    prev = (now.replace(day=1) - dt.timedelta(days=1))
    base = config.API.format(user=user)
    # previous month first, so games are discovered in order around month end
    return [f"{base}/{prev:%Y/%m}", f"{base}/{now:%Y/%m}"]


class Poller:
    def __init__(self, conn, user):
        self.conn, self.user = conn, user
        self.s = requests.Session()
        self.s.headers["User-Agent"] = config.USER_AGENT

    def poll(self):
        """Fetch any changed month archives. Returns ids of games not seen before,
        oldest first."""
        new = []
        for url in month_urls(self.user):
            row = self.conn.execute("SELECT etag FROM poll_state WHERE url = ?", (url,)).fetchone()
            headers = {"If-None-Match": row["etag"]} if row and row["etag"] else {}
            try:
                r = self.s.get(url, headers=headers, timeout=20)
            except requests.RequestException as e:
                log(f"poll failed ({type(e).__name__}); will retry")
                continue
            now = time.time()
            if r.status_code == 304 or r.status_code == 404:  # unchanged / month not started
                self.conn.execute(
                    "INSERT INTO poll_state (url, checked_at) VALUES (?, ?) "
                    "ON CONFLICT(url) DO UPDATE SET checked_at = excluded.checked_at", (url, now))
                self.conn.commit()
                continue
            if r.status_code == 429:
                log("rate limited by chess.com; backing off")
                time.sleep(30)
                continue
            if r.status_code != 200:
                log(f"unexpected HTTP {r.status_code} for {url}")
                continue
            payload = r.json()
            # keep the batch pipeline's raw layer in sync
            y, m = url.rsplit("/", 2)[-2:]
            out = config.BRONZE / f"{y}-{m}.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload))
            tmp.replace(out)
            found = db.store_month(self.conn, payload, self.user, discovered_at=now)
            self.conn.execute(
                "INSERT INTO poll_state (url, etag, checked_at, changed_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(url) DO UPDATE SET etag = excluded.etag, "
                "checked_at = excluded.checked_at, changed_at = excluded.changed_at",
                (url, r.headers.get("ETag"), now, now))
            self.conn.commit()
            new += found
        if new:
            q = ",".join("?" * len(new))
            new = [r[0] for r in self.conn.execute(
                f"SELECT game_id FROM games WHERE game_id IN ({q}) ORDER BY end_time", new)]
        return new


def notify(title, message):
    script = ['-e', 'on run argv', '-e',
              'display notification (item 2 of argv) with title (item 1 of argv)', '-e', 'end run']
    try:
        subprocess.run(["osascript", *script, title, message], timeout=10,
                       capture_output=True, check=False)
    except Exception as e:
        log(f"notification failed: {e}")


def describe(conn, game_id, summary):
    g = db.game(conn, game_id)
    grades = json.loads(summary["my_grades"])
    errs = [f"{grades[k]} {k.lower()}{'s' if grades[k] > 1 else ''}"
            for k in ("Blunder", "Mistake", "Inaccuracy") if grades.get(k)]
    worst = conn.execute(
        """SELECT move_number, color, san, best_san FROM moves
           WHERE game_id = ? AND is_mine AND grade IN ('Blunder', 'Mistake')
           ORDER BY win_drop DESC LIMIT 1""", (game_id,)).fetchone()
    title = f"{g['outcome'].capitalize()} vs {g['opponent']} · {g['time_class']}"
    msg = f"Accuracy {summary['my_accuracy']:.0f}% (opponent {summary['opp_accuracy']:.0f}%). "
    msg += (", ".join(errs) + ".") if errs else "No inaccuracies."
    if worst:
        num = f"{worst['move_number']}{'.' if worst['color'] == 'white' else '...'}"
        msg += f" Worst: {num}{worst['san']}, best was {worst['best_san']}."
    return title, msg


def handle_new(conn, analyzer, ids):
    for gid in ids:
        g = db.game(conn, gid)
        lag = time.time() - g["end_time"] if g["end_time"] else None
        log(f"new game {g['url']} (ended {lag:.0f}s ago)" if lag is not None else f"new game {gid}")
        try:
            s = analyse_safely(analyzer, conn, gid, log=log, threads=config.REALTIME_THREADS)
        except ENGINE_ERRORS:
            log(f"  giving up on {gid}; it stays in the backfill queue")
            continue
        lag = time.time() - g["end_time"]
        log(f"  analysed {s['plies']} moves in {s['seconds']}s; "
            f"{lag:.0f}s after the game ended. accuracy {s['my_accuracy']}")
        if len(ids) <= 3:
            notify(*describe(conn, gid, s))
    if len(ids) > 3:
        notify("Chess games analysed", f"{len(ids)} new games analysed while you were away.")


def run(once=False, backfill=True, user=config.USERNAME):
    conn = db.connect()
    seeded = db.seed_from_bronze(conn)
    if seeded:
        log(f"seeded {seeded} historical games from the raw layer")
    poller, analyzer = Poller(conn, user), Analyzer()
    pending, last_poll, failed = [], 0.0, set()
    log(f"watching {user}: polling every {config.POLL_SECONDS}s, "
        f"{analyzer.name} at {config.DEEP_NODES:,} nodes/position")
    if not once:
        from . import ui
        ui.serve_in_background(log)

    def due_poll():
        nonlocal last_poll
        if time.time() - last_poll >= config.POLL_SECONDS:
            last_poll = time.time()
            pending.extend(g for g in poller.poll() if g not in pending)
        return bool(pending) or db.next_request(conn) is not None

    try:
        while True:
            due_poll()
            if pending:
                ids, pending[:] = list(pending), []
                handle_new(conn, analyzer, ids)
                continue
            req = db.next_request(conn)
            if req:
                log(f"analysis requested from the UI: {req}")
                try:
                    s = analyse_safely(analyzer, conn, req, log=log,
                                       threads=config.REALTIME_THREADS)
                    log(f"  analysed {s['plies']} moves in {s['seconds']}s")
                except ENGINE_ERRORS:
                    log(f"  giving up on {req}")
                db.clear_request(conn, req)
                continue
            if once:
                return
            todo = ([g for g in db.backfill_queue(conn) if g not in failed][:1]
                    if backfill else [])
            if todo:
                try:
                    s = analyse_safely(analyzer, conn, todo[0], log=log,
                                       threads=config.BACKFILL_THREADS, should_abort=due_poll)
                except ENGINE_ERRORS:
                    failed.add(todo[0])
                    continue
                if s:
                    left = len(db.backfill_queue(conn))
                    log(f"backfill: {todo[0]} in {s['seconds']}s, {left} games left")
            else:
                time.sleep(1.0)   # due_poll() only calls chess.com every POLL_SECONDS
    finally:
        analyzer.close()


def replay(game_id):
    """Forget a game and its month's ETag so the next poll finds it as new."""
    conn = db.connect()
    with conn:
        for t in ("moves", "analyses", "games"):
            conn.execute(f"DELETE FROM {t} WHERE game_id = ?", (game_id,))
        conn.execute("DELETE FROM poll_state")
    # also drop it from the raw layer, or the startup seed would re-add it as historical
    for path in config.BRONZE.glob("*.json"):
        payload = json.loads(path.read_text())
        kept = [g for g in payload.get("games", []) if g.get("uuid") != game_id]
        if len(kept) != len(payload.get("games", [])):
            payload["games"] = kept
            path.write_text(json.dumps(payload))
    log(f"forgot {game_id}; it will be picked up as a new game on the next poll")


def install(backfill=True):
    config.DATA.mkdir(parents=True, exist_ok=True)
    plist = {
        "Label": config.LAUNCHD_LABEL,
        "ProgramArguments": [sys.executable, "-m", "chesspipe.watch"]
        + ([] if backfill else ["--no-backfill"]),
        "WorkingDirectory": str(config.ROOT),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "Nice": 5,
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
        "StandardOutPath": str(config.WATCH_LOG),
        "StandardErrorPath": str(config.WATCH_LOG),
    }
    uninstall(quiet=True)
    os.makedirs(os.path.dirname(PLIST), exist_ok=True)
    with open(PLIST, "wb") as f:
        plistlib.dump(plist, f)
    subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", PLIST], check=True)
    print(f"installed {PLIST}\nlog: {config.WATCH_LOG}")


def uninstall(quiet=False):
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{config.LAUNCHD_LABEL}"],
                   capture_output=True)
    if os.path.exists(PLIST):
        os.remove(PLIST)
        if not quiet:
            print(f"removed {PLIST}")


def status():
    r = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{config.LAUNCHD_LABEL}"],
                       capture_output=True, text=True)
    state = [l.strip() for l in r.stdout.splitlines() if l.strip().startswith(("state", "pid"))]
    print("service:", ", ".join(state) if r.returncode == 0 else "not installed")
    conn = db.connect()
    n, done, deep = conn.execute(
        "SELECT count(*), count(a.game_id), sum(a.nodes >= ?) FROM games g "
        "LEFT JOIN analyses a USING (game_id)", (config.DEEP_NODES,)).fetchone()
    print(f"games: {n}, analysed at full depth: {deep or 0}")
    for r in conn.execute("SELECT url, checked_at FROM poll_state"):
        print(f"last checked {time.time() - r['checked_at']:.0f}s ago: {r['url']}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--once", action="store_true")
    p.add_argument("--no-backfill", action="store_true")
    p.add_argument("--replay", metavar="GAME_ID")
    p.add_argument("--install", action="store_true")
    p.add_argument("--uninstall", action="store_true")
    p.add_argument("--status", action="store_true")
    a = p.parse_args()
    if a.install:
        install(backfill=not a.no_backfill)
    elif a.uninstall:
        uninstall()
    elif a.status:
        status()
    elif a.replay:
        replay(a.replay)
    else:
        run(once=a.once, backfill=not a.no_backfill)
