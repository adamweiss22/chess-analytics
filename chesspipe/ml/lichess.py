"""Bronze: stream a capped sample of the Lichess open database (CC0).

Reads the monthly .pgn.zst over HTTP and decompresses it on the fly, so only
the bytes needed are downloaded. Keeps rated blitz and rapid games whose moves
carry both Stockfish evaluations ([%eval]) and clocks ([%clk]) - about 9% of
games - and writes them as gzipped JSON lines, 10k games per file.

    python -m chesspipe.ml.lichess --month 2026-11 --max-games 100000
"""
import argparse
import gzip
import io
import json
import re
import time

import requests
import zstandard

from .. import config

URL = "https://database.lichess.org/standard/lichess_db_standard_rated_{month}.pgn.zst"
OUT = config.DATA / "lichess" / "bronze"
KEEP_EVENTS = {"Rated Blitz game", "Rated Rapid game"}
HEADER = re.compile(r'^\[(\w+) "(.*)"\]$')


class CountingStream(io.RawIOBase):
    """File-like wrapper over an HTTP response that counts compressed bytes."""

    def __init__(self, resp):
        self.it = resp.iter_content(1 << 20)
        self.buf, self.bytes = b"", 0

    def readable(self):
        return True

    def readinto(self, b):
        while not self.buf:
            try:
                self.buf = next(self.it)
            except StopIteration:
                return 0
            self.bytes += len(self.buf)
        n = min(len(b), len(self.buf))
        b[:n], self.buf = self.buf[:n], self.buf[n:]
        return n


def games(text_stream):
    """Yield (headers, movetext) for each game in a PGN text stream."""
    headers, moves = {}, []
    for line in text_stream:
        line = line.rstrip("\n")
        if line.startswith("["):
            if moves:                       # a new game starts
                yield headers, " ".join(moves)
                headers, moves = {}, []
            m = HEADER.match(line)
            if m:
                headers[m.group(1)] = m.group(2)
        elif line:
            moves.append(line)
    if moves:
        yield headers, " ".join(moves)


def keep(h, movetext):
    return (h.get("Event") in KEEP_EVENTS and "%eval" in movetext and "%clk" in movetext
            and h.get("TimeControl", "-") != "-" and h.get("Variant", "Standard") == "Standard"
            and h.get("WhiteElo", "?").isdigit() and h.get("BlackElo", "?").isdigit())


def ingest(month, max_games, max_mb):
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob(f"{month}-*.jsonl.gz"):
        old.unlink()
    url = URL.format(month=month)
    resp = requests.get(url, stream=True, timeout=60,
                        headers={"User-Agent": config.USER_AGENT})
    resp.raise_for_status()
    raw = CountingStream(resp)
    text = io.TextIOWrapper(zstandard.ZstdDecompressor().stream_reader(raw, read_across_frames=True),
                            encoding="utf-8", errors="replace")
    t0, seen, kept, part, rows = time.time(), 0, 0, 0, []

    def flush():
        nonlocal part, rows
        if rows:
            with gzip.open(OUT / f"{month}-{part:04d}.jsonl.gz", "wt") as f:
                f.writelines(json.dumps(r) + "\n" for r in rows)
            part, rows = part + 1, []

    try:
        for h, mt in games(text):
            seen += 1
            if keep(h, mt):
                kept += 1
                rows.append({
                    "game_id": h.get("Site", "").rsplit("/", 1)[-1], "event": h["Event"],
                    "white_elo": int(h["WhiteElo"]), "black_elo": int(h["BlackElo"]),
                    "time_control": h["TimeControl"], "result": h.get("Result"),
                    "termination": h.get("Termination"), "eco": h.get("ECO"),
                    "opening": h.get("Opening"), "movetext": mt,
                })
                if len(rows) == 10_000:
                    flush()
            if seen % 200_000 == 0:
                mb = raw.bytes / 1e6
                print(f"[lichess] {seen:,} games read, {kept:,} kept, {mb:,.0f} MB downloaded, "
                      f"{mb / (time.time() - t0):.1f} MB/s", flush=True)
            if kept >= max_games or raw.bytes >= max_mb * 1e6:
                break
    finally:
        resp.close()
        flush()
    print(f"[lichess] done: {seen:,} games read, {kept:,} kept in {part} files, "
          f"{raw.bytes / 1e6:,.0f} MB downloaded in {(time.time() - t0) / 60:.1f} min")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--month", default="2026-11")
    p.add_argument("--max-games", type=int, default=100_000)
    p.add_argument("--max-mb", type=int, default=800)
    a = p.parse_args()
    ingest(a.month, a.max_games, a.max_mb)
