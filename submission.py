import math
import time


EMPTY = 0
DEFAULT_TIME_LIMIT = 1.65
WIN_SCORE = 1000000
LOSS_SCORE = -WIN_SCORE
EXACT = 0
LOWER = 1
UPPER = 2


class SearchTimeout(Exception):
    pass


class ConnectXEngine:
    def __init__(self, columns, rows, inarow):
        self.columns = columns
        self.rows = rows
        self.inarow = inarow
        self.height1 = rows + 1
        self.size = columns * rows
        self.bottom_mask_all = 0
        self.board_mask = 0
        self.bottom_masks = []
        self.top_masks = []
        self.column_masks = []
        for col in range(columns):
            bottom = 1 << (col * self.height1)
            self.bottom_masks.append(bottom)
            self.top_masks.append(1 << (col * self.height1 + rows - 1))
            column_mask = ((1 << rows) - 1) << (col * self.height1)
            self.column_masks.append(column_mask)
            self.bottom_mask_all |= bottom
            self.board_mask |= column_mask
        self.center_order = sorted(range(columns), key=lambda col: (abs(col - columns // 2), col))
        self.center_column = columns // 2
        self.line_masks = self._build_line_masks()
        self.cell_weights = self._build_cell_weights()
        self.tt = {}
        self.node_count = 0
        self.deadline = 0.0
        self.last_completed_move = None

    def _build_line_masks(self):
        lines = []
        directions = ((1, 0), (0, 1), (1, 1), (1, -1))
        for col in range(self.columns):
            for row in range(self.rows):
                for dc, dr in directions:
                    end_col = col + (self.inarow - 1) * dc
                    end_row = row + (self.inarow - 1) * dr
                    if 0 <= end_col < self.columns and 0 <= end_row < self.rows:
                        mask = 0
                        for step in range(self.inarow):
                            c = col + step * dc
                            r = row + step * dr
                            mask |= 1 << (c * self.height1 + r)
                        lines.append(mask)
        return lines

    def _build_cell_weights(self):
        weights = {}
        for line in self.line_masks:
            bitboard = line
            while bitboard:
                bit = bitboard & -bitboard
                weights[bit] = weights.get(bit, 0) + 1
                bitboard ^= bit
        return weights

    def reset_if_new_game(self, move_count):
        if move_count <= 1 or len(self.tt) > 350000:
            self.tt.clear()

    def can_play(self, mask, col):
        return (mask & self.top_masks[col]) == 0

    def legal_columns(self, mask):
        return [col for col in self.center_order if self.can_play(mask, col)]

    def possible_mask(self, mask):
        return (mask + self.bottom_mask_all) & self.board_mask

    def move_bit(self, mask, col):
        return (mask + self.bottom_masks[col]) & self.column_masks[col]

    def board_drop_row(self, board, col):
        for row in range(self.rows - 1, -1, -1):
            if board[col + row * self.columns] == EMPTY:
                return row
        return -1

    def board_is_win_after_move(self, board, col, row, mark):
        def count(dr, dc):
            total = 0
            r = row + dr
            c = col + dc
            while 0 <= r < self.rows and 0 <= c < self.columns and board[c + r * self.columns] == mark:
                total += 1
                r += dr
                c += dc
            return total

        return (
            count(1, 0) >= self.inarow - 1
            or count(0, 1) + count(0, -1) >= self.inarow - 1
            or count(1, 1) + count(-1, -1) >= self.inarow - 1
            or count(1, -1) + count(-1, 1) >= self.inarow - 1
        )

    def board_immediate_win(self, board, mark):
        for col in self.center_order:
            row = self.board_drop_row(board, col)
            if row < 0:
                continue
            idx = col + row * self.columns
            board[idx] = mark
            won = self.board_is_win_after_move(board, col, row, mark)
            board[idx] = EMPTY
            if won:
                return col
        return None

    def has_alignment(self, position):
        directions = (1, self.height1, self.height1 - 1, self.height1 + 1)
        for shift in directions:
            m = position & (position >> shift)
            if m & (m >> (2 * shift)):
                return True
        return False

    def winning_positions(self, position, mask):
        h1 = self.height1
        r = 0

        p = (position << 1) & (position << 2) & (position << 3)
        r |= p

        p = (position << h1) & (position << (2 * h1))
        r |= p & (position << (3 * h1))
        r |= p & (position >> h1)
        p = (position >> h1) & (position >> (2 * h1))
        r |= p & (position << h1)
        r |= p & (position >> (3 * h1))

        d1 = h1 - 1
        p = (position << d1) & (position << (2 * d1))
        r |= p & (position << (3 * d1))
        r |= p & (position >> d1)
        p = (position >> d1) & (position >> (2 * d1))
        r |= p & (position << d1)
        r |= p & (position >> (3 * d1))

        d2 = h1 + 1
        p = (position << d2) & (position << (2 * d2))
        r |= p & (position << (3 * d2))
        r |= p & (position >> d2)
        p = (position >> d2) & (position >> (2 * d2))
        r |= p & (position << d2)
        r |= p & (position >> (3 * d2))

        return r & (self.board_mask ^ mask)

    def count_bits(self, value):
        return value.bit_count()

    def column_from_bit(self, bit):
        return (bit.bit_length() - 1) // self.height1

    def static_move_score(self, position, mask, col, move_bit):
        player_after_move = position | move_bit
        future_mask = mask | move_bit
        score = 12 - abs(col - self.center_column) * 2
        score += self.count_bits(self.winning_positions(player_after_move, future_mask)) * 20
        score += self.cell_weights.get(move_bit, 0) * 2
        return score

    def order_moves(self, position, mask, valid_mask, tt_move):
        scored = []
        if tt_move is not None and self.can_play(mask, tt_move):
            move_bit = self.move_bit(mask, tt_move)
            if move_bit & valid_mask:
                scored.append((10**9, tt_move, move_bit))
        for col in self.center_order:
            if tt_move is not None and col == tt_move:
                continue
            if not self.can_play(mask, col):
                continue
            move_bit = self.move_bit(mask, col)
            if move_bit & valid_mask:
                scored.append((self.static_move_score(position, mask, col, move_bit), col, move_bit))
        scored.sort(reverse=True)
        return [(col, move_bit) for _, col, move_bit in scored]

    def evaluate_position(self, position, mask):
        opponent = mask ^ position
        immediate_us = self.count_bits(self.winning_positions(position, mask) & self.possible_mask(mask))
        immediate_them = self.count_bits(self.winning_positions(opponent, mask) & self.possible_mask(mask))
        score = (immediate_us - immediate_them) * 90

        center_mask = self.column_masks[self.center_column]
        score += (self.count_bits(position & center_mask) - self.count_bits(opponent & center_mask)) * 15

        window_weights = (0, 2, 12, 80, 0)
        for line in self.line_masks:
            our_count = self.count_bits(position & line)
            opp_count = self.count_bits(opponent & line)
            if our_count and opp_count:
                continue
            if our_count:
                score += window_weights[our_count]
            elif opp_count:
                score -= window_weights[opp_count]
        return score

    def negamax(self, position, mask, depth, alpha, beta):
        self.node_count += 1
        if (self.node_count & 2047) == 0 and time.perf_counter() >= self.deadline:
            raise SearchTimeout

        move_count = self.count_bits(mask)
        possible = self.possible_mask(mask)
        if possible == 0:
            return 0, None

        winning = self.winning_positions(position, mask) & possible
        if winning:
            move_bit = winning & -winning
            return WIN_SCORE - move_count, self.column_from_bit(move_bit)

        opponent = mask ^ position
        opponent_winning = self.winning_positions(opponent, mask)
        forced_moves = possible & opponent_winning
        if forced_moves:
            if forced_moves & (forced_moves - 1):
                return LOSS_SCORE + move_count, None
            possible = forced_moves
        else:
            possible &= ~(opponent_winning >> 1)
            if possible == 0:
                return LOSS_SCORE + move_count, None

        if move_count >= self.size - 2:
            return 0, None

        if depth <= 0:
            return self.evaluate_position(position, mask), None

        alpha_orig = alpha
        key = (position, mask)
        tt_entry = self.tt.get(key)
        tt_move = None
        if tt_entry is not None:
            tt_depth, tt_score, tt_flag, tt_move = tt_entry
            if tt_depth >= depth:
                if tt_flag == EXACT:
                    return tt_score, tt_move
                if tt_flag == LOWER:
                    alpha = max(alpha, tt_score)
                else:
                    beta = min(beta, tt_score)
                if alpha >= beta:
                    return tt_score, tt_move

        best_score = -math.inf
        best_move = None
        ordered_moves = self.order_moves(position, mask, possible, tt_move)
        for col, move_bit in ordered_moves:
            child_position = opponent
            child_mask = mask | move_bit
            score, _ = self.negamax(child_position, child_mask, depth - 1, -beta, -alpha)
            score = -score
            if score > best_score:
                best_score = score
                best_move = col
            if score > alpha:
                alpha = score
            if alpha >= beta:
                break

        flag = EXACT
        if best_score <= alpha_orig:
            flag = UPPER
        elif best_score >= beta:
            flag = LOWER
        self.tt[key] = (depth, best_score, flag, best_move)
        return best_score, best_move

    def choose_move(self, position, mask, move_count, time_limit):
        self.deadline = time.perf_counter() + time_limit
        self.node_count = 0
        self.last_completed_move = None

        legal = self.legal_columns(mask)
        if not legal:
            return 0
        if move_count == 0 and self.center_column in legal:
            return self.center_column

        best_move = legal[0]
        depth = 1
        alpha = LOSS_SCORE
        beta = WIN_SCORE
        while depth <= 18:
            try:
                score, move = self.negamax(position, mask, depth, alpha, beta)
                if move is not None:
                    best_move = move
                    self.last_completed_move = move
                if abs(score) >= WIN_SCORE - self.size:
                    break
                depth += 1
            except SearchTimeout:
                break

        return self.last_completed_move if self.last_completed_move is not None else best_move

    def board_to_bitboards(self, board, mark):
        current = 0
        opponent = 0
        for col in range(self.columns):
            base = col * self.height1
            for row in range(self.rows):
                cell = board[col + row * self.columns]
                bit = 1 << (base + (self.rows - 1 - row))
                if cell == mark:
                    current |= bit
                elif cell != EMPTY:
                    opponent |= bit
        move_count = self.count_bits(current | opponent)
        return current, current | opponent, move_count


_ENGINE_CACHE = {}


def _engine(config):
    key = (config.columns, config.rows, config.inarow)
    engine = _ENGINE_CACHE.get(key)
    if engine is None:
        engine = ConnectXEngine(config.columns, config.rows, config.inarow)
        _ENGINE_CACHE[key] = engine
    return engine


def agent(observation, configuration):
    engine = _engine(configuration)
    winning_move = engine.board_immediate_win(observation.board, observation.mark)
    if winning_move is not None:
        return winning_move

    opponent_mark = 1 if observation.mark == 2 else 2
    blocking_move = engine.board_immediate_win(observation.board, opponent_mark)
    if blocking_move is not None:
        return blocking_move

    position, mask, move_count = engine.board_to_bitboards(observation.board, observation.mark)
    engine.reset_if_new_game(move_count)

    # Tight time control matters more than a tiny amount of extra depth on Kaggle.
    time_limit = DEFAULT_TIME_LIMIT
    if move_count >= 24:
        time_limit = 1.75
    elif move_count <= 6:
        time_limit = 1.55

    move = engine.choose_move(position, mask, move_count, time_limit)
    if engine.can_play(mask, move):
        return move

    for col in engine.center_order:
        if engine.can_play(mask, col):
            return col
    return 0
