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

# Stockfish: nodes searched per position. ~60k is about depth 12-14, plenty to
# catch blunders in amateur games at roughly 3-5 seconds per game per core.
ENGINE_NODES = int(os.environ.get("ENGINE_NODES", "60000"))

# Win-probability drop thresholds (percentage points), same scheme Lichess uses.
INACCURACY, MISTAKE, BLUNDER = 10, 20, 30
