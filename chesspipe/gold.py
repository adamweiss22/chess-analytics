"""Gold: Spark SQL aggregates describing play style. Each table is written to
data/gold/<name> as parquet and bundled into report_data.json for the report."""
import datetime
import decimal
import json

from . import config

WDL = """count(*) AS games,
         sum(int(outcome = 'win')) AS wins, sum(int(outcome = 'draw')) AS draws,
         sum(int(outcome = 'loss')) AS losses, round(avg(score) * 100, 1) AS score"""

PHASE = """CASE WHEN move_number <= 10 THEN '1 Opening (moves 1-10)'
                WHEN move_number <= 25 THEN '2 Middlegame (11-25)'
                ELSE '3 Endgame (26+)' END"""

RATES = """count(*) AS moves,
           round(100 * avg(int(label = 'blunder')), 2) AS blunders,
           round(100 * avg(int(label = 'mistake')), 2) AS mistakes,
           round(100 * avg(int(label = 'inaccuracy')), 2) AS inaccuracies,
           round(avg(accuracy), 1) AS accuracy, round(avg(cp_loss), 1) AS cp_loss"""

QUERIES = {
    "summary": f"""
        SELECT {WDL}, min(date(end_ts)) AS first_game, max(date(end_ts)) AS last_game,
               count(DISTINCT opponent) AS opponents FROM games""",
    "by_class": f"""
        SELECT time_class, {WDL}, round(avg(opp_rating)) AS avg_opp,
               max_by(my_rating, end_ts) AS current_rating, max(my_rating) AS peak_rating
        FROM games GROUP BY time_class ORDER BY games DESC""",
    "rating": """
        SELECT time_class, date(end_ts) AS day, max_by(my_rating, end_ts) AS rating
        FROM games WHERE rated AND time_class IN
            (SELECT time_class FROM games GROUP BY 1 HAVING count(*) >= 20)
        GROUP BY 1, 2 ORDER BY 2""",
    "openings": f"""
        SELECT my_color, opening_family, {WDL} FROM games
        GROUP BY 1, 2 HAVING count(*) >= 10 ORDER BY games DESC""",
    "terminations": """
        SELECT outcome, termination, count(*) AS games FROM games
        GROUP BY 1, 2 ORDER BY games DESC""",
    "by_hour": f"SELECT hour(end_ts) AS hour, {WDL} FROM games GROUP BY 1 ORDER BY 1",
    "by_weekday": f"""
        SELECT dayofweek(end_ts) AS dow, date_format(end_ts, 'E') AS weekday, {WDL}
        FROM games GROUP BY 1, 2 ORDER BY 1""",
    "by_rating_gap": f"""
        SELECT CASE WHEN gap <= -40 THEN '1 Opponent 40+ lower'
                    WHEN gap <= -15 THEN '2 Opponent 15-39 lower'
                    WHEN gap < 15 THEN '3 Within 15 points'
                    WHEN gap < 40 THEN '4 Opponent 15-39 higher'
                    ELSE '5 Opponent 40+ higher' END AS bucket, {WDL}
        FROM gaps GROUP BY 1 ORDER BY 1""",
    # sessions: a gap of 30+ minutes between games starts a new one
    "after_result": f"""
        SELECT prev_outcome, {WDL} FROM sessions
        WHERE NOT new_session GROUP BY 1 ORDER BY 1""",
    "by_session_game": f"""
        SELECT least(game_in_session, 8) AS game_in_session, {WDL}
        FROM sessions GROUP BY 1 ORDER BY 1""",
    "time_by_phase": f"""
        SELECT time_class, {PHASE} AS phase, round(avg(time_spent), 2) AS avg_seconds,
               count(*) AS moves
        FROM moves WHERE is_mine AND time_class IN ('blitz', 'rapid', 'bullet')
        GROUP BY 1, 2 HAVING count(*) >= 200 ORDER BY 1, 2""",
    "clock_at_end": """
        SELECT g.time_class, g.outcome, round(100 * avg(m.clock_frac), 1) AS pct_clock_left,
               count(*) AS games
        FROM games g JOIN (SELECT game_id, min_by(clock_frac, clock) AS clock_frac
                           FROM moves WHERE is_mine GROUP BY 1) m USING (game_id)
        WHERE g.time_class IN ('blitz', 'rapid') GROUP BY 1, 2 ORDER BY 1, 2""",
}

