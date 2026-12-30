"""Silver: Spark job that turns Lichess games into one training row per position.

Each row is the position before a move, its features (see features.py), and
the label: how much winning probability the move actually played cost, per
Lichess's Stockfish evaluations. A move that costs 30+ points is a blunder.

Train / validation / test are split by game (hash of the game id, 80/10/10),
so positions from one game never appear on both sides of a split.

    python -m chesspipe.ml.dataset
"""
import gzip
import json
import re

import chess
from pyspark.sql import functions as F, types as T

from .. import config
from ..transform import spark_session
from . import features as fx

BRONZE = config.DATA / "lichess" / "bronze"
SILVER = config.DATA / "lichess" / "silver" / "positions"

TOKEN = re.compile(r"(\d+)(\.|\.\.\.)\s*([^\s{]+)\s*\{([^}]*)\}")
EVAL = re.compile(r"\[%eval\s+(#?-?[\d.]+)\]")
CLK = re.compile(r"\[%clk\s+(\d+):(\d+):(\d+(?:\.\d+)?)\]")


def _eval_cp(s):
    """'0.18' -> 18 cp; '#3' -> +CAP (White mates); '#-3' -> -CAP. White's view."""
    if s.startswith("#"):
        return fx.CAP if not s.startswith("#-") else -fx.CAP
    return max(-fx.CAP, min(fx.CAP, round(float(s) * 100)))


def parse_movetext(mt):
    """-> [(san, eval_after_cp_white_view or None, clock_after or None)]"""
    out = []
    for _, _, san, comment in TOKEN.findall(mt):
        e, c = EVAL.search(comment), CLK.search(comment)
        clock = int(c.group(1)) * 3600 + int(c.group(2)) * 60 + float(c.group(3)) if c else None
        out.append((san.rstrip("?!"), _eval_cp(e.group(1)) if e else None, clock))
    return out


def game_rows(g):
    """All training rows for one bronze game dict."""
    base, _, inc = g["time_control"].partition("+")
    base, inc = int(base), int(inc or 0)
    elo = {chess.WHITE: g["white_elo"], chess.BLACK: g["black_elo"]}
    clock = {chess.WHITE: float(base), chess.BLACK: float(base)}
    spent = {chess.WHITE: None, chess.BLACK: None}
    board = chess.Board()
    evals = [fx.START_EVAL]           # White's view, before each ply
    for i, (san, ev_after, clk) in enumerate(parse_movetext(g["movetext"])):
        mover = board.turn
        sign = 1 if mover == chess.WHITE else -1
        try:
            move = board.parse_san(san)
        except ValueError:
            return
        ev_before = evals[-1]
        if ev_before is not None and ev_after is not None and clk is not None:
            f = fx.features(
                board, mover_elo=elo[mover], opp_elo=elo[not mover], base_seconds=base,
                increment=inc, clock=clock[mover], opp_clock=clock[not mover],
                prev_spent=spent[mover], opp_prev_spent=spent[not mover], ply=i + 1,
                eval_before=sign * ev_before,
                eval_prev=sign * evals[-2] if len(evals) > 1 and evals[-2] is not None else None)
            drop = fx.label(sign * ev_before, sign * ev_after)
            this_spent = max(0.0, clock[mover] - clk + inc)
            yield {**f, "game_id": g["game_id"], "time_class": g["event"].split()[1].lower(),
                   "mover": "white" if mover == chess.WHITE else "black",
                   "fen": board.fen(), "san": san, "time_spent": this_spent,
                   "win_drop": drop, "is_blunder": int(drop >= config.BLUNDER),
                   "is_mistake": int(drop >= config.MISTAKE)}
        if clk is not None:
            spent[mover] = max(0.0, clock[mover] - clk + inc)
            clock[mover] = clk
        board.push(move)
        evals.append(ev_after)


def _schema():
    ints = {"mover_elo", "opp_elo", "elo_diff", "base_seconds", "increment", "low_clock", "ply",
            "move_number", "eval_before", "abs_eval", "last_swing"} | set(fx.BOARD) | {"is_blunder", "is_mistake"}
    cols = [T.StructField(c, T.IntegerType() if c in ints else T.DoubleType()) for c in fx.FEATURES]
    meta = [("game_id", T.StringType()), ("time_class", T.StringType()), ("mover", T.StringType()),
            ("fen", T.StringType()), ("san", T.StringType()), ("time_spent", T.DoubleType()),
            ("win_drop", T.DoubleType()), ("is_blunder", T.IntegerType()), ("is_mistake", T.IntegerType())]
    return T.StructType(cols + [T.StructField(n, t) for n, t in meta])


def _partition(lines):
    schema = _schema()
    names = [f.name for f in schema.fields]
    casts = [int if isinstance(f.dataType, T.IntegerType) else
             float if isinstance(f.dataType, T.DoubleType) else str for f in schema.fields]
    for line in lines:
        for r in game_rows(json.loads(line)):
            yield tuple(cast(r[n]) for n, cast in zip(names, casts))


def build(spark):
    files = sorted(str(p) for p in BRONZE.glob("*.jsonl.gz"))
    if not files:
        raise SystemExit("no bronze files: run python -m chesspipe.ml.lichess first")
    lines = spark.sparkContext.textFile(",".join(files), minPartitions=64)
    df = spark.createDataFrame(lines.mapPartitions(_partition), _schema())
    bucket = F.pmod(F.hash("game_id"), F.lit(10))
    df = df.withColumn("split", F.when(bucket < 8, "train").when(bucket == 8, "val").otherwise("test"))
    df.write.mode("overwrite").partitionBy("split").parquet(str(SILVER))
    out = spark.read.parquet(str(SILVER))
    stats = out.groupBy("split").agg(F.count("*").alias("positions"),
                                     F.countDistinct("game_id").alias("games"),
                                     F.round(100 * F.avg("is_blunder"), 2).alias("blunder_pct"))
    for r in stats.orderBy("split").collect():
        print(f"[dataset] {r['split']:<5} {r['positions']:>10,} positions  {r['games']:>7,} games  "
              f"{r['blunder_pct']}% blunders")


if __name__ == "__main__":
    s = spark_session()
    s.sparkContext.setLogLevel("ERROR")
    build(s)
    s.stop()
