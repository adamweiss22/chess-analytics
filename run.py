#!/usr/bin/env python
"""Run the whole pipeline: ingest -> transform -> engine -> gold -> report.

    .venv/bin/python run.py                 # incremental run for the default user
    .venv/bin/python run.py --user someone  # a different chess.com account
    .venv/bin/python run.py --engine-limit 200   # only analyse the 200 newest games
    .venv/bin/python run.py --skip-engine   # no Stockfish stage
"""
import argparse

from chesspipe import config, engine, gold, ingest, report, transform


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--user", default=config.USERNAME)
    p.add_argument("--refresh-all", action="store_true", help="re-download every month")
    p.add_argument("--skip-ingest", action="store_true")
    p.add_argument("--skip-engine", action="store_true")
    p.add_argument("--engine-limit", type=int, help="max new games to analyse this run")
    p.add_argument("--engine-nodes", type=int, default=config.ENGINE_NODES)
    a = p.parse_args()

    if not a.skip_ingest:
        ingest.ingest(a.user, a.refresh_all)
    spark = transform.spark_session()
    spark.sparkContext.setLogLevel("ERROR")
    transform.transform(spark, a.user)
    if not a.skip_engine:
        engine.analyse(limit=a.engine_limit, nodes=a.engine_nodes)
    data = gold.build(spark, a.user)
    spark.stop()
    report.render(data)


if __name__ == "__main__":
    main()
