"""Silver: Spark job turning raw archives into a games table and a moves table."""
import os
import re
import sys

from pyspark.sql import SparkSession, Window, functions as F, types as T

from . import config

PLAYER = T.StructType([
    T.StructField("rating", T.IntegerType()),
    T.StructField("result", T.StringType()),
    T.StructField("username", T.StringType()),
])
GAME = T.StructType([
    T.StructField("uuid", T.StringType()),
    T.StructField("url", T.StringType()),
    T.StructField("pgn", T.StringType()),
    T.StructField("time_control", T.StringType()),
    T.StructField("time_class", T.StringType()),
    T.StructField("rules", T.StringType()),
    T.StructField("rated", T.BooleanType()),
    T.StructField("end_time", T.LongType()),
    T.StructField("eco", T.StringType()),
    T.StructField("accuracies", T.StructType([
        T.StructField("white", T.DoubleType()),
        T.StructField("black", T.DoubleType()),
    ])),
    T.StructField("white", PLAYER),
    T.StructField("black", PLAYER),
])
ROOT = T.StructType([T.StructField("games", T.ArrayType(GAME))])

DRAW_CODES = ["agreed", "repetition", "stalemate", "insufficient", "50move",
              "timevsinsufficient"]

_MOVE = re.compile(r"(\d+)(\.{1,3})\s+(\S+)\s+\{\[%clk\s+([\d:.]+)\]\}")


@F.udf(T.ArrayType(T.StructType([
    T.StructField("ply", T.IntegerType()),
    T.StructField("san", T.StringType()),
    T.StructField("clock", T.DoubleType()),
])))
def parse_moves(pgn):
    if not pgn:
        return []
    out = []
    for num, dots, san, clk in _MOVE.findall(pgn.split("\n\n", 1)[-1]):
        secs = 0.0
        for part in clk.split(":"):
            secs = secs * 60 + float(part)
        out.append(((int(num) - 1) * 2 + (1 if dots == "." else 2), san, secs))
    return out


def spark_session():
    # Python workers must run the same interpreter as the driver (this venv),
    # not whatever python3 is first on PATH.
    os.environ["PYSPARK_PYTHON"] = sys.executable
    os.environ["PYSPARK_DRIVER_PYTHON"] = sys.executable
    return (SparkSession.builder.master("local[*]").appName("chesspipe")
            .config("spark.sql.shuffle.partitions", "8")
            .config("spark.ui.showConsoleProgress", "false")
            .config("spark.driver.memory", "2g")
            .getOrCreate())


def transform(spark, user=config.USERNAME):
    raw = (spark.read.schema(ROOT).option("multiLine", True)
           .json(str(config.BRONZE / "*.json")))
    g = (raw.select(F.explode("games").alias("g")).select("g.*")
         .where(F.col("rules") == "chess")       # skip variants
         .dropDuplicates(["uuid"]))

    me_white = F.lower(F.col("white.username")) == user.lower()
    me, opp = (lambda f: F.when(me_white, F.col(f"white.{f}")).otherwise(F.col(f"black.{f}")),
               lambda f: F.when(me_white, F.col(f"black.{f}")).otherwise(F.col(f"white.{f}")))

    opening = F.regexp_replace(F.regexp_extract("eco", r"openings/(.*)$", 1), "-", " ")
    opening = F.trim(F.regexp_replace(opening, r"\s\d.*$", ""))   # drop move suffixes
    family = F.regexp_extract(
        opening, r"^(.*?(?:Defense|Opening|Game|Gambit|Attack|System))", 1)

    games = (g.select(
        F.col("uuid").alias("game_id"), "url",
        F.timestamp_seconds("end_time").alias("end_ts"),   # session (local) timezone
        "time_class", "time_control", "rated",
        F.regexp_extract("time_control", r"^(?:\d+/)?(\d+)", 1).cast("int").alias("base_seconds"),
        F.coalesce(F.regexp_extract("time_control", r"\+(\d+)$", 1).cast("int"),
                   F.lit(0)).alias("increment"),
        F.when(me_white, "white").otherwise("black").alias("my_color"),
        me("rating").alias("my_rating"), opp("rating").alias("opp_rating"),
        opp("username").alias("opponent"),
        me("result").alias("my_result"), opp("result").alias("opp_result"),
        F.when(me_white, F.col("accuracies.white")).otherwise(F.col("accuracies.black"))
         .alias("cc_accuracy"),
        F.regexp_extract("pgn", r'\[ECO "([^"]+)"\]', 1).alias("eco_code"),
        F.when(opening == "", "Unknown").otherwise(opening).alias("opening"),
        F.when(family != "", family).when(opening == "", "Unknown").otherwise(opening)
         .alias("opening_family"),
        "pgn",
    ).withColumn("outcome",
        F.when(F.col("my_result") == "win", "win")
         .when(F.col("my_result").isin(DRAW_CODES), "draw").otherwise("loss"))
     # how the game ended: the loser's result code (or the draw type)
     .withColumn("termination",
        F.when(F.col("outcome") == "win", F.col("opp_result")).otherwise(F.col("my_result")))
     .withColumn("score",
        F.when(F.col("outcome") == "win", 1.0).when(F.col("outcome") == "draw", 0.5)
         .otherwise(0.0)))

    moves_raw = (games.select("game_id", "my_color", "time_class", "base_seconds",
                              "increment", F.explode(parse_moves("pgn")).alias("m"))
                 .select("*", "m.*").drop("m")
                 .withColumn("color", F.when(F.col("ply") % 2 == 1, "white").otherwise("black")))
    w = Window.partitionBy("game_id", "color").orderBy("ply")
    spent = F.coalesce(F.lag("clock").over(w), F.col("base_seconds")) - F.col("clock") + F.col("increment")
    moves = (moves_raw
             .withColumn("is_mine", F.col("color") == F.col("my_color"))
             .withColumn("move_number", F.ceil(F.col("ply") / 2).cast("int"))
             # daily games use a per-move clock, so think time is not comparable
             .withColumn("time_spent", F.when(F.col("time_class") != "daily", F.greatest(spent, F.lit(0.0))))
             .withColumn("clock_frac", F.when(F.col("time_class") != "daily",
                                              F.col("clock") / F.col("base_seconds")))
             .drop("my_color", "base_seconds", "increment"))

    games.write.mode("overwrite").parquet(str(config.SILVER_GAMES))
    moves.write.mode("overwrite").parquet(str(config.SILVER_MOVES))
    n = spark.read.parquet(str(config.SILVER_GAMES)).count()
    m = spark.read.parquet(str(config.SILVER_MOVES)).count()
    print(f"[transform] {n} games, {m} moves -> {config.SILVER_GAMES.parent}")
