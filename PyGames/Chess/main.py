"""
PYGAME CHESS — full rules, a built-in computer opponent, and a clean UI.

Install:  pip install pygame
Run:      python chess_game.py

Features
  * Every rule: castling, en passant, promotion (choose the piece), check,
    checkmate, stalemate, 50-move rule, threefold repetition, insufficient material
  * Play vs the computer (as White or Black) or two players on one computer
  * Computer levels: Easy / Medium / Hard (alpha-beta search, runs in background)
  * Click-to-move or drag-and-drop, legal-move dots, last-move & check highlights
  * Move list in standard notation, undo, flip board, smooth move animation
  * Optional chess clocks (3+2, 5+0, 10+0), captured pieces + material balance
  * Save the game as PGN, synthesised move sounds (no asset files)

Keys:  N new game · U / Ctrl+Z undo · F flip board · S save PGN · M mute · Esc deselect
"""
import math
import os
import random
import sys
import threading
import time
from array import array

import pygame

# ============================================================================
# CHESS ENGINE  (board index: sq = rank*8 + file, a1 = 0, h8 = 63)
# ============================================================================
FILES = "abcdefgh"
START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


def sq_name(sq):
    return FILES[sq % 8] + str(sq // 8 + 1)


def _table(offsets):
    t = []
    for sq in range(64):
        r, f = divmod(sq, 8)
        t.append([(r + dr) * 8 + f + df for dr, df in offsets
                  if 0 <= r + dr < 8 and 0 <= f + df < 8])
    return t


def _rays(dirs):
    t = []
    for sq in range(64):
        r, f = divmod(sq, 8)
        rays = []
        for dr, df in dirs:
            ray, rr, ff = [], r + dr, f + df
            while 0 <= rr < 8 and 0 <= ff < 8:
                ray.append(rr * 8 + ff)
                rr += dr
                ff += df
            rays.append(ray)
        t.append(rays)
    return t


KNIGHT = _table([(1, 2), (2, 1), (-1, 2), (-2, 1), (1, -2), (2, -1), (-1, -2), (-2, -1)])
KING = _table([(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)])
ROOK_RAYS = _rays([(1, 0), (-1, 0), (0, 1), (0, -1)])
BISHOP_RAYS = _rays([(1, 1), (1, -1), (-1, 1), (-1, -1)])
VALUE = {"p": 100, "n": 320, "b": 330, "r": 500, "q": 900, "k": 0}


def color_of(p):
    return "w" if p.isupper() else "b"


class Move:
    __slots__ = ("frm", "to", "promo")

    def __init__(self, frm, to, promo=None):
        self.frm, self.to, self.promo = frm, to, promo

    def __eq__(self, o):
        return isinstance(o, Move) and (self.frm, self.to, self.promo) == (o.frm, o.to, o.promo)

    def __hash__(self):
        return hash((self.frm, self.to, self.promo))

    def uci(self):
        return sq_name(self.frm) + sq_name(self.to) + (self.promo.lower() if self.promo else "")

    __repr__ = uci


class Position:
    def __init__(self, fen=START_FEN):
        self.set_fen(fen)

    # ----- FEN ------------------------------------------------------------
    def set_fen(self, fen):
        parts = fen.split()
        self.board = [None] * 64
        for i, row in enumerate(parts[0].split("/")):
            f = 0
            for ch in row:
                if ch.isdigit():
                    f += int(ch)
                else:
                    self.board[(7 - i) * 8 + f] = ch
                    f += 1
        self.turn = parts[1]
        self.castling = "" if parts[2] == "-" else parts[2]
        self.ep = None if parts[3] == "-" else FILES.index(parts[3][0]) + (int(parts[3][1]) - 1) * 8
        self.halfmove = int(parts[4]) if len(parts) > 4 else 0
        self.fullmove = int(parts[5]) if len(parts) > 5 else 1
        self.history = []
        self.keys = [self.key()]

    def fen(self):
        rows = []
        for r in range(7, -1, -1):
            s, empty = "", 0
            for f in range(8):
                p = self.board[r * 8 + f]
                if p is None:
                    empty += 1
                else:
                    s += (str(empty) if empty else "") + p
                    empty = 0
            rows.append(s + (str(empty) if empty else ""))
        ep = sq_name(self.ep) if self.ep is not None else "-"
        return f"{'/'.join(rows)} {self.turn} {self.castling or '-'} {ep} {self.halfmove} {self.fullmove}"

    def copy(self):
        p = Position.__new__(Position)
        p.board = self.board[:]
        p.turn, p.castling, p.ep = self.turn, self.castling, self.ep
        p.halfmove, p.fullmove = self.halfmove, self.fullmove
        p.history = []
        p.keys = self.keys[:]
        return p

    def key(self):
        ep = self.ep
        if ep is not None:     # only counts if an en-passant capture is actually possible
            pawn = "P" if self.turn == "w" else "p"
            src = ep - 8 if self.turn == "w" else ep + 8
            f = ep % 8
            if not ((f > 0 and self.board[src - 1] == pawn) or (f < 7 and self.board[src + 1] == pawn)):
                ep = None
        return (tuple(self.board), self.turn, self.castling, ep)

    # ----- attacks --------------------------------------------------------
    def attacked(self, sq, by):
        b = self.board
        f = sq % 8
        if by == "w":
            if sq >= 8:
                if f > 0 and b[sq - 9] == "P":
                    return True
                if f < 7 and b[sq - 7] == "P":
                    return True
            n, k, rq, bq = "N", "K", ("R", "Q"), ("B", "Q")
        else:
            if sq < 56:
                if f > 0 and b[sq + 7] == "p":
                    return True
                if f < 7 and b[sq + 9] == "p":
                    return True
            n, k, rq, bq = "n", "k", ("r", "q"), ("b", "q")
        for s in KNIGHT[sq]:
            if b[s] == n:
                return True
        for s in KING[sq]:
            if b[s] == k:
                return True
        for ray in ROOK_RAYS[sq]:
            for s in ray:
                if b[s] is not None:
                    if b[s] in rq:
                        return True
                    break
        for ray in BISHOP_RAYS[sq]:
            for s in ray:
                if b[s] is not None:
                    if b[s] in bq:
                        return True
                    break
        return False

    def king_sq(self, color):
        k = "K" if color == "w" else "k"
        return self.board.index(k)

    def in_check(self, color=None):
        color = color or self.turn
        return self.attacked(self.king_sq(color), "b" if color == "w" else "w")

    # ----- move generation ------------------------------------------------
    def pseudo_moves(self, captures_only=False):
        b, us = self.board, self.turn
        them = "b" if us == "w" else "w"
        moves = []
        add = moves.append
        for sq in range(64):
            p = b[sq]
            if p is None or color_of(p) != us:
                continue
            t = p.lower()
            if t == "p":
                d, start, last = (8, 1, 7) if us == "w" else (-8, 6, 0)
                r, f = divmod(sq, 8)
                one = sq + d
                promos = ("Q", "R", "B", "N") if us == "w" else ("q", "r", "b", "n")
                if not captures_only and b[one] is None:
                    if one // 8 == last:
                        for pr in promos:
                            add(Move(sq, one, pr))
                    else:
                        add(Move(sq, one))
                        if r == start and b[one + d] is None:
                            add(Move(sq, one + d))
                for df in (-1, 1):
                    if 0 <= f + df < 8:
                        to = one + df
                        target = b[to]
                        if (target is not None and color_of(target) == them) or to == self.ep:
                            if to // 8 == last:
                                for pr in promos:
                                    add(Move(sq, to, pr))
                            else:
                                add(Move(sq, to))
            elif t == "n" or t == "k":
                for to in (KNIGHT if t == "n" else KING)[sq]:
                    target = b[to]
                    if target is None:
                        if not captures_only:
                            add(Move(sq, to))
                    elif color_of(target) == them:
                        add(Move(sq, to))
                if t == "k" and not captures_only:
                    self._castles(sq, moves)
            else:
                rays = []
                if t in "rq":
                    rays += ROOK_RAYS[sq]
                if t in "bq":
                    rays += BISHOP_RAYS[sq]
                for ray in rays:
                    for to in ray:
                        target = b[to]
                        if target is None:
                            if not captures_only:
                                add(Move(sq, to))
                        else:
                            if color_of(target) == them:
                                add(Move(sq, to))
                            break
        return moves

    def _castles(self, sq, moves):
        b, c = self.board, self.castling
        if self.turn == "w" and sq == 4:
            if "K" in c and b[5] is None and b[6] is None and b[7] == "R" and \
                    not any(self.attacked(s, "b") for s in (4, 5, 6)):
                moves.append(Move(4, 6))
            if "Q" in c and b[3] is None and b[2] is None and b[1] is None and b[0] == "R" and \
                    not any(self.attacked(s, "b") for s in (4, 3, 2)):
                moves.append(Move(4, 2))
        elif self.turn == "b" and sq == 60:
            if "k" in c and b[61] is None and b[62] is None and b[63] == "r" and \
                    not any(self.attacked(s, "w") for s in (60, 61, 62)):
                moves.append(Move(60, 62))
            if "q" in c and b[59] is None and b[58] is None and b[57] is None and b[56] == "r" and \
                    not any(self.attacked(s, "w") for s in (60, 59, 58)):
                moves.append(Move(60, 58))

    def legal_moves(self, captures_only=False):
        us = self.turn
        out = []
        for m in self.pseudo_moves(captures_only):
            self.push(m)
            if not self.attacked(self.king_sq(us), self.turn):
                out.append(m)
            self.pop()
        return out

    # ----- make / unmake --------------------------------------------------
    def push(self, m):
        b = self.board
        piece = b[m.frm]
        captured = b[m.to]
        ep_capture_sq = None
        if piece in "Pp" and m.to == self.ep and captured is None:
            ep_capture_sq = m.to - 8 if piece == "P" else m.to + 8
            captured = b[ep_capture_sq]
            b[ep_capture_sq] = None
        self.history.append((m, piece, captured, ep_capture_sq, self.castling, self.ep, self.halfmove))
        b[m.to] = m.promo if m.promo else piece
        b[m.frm] = None
        if piece in "Kk" and abs(m.to - m.frm) == 2:            # castling: move the rook
            if m.to % 8 == 6:
                b[m.to - 1], b[m.to + 1] = b[m.to + 1], None
            else:
                b[m.to + 1], b[m.to - 2] = b[m.to - 2], None
        c = self.castling
        if c:
            if piece == "K":
                c = c.replace("K", "").replace("Q", "")
            elif piece == "k":
                c = c.replace("k", "").replace("q", "")
            for s, right in ((0, "Q"), (7, "K"), (56, "q"), (63, "k")):
                if m.frm == s or m.to == s:
                    c = c.replace(right, "")
            self.castling = c
        self.ep = (m.frm + m.to) // 2 if piece in "Pp" and abs(m.to - m.frm) == 16 else None
        self.halfmove = 0 if piece in "Pp" or captured else self.halfmove + 1
        if self.turn == "b":
            self.fullmove += 1
        self.turn = "b" if self.turn == "w" else "w"
        self.keys.append(self.key())

    def pop(self):
        m, piece, captured, ep_sq, castling, ep, halfmove = self.history.pop()
        self.keys.pop()
        b = self.board
        self.turn = "b" if self.turn == "w" else "w"
        if self.turn == "b":
            self.fullmove -= 1
        b[m.frm] = piece
        if ep_sq is not None:
            b[m.to] = None
            b[ep_sq] = captured
        else:
            b[m.to] = captured
        if piece in "Kk" and abs(m.to - m.frm) == 2:
            if m.to % 8 == 6:
                b[m.to + 1], b[m.to - 1] = b[m.to - 1], None
            else:
                b[m.to - 2], b[m.to + 1] = b[m.to + 1], None
        self.castling, self.ep, self.halfmove = castling, ep, halfmove
        return m

    # ----- game state -----------------------------------------------------
    def insufficient_material(self):
        pieces = [(p, i) for i, p in enumerate(self.board) if p and p not in "Kk"]
        if not pieces:
            return True
        if len(pieces) == 1 and pieces[0][0] in "NnBb":
            return True
        if all(p in "Bb" for p, _ in pieces):        # only bishops, all on one colour
            colours = {(i // 8 + i % 8) % 2 for _, i in pieces}
            return len(colours) == 1
        return False

    def outcome(self):
        """Returns (result, reason) or None. result: '1-0', '0-1', '1/2-1/2'."""
        if not self.legal_moves():
            if self.in_check():
                return ("0-1" if self.turn == "w" else "1-0", "Checkmate")
            return ("1/2-1/2", "Stalemate")
        if self.insufficient_material():
            return ("1/2-1/2", "Insufficient material")
        if self.halfmove >= 100:
            return ("1/2-1/2", "50-move rule")
        if self.keys.count(self.keys[-1]) >= 3:
            return ("1/2-1/2", "Threefold repetition")
        return None

    def san(self, m):
        """Standard algebraic notation for a legal move (call before pushing)."""
        piece = self.board[m.frm]
        t = piece.upper()
        if t == "K" and abs(m.to - m.frm) == 2:
            s = "O-O" if m.to % 8 == 6 else "O-O-O"
        else:
            capture = self.board[m.to] is not None or (t == "P" and m.to == self.ep)
            if t == "P":
                s = (FILES[m.frm % 8] + "x" if capture else "") + sq_name(m.to)
                if m.promo:
                    s += "=" + m.promo.upper()
            else:
                others = [o for o in self.legal_moves() if o.to == m.to and o.frm != m.frm
                          and self.board[o.frm] == piece]
                dis = ""
                if others:
                    if all(o.frm % 8 != m.frm % 8 for o in others):
                        dis = FILES[m.frm % 8]
                    elif all(o.frm // 8 != m.frm // 8 for o in others):
                        dis = str(m.frm // 8 + 1)
                    else:
                        dis = sq_name(m.frm)
                s = t + dis + ("x" if capture else "") + sq_name(m.to)
        self.push(m)
        if self.in_check():
            s += "#" if not self.legal_moves() else "+"
        self.pop()
        return s


def perft(pos, depth):
    if depth == 0:
        return 1
    n = 0
    for m in pos.legal_moves():
        pos.push(m)
        n += perft(pos, depth - 1)
        pos.pop()
    return n


# ============================================================================
# COMPUTER PLAYER  (negamax + alpha-beta + quiescence, piece-square tables)
# ============================================================================
PST = {  # from White's point of view, rank 8 first
    "p": [0, 0, 0, 0, 0, 0, 0, 0, 50, 50, 50, 50, 50, 50, 50, 50, 10, 10, 20, 30, 30, 20, 10, 10,
          5, 5, 10, 25, 25, 10, 5, 5, 0, 0, 0, 20, 20, 0, 0, 0, 5, -5, -10, 0, 0, -10, -5, 5,
          5, 10, 10, -20, -20, 10, 10, 5, 0, 0, 0, 0, 0, 0, 0, 0],
    "n": [-50, -40, -30, -30, -30, -30, -40, -50, -40, -20, 0, 0, 0, 0, -20, -40, -30, 0, 10, 15, 15, 10, 0, -30,
          -30, 5, 15, 20, 20, 15, 5, -30, -30, 0, 15, 20, 20, 15, 0, -30, -30, 5, 10, 15, 15, 10, 5, -30,
          -40, -20, 0, 5, 5, 0, -20, -40, -50, -40, -30, -30, -30, -30, -40, -50],
    "b": [-20, -10, -10, -10, -10, -10, -10, -20, -10, 0, 0, 0, 0, 0, 0, -10, -10, 0, 5, 10, 10, 5, 0, -10,
          -10, 5, 5, 10, 10, 5, 5, -10, -10, 0, 10, 10, 10, 10, 0, -10, -10, 10, 10, 10, 10, 10, 10, -10,
          -10, 5, 0, 0, 0, 0, 5, -10, -20, -10, -10, -10, -10, -10, -10, -20],
    "r": [0, 0, 0, 0, 0, 0, 0, 0, 5, 10, 10, 10, 10, 10, 10, 5, -5, 0, 0, 0, 0, 0, 0, -5,
          -5, 0, 0, 0, 0, 0, 0, -5, -5, 0, 0, 0, 0, 0, 0, -5, -5, 0, 0, 0, 0, 0, 0, -5,
          -5, 0, 0, 0, 0, 0, 0, -5, 0, 0, 0, 5, 5, 0, 0, 0],
    "q": [-20, -10, -10, -5, -5, -10, -10, -20, -10, 0, 0, 0, 0, 0, 0, -10, -10, 0, 5, 5, 5, 5, 0, -10,
          -5, 0, 5, 5, 5, 5, 0, -5, 0, 0, 5, 5, 5, 5, 0, -5, -10, 5, 5, 5, 5, 5, 0, -10,
          -10, 0, 5, 0, 0, 0, 0, -10, -20, -10, -10, -5, -5, -10, -10, -20],
    "k": [-30, -40, -40, -50, -50, -40, -40, -30, -30, -40, -40, -50, -50, -40, -40, -30,
          -30, -40, -40, -50, -50, -40, -40, -30, -30, -40, -40, -50, -50, -40, -40, -30,
          -20, -30, -30, -40, -40, -30, -30, -20, -10, -20, -20, -20, -20, -20, -20, -10,
          20, 20, 0, 0, 0, 0, 20, 20, 20, 30, 10, 0, 0, 10, 30, 20],
    "k_end": [-50, -40, -30, -20, -20, -30, -40, -50, -30, -20, -10, 0, 0, -10, -20, -30,
              -30, -10, 20, 30, 30, 20, -10, -30, -30, -10, 30, 40, 40, 30, -10, -30,
              -30, -10, 30, 40, 40, 30, -10, -30, -30, -10, 20, 30, 30, 20, -10, -30,
              -30, -30, 0, 0, 0, 0, -30, -30, -50, -30, -30, -30, -30, -30, -30, -50],
}
MATE = 100000


class SearchTimeout(Exception):
    pass


class Engine:
    LEVELS = {  # name: (max depth, seconds, random noise in centipawns)
        "Easy": (1, 0.5, 120),
        "Medium": (3, 1.5, 15),
        "Hard": (6, 3.5, 0),
    }

    def __init__(self):
        self.stop = False

    def evaluate(self, pos):
        b = pos.board
        queens = sum(1 for p in b if p in ("Q", "q"))
        minors = sum(1 for p in b if p and p in "NnBbRr")
        endgame = queens == 0 or (queens <= 2 and minors <= 2)
        score = 0
        for sq, p in enumerate(b):
            if p is None:
                continue
            t = p.lower()
            table = PST["k_end" if (t == "k" and endgame) else t]
            r, f = divmod(sq, 8)
            if p.isupper():
                score += VALUE[t] + table[(7 - r) * 8 + f]
            else:
                score -= VALUE[t] + table[r * 8 + f]
        return score if pos.turn == "w" else -score

    def order(self, pos, moves, best=None):
        b = pos.board

        def k(m):
            if m == best:
                return -10 ** 6
            s = 0
            if b[m.to]:
                s -= 10 * VALUE[b[m.to].lower()] - VALUE[b[m.frm].lower()]
            if m.promo:
                s -= VALUE[m.promo.lower()]
            return s
        return sorted(moves, key=k)

    def quiesce(self, pos, alpha, beta, depth=0):
        self.nodes += 1
        if self.nodes & 1023 == 0 and (time.time() > self.deadline or self.stop):
            raise SearchTimeout
        stand = self.evaluate(pos)
        if stand >= beta:
            return beta
        alpha = max(alpha, stand)
        if depth > 6:
            return alpha
        for m in self.order(pos, pos.legal_moves(captures_only=True)):
            pos.push(m)
            score = -self.quiesce(pos, -beta, -alpha, depth + 1)
            pos.pop()
            if score >= beta:
                return beta
            alpha = max(alpha, score)
        return alpha

    def negamax(self, pos, depth, alpha, beta, ply):
        self.nodes += 1
        if self.nodes & 1023 == 0 and (time.time() > self.deadline or self.stop):
            raise SearchTimeout
        if ply and (pos.halfmove >= 100 or pos.keys.count(pos.keys[-1]) >= 2):
            return 0
        moves = pos.legal_moves()
        if not moves:
            return -MATE + ply if pos.in_check() else 0
        if depth == 0:
            return self.quiesce(pos, alpha, beta)
        for m in self.order(pos, moves, self.killer.get(ply)):
            pos.push(m)
            score = -self.negamax(pos, depth - 1, -beta, -alpha, ply + 1)
            pos.pop()
            if score >= beta:
                self.killer[ply] = m
                return beta
            if score > alpha:
                alpha = score
        return alpha

    def best_move(self, pos, level="Medium"):
        max_depth, seconds, noise = self.LEVELS[level]
        pos = pos.copy()
        self.stop = False
        self.deadline = time.time() + seconds
        self.nodes = 0
        self.killer = {}
        moves = pos.legal_moves()
        if not moves:
            return None
        best = random.choice(moves)
        try:
            for depth in range(1, max_depth + 1):
                best_raw = -MATE * 2          # true score of the best move so far
                best_noisy, cur_best = -MATE * 3, None
                for m in self.order(pos, moves, best):
                    # moves within 2*noise of the best are searched exactly, so the
                    # random "personality" only picks between genuinely close moves
                    window = best_raw - 2 * noise if cur_best else -MATE * 2
                    pos.push(m)
                    raw = -self.negamax(pos, depth - 1, -MATE * 2, -window, 1)
                    pos.pop()
                    if cur_best is not None and raw <= window:
                        continue
                    noisy = raw + (random.randint(-noise, noise) if noise else 0)
                    best_raw = max(best_raw, raw)
                    if noisy > best_noisy:
                        best_noisy, cur_best = noisy, m
                best = cur_best
                if best_raw > MATE - 100:
                    break
        except SearchTimeout:
            pass
        return best


# ============================================================================
# USER INTERFACE
# ============================================================================
SQ = 80
BOARD_PX = SQ * 8
PANEL_W = 300
W, H = BOARD_PX + PANEL_W, BOARD_PX
LIGHT, DARK = (240, 217, 181), (181, 136, 99)
SEL_COL = (246, 246, 105)
LAST_COL = (205, 210, 106)
CHECK_COL = (235, 80, 70)
PANEL_BG, PANEL_FG, PANEL_DIM = (38, 37, 34), (235, 235, 230), (150, 150, 145)
BTN, BTN_HOVER, ACCENT = (60, 58, 54), (82, 80, 75), (129, 182, 76)

MODES = ["vs Computer (you White)", "vs Computer (you Black)", "Two players"]
TIME_CONTROLS = [("No clock", None, 0), ("3 + 2", 180, 2), ("5 + 0", 300, 0), ("10 + 0", 600, 0)]


# ----- vector-drawn pieces ---------------------------------------------------
def draw_piece_surface(piece, size):
    big = size * 4
    s = pygame.Surface((big, big), pygame.SRCALPHA)
    white = piece.isupper()
    fill = (250, 250, 245) if white else (45, 45, 45)
    line = (30, 30, 30)
    detail = (30, 30, 30) if white else (220, 220, 215)
    lw = max(2, big // 40)

    def P(pts):
        return [(x * big, y * big) for x, y in pts]

    def poly(pts):
        pygame.draw.polygon(s, fill, P(pts))
        pygame.draw.polygon(s, line, P(pts), lw)

    def circ(x, y, r):
        pygame.draw.circle(s, fill, (x * big, y * big), r * big)
        pygame.draw.circle(s, line, (x * big, y * big), r * big, lw)

    def ell(x, y, w, h):
        rect = pygame.Rect(x * big, y * big, w * big, h * big)
        pygame.draw.ellipse(s, fill, rect)
        pygame.draw.ellipse(s, line, rect, lw)

    def base():
        rect = pygame.Rect(0.22 * big, 0.76 * big, 0.56 * big, 0.11 * big)
        pygame.draw.rect(s, fill, rect, border_radius=big // 30)
        pygame.draw.rect(s, line, rect, lw, border_radius=big // 30)

    t = piece.lower()
    if t == "p":
        poly([(0.34, 0.78), (0.42, 0.50), (0.58, 0.50), (0.66, 0.78)])
        ell(0.36, 0.44, 0.28, 0.09)
        circ(0.5, 0.33, 0.12)
        base()
    elif t == "r":
        poly([(0.32, 0.76), (0.34, 0.40), (0.66, 0.40), (0.68, 0.76)])
        poly([(0.26, 0.40), (0.26, 0.18), (0.36, 0.18), (0.36, 0.25), (0.45, 0.25), (0.45, 0.18),
              (0.55, 0.18), (0.55, 0.25), (0.64, 0.25), (0.64, 0.18), (0.74, 0.18), (0.74, 0.40)])
        pygame.draw.line(s, detail, (0.34 * big, 0.48 * big), (0.66 * big, 0.48 * big), lw)
        base()
    elif t == "n":
        poly([(0.28, 0.78), (0.33, 0.58), (0.46, 0.44), (0.30, 0.50), (0.20, 0.44), (0.20, 0.36),
              (0.40, 0.20), (0.44, 0.12), (0.52, 0.19), (0.64, 0.22), (0.75, 0.40), (0.76, 0.78)])
        pygame.draw.circle(s, detail, (0.44 * big, 0.29 * big), big * 0.03)
        pygame.draw.line(s, detail, (0.24 * big, 0.42 * big), (0.30 * big, 0.42 * big), lw)
        base()
    elif t == "b":
        poly([(0.34, 0.78), (0.42, 0.56), (0.58, 0.56), (0.66, 0.78)])
        ell(0.35, 0.21, 0.30, 0.38)
        ell(0.36, 0.52, 0.28, 0.08)
        circ(0.5, 0.17, 0.05)
        pygame.draw.line(s, detail, (0.55 * big, 0.29 * big), (0.45 * big, 0.42 * big), lw + 1)
        base()
    elif t == "q":
        tips = [(0.18, 0.28), (0.36, 0.22), (0.50, 0.18), (0.64, 0.22), (0.82, 0.28)]
        poly([(0.26, 0.74), (0.18, 0.28), (0.34, 0.50), (0.36, 0.22), (0.50, 0.46), (0.64, 0.22),
              (0.66, 0.50), (0.82, 0.28), (0.74, 0.74)])
        for x, y in tips:
            circ(x, y, 0.045)
        ell(0.26, 0.64, 0.48, 0.10)
        base()
    elif t == "k":
        poly([(0.26, 0.74), (0.20, 0.46), (0.36, 0.38), (0.50, 0.46), (0.64, 0.38), (0.80, 0.46), (0.74, 0.74)])
        ell(0.38, 0.32, 0.24, 0.18)
        poly([(0.46, 0.34), (0.46, 0.22), (0.39, 0.22), (0.39, 0.15), (0.46, 0.15), (0.46, 0.08),
              (0.54, 0.08), (0.54, 0.15), (0.61, 0.15), (0.61, 0.22), (0.54, 0.22), (0.54, 0.34)])
        ell(0.26, 0.64, 0.48, 0.10)
        base()
    return pygame.transform.smoothscale(s, (size, size))


class Sounds:
    def __init__(self):
        self.ok, self.muted, self.s = False, False, {}
        try:
            if not pygame.mixer.get_init():
                pygame.mixer.init(22050, -16, 1, 512)
            self.rate, _, self.ch = pygame.mixer.get_init()
            self.s = {"move": self._click(0.05, 600), "capture": self._click(0.09, 300),
                      "check": self._click(0.12, 900), "end": self._click(0.35, 440)}
            self.ok = True
        except Exception:
            pass

    def _click(self, dur, freq):
        buf = array("h")
        n = int(self.rate * dur)
        for i in range(n):
            env = (1 - i / n) ** 3
            v = math.sin(2 * math.pi * freq * i / self.rate) * env
            v += random.uniform(-1, 1) * env * 0.3
            for _ in range(self.ch):
                buf.append(int(max(-1, min(1, v)) * 9000))
        return pygame.mixer.Sound(buffer=buf.tobytes())

    def play(self, name):
        if self.ok and not self.muted:
            self.s[name].play()


class Button:
    def __init__(self, rect, label, action):
        self.rect, self.label, self.action = pygame.Rect(rect), label, action


class ChessApp:
    def __init__(self, screen):
        self.screen = screen
        self.clock = pygame.time.Clock()
        self.font = pygame.font.Font(None, 26)
        self.font_small = pygame.font.Font(None, 21)
        self.font_big = pygame.font.Font(None, 40)
        self.font_coord = pygame.font.Font(None, 20)
        self.pieces = {p: draw_piece_surface(p, SQ) for p in "PNBRQKpnbrqk"}
        self.small_pieces = {p: draw_piece_surface(p, 22) for p in "PNBRQKpnbrqk"}
        self.sounds = Sounds()
        self.engine = Engine()
        self.mode_i, self.level, self.tc_i = 0, "Medium", 0
        self.flipped = False
        self.status_msg = ""
        self.ai_thread = None
        self.ai_result = None
        self.ai_gen = 0
        self.buttons = []
        self.new_game()

    # ----- game control ------------------------------------------------------
    def new_game(self):
        self.ai_gen += 1
        self.engine.stop = True
        self.pos = Position()
        self.sans = []
        self.selected = None
        self.dragging = False
        self.drag_pos = (0, 0)
        self.promo_choice = None          # (from, to) awaiting promotion pick
        self.last_move = None
        self.result = None
        self.anim = None
        self.scroll = 0
        self.legal = self.pos.legal_moves()
        _, base, inc = TIME_CONTROLS[self.tc_i]
        self.clock_on = base is not None
        self.times = {"w": float(base or 0), "b": float(base or 0)}
        self.increment = inc
        self.flipped = self.mode_i == 1
        self.status_msg = ""

    @property
    def human_colors(self):
        return {0: {"w"}, 1: {"b"}, 2: {"w", "b"}}[self.mode_i]

    def is_human_turn(self):
        return self.pos.turn in self.human_colors

    def make_move(self, m, animate=True):
        mover = self.pos.turn
        capture = self.pos.board[m.to] is not None or (self.pos.board[m.frm] in "Pp" and m.to == self.pos.ep)
        san = self.pos.san(m)
        if animate:
            self.anim = (self.pos.board[m.frm] if not m.promo else m.promo, m.frm, m.to, 0.0)
        self.pos.push(m)
        self.sans.append(san)
        self.last_move = m
        self.selected = None
        if self.clock_on:
            self.times[mover] += self.increment
        self.legal = self.pos.legal_moves()
        self.result = self.pos.outcome()
        self.scroll = 0
        if self.result:
            self.sounds.play("end")
        elif self.pos.in_check():
            self.sounds.play("check")
        else:
            self.sounds.play("capture" if capture else "move")

    def undo(self):
        if not self.pos.history:
            return
        self.ai_gen += 1
        self.engine.stop = True
        steps = 1
        if self.mode_i != 2:      # vs computer: take back to the human's last turn
            steps = 2 if self.is_human_turn() else 1
            steps = min(steps, len(self.pos.history))
        for _ in range(steps):
            self.pos.pop()
            self.sans.pop()
        self.last_move = self.pos.history[-1][0] if self.pos.history else None
        self.legal = self.pos.legal_moves()
        self.result = None
        self.selected = None
        self.anim = None

    def save_pgn(self):
        res = self.result[0] if self.result else "*"
        white = "Computer" if self.mode_i == 1 else "Player"
        black = "Computer" if self.mode_i == 0 else "Player"
        lines = [f'[Event "Pygame Chess"]', f'[Date "{time.strftime("%Y.%m.%d")}"]',
                 f'[White "{white}"]', f'[Black "{black}"]', f'[Result "{res}"]', ""]
        moves = []
        for i, s in enumerate(self.sans):
            moves.append((f"{i // 2 + 1}. " if i % 2 == 0 else "") + s)
        lines.append(" ".join(moves + [res]))
        name = f"chess_{time.strftime('%Y%m%d_%H%M%S')}.pgn"
        try:
            with open(name, "w") as f:
                f.write("\n".join(lines) + "\n")
            self.status_msg = f"Saved {name}"
        except OSError as e:
            self.status_msg = f"Save failed: {e}"

    # ----- AI ----------------------------------------------------------------
    def maybe_start_ai(self):
        if self.result or self.is_human_turn() or self.anim:
            return
        if self.ai_thread and self.ai_thread.is_alive():
            return
        gen = self.ai_gen
        pos = self.pos.copy()
        level = self.level

        def work():
            m = self.engine.best_move(pos, level)
            self.ai_result = (gen, m)
        self.engine.stop = False
        self.ai_result = None
        self.ai_thread = threading.Thread(target=work, daemon=True)
        self.ai_thread.start()

    def collect_ai(self):
        if self.ai_result:
            gen, m = self.ai_result
            self.ai_result = None
            if gen == self.ai_gen and m and m in self.legal and not self.result:
                self.make_move(m)

    # ----- coordinates -------------------------------------------------------
    def sq_at(self, x, y):
        if not (0 <= x < BOARD_PX and 0 <= y < BOARD_PX):
            return None
        f, r = x // SQ, 7 - y // SQ
        if self.flipped:
            f, r = 7 - f, 7 - r
        return r * 8 + f

    def sq_xy(self, sq):
        r, f = divmod(sq, 8)
        if self.flipped:
            f, r = 7 - f, 7 - r
        return f * SQ, (7 - r) * SQ

    # ----- input -------------------------------------------------------------
    def targets(self, sq):
        return [m for m in self.legal if m.frm == sq]

    def try_move(self, frm, to):
        cands = [m for m in self.legal if m.frm == frm and m.to == to]
        if not cands:
            return False
        if len(cands) > 1:             # promotion: ask which piece
            self.promo_choice = (frm, to)
        else:
            self.make_move(cands[0], animate=False)
        return True

    def promo_rects(self):
        frm, to = self.promo_choice
        x, y = self.sq_xy(to)
        down = y == 0
        choices = "QRBN" if self.pos.turn == "w" else "qrbn"
        out = []
        for i, p in enumerate(choices):
            yy = y + i * SQ if down else y - i * SQ
            out.append((pygame.Rect(x, yy, SQ, SQ), p))
        return out

    def on_click(self, pos):
        for b in self.buttons:
            if b.rect.collidepoint(pos):
                b.action()
                return
        if self.promo_choice:
            for rect, p in self.promo_rects():
                if rect.collidepoint(pos):
                    frm, to = self.promo_choice
                    self.promo_choice = None
                    self.make_move(Move(frm, to, p), animate=False)
                    return
            self.promo_choice = None
            return
        if self.result or not self.is_human_turn():
            return
        sq = self.sq_at(*pos)
        if sq is None:
            return
        piece = self.pos.board[sq]
        if self.selected is not None and self.try_move(self.selected, sq):
            return
        if piece and color_of(piece) == self.pos.turn:
            self.selected = sq
            self.dragging = True
            self.drag_pos = pos
        else:
            self.selected = None

    def on_release(self, pos):
        if not self.dragging:
            return
        self.dragging = False
        sq = self.sq_at(*pos)
        if sq is not None and self.selected is not None and sq != self.selected:
            if not self.try_move(self.selected, sq):
                pass

    def handle_event(self, e):
        if e.type == pygame.QUIT:
            pygame.quit()
            sys.exit()
        elif e.type == pygame.MOUSEBUTTONDOWN and e.button == 1:
            self.on_click(e.pos)
        elif e.type == pygame.MOUSEBUTTONUP and e.button == 1:
            self.on_release(e.pos)
        elif e.type == pygame.MOUSEMOTION and self.dragging:
            self.drag_pos = e.pos
        elif e.type == pygame.MOUSEWHEEL:
            self.scroll = max(0, self.scroll + e.y)
        elif e.type == pygame.KEYDOWN:
            ctrl = e.mod & pygame.KMOD_CTRL
            if e.key == pygame.K_n:
                self.new_game()
            elif e.key == pygame.K_u or (ctrl and e.key == pygame.K_z):
                self.undo()
            elif e.key == pygame.K_f:
                self.flipped = not self.flipped
            elif e.key == pygame.K_s:
                self.save_pgn()
            elif e.key == pygame.K_m:
                self.sounds.muted = not self.sounds.muted
            elif e.key == pygame.K_ESCAPE:
                self.selected = None
                self.promo_choice = None

    # ----- update ------------------------------------------------------------
    def update(self, dt):
        if self.anim:
            p, a, b, t = self.anim
            t += dt / 0.16
            self.anim = None if t >= 1 else (p, a, b, t)
        self.collect_ai()
        if self.clock_on and not self.result and self.pos.history:
            side = self.pos.turn
            self.times[side] -= dt
            if self.times[side] <= 0:
                self.times[side] = 0
                self.result = ("0-1" if side == "w" else "1-0", "Time out")
                self.engine.stop = True
                self.sounds.play("end")
        self.maybe_start_ai()

    # ----- drawing -----------------------------------------------------------
    def draw(self):
        scr = self.screen
        lm = self.last_move
        check_sq = self.pos.king_sq(self.pos.turn) if self.pos.in_check() else None
        for sq in range(64):
            x, y = self.sq_xy(sq)
            r, f = divmod(sq, 8)
            col = LIGHT if (r + f) % 2 else DARK
            if lm and sq in (lm.frm, lm.to):
                col = tuple((a + b) // 2 for a, b in zip(col, LAST_COL))
            if sq == self.selected:
                col = tuple((a + b) // 2 for a, b in zip(col, SEL_COL))
            pygame.draw.rect(scr, col, (x, y, SQ, SQ))
            if sq == check_sq:
                pygame.draw.circle(scr, CHECK_COL, (x + SQ // 2, y + SQ // 2), SQ // 2 - 2)
            # coordinates on the edge squares
            light_sq = (r + f) % 2
            ccol = DARK if light_sq else LIGHT
            if (f == 0 and not self.flipped) or (f == 7 and self.flipped):
                scr.blit(self.font_coord.render(str(r + 1), True, ccol), (x + 3, y + 3))
            if (r == 0 and not self.flipped) or (r == 7 and self.flipped):
                img = self.font_coord.render(FILES[f], True, ccol)
                scr.blit(img, (x + SQ - img.get_width() - 3, y + SQ - img.get_height() - 2))

        anim_to = self.anim[2] if self.anim else None
        for sq, p in enumerate(self.pos.board):
            if p is None or sq == anim_to or (self.dragging and sq == self.selected):
                continue
            scr.blit(self.pieces[p], self.sq_xy(sq))

        # legal move hints
        if self.selected is not None:
            hint = pygame.Surface((SQ, SQ), pygame.SRCALPHA)
            for m in self.targets(self.selected):
                hint.fill((0, 0, 0, 0))
                if self.pos.board[m.to] or (self.pos.board[m.frm] in "Pp" and m.to == self.pos.ep):
                    pygame.draw.circle(hint, (20, 85, 30, 90), (SQ // 2, SQ // 2), SQ // 2 - 2, 7)
                else:
                    pygame.draw.circle(hint, (20, 85, 30, 90), (SQ // 2, SQ // 2), SQ // 7)
                scr.blit(hint, self.sq_xy(m.to))

        if self.anim:
            p, a, b, t = self.anim
            ax, ay = self.sq_xy(a)
            bx, by = self.sq_xy(b)
            e = 1 - (1 - t) ** 3
            scr.blit(self.pieces[p], (ax + (bx - ax) * e, ay + (by - ay) * e))
        if self.dragging and self.selected is not None and self.pos.board[self.selected]:
            img = self.pieces[self.pos.board[self.selected]]
            scr.blit(img, (self.drag_pos[0] - SQ // 2, self.drag_pos[1] - SQ // 2))

        if self.promo_choice:
            shade = pygame.Surface((BOARD_PX, BOARD_PX), pygame.SRCALPHA)
            shade.fill((0, 0, 0, 120))
            scr.blit(shade, (0, 0))
            for rect, p in self.promo_rects():
                pygame.draw.rect(scr, (245, 245, 245), rect, border_radius=10)
                pygame.draw.rect(scr, ACCENT, rect, 3, border_radius=10)
                scr.blit(self.pieces[p], rect.topleft)

        if self.result:
            self.draw_result_banner()
        self.draw_panel()

    def draw_result_banner(self):
        res, reason = self.result
        if res == "1/2-1/2":
            title = "Draw"
        else:
            winner = "White" if res == "1-0" else "Black"
            title = f"{winner} wins"
            if self.mode_i != 2:
                title = "You win!" if winner[0].lower() in self.human_colors else "Computer wins"
        box = pygame.Rect(0, 0, 360, 120)
        box.center = (BOARD_PX // 2, BOARD_PX // 2)
        shade = pygame.Surface(box.size, pygame.SRCALPHA)
        shade.fill((20, 20, 20, 215))
        self.screen.blit(shade, box.topleft)
        pygame.draw.rect(self.screen, ACCENT, box, 3, border_radius=8)
        t = self.font_big.render(title, True, PANEL_FG)
        self.screen.blit(t, t.get_rect(center=(box.centerx, box.y + 38)))
        t = self.font.render(f"{reason}  ·  {res}", True, PANEL_DIM)
        self.screen.blit(t, t.get_rect(center=(box.centerx, box.y + 74)))
        t = self.font_small.render("Press N for a new game", True, PANEL_DIM)
        self.screen.blit(t, t.get_rect(center=(box.centerx, box.y + 100)))

    def text(self, s, x, y, font=None, color=PANEL_FG):
        img = (font or self.font).render(s, True, color)
        self.screen.blit(img, (x, y))
        return img

    def captured_row(self, color, x, y):
        """Pieces of `color` that have been captured, plus material lead."""
        start = {"p": 8, "n": 2, "b": 2, "r": 2, "q": 1}
        on_board = {}
        for p in self.pos.board:
            if p:
                on_board[p] = on_board.get(p, 0) + 1
        cx = x
        for t in "qrbnp":
            p = t.upper() if color == "w" else t
            lost = max(0, start[t] - on_board.get(p, 0))
            for _ in range(lost):
                self.screen.blit(self.small_pieces[p], (cx, y))
                cx += 14
        return cx

    def material(self):
        s = 0
        for p in self.pos.board:
            if p:
                s += VALUE[p.lower()] * (1 if p.isupper() else -1)
        return s // 100

    def draw_panel(self):
        scr = self.screen
        x0 = BOARD_PX
        pygame.draw.rect(scr, PANEL_BG, (x0, 0, PANEL_W, H))
        x = x0 + 18
        mouse = pygame.mouse.get_pos()

        # status
        if self.result:
            status = self.result[1]
        elif not self.is_human_turn():
            status = "Computer is thinking…"
        else:
            status = ("White" if self.pos.turn == "w" else "Black") + " to move"
            if self.pos.in_check():
                status += " — CHECK!"
        self.text(status, x, 14, self.font, ACCENT if not self.result else PANEL_FG)

        # players / clocks / captures (top = side at the top of the board)
        top_c, bot_c = ("w", "b") if self.flipped else ("b", "w")
        mat = self.material()
        for i, c in enumerate((top_c, bot_c)):
            y = 46 + i * 52
            active = self.pos.turn == c and not self.result
            pygame.draw.rect(scr, BTN_HOVER if active else BTN, (x, y, PANEL_W - 36, 44), border_radius=6)
            name = "White" if c == "w" else "Black"
            if self.mode_i != 2:
                name += " (you)" if c in self.human_colors else " (computer)"
            self.text(name, x + 8, y + 5, self.font_small)
            # pieces this side has captured = opponent's lost pieces
            cx = self.captured_row("b" if c == "w" else "w", x + 8, y + 21)
            lead = mat if c == "w" else -mat
            if lead > 0:
                self.text(f"+{lead}", cx + 4, y + 24, self.font_small, PANEL_DIM)
            if self.clock_on:
                t = max(0, self.times[c])
                s = f"{int(t // 60)}:{int(t % 60):02d}" if t >= 20 else f"{t:0.1f}"
                img = self.font_big.render(s, True, (240, 90, 80) if t < 20 else PANEL_FG)
                scr.blit(img, (x + PANEL_W - 44 - img.get_width(), y + 9))

        # move list
        y = 156
        self.text("Moves", x, y, self.font_small, PANEL_DIM)
        rows = [(i // 2 + 1, self.sans[i], self.sans[i + 1] if i + 1 < len(self.sans) else "")
                for i in range(0, len(self.sans), 2)]
        visible = 13
        start = max(0, len(rows) - visible - self.scroll)
        for j, (n, a, b) in enumerate(rows[start:start + visible]):
            yy = y + 22 + j * 21
            self.text(f"{n}.", x, yy, self.font_small, PANEL_DIM)
            self.text(a, x + 40, yy, self.font_small)
            self.text(b, x + 140, yy, self.font_small)

        # settings + buttons
        self.buttons = []
        y = 452

        def button(label, rect, action, highlight=False):
            r = pygame.Rect(rect)
            hov = r.collidepoint(mouse)
            pygame.draw.rect(scr, ACCENT if highlight else (BTN_HOVER if hov else BTN), r, border_radius=6)
            img = self.font_small.render(label, True, (20, 20, 20) if highlight else PANEL_FG)
            scr.blit(img, img.get_rect(center=r.center))
            self.buttons.append(Button(r, label, action))

        bw = PANEL_W - 36

        def cycle_mode():
            self.mode_i = (self.mode_i + 1) % len(MODES)

        def cycle_level():
            names = list(Engine.LEVELS)
            self.level = names[(names.index(self.level) + 1) % len(names)]

        def cycle_tc():
            self.tc_i = (self.tc_i + 1) % len(TIME_CONTROLS)

        button(f"Mode: {MODES[self.mode_i]}", (x, y, bw, 28), cycle_mode)
        button(f"Computer level: {self.level}", (x, y + 34, bw, 28), cycle_level)
        button(f"Clock: {TIME_CONTROLS[self.tc_i][0]}", (x, y + 68, bw, 28), cycle_tc)
        third = (bw - 12) // 3
        button("New game", (x, y + 108, third, 32), self.new_game, highlight=True)
        button("Undo", (x + third + 6, y + 108, third, 32), self.undo)
        button("Flip", (x + 2 * (third + 6), y + 108, third, 32),
               lambda: setattr(self, "flipped", not self.flipped))
        hint = self.status_msg or "Settings apply on New game · S saves PGN"
        self.text(hint, x, y + 150, self.font_small, PANEL_DIM)

    # ----- main loop ---------------------------------------------------------
    def run(self):
        while True:
            dt = self.clock.tick(60) / 1000.0
            for e in pygame.event.get():
                self.handle_event(e)
            self.update(dt)
            self.draw()
            pygame.display.flip()


def main():
    pygame.mixer.pre_init(22050, -16, 1, 512)
    pygame.init()
    pygame.display.set_caption("Pygame Chess")
    try:
        screen = pygame.display.set_mode((W, H), pygame.SCALED | pygame.RESIZABLE)
    except Exception:
        screen = pygame.display.set_mode((W, H))
    ChessApp(screen).run()


if __name__ == "__main__":
    main()