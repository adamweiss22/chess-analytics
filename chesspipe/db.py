"""SQLite serving store: games, per-move analysis, per-game summaries.

The watcher writes here; the batch Spark job and (later) the UI read from it.
WAL mode lets readers keep working while the watcher writes.
"""
import json
import sqlite3
import time

from . import config
from .model import is_standard, normalize_game

SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
    game_id        TEXT PRIMARY KEY,
    url            TEXT,
    end_time       INTEGER,          -- unix seconds, from chess.com
    time_class     TEXT,
    time_control   TEXT,
    base_seconds   INTEGER,
    increment      INTEGER,
    rated          INTEGER,
    my_color       TEXT,
    my_rating      INTEGER,          -- after the game, as chess.com reports it
    opp_rating     INTEGER,
    opponent       TEXT,
    my_result      TEXT,
    opp_result     TEXT,
    outcome        TEXT,             -- win / draw / loss
    termination    TEXT,
    eco_code       TEXT,
    opening        TEXT,
    opening_family TEXT,
    cc_accuracy    REAL,             -- chess.com's own accuracy, if it ran one
    pgn            TEXT,
    discovered_at  REAL              -- when the watcher first saw it; NULL = historical
);
CREATE INDEX IF NOT EXISTS games_end ON games(end_time);

-- One row per game that has been analysed, with the settings used.
CREATE TABLE IF NOT EXISTS analyses (
    game_id          TEXT PRIMARY KEY REFERENCES games(game_id),
    engine           TEXT,
    nodes            INTEGER,
    multipv          INTEGER,
    analysed_at      REAL,
    seconds          REAL,
    plies            INTEGER,
    my_accuracy      REAL,
    opp_accuracy     REAL,
    my_grades        TEXT,           -- JSON {"Blunder": 1, "Best": 12, ...}
    opp_grades       TEXT
);

-- One row per move played.
CREATE TABLE IF NOT EXISTS moves (
    game_id       TEXT REFERENCES games(game_id),
    ply           INTEGER,           -- 1 = White's first move
    move_number   INTEGER,
    color         TEXT,              -- side that moved
    is_mine       INTEGER,
    fen_before    TEXT,
    san           TEXT,              -- move played
    uci           TEXT,
    clock         REAL,              -- mover's clock after the move, seconds
    time_spent    REAL,              -- NULL for daily games
    -- evaluations are from WHITE's point of view, in centipawns (capped at
    -- +/-1000); eval_mate is mate-in-N (negative = Black mates), else NULL
    eval_before   INTEGER,
    mate_before   INTEGER,
    eval_after    INTEGER,
    mate_after    INTEGER,
    best_uci      TEXT,              -- engine's top move in fen_before
    best_san      TEXT,
    best_line     TEXT,              -- SAN, space separated, starting with best_san
    lines         TEXT,              -- JSON: top MULTIPV lines [{san, uci, eval, mate, line}]
    -- win chances from the MOVER's point of view, 0-100
    win_before    REAL,
    win_after     REAL,
    win_drop      REAL,
    accuracy      REAL,              -- 0-100, Lichess per-move formula
    grade         TEXT,              -- Only move / Best / Excellent / Good / Inaccuracy /
                                     -- Mistake / Blunder; NULL for 5-10 point drops
    PRIMARY KEY (game_id, ply)
);

-- Games the UI asked to have analysed now; the watcher takes them first.
CREATE TABLE IF NOT EXISTS analysis_requests (
    game_id      TEXT PRIMARY KEY REFERENCES games(game_id),
    requested_at REAL
);

CREATE TABLE IF NOT EXISTS poll_state (
    url        TEXT PRIMARY KEY,
    etag       TEXT,
    checked_at REAL,
    changed_at REAL
);
"""

GAME_COLS = ["game_id", "url", "end_time", "time_class", "time_control", "base_seconds",
             "increment", "rated", "my_color", "my_rating", "opp_rating", "opponent",
             "my_result", "opp_result", "outcome", "termination", "eco_code", "opening",
             "opening_family", "cc_accuracy", "pgn"]


def connect():
    config.DATA.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    return conn


def has_game(conn, game_id):
    return conn.execute("SELECT 1 FROM games WHERE game_id = ?", (game_id,)).fetchone() is not None


def insert_game(conn, row, discovered_at=None):
    """Insert if new. Returns True if the game was not already stored."""
    cols = GAME_COLS + ["discovered_at"]
    cur = conn.execute(
        f"INSERT OR IGNORE INTO games ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
        [row[c] for c in GAME_COLS] + [discovered_at])
    return cur.rowcount == 1


def store_month(conn, payload, user, discovered_at=None):
    """Insert every standard game in one monthly archive. Returns new game ids."""
    new = []
    for raw in payload.get("games", []):
        if is_standard(raw) and insert_game(conn, normalize_game(raw, user), discovered_at):
            new.append(raw["uuid"])
    conn.commit()
    return new


def seed_from_bronze(conn, user=config.USERNAME):
    """Load every game already downloaded, as historical (no notification)."""
    n = 0
    for path in sorted(config.BRONZE.glob("*.json")):
        n += len(store_month(conn, json.loads(path.read_text()), user))
    return n


def game(conn, game_id):
    return conn.execute("SELECT * FROM games WHERE game_id = ?", (game_id,)).fetchone()


def backfill_queue(conn, nodes=config.DEEP_NODES, limit=None):
    """Games never analysed, or analysed more shallowly than `nodes`; newest first."""
    sql = """SELECT g.game_id FROM games g LEFT JOIN analyses a USING (game_id)
             WHERE a.game_id IS NULL OR a.nodes < ? ORDER BY g.end_time DESC"""
    if limit:
        sql += f" LIMIT {int(limit)}"
    return [r[0] for r in conn.execute(sql, (nodes,))]


def save_analysis(conn, game_id, rows, summary):
    with conn:
        conn.execute("DELETE FROM moves WHERE game_id = ?", (game_id,))
        if rows:
            cols = list(rows[0])
            conn.executemany(
                f"INSERT INTO moves ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                [[r[c] for c in cols] for r in rows])
        cols = list(summary)
        conn.execute(
            f"INSERT OR REPLACE INTO analyses ({', '.join(cols)}) "
            f"VALUES ({', '.join('?' * len(cols))})", [summary[c] for c in cols])


def request_analysis(conn, game_id):
    with conn:
        conn.execute("INSERT OR IGNORE INTO analysis_requests VALUES (?, ?)",
                     (game_id, time.time()))


def next_request(conn):
    r = conn.execute("SELECT game_id FROM analysis_requests ORDER BY requested_at LIMIT 1").fetchone()
    return r[0] if r else None


def clear_request(conn, game_id):
    with conn:
        conn.execute("DELETE FROM analysis_requests WHERE game_id = ?", (game_id,))


def evals_frame(conn):
    """Per-move evaluations in the shape the batch gold job expects."""
    import pandas as pd
    return pd.read_sql_query("""
        SELECT game_id, ply, eval_before, eval_after,
               max(0, (eval_before - eval_after) * IIF(color = 'white', 1, -1)) AS cp_loss,
               win_drop, accuracy,
               CASE grade WHEN 'Blunder' THEN 'blunder' WHEN 'Mistake' THEN 'mistake'
                          WHEN 'Inaccuracy' THEN 'inaccuracy' ELSE 'ok' END AS label,
               best_san AS best_move
        FROM moves""", conn)
