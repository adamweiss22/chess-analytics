"""Position features for the blunder-risk model.

Everything here is known *before* the player to move chooses a move: the
board, both clocks, both ratings, the engine's evaluation of the current
position, and what happened on the previous moves. Think time on the move
itself is deliberately excluded (it is only known after the move).

The same function builds features for Lichess training data, for your own
games, and for live scoring, so training and serving cannot drift apart.
"""
import math

import chess

VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0}
ATTACKER_VALUE = {**VALUE, chess.KING: 100}   # a king can only take undefended pieces
CAP = 1000          # centipawn cap, same as the analysis pipeline
START_EVAL = 20     # typical engine eval of the starting position

# Feature groups, for ablations. Order is the model's column order.
CONTEXT = ["mover_elo", "opp_elo", "elo_diff", "base_seconds", "increment",
           "clock", "clock_frac", "opp_clock_frac", "clock_ratio", "low_clock",
           "prev_spent", "opp_prev_spent", "ply", "move_number"]
BOARD = ["n_legal", "n_captures", "n_checks", "in_check", "mat_us", "mat_them", "mat_diff",
         "mat_total", "queens_on", "hang_us", "hang_us_max", "hang_them", "hang_them_max",
         "pinned_us", "king_zone_attacked", "opp_last_capture"]
ENGINE = ["eval_before", "win_before", "abs_eval", "last_swing"]
FEATURES = CONTEXT + BOARD + ENGINE


def win_pct(cp):
    """Centipawns (for the side to judge) -> chance of winning, 0-100 (Lichess model)."""
    return 50 + 50 * (2 / (1 + math.exp(-0.00368208 * cp)) - 1)


def _material(board, color):
    return sum(len(board.pieces(pt, color)) * v for pt, v in VALUE.items())


def _hanging(board, color):
    """Pieces of `color` that are attacked and either undefended or attacked by
    something cheaper. Returns (count, value of the most valuable one)."""
    n = top = 0
    for sq in chess.SquareSet(board.occupied_co[color]):
        pt = board.piece_type_at(sq)
        if pt == chess.KING:
            continue
        attackers = board.attackers(not color, sq)
        if not attackers:
            continue
        cheapest = min(ATTACKER_VALUE[board.piece_type_at(a)] for a in attackers)
        if not board.is_attacked_by(color, sq) or cheapest < VALUE[pt]:
            n += 1
            top = max(top, VALUE[pt])
    return n, top


def board_features(board):
    us, them = board.turn, not board.turn
    legal = list(board.legal_moves)
    hu, hu_max = _hanging(board, us)
    ht, ht_max = _hanging(board, them)
    king = board.king(us)
    zone = chess.SquareSet(chess.BB_KING_ATTACKS[king]) | chess.SquareSet.from_square(king)
    mu, mt = _material(board, us), _material(board, them)
    last = board.peek() if board.move_stack else None
    return {
        "n_legal": len(legal),
        "n_captures": sum(board.is_capture(m) for m in legal),
        "n_checks": sum(board.gives_check(m) for m in legal),
        "in_check": int(board.is_check()),
        "mat_us": mu, "mat_them": mt, "mat_diff": mu - mt, "mat_total": mu + mt,
        "queens_on": len(board.pieces(chess.QUEEN, chess.WHITE)) + len(board.pieces(chess.QUEEN, chess.BLACK)),
        "hang_us": hu, "hang_us_max": hu_max, "hang_them": ht, "hang_them_max": ht_max,
        "pinned_us": sum(board.is_pinned(us, sq) for sq in chess.SquareSet(board.occupied_co[us])),
        "king_zone_attacked": sum(board.is_attacked_by(them, sq) for sq in zone),
        "opp_last_capture": int(last is not None and _was_capture(board, last)),
    }


def _was_capture(board, move):
    b = board.copy(stack=1)
    b.pop()
    return b.is_capture(move)


def context_features(*, mover_elo, opp_elo, base_seconds, increment, clock, opp_clock,
                     prev_spent, opp_prev_spent, ply, eval_before, eval_prev):
    """eval_before: mover's-view centipawns now; eval_prev: mover's-view
    centipawns before the opponent's last move (None at the start)."""
    base = base_seconds or 1
    e = max(-CAP, min(CAP, eval_before))
    return {
        "mover_elo": mover_elo, "opp_elo": opp_elo, "elo_diff": mover_elo - opp_elo,
        "base_seconds": base_seconds, "increment": increment,
        "clock": clock, "clock_frac": clock / base, "opp_clock_frac": opp_clock / base,
        "clock_ratio": clock / max(opp_clock, 1.0), "low_clock": int(clock / base < 0.1 or clock < 20),
        "prev_spent": prev_spent if prev_spent is not None else -1.0,
        "opp_prev_spent": opp_prev_spent if opp_prev_spent is not None else -1.0,
        "ply": ply, "move_number": (ply + 1) // 2,
        "eval_before": e, "win_before": win_pct(e), "abs_eval": abs(e),
        "last_swing": 0 if eval_prev is None else e - max(-CAP, min(CAP, eval_prev)),
    }


def features(board, **ctx):
    """All model features for the position `board` (player to move = board.turn)."""
    return {**context_features(**ctx), **board_features(board)}


def label(eval_before, eval_after):
    """Mover's-view centipawns before/after the move -> win-probability drop."""
    cap = lambda v: max(-CAP, min(CAP, v))
    return max(0.0, win_pct(cap(eval_before)) - win_pct(cap(eval_after)))
