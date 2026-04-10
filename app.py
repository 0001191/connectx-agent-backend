import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from flask import Flask, jsonify, request
from flask_cors import CORS

import submission


ROWS = 6
COLS = 7
INAROW = 4
EMPTY = 0
HUMAN = 1
AI = 2
MAX_GAMES = int(os.environ.get("MAX_GAMES", "2048"))
GAME_TTL_SECONDS = int(os.environ.get("GAME_TTL_SECONDS", "21600"))


@dataclass
class Config:
    columns: int = COLS
    rows: int = ROWS
    inarow: int = INAROW


@dataclass
class GameState:
    board: List[int]
    human_mark: int
    ai_mark: int
    turn: int
    done: bool = False
    winner: int = EMPTY
    winning_cells: List[Dict[str, int]] = field(default_factory=list)
    message: str = "Your move."
    last_move: Optional[Dict[str, int | str]] = None
    move_count: int = 0
    updated_at: float = field(default_factory=time.time)


CFG = Config()
GAMES: Dict[str, GameState] = {}
GAMES_LOCK = threading.Lock()


def create_app():
    app = Flask(__name__)

    allowed_origins = os.environ.get("ALLOWED_ORIGINS", "*")
    origins = "*" if allowed_origins.strip() == "*" else [origin.strip() for origin in allowed_origins.split(",") if origin.strip()]
    CORS(app, resources={r"/api/*": {"origins": origins}})

    @app.get("/")
    def index():
        return jsonify(
            {
                "name": "ConnectX Space Backend",
                "status": "ok",
                "frontend": "Deploy the static site from gh_pages_connectx to GitHub Pages and point it at this Space URL.",
            }
        )

    @app.get("/health")
    def health():
        return jsonify({"status": "ok", "games": len(GAMES)})

    @app.post("/api/new-game")
    def new_game():
        data = request.get_json(silent=True) or {}
        human_mark = HUMAN if data.get("human_mark") != AI else AI
        with GAMES_LOCK:
            game_id, game = create_game(human_mark)
        return jsonify(build_payload(game_id, game))

    @app.get("/api/state/<game_id>")
    def state(game_id: str):
        with GAMES_LOCK:
            game = get_game(game_id)
            touch(game)
            payload = build_payload(game_id, game)
        return jsonify(payload)

    @app.post("/api/move/<game_id>")
    def move(game_id: str):
        data = request.get_json(silent=True) or {}
        if "column" not in data:
            return jsonify({"error": "Missing column."}), 400

        try:
            column = int(data["column"])
        except (TypeError, ValueError):
            return jsonify({"error": "Column must be an integer."}), 400

        with GAMES_LOCK:
            game = get_game(game_id)
            if game.done:
                return jsonify({"error": "Game is already over.", **build_payload(game_id, game)}), 400
            if game.turn != game.human_mark:
                return jsonify({"error": "It is not your turn.", **build_payload(game_id, game)}), 400
            if not is_legal_move(game.board, column):
                return jsonify({"error": "That column is full or invalid.", **build_payload(game_id, game)}), 400

            human_row = apply_move(game.board, column, game.human_mark)
            game.last_move = {"player": "human", "column": column, "row": human_row}
            finalize_after_move(game, game.human_mark, column, human_row)
            payload = build_payload(game_id, game)
        return jsonify(payload)

    @app.post("/api/ai-move/<game_id>")
    def ai_move(game_id: str):
        with GAMES_LOCK:
            game = get_game(game_id)
            if game.done:
                return jsonify(build_payload(game_id, game))
            if game.turn != game.ai_mark:
                return jsonify({"error": "It is not AI's turn.", **build_payload(game_id, game)}), 400

            play_ai_turn(game)
            payload = build_payload(game_id, game)
        return jsonify(payload)

    return app


def empty_board() -> List[int]:
    return [EMPTY] * (ROWS * COLS)


def create_game(human_mark: int) -> Tuple[str, GameState]:
    prune_games()
    game_id = uuid.uuid4().hex
    ai_mark = AI if human_mark == HUMAN else HUMAN
    game = GameState(
        board=empty_board(),
        human_mark=human_mark,
        ai_mark=ai_mark,
        turn=HUMAN,
        message="Your move." if human_mark == HUMAN else "AI is thinking...",
    )
    GAMES[game_id] = game
    return game_id, game


