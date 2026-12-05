# CodeFix

Ask any coding question or paste an error; Google Gemini explains it. Dark UI by default (toggle in the top right).

## Setup
1. Get a key: https://aistudio.google.com/apikey
2. `pip install -r requirements.txt`
3. Copy `.env.example` to `.env` and put your key in it
   (or set the `GEMINI_API_KEY` environment variable)
4. `python app.py` then open http://127.0.0.1:5000

## Files
- `app.py` – Flask backend, Gemini API call, SQLite history
- `templates/index.html` – the whole UI
- `history.db` – created automatically on first run

Optional: set `GEMINI_MODEL` in `.env` to change the model (default `gemini-2.5-flash`).