ENGINE_QUERIES = {
    "quality": f"""
        SELECT time_class, is_mine, {RATES} FROM em
        WHERE time_class IN (SELECT time_class FROM games GROUP BY 1 HAVING count(*) >= 20)
        GROUP BY 1, 2 ORDER BY 1, 2""",
    "quality_overall": f"SELECT is_mine, {RATES}, count(DISTINCT game_id) AS games FROM em GROUP BY 1",
    "quality_by_phase": f"SELECT {PHASE} AS bucket, is_mine, {RATES} FROM em GROUP BY 1, 2 ORDER BY 1, 2",
    "quality_by_clock": f"""
        SELECT CASE WHEN clock_frac >= 0.5 THEN '1 Over half the clock left'
                    WHEN clock_frac >= 0.25 THEN '2 25-50% left'
                    WHEN clock_frac >= 0.10 THEN '3 10-25% left'
                    ELSE '4 Under 10% left' END AS bucket, {RATES}
        FROM em WHERE is_mine AND clock_frac IS NOT NULL GROUP BY 1 ORDER BY 1""",
    "quality_by_think": f"""
        SELECT CASE WHEN time_spent < 2 THEN '1 Under 2s'
                    WHEN time_spent < 5 THEN '2 2-5s'
                    WHEN time_spent < 15 THEN '3 5-15s'
                    WHEN time_spent < 30 THEN '4 15-30s'
                    ELSE '5 Over 30s' END AS bucket, {RATES}
        FROM em WHERE is_mine AND time_spent IS NOT NULL AND move_number > 5
        GROUP BY 1 ORDER BY 1""",
    "quality_by_piece": f"""
        SELECT CASE substr(san, 1, 1) WHEN 'K' THEN 'King' WHEN 'Q' THEN 'Queen'
                    WHEN 'R' THEN 'Rook' WHEN 'B' THEN 'Bishop' WHEN 'N' THEN 'Knight'
                    WHEN 'O' THEN 'Castling' ELSE 'Pawn' END AS bucket, {RATES}
        FROM em WHERE is_mine GROUP BY 1 ORDER BY blunders DESC""",
    "quality_by_month": f"""
        SELECT date_format(end_ts, 'yyyy-MM') AS month, {RATES}
        FROM em WHERE is_mine GROUP BY 1 HAVING count(*) >= 300 ORDER BY 1""",
    "quality_by_opening": f"""
        SELECT my_color, opening_family, count(DISTINCT game_id) AS games, {RATES}
        FROM em WHERE is_mine GROUP BY 1, 2 HAVING count(DISTINCT game_id) >= 10""",
    # did I ever stand clearly better (+3) / clearly worse (-3), and what happened?
    "conversion": """
        SELECT sum(int(best >= 300)) AS had_winning,
               sum(int(best >= 300 AND outcome = 'win')) AS converted,
               sum(int(worst <= -300)) AS had_losing,
               sum(int(worst <= -300 AND outcome != 'loss')) AS saved,
               count(*) AS games
        FROM (SELECT game_id, first(outcome) AS outcome, max(my_eval) AS best,
                     min(my_eval) AS worst FROM em GROUP BY 1)""",
    "worst_blunders": """
        SELECT url, date(end_ts) AS day, time_class, opening_family, move_number, san,
               best_move, round(my_eval_before / 100, 1) AS eval_before,
               round(my_eval / 100, 1) AS eval_after, round(win_drop, 1) AS win_drop,
               round(time_spent, 1) AS time_spent, outcome
        FROM em WHERE is_mine AND label = 'blunder'
        ORDER BY win_drop DESC, end_ts DESC LIMIT 15""",
}


EVAL_COLS = {"game_id": "string", "ply": "int", "eval_before": "int", "eval_after": "int",
             "cp_loss": "int", "win_drop": "double", "accuracy": "double", "label": "string",
             "best_move": "string"}