def get_game(game_id: str) -> GameState:
    game = GAMES.get(game_id)
    if game is None:
        raise NotFoundError(f"Unknown game_id: {game_id}")
    return game


def touch(game: GameState):
    game.updated_at = time.time()


class NotFoundError(Exception):
    pass


def board_index(row: int, col: int) -> int:
    return col + row * COLS


def is_legal_move(board: List[int], column: int) -> bool:
    return 0 <= column < COLS and board[column] == EMPTY


def drop_row(board: List[int], column: int) -> int:
    for row in range(ROWS - 1, -1, -1):
        if board[board_index(row, column)] == EMPTY:
            return row
    return -1


def apply_move(board: List[int], column: int, mark: int) -> int:
    row = drop_row(board, column)
    if row < 0:
        raise ValueError(f"Column {column} is full")
    board[board_index(row, column)] = mark
    return row


def find_winning_cells(board: List[int], row: int, col: int, mark: int) -> Optional[List[Tuple[int, int]]]:
    directions = ((1, 0), (0, 1), (1, 1), (1, -1))
    for dc, dr in directions:
        cells = [(row, col)]

        r = row + dr
        c = col + dc
        while 0 <= r < ROWS and 0 <= c < COLS and board[board_index(r, c)] == mark:
            cells.append((r, c))
            r += dr
            c += dc

        r = row - dr
        c = col - dc
        while 0 <= r < ROWS and 0 <= c < COLS and board[board_index(r, c)] == mark:
            cells.append((r, c))
            r -= dr
            c -= dc

        if len(cells) >= INAROW:
            cells.sort()
            return cells
    return None


def finalize_after_move(game: GameState, mark: int, column: int, row: int):
    game.move_count += 1
    touch(game)
    winning_cells = find_winning_cells(game.board, row, column, mark)
    if winning_cells:
        game.done = True
        game.winner = mark
        game.winning_cells = [{"row": r, "col": c} for r, c in winning_cells]
        game.turn = EMPTY
        game.message = "You win!" if mark == game.human_mark else "AI wins."
        return

    if all(cell != EMPTY for cell in game.board):
        game.done = True
        game.winner = EMPTY
        game.winning_cells = []
        game.turn = EMPTY
        game.message = "Draw game."
        return

    next_turn = HUMAN if mark == AI else AI
    game.turn = next_turn
    game.message = "Your move." if next_turn == game.human_mark else "AI is thinking..."


def play_ai_turn(game: GameState):
    obs = type("Obs", (), {"board": game.board[:], "mark": game.ai_mark})
    ai_column = submission.agent(obs, CFG)
    if not is_legal_move(game.board, ai_column):
        legal_columns = [col for col in range(COLS) if is_legal_move(game.board, col)]
        ai_column = legal_columns[0]
    ai_row = apply_move(game.board, ai_column, game.ai_mark)
    game.last_move = {"player": "ai", "column": ai_column, "row": ai_row}
    finalize_after_move(game, game.ai_mark, ai_column, ai_row)


def build_payload(game_id: str, game: GameState) -> Dict[str, object]:
    return {
        "game_id": game_id,
        "board": game.board,
        "rows": ROWS,
        "columns": COLS,
        "human_mark": game.human_mark,
        "ai_mark": game.ai_mark,
        "turn": game.turn,
        "done": game.done,
        "winner": game.winner,
        "winning_cells": game.winning_cells,
        "message": game.message,
        "last_move": game.last_move,
        "move_count": game.move_count,
    }


def prune_games():
    now = time.time()
    stale_ids = [game_id for game_id, game in GAMES.items() if now - game.updated_at > GAME_TTL_SECONDS]
    for game_id in stale_ids:
        GAMES.pop(game_id, None)

    if len(GAMES) <= MAX_GAMES:
        return

    overflow = len(GAMES) - MAX_GAMES
    oldest = sorted(GAMES.items(), key=lambda item: item[1].updated_at)[:overflow]
    for game_id, _ in oldest:
        GAMES.pop(game_id, None)


app = create_app()


@app.errorhandler(NotFoundError)
def handle_not_found(error: NotFoundError):
    return jsonify({"error": str(error)}), 404


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "7860"))
    app.run(host="0.0.0.0", port=port, debug=False)
