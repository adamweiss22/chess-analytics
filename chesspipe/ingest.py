"""Bronze: pull monthly game archives from the chess.com public API.

Incremental: finished months are immutable, so they are downloaded once.
The two most recent months are always re-fetched (games still being added).
"""
import json
import time

import requests

from . import config


def _get(session, url):
    for attempt in range(5):
        r = session.get(url, timeout=30)
        if r.status_code == 429:  # rate limited: back off and retry
            time.sleep(2 ** attempt)
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError(f"rate limited fetching {url}")


def ingest(user=config.USERNAME, refresh_all=False):
    config.BRONZE.mkdir(parents=True, exist_ok=True)
    s = requests.Session()
    s.headers["User-Agent"] = config.USER_AGENT

    archives = _get(s, config.API.format(user=user) + "/archives")["archives"]
    fetched = games = 0
    for i, url in enumerate(archives):
        year, month = url.rstrip("/").split("/")[-2:]
        out = config.BRONZE / f"{year}-{month}.json"
        mutable = i >= len(archives) - 2
        if out.exists() and not mutable and not refresh_all:
            continue
        payload = _get(s, url)
        tmp = out.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload))
        tmp.replace(out)
        fetched += 1
        games += len(payload.get("games", []))
    print(f"[ingest] {user}: {len(archives)} monthly archives, "
          f"fetched {fetched} ({games} games) -> {config.BRONZE}")


if __name__ == "__main__":
    ingest()
