import os
import sqlite3
import time
import uuid
from collections import defaultdict, deque

import requests
from flask import Flask, jsonify, make_response, render_template, request

# Optional: load GEMINI_API_KEY from a .env file if python-dotenv is installed
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

app = Flask(__name__)

DATABASE = "history.db"
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
MAX_QUESTION_CHARS = 8000

# Simple per-visitor rate limit to protect your API quota (in memory)
RATE_LIMIT = int(os.environ.get("RATE_LIMIT_PER_MIN", "8"))
_hits = defaultdict(deque)

SYSTEM_PROMPT = """You are an expert programming assistant inside a tool called CodeFix.
Help with any question about code: error messages, stack traces, bugs, concepts, and code reviews.

Format every answer in Markdown using this structure when the user pastes an error:
## What it means
A short, plain-English explanation.
## Likely causes
A bullet list.
## How to fix it
Numbered steps with corrected code in fenced code blocks (always include the language tag).

For other questions (concepts, how-to, review), answer clearly and concisely with examples in fenced code blocks.
If the question is not about programming, politely say you only help with code."""


# ---------------- DATABASE (chat history only) ---------------- #

def get_conn():
    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                question TEXT NOT NULL,
                answer TEXT NOT NULL,
                vid TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        # Upgrade an older history.db that has no visitor column
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(history)")]
        if "vid" not in cols:
            conn.execute("ALTER TABLE history ADD COLUMN vid TEXT")


def save_history(question, answer, vid=None):
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO history (question, answer, vid) VALUES (?, ?, ?)",
            (question, answer, vid),
        )
        return cur.lastrowid


# ---------------- GEMINI ---------------- #

class GeminiError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def ask_gemini(question):
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise GeminiError(
            "GEMINI_API_KEY is not set. Get a key at https://aistudio.google.com/apikey "
            "and set it as an environment variable, then restart the app.",
            status=500,
        )

    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": question}]}],
        "generationConfig": {"temperature": 0.4, "maxOutputTokens": 2048},
    }

    try:
        resp = requests.post(
            GEMINI_URL,
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            json=payload,
            timeout=60,
        )
    except requests.exceptions.Timeout:
        raise GeminiError("Gemini took too long to respond. Please try again.", 504)
    except requests.exceptions.ConnectionError:
        raise GeminiError("Could not reach the Gemini API. Check your internet connection.", 503)

    if resp.status_code != 200:
        try:
            detail = resp.json().get("error", {}).get("message", resp.text)
        except ValueError:
            detail = resp.text
        if resp.status_code == 429:
            detail = "Rate limit reached. Wait a moment and try again. (" + detail + ")"
        raise GeminiError(f"Gemini API error ({resp.status_code}): {detail}", 502)

    data = resp.json()
    try:
        parts = data["candidates"][0]["content"]["parts"]
        text = "".join(p.get("text", "") for p in parts).strip()
    except (KeyError, IndexError):
        reason = data.get("promptFeedback", {}).get("blockReason", "no content returned")
        raise GeminiError(f"Gemini returned no answer ({reason}).", 502)

    if not text:
        raise GeminiError("Gemini returned an empty answer. Try rephrasing.", 502)
    return text


# ---------------- VISITOR + RATE LIMIT ---------------- #

def visitor_id():
    """Each browser gets a private id cookie, so people only see their own history."""
    return request.cookies.get("vid") or uuid.uuid4().hex


def with_cookie(resp, vid):
    resp.set_cookie("vid", vid, max_age=60 * 60 * 24 * 365, httponly=True, samesite="Lax")
    return resp


def rate_limited():
    ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "?").split(",")[0].strip()
    now = time.time()
    q = _hits[ip]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= RATE_LIMIT:
        return True
    q.append(now)
    return False


# ---------------- ROUTES ---------------- #

@app.route("/")
def home():
    vid = visitor_id()
    return with_cookie(make_response(render_template("index.html")), vid)


@app.route("/health")
def health():
    return "ok"


@app.route("/api/ask", methods=["POST"])
def api_ask():
    vid = visitor_id()
    body = request.get_json(silent=True) or {}
    question = (body.get("question") or "").strip()

    if not question:
        return jsonify(error="Please enter a question or paste an error."), 400
    if len(question) > MAX_QUESTION_CHARS:
        return jsonify(error=f"Too long. Keep it under {MAX_QUESTION_CHARS} characters."), 400
    if rate_limited():
        return jsonify(error="Too many requests. Please wait a minute and try again."), 429

    try:
        answer = ask_gemini(question)
    except GeminiError as e:
        return jsonify(error=str(e)), e.status

    item_id = save_history(question, answer, vid)
    return with_cookie(jsonify(id=item_id, answer=answer), vid)


@app.route("/api/history")
def api_history():
    vid = request.cookies.get("vid", "")
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, question, created_at FROM history WHERE vid=? ORDER BY id DESC LIMIT 50",
            (vid,),
        ).fetchall()
    return jsonify(items=[dict(r) for r in rows])


@app.route("/api/history/<int:item_id>")
def api_history_item(item_id):
    vid = request.cookies.get("vid", "")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, question, answer FROM history WHERE id=? AND vid=?", (item_id, vid)
        ).fetchone()
    if not row:
        return jsonify(error="Not found"), 404
    return jsonify(dict(row))


@app.route("/api/history/<int:item_id>", methods=["DELETE"])
def api_history_delete(item_id):
    vid = request.cookies.get("vid", "")
    with get_conn() as conn:
        conn.execute("DELETE FROM history WHERE id=? AND vid=?", (item_id, vid))
    return jsonify(ok=True)


@app.route("/api/history", methods=["DELETE"])
def api_history_clear():
    vid = request.cookies.get("vid", "")
    with get_conn() as conn:
        conn.execute("DELETE FROM history WHERE vid=?", (vid,))
    return jsonify(ok=True)


init_db()

if __name__ == "__main__":
    # Debug only when you ask for it locally: set FLASK_DEBUG=1
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
