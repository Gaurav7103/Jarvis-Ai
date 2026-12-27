"""SAMYRA SQLite database helper. app.py runs init_db() automatically."""
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent / "jarvis.db"


def connect():
    conn = sqlite3.connect(str(DB_PATH), timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = connect()

    # 1. Users Table (Login/Register ke liye)
    conn.execute("""CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password TEXT NOT NULL DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    # Purane users table mein naye columns add karna (bina data delete kiye)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    for name, definition in [("email", "TEXT"), ("mobile", "TEXT"), ("password_hash", "TEXT")]:
        if name not in cols:
            conn.execute(f"ALTER TABLE users ADD COLUMN {name} {definition}")

    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email ON users(email) WHERE email IS NOT NULL AND email <> ''")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_mobile ON users(mobile) WHERE mobile IS NOT NULL AND mobile <> ''")

    # 2. Chat Table (Normal chat aur File memory ke liye)
    conn.execute("""CREATE TABLE IF NOT EXISTS chat (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user TEXT NOT NULL, session_id TEXT NOT NULL,
        message TEXT NOT NULL, response TEXT NOT NULL, timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    # 3. NAYA: Media History Table (Image Generation aur File Uploads ke liye)
    conn.execute("""CREATE TABLE IF NOT EXISTS media_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user TEXT NOT NULL,
        session_id TEXT NOT NULL,
        type TEXT NOT NULL,
        prompt TEXT,
        file_name TEXT,
        response TEXT NOT NULL,
        timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")

    # 4. Password Resets Table (OTP ke liye)
    conn.execute("""CREATE TABLE IF NOT EXISTS password_resets (
        user_id INTEGER PRIMARY KEY, otp_hash TEXT NOT NULL, expires_at TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0, last_sent_at TEXT NOT NULL,
        verified INTEGER NOT NULL DEFAULT 0, reset_token_hash TEXT,
        FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
    )""")

    conn.commit()
    conn.close()


# ================= NEW HELPERS =================

def save_media_history(user, session_id, media_type, prompt, file_name, response):
    """Insert a media history row (image gen / file upload / image analysis)."""
    try:
        conn = connect()
        conn.execute(
            """INSERT INTO media_history
               (user, session_id, type, prompt, file_name, response, timestamp)
               VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""",
            (user, session_id, media_type, prompt, file_name, response)
        )
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        print(f"❌ MEDIA SAVE ERROR: {e}")
        return False


def get_media_history(user, session_id=None, limit=50):
    """Fetch media history. If session_id is None, fetch across all sessions."""
    conn = connect()
    c = conn.cursor()
    if session_id:
        c.execute(
            """SELECT id, type, prompt, file_name, response, timestamp
               FROM media_history
               WHERE user=? AND session_id=?
               ORDER BY id DESC LIMIT ?""",
            (user, session_id, limit)
        )
    else:
        c.execute(
            """SELECT id, type, prompt, file_name, response, timestamp
               FROM media_history
               WHERE user=?
               ORDER BY id DESC LIMIT ?""",
            (user, limit)
        )
    rows = c.fetchall()
    conn.close()
    return [
        {
            "id": r[0],
            "type": r[1],
            "prompt": r[2],
            "file_name": r[3],
            "response": r[4],
            "timestamp": r[5],
        }
        for r in rows
    ]


def save_chat(user, session_id, message, response):
    """Insert a chat row."""
    try:
        conn = connect()
        conn.execute(
            """INSERT INTO chat (user, session_id, message, response, timestamp)
               VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)""",
            (user, session_id, message, response)
        )
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        print(f"❌ CHAT SAVE ERROR: {e}")
        return False


def get_chat_history(user, session_id=None, limit=50):
    """Fetch chat history."""
    conn = connect()
    c = conn.cursor()
    if session_id:
        c.execute(
            """SELECT id, message, response, timestamp FROM chat
               WHERE user=? AND session_id=? ORDER BY id DESC LIMIT ?""",
            (user, session_id, limit)
        )
    else:
        c.execute(
            """SELECT id, message, response, timestamp FROM chat
               WHERE user=? ORDER BY id DESC LIMIT ?""",
            (user, limit)
        )
    rows = c.fetchall()
    conn.close()
    return [
        {"id": r[0], "message": r[1], "response": r[2], "timestamp": r[3]}
        for r in rows
    ]


if __name__ == "__main__":
    init_db()
    print("✅ Database ready:", DB_PATH)
