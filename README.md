---
title: ConnectX Agent Arena
emoji: game_die
colorFrom: blue
colorTo: green
sdk: docker
app_port: 7860
pinned: false
license: mit
---

# ConnectX Space Backend

This Space hosts only the backend API for the ConnectX agent. The public frontend lives in the `gh_pages_connectx` folder and is intended for GitHub Pages.

## API

- `POST /api/new-game`
- `GET /api/state/<game_id>`
- `POST /api/move/<game_id>`
- `POST /api/ai-move/<game_id>`
- `GET /health`

The backend stores active games in memory and returns a `game_id` so the static frontend can keep talking to the same match without relying on cookies.

## Environment

- `ALLOWED_ORIGINS`
  Example: `https://your-name.github.io`
- `GAME_TTL_SECONDS`
  Default: `21600`
- `MAX_GAMES`
  Default: `2048`

## Local Run

```bash
pip install -r requirements.txt
python app.py
```

## Hugging Face Spaces

Choose a `Docker` Space. Start with `CPU Basic` for this search agent. If you later add a real model server or a heavier inference stack, move up to `ZeroGPU` or `Custom Hardware`.
