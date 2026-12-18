# lifemord_bot

## Render

Deploy this bot as a **Web Service** with the start command `python bot.py`.
The process listens on `0.0.0.0:$PORT` and responds to `GET /` and
`GET /health` for Render's port and health checks while the bot uses Telegram
polling.

Set `BOT_TOKEN` in the Render service's environment variables. Do not store the
token in source code.