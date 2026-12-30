"""Compact board encoding for the neural model.

Each position becomes 12 bitboards (64-bit ints: 6 piece types for the side to
move, then 6 for the opponent), always from the mover's point of view: when
Black is to move the board is flipped so the mover's pieces start at the
bottom. Plus 5 flags: castling rights (us K/Q, them K/Q) and en passant.

12 int64s is 96 bytes a position, so all 5.3M training positions fit in about
500 MB of RAM; the network expands them to 12x8x8 planes on the GPU per batch.
Encoding takes about 40 s for the training split on 8 cores, so it is done in
memory at training time rather than cached to disk.
"""
from multiprocessing import Pool

import chess
import numpy as np


PIECES = [chess.PAWN, chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN, chess.KING]


def encode(fen):
    b = chess.Board(fen)
    us, them = b.turn, not b.turn
    flip = chess.flip_vertical if us == chess.BLACK else (lambda x: x)
    bbs = [flip(b.pieces_mask(pt, c)) for c in (us, them) for pt in PIECES]
    ep = b.ep_square is not None
    flags = [b.has_kingside_castling_rights(us), b.has_queenside_castling_rights(us),
             b.has_kingside_castling_rights(them), b.has_queenside_castling_rights(them), ep]
    return bbs, flags


def _encode_chunk(fens):
    bb = np.empty((len(fens), 12), dtype=np.uint64)
    fl = np.empty((len(fens), 5), dtype=np.uint8)
    for i, f in enumerate(fens):
        b, g = encode(f)
        bb[i], fl[i] = b, g
    return bb, fl


def encode_fens(fens, workers=8, chunk=50_000):
    parts = [fens[i:i + chunk] for i in range(0, len(fens), chunk)]
    with Pool(workers) as pool:
        out = pool.map(_encode_chunk, parts)
    return (np.concatenate([o[0] for o in out]).view(np.int64),
            np.concatenate([o[1] for o in out]))
