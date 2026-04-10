import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import psutil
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
SERVER_STARTED_AT = time.time()
PROCESS = psutil.Process(os.getpid())
_LAST_NET = {"bytes_sent": 0, "bytes_recv": 0, "timestamp": time.time()}


@dataclass
class Config:
    columns: int = COLS
    rows: int = ROWS
    inarow: int = INAROW


@dataclass
class SearchSnapshot:
    phase: str = "idle"
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    elapsed_ms: float = 0.0
    best_move: Optional[int] = None
    selected_move: Optional[int] = None
    depth: int = 0
    node_count: int = 0
    reason: str = "idle"
    candidate_moves: List[Dict[str, object]] = field(default_factory=list)
    trace: List[Dict[str, object]] = field(default_factory=list)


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
    created_at: float = field(default_factory=time.time)
    ai_status: str = "idle"
    ai_search: SearchSnapshot = field(default_factory=SearchSnapshot)
    ai_history: List[Dict[str, object]] = field(default_factory=list)


CFG = Config()
GAMES: Dict[str, GameState] = {}
GAMES_LOCK = threading.RLock()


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

    @app.get("/api/admin/overview")
    def admin_overview():
        with GAMES_LOCK:
            active_games = len(GAMES)
            thinking_games = sum(1 for game in GAMES.values() if game.ai_status == "thinking")
            recent_games = [build_admin_summary_payload(game_id, game, include_board=False) for game_id, game in sorted(GAMES.items(), key=lambda item: item[1].updated_at, reverse=True)[:12]]
        return jsonify(
            {
                "status": "ok",
                "server": collect_system_metrics(),
                "active_games": active_games,
                "thinking_games": thinking_games,
                "recent_games": recent_games,
            }
        )

    @app.get("/api/admin/games")
    def admin_games():
        with GAMES_LOCK:
            games = [build_admin_summary_payload(game_id, game, include_board=True) for game_id, game in sorted(GAMES.items(), key=lambda item: item[1].updated_at, reverse=True)]
        return jsonify({"games": games, "count": len(games)})

    @app.get("/api/admin/games/<game_id>")
    def admin_game(game_id: str):
        with GAMES_LOCK:
            game = get_game(game_id)
            payload = build_admin_detail_payload(game_id, game)
        return jsonify(payload)

    @app.post("/api/new-game")
    def new_game():
        data = request.get_json(silent=True) or {}
        human_mark = HUMAN if data.get("human_mark") != AI else AI
        with GAMES_LOCK:
            game_id, game = create_game(human_mark)
            payload = build_payload(game_id, game)
        return jsonify(payload)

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
            if game.ai_status == "thinking":
                return jsonify({"error": "AI is still thinking.", **build_payload(game_id, game)}), 400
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
            if game.ai_status == "thinking":
                return jsonify({"error": "AI is already thinking.", **build_payload(game_id, game)}), 400
            prepare_ai_search(game)

        move_result = run_ai_search(game_id)

        with GAMES_LOCK:
            game = get_game(game_id)
            if move_result["selected_move"] is None:
                complete_ai_search(game, move_result)
                return jsonify({"error": "AI did not produce a move.", **build_payload(game_id, game)}), 500

            ai_column = int(move_result["selected_move"])
            if not is_legal_move(game.board, ai_column):
                legal_columns = [col for col in range(COLS) if is_legal_move(game.board, col)]
                ai_column = legal_columns[0]
            ai_row = apply_move(game.board, ai_column, game.ai_mark)
            game.last_move = {"player": "ai", "column": ai_column, "row": ai_row}
            finalize_after_move(game, game.ai_mark, ai_column, ai_row)
            move_result["selected_move"] = ai_column
            complete_ai_search(game, move_result)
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
    if human_mark == AI:
        game.ai_status = "ready"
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


def prepare_ai_search(game: GameState):
    now = time.time()
    game.ai_status = "thinking"
    game.ai_search = SearchSnapshot(phase="starting", started_at=now, reason="search")
    game.message = "AI is thinking..."
    touch(game)


def update_ai_progress(game_id: str, event: Dict[str, object]):
    with GAMES_LOCK:
        game = GAMES.get(game_id)
        if game is None:
            return
        game.ai_status = "thinking"
        game.ai_search.phase = str(event.get("phase", game.ai_search.phase))
        if event.get("best_move") is not None:
            game.ai_search.best_move = int(event["best_move"])
        if event.get("depth") is not None:
            game.ai_search.depth = int(event["depth"])
        if event.get("node_count") is not None:
            game.ai_search.node_count = int(event["node_count"])
        if event.get("elapsed_ms") is not None:
            game.ai_search.elapsed_ms = float(event["elapsed_ms"])
        if event.get("heuristic_candidates") is not None:
            game.ai_search.candidate_moves = list(event["heuristic_candidates"])
        game.ai_search.trace.append(dict(event))
        game.ai_search.trace = game.ai_search.trace[-24:]
        touch(game)


def run_ai_search(game_id: str) -> Dict[str, object]:
    with GAMES_LOCK:
        game = get_game(game_id)
        board = game.board[:]
        ai_mark = game.ai_mark
    obs = type("Obs", (), {"board": board, "mark": ai_mark})
    move, info = submission.agent(obs, CFG, observer=lambda event: update_ai_progress(game_id, event), return_info=True)
    return info


