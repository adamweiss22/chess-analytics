"""Shared paths and settings for the pipeline."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("CHESSPIPE_DATA", ROOT / "data"))

USERNAME = os.environ.get("CHESS_USERNAME", "adamweiss22")

# Medallion layout
BRONZE = DATA / "bronze" / "games"        # raw monthly API responses, one JSON per month
SILVER_GAMES = DATA / "silver" / "games"  # one row per game, from my point of view
SILVER_MOVES = DATA / "silver" / "moves"  # one row per ply, with clock data
SILVER_EVALS = DATA / "silver" / "evals"  # one row per ply, Stockfish evaluation
GOLD = DATA / "gold"                      # aggregated tables + report_data.json
REPORT = ROOT / "report.html"

API = "https://api.chess.com/pub/player/{user}/games"
USER_AGENT = "chess-analytics-pipeline/0.1"

# Win-probability drop thresholds (percentage points), same scheme Lichess uses.
INACCURACY, MISTAKE, BLUNDER = 10, 20, 30
# Below these drops a move is graded Excellent / Good. Drops between GOOD and
# INACCURACY get no grade.
EXCELLENT, GOOD = 2, 5
# "Only move": you played the engine's choice, and the second-best move would
# have cost at least this much win probability.
ONLY_MOVE_GAP = 20

# ---- Serving store + deep per-game analysis (real-time path) ----
DB = DATA / "chess.db"
DEEP_NODES = int(os.environ.get("DEEP_NODES", "1500000"))  # per position
POSITION_TIME_CAP = 10.0  # seconds; guards against a stalled search
MULTIPV = 3               # engine lines kept per position (best + 2 alternatives)
LINE_PLIES = 8            # length of each stored line
CPU = os.cpu_count() or 4
REALTIME_THREADS = CPU    # a just-finished game gets the whole machine
BACKFILL_THREADS = 2      # re-analysis of old games stays in the background
POLL_SECONDS = int(os.environ.get("POLL_SECONDS", "20"))
WATCH_LOG = DATA / "watcher.log"
LAUNCHD_LABEL = "local.chess-analytics.watcher"
UI_PORT = int(os.environ.get("UI_PORT", "8800"))  # http://localhost:8800, served by the watcher
