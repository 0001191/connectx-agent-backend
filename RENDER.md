# Render Deploy Notes

This backend can run on Render as a Python web service.

## Recommended settings

- Runtime: `Python`
- Build Command: `pip install -r requirements.txt`
- Start Command: `gunicorn app:app --bind 0.0.0.0:$PORT --workers 1 --threads 4`
- Health Check Path: `/health`

## Environment variables

- `ALLOWED_ORIGINS`
  Example: `https://0001191.github.io`
- `GAME_TTL_SECONDS`
  Default: `21600`
- `MAX_GAMES`
  Default: `2048`

## Blueprint

The included `render.yaml` defines the service as `connectx-agent-backend`.