def complete_ai_search(game: GameState, info: Dict[str, object]):
    now = time.time()
    game.ai_status = "idle"
    game.ai_search.phase = "finished"
    game.ai_search.finished_at = now
    game.ai_search.elapsed_ms = float(info.get("elapsed_ms", game.ai_search.elapsed_ms))
    game.ai_search.selected_move = int(info["selected_move"]) if info.get("selected_move") is not None else None
    game.ai_search.best_move = int(info["selected_move"]) if info.get("selected_move") is not None else game.ai_search.best_move
    game.ai_search.depth = int(info.get("depth", game.ai_search.depth))
    game.ai_search.node_count = int(info.get("node_count", game.ai_search.node_count))
    game.ai_search.reason = str(info.get("reason", game.ai_search.reason))
    game.ai_search.candidate_moves = list(info.get("candidate_moves", game.ai_search.candidate_moves))
    trace = info.get("search_trace")
    if isinstance(trace, list):
        game.ai_search.trace = list(trace)[-24:]
    history_entry = {
        "finished_at": now,
        "selected_move": game.ai_search.selected_move,
        "depth": game.ai_search.depth,
        "node_count": game.ai_search.node_count,
        "elapsed_ms": game.ai_search.elapsed_ms,
        "reason": game.ai_search.reason,
        "candidate_moves": game.ai_search.candidate_moves,
    }
    game.ai_history.append(history_entry)
    game.ai_history = game.ai_history[-16:]
    touch(game)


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
        "ai_status": game.ai_status,
    }


def build_admin_summary_payload(game_id: str, game: GameState, include_board: bool) -> Dict[str, object]:
    payload = {
        "game_id": game_id,
        "human_mark": game.human_mark,
        "ai_mark": game.ai_mark,
        "turn": game.turn,
        "done": game.done,
        "winner": game.winner,
        "message": game.message,
        "move_count": game.move_count,
        "last_move": game.last_move,
        "updated_at": game.updated_at,
        "created_at": game.created_at,
        "ai_status": game.ai_status,
        "ai_search": {
            "phase": game.ai_search.phase,
            "elapsed_ms": game.ai_search.elapsed_ms,
            "best_move": game.ai_search.best_move,
            "selected_move": game.ai_search.selected_move,
            "depth": game.ai_search.depth,
            "node_count": game.ai_search.node_count,
            "reason": game.ai_search.reason,
            "candidate_moves": game.ai_search.candidate_moves[:4],
        },
    }
    if include_board:
        payload["board"] = game.board
        payload["winning_cells"] = game.winning_cells
    return payload


def build_admin_detail_payload(game_id: str, game: GameState) -> Dict[str, object]:
    payload = {
        "game_id": game_id,
        "human_mark": game.human_mark,
        "ai_mark": game.ai_mark,
        "turn": game.turn,
        "done": game.done,
        "winner": game.winner,
        "message": game.message,
        "move_count": game.move_count,
        "last_move": game.last_move,
        "updated_at": game.updated_at,
        "created_at": game.created_at,
        "ai_status": game.ai_status,
        "ai_search": {
            "phase": game.ai_search.phase,
            "started_at": game.ai_search.started_at,
            "finished_at": game.ai_search.finished_at,
            "elapsed_ms": game.ai_search.elapsed_ms,
            "best_move": game.ai_search.best_move,
            "selected_move": game.ai_search.selected_move,
            "depth": game.ai_search.depth,
            "node_count": game.ai_search.node_count,
            "reason": game.ai_search.reason,
            "candidate_moves": game.ai_search.candidate_moves,
            "trace": game.ai_search.trace,
        },
        "ai_history": game.ai_history,
        "board": game.board,
        "winning_cells": game.winning_cells,
    }
    return payload


def collect_system_metrics():
    now = time.time()
    net = psutil.net_io_counters()
    last_timestamp = _LAST_NET["timestamp"]
    elapsed = max(now - last_timestamp, 1e-6)
    sent_rate = (net.bytes_sent - _LAST_NET["bytes_sent"]) / elapsed
    recv_rate = (net.bytes_recv - _LAST_NET["bytes_recv"]) / elapsed
    _LAST_NET.update({"bytes_sent": net.bytes_sent, "bytes_recv": net.bytes_recv, "timestamp": now})

    mem = psutil.virtual_memory()
    process_mem = PROCESS.memory_info()
    return {
        "uptime_seconds": round(now - SERVER_STARTED_AT, 1),
        "process_pid": PROCESS.pid,
        "process_threads": PROCESS.num_threads(),
        "process_rss_mb": round(process_mem.rss / (1024 * 1024), 2),
        "cpu_percent": psutil.cpu_percent(interval=None),
        "memory_percent": mem.percent,
        "memory_used_mb": round(mem.used / (1024 * 1024), 2),
        "memory_available_mb": round(mem.available / (1024 * 1024), 2),
        "net_bytes_sent": net.bytes_sent,
        "net_bytes_recv": net.bytes_recv,
        "net_send_bytes_per_sec": round(sent_rate, 1),
        "net_recv_bytes_per_sec": round(recv_rate, 1),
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
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
