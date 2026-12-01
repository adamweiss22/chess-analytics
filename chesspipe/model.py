"""Turn one raw chess.com API game into a row from the player's point of view.

Plain Python (no Spark) so the real-time path can use it. The rules mirror
transform.py, which does the same thing in bulk for the batch path.
"""
import re

DRAW_CODES = {"agreed", "repetition", "stalemate", "insufficient", "50move",
              "timevsinsufficient"}
_FAMILY = re.compile(r"^(.*?(?:Defense|Opening|Game|Gambit|Attack|System))")


def opening_names(eco_url):
    m = re.search(r"openings/(.*)$", eco_url or "")
    name = re.sub(r"\s\d.*$", "", m.group(1).replace("-", " ")).strip() if m else ""
    if not name:
        return "Unknown", "Unknown"
    fam = _FAMILY.match(name)
    return name, fam.group(1) if fam else name


def time_control(tc):
    """'600' -> (600, 0); '180+2' -> (180, 2); daily '1/259200' -> (259200, 0)."""
    tc = tc or ""
    base = re.match(r"^(?:\d+/)?(\d+)", tc)
    inc = re.search(r"\+(\d+)$", tc)
    return (int(base.group(1)) if base else None, int(inc.group(1)) if inc else 0)


def is_standard(raw):
    return raw.get("rules") == "chess" and bool(raw.get("pgn"))


def normalize_game(raw, user):
    white = raw["white"]["username"].lower() == user.lower()
    me, opp = (raw["white"], raw["black"]) if white else (raw["black"], raw["white"])
    if me["result"] == "win":
        outcome, termination = "win", opp["result"]
    elif me["result"] in DRAW_CODES:
        outcome, termination = "draw", me["result"]
    else:
        outcome, termination = "loss", me["result"]
    eco = re.search(r'\[ECO "([^"]+)"\]', raw.get("pgn", ""))
    opening, family = opening_names(raw.get("eco"))
    base, inc = time_control(raw.get("time_control"))
    acc = (raw.get("accuracies") or {}).get("white" if white else "black")
    return {
        "game_id": raw["uuid"], "url": raw.get("url"), "end_time": raw.get("end_time"),
        "time_class": raw.get("time_class"), "time_control": raw.get("time_control"),
        "base_seconds": base, "increment": inc, "rated": int(bool(raw.get("rated"))),
        "my_color": "white" if white else "black",
        "my_rating": me.get("rating"), "opp_rating": opp.get("rating"),
        "opponent": opp.get("username"), "my_result": me["result"],
        "opp_result": opp["result"], "outcome": outcome, "termination": termination,
        "eco_code": eco.group(1) if eco else None, "opening": opening,
        "opening_family": family, "cc_accuracy": acc, "pgn": raw["pgn"],
    }