def load_evals(spark):
    """Per-move evaluations: the deep analysis in SQLite, plus the older shallow
    parquet evals for any game the deep analysis has not reached yet."""
    from pyspark.sql import functions as F
    from . import db

    def shape(df):
        return df.select([F.col(c).cast(t).alias(c) for c, t in EVAL_COLS.items()])

    frames = []
    if config.DB.exists():
        conn = db.connect()
        pdf = db.evals_frame(conn)
        conn.close()
        if len(pdf):
            # hand off through parquet: Spark 3.5's pandas bridge breaks on Python 3.12
            snap = config.DATA / "silver" / "evals_deep.parquet"
            pdf.to_parquet(snap, index=False)
            frames.append(shape(spark.read.parquet(str(snap))))
    if config.SILVER_EVALS.exists() and any(config.SILVER_EVALS.glob("*.parquet")):
        legacy = shape(spark.read.parquet(str(config.SILVER_EVALS)))
        if frames:
            legacy = legacy.join(frames[0].select("game_id").distinct(), "game_id", "left_anti")
        frames.append(legacy)
    if not frames:
        return None
    out = frames[0]
    for f in frames[1:]:
        out = out.unionByName(f)
    return out


def _plain(v):
    if isinstance(v, (datetime.date, datetime.datetime)):
        return v.isoformat()
    if isinstance(v, decimal.Decimal):
        return float(v)
    return v


def build(spark, user=config.USERNAME):
    spark.read.parquet(str(config.SILVER_GAMES)).drop("pgn").createOrReplaceTempView("games")
    spark.read.parquet(str(config.SILVER_MOVES)).createOrReplaceTempView("moves")
    spark.sql("""
        SELECT *, sum(int(new_session)) OVER (ORDER BY end_ts) AS session_id FROM (
            SELECT *, lag(outcome) OVER (ORDER BY end_ts) AS prev_outcome,
                   coalesce(unix_timestamp(end_ts) - unix_timestamp(lag(end_ts) OVER (ORDER BY end_ts))
                            > 1800, true) AS new_session
            FROM games)""").createOrReplaceTempView("s0")
    spark.sql("""SELECT *, row_number() OVER (PARTITION BY session_id ORDER BY end_ts)
                 AS game_in_session FROM s0""").createOrReplaceTempView("sessions")

    # The API reports post-game ratings. Recover the pre-game gap: my previous
    # rating in that time class, and the opponent's rating with my change undone.
    spark.sql("""
        SELECT *, (opp_rating + my_rating - pre_rating) - pre_rating AS gap FROM (
            SELECT *, lag(my_rating) OVER (PARTITION BY time_class ORDER BY end_ts) AS pre_rating
            FROM games WHERE rated) WHERE pre_rating IS NOT NULL""").createOrReplaceTempView("gaps")

    queries = dict(QUERIES)
    evals = load_evals(spark)
    has_evals = evals is not None
    if has_evals:
        evals.createOrReplaceTempView("evals")
        spark.sql("""
            SELECT g.*, m.ply, m.san, m.move_number, m.is_mine, m.time_spent, m.clock_frac,
                   e.cp_loss, e.win_drop, e.accuracy, e.label, e.best_move,
                   e.eval_after * IF(g.my_color = 'white', 1, -1) AS my_eval,
                   e.eval_before * IF(g.my_color = 'white', 1, -1) AS my_eval_before
            FROM evals e JOIN moves m USING (game_id, ply) JOIN games g USING (game_id)
        """).createOrReplaceTempView("em")
        queries.update(ENGINE_QUERIES)

    data = {"user": user, "has_engine": has_evals,
            "generated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M")}
    for name, sql in queries.items():
        df = spark.sql(sql).cache()
        df.write.mode("overwrite").parquet(str(config.GOLD / name))
        data[name] = [{k: _plain(v) for k, v in r.asDict().items()} for r in df.collect()]
    (config.GOLD / "report_data.json").write_text(json.dumps(data))
    print(f"[gold] {len(queries)} tables -> {config.GOLD}"
          + ("" if has_evals else " (no engine evals yet)"))
    return data
