from flask import Flask, request, jsonify, send_from_directory, Response, stream_with_context
from flask_cors import CORS
import os, subprocess, webbrowser, datetime, json, requests, time
import tempfile, sqlite3, io, base64, urllib.parse, random, shutil
from pathlib import Path
from collections import defaultdict
from email.utils import formataddr
import threading, socket

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = BASE_DIR.parent / "frontend"
app = Flask(__name__, static_folder=str(FRONTEND_DIR), static_url_path="")
app.config["SECRET_KEY"] = os.getenv("FLASK_SECRET_KEY", "CHANGE_THIS_SECRET_KEY_BEFORE_DEPLOYMENT")
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024
CORS(app)

DB_PATH = BASE_DIR / "jarvis.db"
IS_CLOUD = os.getenv("RENDER") is not None


# ================= TURSO HTTP / LOCAL SQLITE CONNECTION =================
class _TursoResult:
    def __init__(self, data):
        self._rows = []
        self._rowcount = 0
        results = data.get("results", []) if isinstance(data, dict) else []
        if results:
            resp = results[0].get("response", {})
            result = resp.get("result", {})
            cols = [c.get("name") for c in result.get("cols", [])]
            rows = result.get("rows", [])
            for row in rows:
                vals = []
                for cell in row:
                    if isinstance(cell, dict):
                        v = cell.get("value")
                        if isinstance(v, dict) and "base64" in v:
                            vals.append(base64.b64decode(v["base64"]))
                        else:
                            vals.append(v)
                    else:
                        vals.append(cell)
                self._rows.append(dict(zip(cols, vals)) if cols else tuple(vals))
            self._rowcount = len(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows

    @property
    def rowcount(self):
        return self._rowcount


class TursoHTTPConn:
    def __init__(self, base_url, auth_token):
        self.base_url = base_url.rstrip("/")
        self.auth_token = auth_token

    def _pipeline(self, stmts):
        headers = {
            "Authorization": f"Bearer {self.auth_token}",
            "Content-Type": "application/json"
        }
        body = json.dumps({"requests": stmts}).encode("utf-8")
        r = requests.post(f"{self.base_url}/v2/pipeline", headers=headers, data=body, timeout=30)
        r.raise_for_status()
        return r.json()

    def execute(self, sql, params=None):
        args = []
        for p in (params or []):
            if p is None:
                args.append({"type": "null"})
            elif isinstance(p, bool):
                args.append({"type": "integer", "value": "1" if p else "0"})
            elif isinstance(p, int):
                args.append({"type": "integer", "value": str(p)})
            elif isinstance(p, float):
                args.append({"type": "float", "value": p})
            elif isinstance(p, bytes):
                args.append({"type": "blob", "base64": base64.b64encode(p).decode("ascii")})
            else:
                args.append({"type": "text", "value": str(p)})
        data = self._pipeline([{
            "type": "execute",
            "stmt": {"sql": sql, "args": args}
        }])
        return _TursoResult(data)

    def commit(self):
        pass

    def close(self):
        pass


def connect():
    url = os.getenv("TURSO_DATABASE_URL")
    token = os.getenv("TURSO_AUTH_TOKEN")
    if url and token:
        http_url = url.replace("libsql://", "https://")
        return TursoHTTPConn(http_url, token)
    conn = sqlite3.connect(str(DB_PATH), timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def _add_column_if_missing(conn, table, column, definition):
    try:
        res = conn.execute(f"PRAGMA table_info({table})")
        rows = res.fetchall() if hasattr(res, "fetchall") else []
        columns = []
        for r in rows:
            columns.append(r["name"] if isinstance(r, dict) else r[1])
        if column not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            conn.commit()
    except Exception:
        pass


def init_db():
    conn = connect()
    conn.execute("""CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password TEXT NOT NULL DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    _add_column_if_missing(conn, "users", "email", "TEXT")
    _add_column_if_missing(conn, "users", "mobile", "TEXT")
    _add_column_if_missing(conn, "users", "password_hash", "TEXT")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email ON users(email) WHERE email IS NOT NULL AND email <> ''")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_mobile ON users(mobile) WHERE mobile IS NOT NULL AND mobile <> ''")
    conn.execute("""CREATE TABLE IF NOT EXISTS chat (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user TEXT NOT NULL,
        session_id TEXT NOT NULL,
        message TEXT NOT NULL,
        response TEXT NOT NULL,
        timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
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
    conn.execute("""CREATE TABLE IF NOT EXISTS password_resets (
        user_id INTEGER PRIMARY KEY,
        otp_hash TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        last_sent_at TEXT NOT NULL,
        verified INTEGER NOT NULL DEFAULT 0,
        reset_token_hash TEXT,
        FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
    )""")
    conn.commit()
    conn.close()
    print("✅ Database initialized / migrated")


init_db()

# ================= INTERNET CHECK =================
def is_internet_available():
    try:
        socket.create_connection(("8.8.8.8", 53), timeout=2)
        return True
    except:
        try:
            requests.get("https://www.google.com", timeout=2)
            return True
        except:
            return False

# ================= 7-DAY MEMORY =================
conversation_memory = defaultdict(list)

def clean_old_memory(session_id):
    if session_id not in conversation_memory:
        return
    now = datetime.datetime.now()
    cutoff_time = now - datetime.timedelta(days=7)
    conversation_memory[session_id] = [
        msg for msg in conversation_memory[session_id]
        if msg.get("timestamp", cutoff_time) > cutoff_time
    ]

def add_to_memory(session_id, user_msg, assistant_reply):
    now = datetime.datetime.now()
    conversation_memory[session_id].append({"role": "user", "content": user_msg, "timestamp": now})
    conversation_memory[session_id].append({"role": "assistant", "content": assistant_reply, "timestamp": now})
    if len(conversation_memory[session_id]) > 200:
        conversation_memory[session_id] = conversation_memory[session_id][-200:]

def get_conversation_context(session_id, last_n=20):
    clean_old_memory(session_id)
    if session_id not in conversation_memory or not conversation_memory[session_id]:
        return ""
    recent_msgs = conversation_memory[session_id][-last_n * 2:]
    context = ""
    for msg in recent_msgs:
        role = "User" if msg["role"] == "user" else "Samyra"
        context += f"{role}: {msg['content']}\n"
    return context

# ================= VOICE SETUP =================
try:
    import edge_tts
    import asyncio
    EDGE_TTS_AVAILABLE = True
    FEMALE_VOICES = {
        "swara": "hi-IN-SwaraNeural",
        "tanvi": "hi-IN-TanviNeural",
        "neerja": "hi-IN-NeerjaNeural"
    }
except:
    EDGE_TTS_AVAILABLE = False
    print("⚠️ edge_tts not available")

def speak_female_hindi(text, voice_name="swara"):
    if not EDGE_TTS_AVAILABLE or not text:
        return False
    if text.startswith(("✅", "🔍", "🎵", "🕐", "📅", "⚠️", "🔒", "⚡", "❌", "📋", "✏️", "📌", "🗑")):
        return False
    clean_text = text.replace('*', '').replace('#', '').replace('_', '').replace('```', '').strip()
    if len(clean_text) < 5:
        return False
    voice = FEMALE_VOICES.get(voice_name, "hi-IN-SwaraNeural")
    try:
        async def _speak():
            communicate = edge_tts.Communicate(clean_text, voice)
            with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as f:
                await communicate.save(f.name)
                return f.name
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        audio_file = loop.run_until_complete(_speak())
        loop.close()
        try:
            import pygame
            pygame.mixer.init()
            pygame.mixer.music.load(audio_file)
            pygame.mixer.music.play()
            while pygame.mixer.music.get_busy():
                time.sleep(0.05)
            pygame.mixer.music.unload()
        except Exception:
            pass
        os.unlink(audio_file)
        return True
    except Exception as e:
        print(f"TTS error: {e}")
        return False

# ================= CLOUD AI SETUP (GROQ) =================
def groq_stream(prompt):
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key or not is_internet_available():
        print("⚠️ Groq skipped (no key or offline) -> Ollama fallback")
        for token in ollama_stream(prompt):
            yield token
        return

    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": "openai/gpt-oss-20b",
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "temperature": 0.5
    }

    try:
        with requests.post(url, headers=headers, json=payload, stream=True, timeout=(5, 30)) as resp:
            if resp.status_code == 200:
                for line in resp.iter_lines():
                    if line:
                        decoded = line.decode("utf-8")
                        if decoded.startswith("data: ") and decoded != "data: [DONE]":
                            try:
                                data = json.loads(decoded[6:])
                                token = data["choices"][0]["delta"].get("content", "")
                                if token:
                                    yield token
                            except:
                                continue
                return
            else:
                print(f"Groq status {resp.status_code}: {resp.text[:200]}")
    except Exception as e:
        print(f"Groq failed: {e}")

    for token in ollama_stream(prompt):
        yield token

# ================= OLLAMA SETUP =================
MODEL_NAME = "openai/gpt-oss-20b"
VISION_MODEL_NAME = "qwen/qwen3.8-27b"

def ollama_stream(prompt):
    payload = {
        "model": "qwen3:4b",
        "prompt": prompt,
        "stream": True,
        "options": {"temperature": 0.7, "num_predict": 1000, "top_p": 0.9}
    }
    try:
        with requests.post("http://127.0.0.1:11434/api/generate", json=payload, stream=True, timeout=180) as resp:
            if resp.status_code != 200:
                yield "⚠️ Ollama error"
                return
            for line in resp.iter_lines():
                if line:
                    try:
                        data = json.loads(line.decode("utf-8"))
                        token = data.get("response", "")
                        if token:
                            yield token
                    except:
                        continue
    except requests.exceptions.ConnectionError:
        yield "⚠️ Ollama is not running. Please start Ollama (run `ollama serve` or open Ollama app)."
    except Exception as e:
        print(f"Ollama error: {e}")
        yield f"⚠️ Error: {str(e)[:100]}"

# ================= SMART APP SEARCH =================
def find_installed_app(app_name):
    app_lower = app_name.lower()
    search_paths = [
        os.path.expandvars(r"%ProgramData%\Microsoft\Windows\Start Menu\Programs"),
        os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs"),
    ]
    matches = []
    for base in search_paths:
        if not os.path.exists(base):
            continue
        for root, dirs, files in os.walk(base):
            for f in files:
                if f.endswith(".lnk") and app_lower in f.lower():
                    matches.append((f[:-4], os.path.join(root, f)))
    return matches

def open_app_or_website(query):
    query_lower = query.lower().strip()

    if not IS_CLOUD:
        matches = find_installed_app(query_lower)
        if len(matches) == 1:
            name, path = matches[0]
            try:
                os.startfile(path)
                return f"✅ {name} खुल रहा है (installed app)"
            except Exception as e:
                return f"⚠️ {name} open nahi hua: {str(e)[:80]}"
        elif len(matches) > 1:
            names = [n for n, _ in matches[:5]]
            return f"🤔 कौन सा {query}? Options: {', '.join(names)}"

    websites = {
        "youtube": "https://youtube.com", "google": "https://google.com",
        "whatsapp": "https://web.whatsapp.com", "instagram": "https://instagram.com",
        "facebook": "https://facebook.com", "twitter": "https://twitter.com",
        "github": "https://github.com", "gmail": "https://gmail.com",
        "outlook": "https://outlook.com", "linkedin": "https://linkedin.com",
        "reddit": "https://reddit.com", "amazon": "https://amazon.com",
        "flipkart": "https://flipkart.com", "netflix": "https://netflix.com",
        "hotstar": "https://hotstar.com", "spotify": "https://spotify.com",
        "chatgpt": "https://chat.openai.com", "gemini": "https://gemini.google.com",
        "claude": "https://claude.ai", "stackoverflow": "https://stackoverflow.com"
    }
    for name, url in websites.items():
        if name in query_lower:
            if IS_CLOUD:
                return f"🌐 {name.title()} kholo: {url}"
            webbrowser.open(url)
            return f"✅ {name.title()} website खुल रही है"

    return f"❌ '{query}' naam ka koi app ya website nahi mila."

# ================= COMMANDS =================
def execute_command(msg):
    m = msg.lower().strip()
    if m == "time":
        return datetime.datetime.now().strftime("🕐 %I:%M %p")
    if m == "date":
        return datetime.datetime.now().strftime("📅 %B %d, %Y")

    if IS_CLOUD and (m.startswith(("open ", "play ", "search ")) or any(k in m for k in ["shutdown", "restart", "lock", "windows media player", "wmp"])):
        if m.startswith("open "):
            return open_app_or_website(m[5:].strip())
        return "⚠️ Yeh system/app commands sirf local PC par kaam karte hain. Cloud version mein chat, image, aur document analysis kaam karta hai."

    if m.startswith("open "):
        query = m[5:].strip()
        return open_app_or_website(query)

    if "open windows media player" in m or "open wmp" in m or "open media player" in m:
        os.system("start wmplayer")
        return "✅ Windows Media Player खुल रहा है"

    if m.startswith("search "):
        query = m[7:].strip()
        webbrowser.open(f"https://www.google.com/search?q={query}")
        return f"🔍 {query} सर्च कर रहा हूँ"
    if m.startswith("play "):
        song = m[5:].strip()
        webbrowser.open(f"https://www.youtube.com/results?search_query={song}")
        return f"🎵 {song} बजा रहा हूँ"
    if "shutdown" in m:
        os.system("shutdown /s /t 10")
        return "⚠️ 10 सेकंड में कंप्यूटर बंद होगा"
    if "restart" in m:
        os.system("shutdown /r /t 10")
        return "⚠️ 10 सेकंड में कंप्यूटर रीस्टार्ट होगा"
    if "lock" in m:
        os.system("rundll32.exe user32.dll,LockWorkStation")
        return "🔒 कंप्यूटर लॉक हो रहा है"
    if "cancel shutdown" in m:
        os.system("shutdown /a")
        return "✅ शटडाउन कैंसल कर दिया गया"
    if m in ["help", "commands"]:
        return "⚡ **Samyra Commands** — open youtube, open notepad, open vs code, time, date, search python, play song, shutdown, lock, help"
    return None

# ================= DB SAVE =================
def save_chat(user, session_id, message, response):
    try:
        conn = connect()
        conn.execute("INSERT INTO chat (user, session_id, message, response, timestamp) VALUES (?, ?, ?, ?, ?)",
                     (user, session_id, message, response, datetime.datetime.now()))
        conn.commit(); conn.close()
        print(f"💾 SAVED: {message[:30]}...")
        return True
    except Exception as e:
        print(f"❌ SAVE ERROR: {e}")
        return False

def save_media_history(user, session_id, media_type, prompt, file_name, response):
    try:
        conn = connect()
        conn.execute("INSERT INTO media_history (user, session_id, type, prompt, file_name, response, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (user, session_id, media_type, prompt, file_name, response, datetime.datetime.now()))
        conn.commit(); conn.close()
        return True
    except Exception as e:
        print(f"❌ MEDIA SAVE ERROR: {e}")
        return False

# ================= FILE READER & VIDEO HELPERS =================
ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
ALLOWED_DOC_EXTENSIONS = {".pdf", ".txt", ".md", ".docx", ".xlsx", ".csv",
                          ".py", ".js", ".html", ".css", ".json", ".zip",
                          ".mp4", ".mov", ".mkv", ".webm", ".avi"}

def _get_ffmpeg_bin():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg") or "ffmpeg"

def extract_audio_from_video(video_bytes, filename):
    ffmpeg_bin = _get_ffmpeg_bin()
    with tempfile.NamedTemporaryFile(delete=False, suffix=Path(filename).suffix) as vf:
        vf.write(video_bytes)
        video_path = vf.name
    audio_path = video_path + ".mp3"
    try:
        subprocess.run(
            [ffmpeg_bin, "-y", "-i", video_path, "-vn", "-acodec", "libmp3lame", "-ar", "16000", "-ac", "1", audio_path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60
        )
        if os.path.exists(audio_path) and os.path.getsize(audio_path) > 1024:
            with open(audio_path, "rb") as f:
                return f.read()
    except Exception as e:
        print(f"⚠️ Audio extract failed: {e}")
    finally:
        for p in (video_path, audio_path):
            try:
                if os.path.exists(p): os.unlink(p)
            except Exception:
                pass
    return None

def extract_video_frames(video_bytes, filename, num_frames=3):
    ffmpeg_bin = _get_ffmpeg_bin()
    with tempfile.NamedTemporaryFile(delete=False, suffix=Path(filename).suffix) as vf:
        vf.write(video_bytes)
        video_path = vf.name
    frame_dir = tempfile.mkdtemp()
    frames = []
    try:
        subprocess.run(
            [ffmpeg_bin, "-y", "-i", video_path, "-vf", f"fps=1/{max(1, num_frames)},scale=640:-1", os.path.join(frame_dir, "frame_%02d.jpg")],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60
        )
        for fn in sorted(os.listdir(frame_dir)):
            if fn.endswith(".jpg"):
                with open(os.path.join(frame_dir, fn), "rb") as f:
                    frames.append(base64.b64encode(f.read()).decode("ascii"))
                if len(frames) >= 3:
                    break
    except Exception as e:
        print(f"⚠️ Frame extract failed: {e}")
    finally:
        try: os.unlink(video_path)
        except Exception: pass
        shutil.rmtree(frame_dir, ignore_errors=True)
    return frames

def transcribe_audio_groq(audio_bytes):
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        return ""
    url = "https://api.groq.com/openai/v1/audio/transcriptions"
    headers = {"Authorization": f"Bearer {api_key}"}
    files = {"file": ("audio.mp3", audio_bytes, "audio/mpeg")}
    data = {"model": "whisper-large-v3-turbo", "language": "hi"}
    try:
        r = requests.post(url, headers=headers, files=files, data=data, timeout=60)
        if r.status_code == 200:
            return r.json().get("text", "").strip()
        print(f"Whisper status {r.status_code}: {r.text[:200]}")
    except Exception as e:
        print(f"Whisper error: {e}")
    return ""

def extract_text_from_file(file_bytes, filename):
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        try:
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(file_bytes))
            return "\n".join([page.extract_text() for page in reader.pages if page.extract_text()]).strip()
        except Exception as e:
            return f"Error PDF: {e}"
    elif ext == ".docx":
        try:
            import docx
            doc = docx.Document(io.BytesIO(file_bytes))
            return "\n".join([para.text for para in doc.paragraphs]).strip()
        except Exception as e:
            return f"Error Word: {e}"
    elif ext == ".xlsx":
        try:
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
            text = ""
            for sheet in wb.sheetnames:
                ws = wb[sheet]
                text += f"\n--- Sheet: {sheet} ---\n"
                for row in ws.iter_rows(values_only=True):
                    row_text = " | ".join([str(cell) for cell in row if cell is not None])
                    if row_text:
                        text += row_text + "\n"
            return text.strip()
        except Exception as e:
            return f"Error Excel: {e}"
    elif ext in [".txt", ".md", ".py", ".js", ".html", ".css", ".json", ".csv"]:
        try:
            return file_bytes.decode("utf-8", errors="ignore").strip()
        except Exception as e:
            return f"Error Text: {e}"
    elif ext == ".zip":
        try:
            import zipfile
            zf = zipfile.ZipFile(io.BytesIO(file_bytes))
            text = ""
            total = 0
            for name in zf.namelist():
                if name.endswith("/"):
                    continue
                try:
                    info = zf.getinfo(name)
                except KeyError:
                    continue
                if info.file_size > 5 * 1024 * 1024:
                    continue
                if total > 30 * 1024 * 1024:
                    break
                try:
                    inner = zf.read(name)
                    inner_text = extract_text_from_file(inner, name)
                    if inner_text:
                        text += f"\n--- {name} ---\n{inner_text}\n"
                        total += len(inner_text)
                except Exception:
                    continue
            return text.strip()
        except Exception as e:
            return f"Error ZIP: {e}"
    return ""

# ================= ROUTES =================
@app.route("/chat-stream")
def chat_stream():
    question = request.args.get("msg", "").strip()
    user = request.args.get("user", "guest")
    session_id = request.args.get("session", "default")
    print(f"\n📨 Q: {question}")
    if not question:
        return Response("", mimetype="text/plain")

    cmd_response = execute_command(question)
    if cmd_response:
        def gen_cmd():
            yield cmd_response
            # Commands DB history me save nahi honge
        return Response(stream_with_context(gen_cmd()), mimetype="text/plain")

    context = get_conversation_context(session_id, 20)
    accuracy_rule = (
        "CRITICAL RULES:\n"
        "1. Be 100% accurate with mathematics, numbers, logic, and calculations. Verify before answering.\n"
        "2. Never guess or hallucinate RTO codes, government facts, dates, or numbers. If unsure, clearly say so and advise checking official sources.\n"
        "3. Always give clean, bug-free, working code when asked.\n"
        "4. Reply naturally in Hinglish with COMPLETE and DETAILED answers (minimum 4-5 sentences)."
    )

    if context:
        prompt = f"""You are Samyra, a friendly Hindi-English bilingual AI assistant.
{accuracy_rule}

Previous conversation:
{context}

User: {question}
Samyra:"""
    else:
        prompt = f"""You are Samyra, a friendly Hindi-English bilingual AI assistant.
{accuracy_rule}

User: {question}
Samyra:"""

    full_response = ""
    def generate():
        nonlocal full_response
        try:
            for token in groq_stream(prompt):
                full_response += token
                yield token
            if full_response.strip():
                save_chat(user, session_id, question, full_response)
                add_to_memory(session_id, question, full_response)
            else:
                fallback = f"Namaste! Main Samyra hoon. Aapne poochha: '{question}'. Main aapki kaise madad kar sakti hoon?"
                full_response = fallback
                yield fallback
                save_chat(user, session_id, question, fallback)
                add_to_memory(session_id, question, fallback)
        except Exception as e:
            error_msg = f"Error: {str(e)[:100]}"
            yield error_msg
            save_chat(user, session_id, question, error_msg)
    return Response(stream_with_context(generate()), mimetype="text/plain")

@app.route("/api/analyze-document", methods=["POST"])
def analyze_document():
    from werkzeug.utils import secure_filename
    uploaded = request.files.get("file")
    user = request.form.get("user", "guest")
    session_id = request.form.get("session", "default")
    question = (request.form.get("question") or "Is file ka summary do.").strip()
    if not uploaded or not uploaded.filename:
        return jsonify({"reply": "Please select a file."}), 400
    safe_name = secure_filename(uploaded.filename)
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_DOC_EXTENSIONS:
        return jsonify({"reply": "Unsupported format."}), 400
    file_bytes = uploaded.read()
    if len(file_bytes) > 50 * 1024 * 1024:
        return jsonify({"reply": "File is too large. Max 50 MB."}), 413

    try:
        # 🎥 Video file check
        if ext in {".mp4", ".mov", ".mkv", ".webm", ".avi"}:
            audio_bytes = extract_audio_from_video(file_bytes, safe_name)
            transcript = transcribe_audio_groq(audio_bytes) if audio_bytes else ""
            frames = extract_video_frames(file_bytes, safe_name)
            video_context = ""
            if transcript:
                video_context += f"\n[Video Audio Transcript]:\n{transcript[:12000]}\n"
            if frames:
                api_key = os.getenv("GROQ_API_KEY")
                if api_key:
                    try:
                        v_url = "https://api.groq.com/openai/v1/chat/completions"
                        v_headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
                        v_payload = {
                            "model": VISION_MODEL_NAME,
                            "messages": [{
                                "role": "user",
                                "content": [
                                    {"type": "text", "text": "Describe this video frame in detail."},
                                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{frames[0]}"}}
                                ]
                            }],
                            "max_tokens": 400
                        }
                        vr = requests.post(v_url, headers=v_headers, json=v_payload, timeout=(5, 60))
                        if vr.status_code == 200:
                            desc = vr.json()["choices"][0]["message"]["content"].strip()
                            video_context += f"\n[Video Visual Frame Description]:\n{desc}\n"
                    except Exception as ve:
                        print(f"Video vision error: {ve}")
            if not video_context:
                return jsonify({"reply": "Video me koi audio ya readable frame nahi mila."}), 422
            prompt = f"Video '{safe_name}' content:\n{video_context}\n\nQuestion: {question}\nAnswer in detail accurately:"
            answer = ""
            for token in groq_stream(prompt):
                answer += token
            save_chat(user, session_id, f"🎥 Video: {safe_name} (Q: {question})", answer)
            save_media_history(user, session_id, "video", question, safe_name, answer)
            return jsonify({"reply": answer})

        # 📄 Normal Document
        extracted_text = extract_text_from_file(file_bytes, safe_name)
        if not extracted_text:
            return jsonify({"reply": "No readable text found."}), 422
        prompt = f"File '{safe_name}' content:\n{extracted_text[:15000]}\n\nQuestion: {question}\nAnswer in detail and accurately:"
        answer = ""
        for token in groq_stream(prompt):
            answer += token
        save_chat(user, session_id, f"📄 Uploaded: {safe_name} (Q: {question})", answer)
        save_media_history(user, session_id, ext.replace('.', ''), question, safe_name, answer)
        return jsonify({"reply": answer})
    except Exception as exc:
        return jsonify({"reply": f"Error: {str(exc)[:100]}"}), 500

@app.route("/api/analyze-image", methods=["POST"])
def analyze_image():
    uploaded = request.files.get("file")
    question = (request.form.get("question") or "Describe this image.").strip()
    if not uploaded or not uploaded.filename:
        return jsonify({"reply": "Please select an image."}), 400
    image_bytes = uploaded.read()
    if len(image_bytes) > 500 * 1024:
        return jsonify({"reply": "Image too large. Max 500 KB."}), 413
    encoded_image = base64.b64encode(image_bytes).decode("ascii")

    api_key = os.getenv("GROQ_API_KEY")
    if api_key and is_internet_available():
        url = "https://api.groq.com/openai/v1/chat/completions"
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        payload = {
            "model": VISION_MODEL_NAME,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": f"Analyze this image. Question: {question}"},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{encoded_image}"}}
                ]
            }],
            "max_tokens": 1000
        }
        try:
            response = requests.post(url, headers=headers, json=payload, timeout=(5, 60))
            response.raise_for_status()
            result = response.json()["choices"][0]["message"]["content"].strip()
            return jsonify({"reply": result})
        except Exception as exc:
            print(f"Groq vision failed: {exc}")

    if IS_CLOUD:
        return jsonify({"reply": "⚠️ Cloud vision unavailable. Try again."}), 502

    payload = {"model": "qwen3-vl:4b", "stream": False,
               "messages": [{"role": "user", "content": f"Analyze image. Q: {question}", "images": [encoded_image]}]}
    try:
        response = requests.post("http://127.0.0.1:11434/api/chat", json=payload, timeout=240)
        response.raise_for_status()
        result = response.json().get("message", {}).get("content", "").strip()
        return jsonify({"reply": result})
    except Exception as exc:
        return jsonify({"reply": f"Error: {str(exc)[:100]}"}), 502

@app.route("/api/generate-image", methods=["POST"])
def generate_image():
    data = request.get_json(silent=True) or {}
    prompt = data.get("prompt", "").strip()
    user = data.get("user", "guest")
    session_id = data.get("session", "default")
    count = int(data.get("count", 1))
    count = max(1, min(count, 4))
    if not prompt:
        return jsonify({"reply": "Prompt required."}), 400
    if not is_internet_available():
        return jsonify({"reply": "❌ Internet required for image generation."}), 503
    encoded_prompt = urllib.parse.quote(prompt)
    urls = [
        f"https://image.pollinations.ai/prompt/{encoded_prompt}?width=1024&height=1024&nologo=true&model=flux",
        f"https://image.pollinations.ai/prompt/{encoded_prompt}?width=1024&height=1024",
        f"https://image.pollinations.ai/prompt/{encoded_prompt}"
    ]
    images = []
    for i in range(count):
        seed_url = f"{urls[0]}&seed={random.randint(1, 999999)}"
        got = False
        for image_url in [seed_url] + urls:
            try:
                response = requests.get(image_url, timeout=60)
                if response.status_code == 200:
                    encoded_image = base64.b64encode(response.content).decode("ascii")
                    images.append(encoded_image)
                    got = True
                    break
            except Exception:
                continue
        if not got:
            continue
    if not images:
        return jsonify({"reply": "❌ Image generation failed. Try again later."}), 500
    save_media_history(user, session_id, "image_gen", prompt, None, f"{len(images)} image(s) generated")
    return jsonify({
        "reply": f"✅ {len(images)} image(s) generated for: **{prompt}**",
        "image_base64": images[0],
        "images": images,
        "count": len(images)
    })

@app.route("/api/run-code", methods=["POST"])
def run_code():
    data = request.get_json(silent=True) or {}
    code = data.get("code", "")
    language = data.get("language", "python").lower()
    if not code:
        return jsonify({"error": "No code provided"}), 400
    if language == "html":
        return jsonify({"output": "HTML preview rendered in browser.", "preview": True})
    if language != "python":
        return jsonify({"error": f"Language '{language}' not supported. Use Python or HTML."}), 400
    try:
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False, encoding="utf-8") as f:
            f.write(code)
            temp_path = f.name
        result = subprocess.run(["python", temp_path], capture_output=True, text=True, timeout=10)
        os.unlink(temp_path)
        output = result.stdout or ""
        if result.stderr:
            output += ("\n" if output else "") + "STDERR:\n" + result.stderr
        return jsonify({"output": output.strip() or "(no output)"})
    except subprocess.TimeoutExpired:
        return jsonify({"error": "Code execution timed out (10s limit)"}), 408
    except Exception as e:
        return jsonify({"error": str(e)[:200]}), 500

@app.route("/speak-audio", methods=["POST"])
def speak_audio():
    if not EDGE_TTS_AVAILABLE:
        return jsonify({"reply": "TTS missing. Install edge-tts."}), 503
    data = request.get_json(silent=True) or {}
    text_to_speak = (data.get("text") or "").strip()
    voice_name = (data.get("voice") or "swara").lower()
    if not text_to_speak:
        return jsonify({"reply": "Text required."}), 400
    voice = FEMALE_VOICES.get(voice_name, "hi-IN-SwaraNeural")
    try:
        async def make_audio():
            communicate = edge_tts.Communicate(text_to_speak, voice)
            with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as temp_file:
                temp_path = temp_file.name
            try:
                await communicate.save(temp_path)
                return Path(temp_path).read_bytes()
            finally:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
        loop = asyncio.new_event_loop()
        try:
            audio_bytes = loop.run_until_complete(make_audio())
        finally:
            loop.close()
        return Response(audio_bytes, mimetype="audio/mpeg")
    except Exception as exc:
        print(f"\n❌ TTS ERROR: {str(exc)}")
        return jsonify({"reply": f"Audio error: {str(exc)[:160]}"}), 502

# ================= EMAIL =================
def send_otp_email(recipient, otp):
    import smtplib, ssl
    from email.message import EmailMessage
    smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USER", "")
    smtp_password = os.getenv("SMTP_PASSWORD", "")
    sender = os.getenv("SMTP_FROM", smtp_user)
    if not smtp_user or not smtp_password or not sender:
        raise RuntimeError("Email OTP is not configured.")

    message = EmailMessage()
    message["Subject"] = "Your SAMYRA AI Password Reset Code"
    message["From"] = formataddr(("SAMYRA AI", sender))
    message["To"] = recipient

    html_content = f"""
    <!DOCTYPE html>
    <html><head><meta charset="UTF-8"><style>
    body{{font-family:'Segoe UI',Arial,sans-serif;background:#f4f4f7;margin:0;padding:20px}}
    .container{{max-width:520px;margin:0 auto;background:#fff;border-radius:12px;overflow:hidden;box-shadow:0 4px 20px rgba(0,0,0,.08)}}
    .header{{background:linear-gradient(135deg,#10a37f,#0d8f6f);padding:28px 24px;text-align:center}}
    .header h1{{color:#fff;font-size:22px;margin:0;font-weight:600}}
    .body{{padding:28px;color:#1e293b;line-height:1.7}}
    .body p{{margin:0 0 14px;font-size:14px}}
    .otp-box{{background:#f0fdf4;border:1px dashed #10a37f;border-radius:10px;padding:18px;text-align:center;margin:20px 0}}
    .otp-box .label{{font-size:12px;color:#64748b;text-transform:uppercase;letter-spacing:1px;margin-bottom:6px}}
    .otp-box .code{{font-size:32px;font-weight:700;color:#10a37f;letter-spacing:6px}}
    .note{{background:#fef9c3;border-left:4px solid #eab308;padding:12px 14px;border-radius:6px;font-size:12.5px;color:#854d0e;margin:20px 0}}
    .footer{{padding:18px 28px;background:#f8fafc;border-top:1px solid #e2e8f0;font-size:11px;color:#64748b;line-height:1.6}}
    </style></head><body>
    <div class="container">
      <div class="header"><h1>SAMYRA AI</h1></div>
      <div class="body">
        <p>Hello,</p>
        <p>We received a request to reset the password for your <strong>SAMYRA AI</strong> account. Please use the verification code below:</p>
        <div class="otp-box"><div class="label">Verification Code</div><div class="code">{otp}</div></div>
        <p>This code is valid for <strong>5 minutes</strong> and can only be used once. Do not share it with anyone.</p>
        <div class="note"><strong>Didn't request this?</strong><br>If you did not attempt to reset your password, you can safely ignore this email.</div>
        <p>— The SAMYRA AI Team</p>
      </div>
      <div class="footer">This is an automated security notification from SAMYRA AI.<br>© 2026 SAMYRA AI.</div>
    </div></body></html>"""

    plain = f"Hello,\n\nYour SAMYRA AI password reset OTP is: {otp}\nValid for 5 minutes.\n\n— SAMYRA AI Team"
    message.set_content(plain)
    message.add_alternative(html_content, subtype="html")

    context = ssl.create_default_context()
    with smtplib.SMTP(smtp_host, smtp_port, timeout=20) as server:
        server.starttls(context=context)
        server.login(smtp_user, smtp_password)
        server.send_message(message)


def send_password_reset_confirmation_email(recipient, username):
    import smtplib, ssl
    from email.message import EmailMessage
    smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USER", "")
    smtp_password = os.getenv("SMTP_PASSWORD", "")
    sender = os.getenv("SMTP_FROM", smtp_user)
    if not smtp_user or not smtp_password or not sender:
        raise RuntimeError("Email not configured.")

    message = EmailMessage()
    message["Subject"] = "Your SAMYRA AI Password Was Successfully Changed"
    message["From"] = formataddr(("SAMYRA AI", sender))
    message["To"] = recipient

    html_content = f"""
    <!DOCTYPE html>
    <html><head><meta charset="UTF-8"><style>
    body{{font-family:'Segoe UI',Arial,sans-serif;background:#f4f4f7;margin:0;padding:20px}}
    .container{{max-width:520px;margin:0 auto;background:#fff;border-radius:12px;overflow:hidden;box-shadow:0 4px 20px rgba(0,0,0,.08)}}
    .header{{background:linear-gradient(135deg,#10a37f,#0d8f6f);padding:28px 24px;text-align:center}}
    .header h1{{color:#fff;font-size:22px;margin:0;font-weight:600}}
    .body{{padding:28px;color:#1e293b;line-height:1.7}}
    .success-box{{background:#f0fdf4;border:1px solid #10a37f;border-radius:10px;padding:18px;text-align:center;margin:20px 0}}
    .success-box .title{{font-size:16px;font-weight:700;color:#10a37f}}
    .note{{background:#fee2e2;border-left:4px solid #ef4444;padding:12px 14px;border-radius:6px;font-size:12.5px;color:#991b1b;margin:20px 0}}
    .footer{{padding:18px 28px;background:#f8fafc;border-top:1px solid #e2e8f0;font-size:11px;color:#64748b;line-height:1.6}}
    </style></head><body>
    <div class="container">
      <div class="header"><h1>SAMYRA AI</h1></div>
      <div class="body">
        <p>Hello <strong>{username}</strong>,</p>
        <p>Your <strong>SAMYRA AI</strong> account password has been successfully changed.</p>
        <div class="success-box"><div class="title">Password Changed Successfully</div></div>
        <p>Your new password is now active. You can immediately sign in.</p>
        <div class="note"><strong>Didn't make this change?</strong><br>Contact support immediately or reset your password again.</div>
        <p>— The SAMYRA AI Team</p>
      </div>
      <div class="footer">This is an automated security notification from SAMYRA AI.<br>© 2026 SAMYRA AI.</div>
    </div></body></html>"""

    plain = f"Hello {username},\n\nYour SAMYRA AI password was successfully changed.\n\n— SAMYRA AI Team"
    message.set_content(plain)
    message.add_alternative(html_content, subtype="html")

    context = ssl.create_default_context()
    with smtplib.SMTP(smtp_host, smtp_port, timeout=20) as server:
        server.starttls(context=context)
        server.login(smtp_user, smtp_password)
        server.send_message(message)

# ================= AUTH =================
@app.route("/")
@app.route("/loginpage")
def loginpage():
    return send_from_directory(str(FRONTEND_DIR), "login.html")

@app.route("/chatpage")
def chatpage():
    return send_from_directory(str(FRONTEND_DIR), "chat.html")

@app.route("/registerpage")
def registerpage():
    return send_from_directory(str(FRONTEND_DIR), "register.html")

@app.route("/forgotpassword")
def forgot_password_page():
    return send_from_directory(str(FRONTEND_DIR), "forgot_password.html")

def normalize_mobile(value):
    return "".join(ch for ch in (value or "") if ch.isdigit())

@app.route("/login", methods=["POST"])
def login():
    from werkzeug.security import check_password_hash, generate_password_hash
    data = request.get_json(silent=True) or {}
    identifier = (data.get("username") or "").strip()
    password = data.get("password") or ""
    if not identifier or not password:
        return jsonify({"reply": "Enter username/email/mobile and password"}), 400
    conn = connect()
    user = conn.execute(
        "SELECT * FROM users WHERE lower(username)=lower(?) OR lower(email)=lower(?) OR mobile=? LIMIT 1",
        (identifier, identifier, normalize_mobile(identifier))
    ).fetchone()
    if not user:
        conn.close()
        return jsonify({"reply": "Invalid Login"}), 401
    user = dict(user) if not isinstance(user, dict) else user
    stored_hash = user.get("password_hash")
    raw_pass = user.get("password", "")
    valid = check_password_hash(stored_hash, password) if stored_hash else (raw_pass == password)
    if valid and not stored_hash:
        conn.execute("UPDATE users SET password_hash=?, password='' WHERE id=?",
                     (generate_password_hash(password), user["id"]))
        conn.commit()
    conn.close()
    if valid:
        return jsonify({"reply": "success", "username": user["username"]})
    return jsonify({"reply": "Invalid Login"}), 401

@app.route("/register", methods=["POST"])
def register():
    from werkzeug.security import generate_password_hash
    import re
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    email = (data.get("email") or "").strip().lower()
    mobile = normalize_mobile(data.get("mobile") or "")
    password = data.get("password") or ""
    if not username or not email or not mobile or not password:
        return jsonify({"reply": "All fields are required"}), 400
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        return jsonify({"reply": "Enter a valid email address"}), 400
    if len(mobile) < 10 or len(mobile) > 15:
        return jsonify({"reply": "Enter a valid mobile number"}), 400
    if len(password) < 8:
        return jsonify({"reply": "Password must be at least 8 characters"}), 400
    conn = connect()
    try:
        conn.execute("INSERT INTO users (username, password, email, mobile, password_hash) VALUES (?, '', ?, ?, ?)",
                     (username, email, mobile, generate_password_hash(password)))
        conn.commit()
        return jsonify({"reply": "success"})
    except Exception as e:
        if "UNIQUE" in str(e).upper() or "CONSTRAINT" in str(e).upper():
            return jsonify({"reply": "Username, email or mobile already registered"}), 409
        return jsonify({"reply": f"Error: {str(e)[:100]}"}), 500
    finally:
        conn.close()

@app.route("/forgot-password/send-otp", methods=["POST"])
def forgot_password_send_otp():
    import hashlib, secrets
    data = request.get_json(silent=True) or {}
    identifier = (data.get("identifier") or "").strip()
    if not identifier:
        return jsonify({"reply": "Enter username, email or mobile number"}), 400
    conn = connect()
    user = conn.execute(
        "SELECT * FROM users WHERE lower(username)=lower(?) OR lower(email)=lower(?) OR mobile=? LIMIT 1",
        (identifier, identifier.lower(), normalize_mobile(identifier))
    ).fetchone()
    if not user:
        conn.close()
        return jsonify({"reply": "Account not found."}), 404
    user = dict(user) if not isinstance(user, dict) else user
    email = user.get("email")
    if not email:
        conn.close()
        return jsonify({"reply": "This account has no registered email."}), 400
    now = datetime.datetime.now(datetime.UTC)
    existing = conn.execute("SELECT last_sent_at FROM password_resets WHERE user_id=?", (user["id"],)).fetchone()
    if existing:
        try:
            existing = dict(existing) if not isinstance(existing, dict) else existing
            last_sent = datetime.datetime.fromisoformat(existing["last_sent_at"])
            if last_sent.tzinfo is None:
                last_sent = last_sent.replace(tzinfo=datetime.UTC)
            wait = 60 - int((now - last_sent).total_seconds())
            if wait > 0:
                conn.close()
                return jsonify({"reply": f"Please wait {wait} seconds before requesting another OTP"}), 429
        except Exception:
            pass
    otp = f"{secrets.randbelow(1000000):06d}"
    otp_hash = hashlib.sha256(otp.encode()).hexdigest()
    expires = (now + datetime.timedelta(minutes=5)).isoformat()
    try:
        send_otp_email(email, otp)
    except Exception as exc:
        conn.close()
        app.logger.exception("Could not send password reset email")
        return jsonify({"reply": "Could not send OTP email. Check SMTP settings in backend/.env."}), 500
    conn.execute("""INSERT INTO password_resets (user_id, otp_hash, expires_at, attempts, last_sent_at, verified, reset_token_hash)
        VALUES (?, ?, ?, 0, ?, 0, NULL)
        ON CONFLICT(user_id) DO UPDATE SET otp_hash=excluded.otp_hash, expires_at=excluded.expires_at,
        attempts=0, last_sent_at=excluded.last_sent_at, verified=0, reset_token_hash=NULL""",
        (user["id"], otp_hash, expires, now.isoformat()))
    conn.commit(); conn.close()
    masked = email[:2] + "***" + email[email.find("@"):]
    return jsonify({"reply": f"OTP sent to registered email {masked}", "sent": True})

@app.route("/forgot-password/verify-otp", methods=["POST"])
def forgot_password_verify_otp():
    import hashlib, secrets
    data = request.get_json(silent=True) or {}
    identifier = (data.get("identifier") or "").strip()
    otp = (data.get("otp") or "").strip()
    if not identifier or not otp:
        return jsonify({"reply": "Enter your account details and OTP"}), 400
    conn = connect()
    user = conn.execute(
        "SELECT id FROM users WHERE lower(username)=lower(?) OR lower(email)=lower(?) OR mobile=? LIMIT 1",
        (identifier, identifier.lower(), normalize_mobile(identifier))
    ).fetchone()
    if not user:
        conn.close()
        return jsonify({"reply": "Invalid or expired OTP"}), 400
    user = dict(user) if not isinstance(user, dict) else user
    reset = conn.execute("SELECT * FROM password_resets WHERE user_id=?", (user["id"],)).fetchone()
    now = datetime.datetime.now(datetime.UTC)
    if not reset:
        conn.close()
        return jsonify({"reply": "OTP expired. Request a new OTP."}), 400
    reset = dict(reset) if not isinstance(reset, dict) else reset
    if reset.get("verified") or now > datetime.datetime.fromisoformat(reset["expires_at"]):
        conn.close()
        return jsonify({"reply": "OTP expired. Request a new OTP."}), 400
    if int(reset.get("attempts") or 0) >= 5:
        conn.close()
        return jsonify({"reply": "Too many attempts. Request a new OTP."}), 429
    digest = hashlib.sha256(otp.encode()).hexdigest()
    if not secrets.compare_digest(digest, reset["otp_hash"]):
        conn.execute("UPDATE password_resets SET attempts=attempts+1 WHERE user_id=?", (user["id"],))
        conn.commit(); conn.close()
        return jsonify({"reply": "Incorrect OTP"}), 400
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    conn.execute("UPDATE password_resets SET verified=1, reset_token_hash=? WHERE user_id=?", (token_hash, user["id"]))
    conn.commit(); conn.close()
    return jsonify({"reply": "OTP verified", "reset_token": token})

@app.route("/forgot-password/reset", methods=["POST"])
def forgot_password_reset():
    import hashlib, secrets
    from werkzeug.security import generate_password_hash
    data = request.get_json(silent=True) or {}
    identifier = (data.get("identifier") or "").strip()
    token = data.get("reset_token") or ""
    password = data.get("password") or ""
    if len(password) < 8:
        return jsonify({"reply": "Password must be at least 8 characters"}), 400
    if not token:
        return jsonify({"reply": "Verify OTP first"}), 400
    conn = connect()
    user = conn.execute(
        "SELECT id, email, username FROM users WHERE lower(username)=lower(?) OR lower(email)=lower(?) OR mobile=? LIMIT 1",
        (identifier, identifier.lower(), normalize_mobile(identifier))
    ).fetchone()
    if not user:
        conn.close()
        return jsonify({"reply": "Invalid reset request"}), 400
    user = dict(user) if not isinstance(user, dict) else user
    reset = conn.execute("SELECT * FROM password_resets WHERE user_id=?", (user["id"],)).fetchone()
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    if not reset:
        conn.close()
        return jsonify({"reply": "Reset session invalid. Verify OTP again."}), 400
    reset = dict(reset) if not isinstance(reset, dict) else reset
    if not reset.get("verified") or not reset.get("reset_token_hash") or not secrets.compare_digest(token_hash, reset["reset_token_hash"]):
        conn.close()
        return jsonify({"reply": "Reset session invalid. Verify OTP again."}), 400
    if datetime.datetime.now(datetime.UTC) > datetime.datetime.fromisoformat(reset["expires_at"]):
        conn.close()
        return jsonify({"reply": "Reset session expired. Request a new OTP."}), 400
    conn.execute("UPDATE users SET password_hash=?, password='' WHERE id=?", (generate_password_hash(password), user["id"]))
    conn.execute("DELETE FROM password_resets WHERE user_id=?", (user["id"],))
    conn.commit()
    if user.get("email"):
        try:
            send_password_reset_confirmation_email(user["email"], user["username"])
        except Exception as exc:
            print(f"⚠️ Confirmation email failed: {exc}")
    conn.close()
    return jsonify({"reply": "Password reset successful"})

@app.route("/history")
def history():
    user = request.args.get("user", "guest")
    conn = connect()
    rows = conn.execute("SELECT id, session_id, message, response, timestamp FROM chat WHERE user=? ORDER BY id DESC LIMIT 50", (user,)).fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r) if not isinstance(r, dict) else r
        out.append({"id": d.get("id"), "session_id": d.get("session_id"), "message": d.get("message"), "response": d.get("response")})
    return jsonify({"data": out})

@app.route("/media-history")
def media_history():
    user = request.args.get("user", "guest")
    conn = connect()
    rows = conn.execute("SELECT id, type, prompt, file_name, response, timestamp FROM media_history WHERE user=? ORDER BY id DESC LIMIT 50", (user,)).fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r) if not isinstance(r, dict) else r
        out.append({"id": d.get("id"), "type": d.get("type"), "prompt": d.get("prompt"), "file_name": d.get("file_name"), "response": d.get("response")})
    return jsonify({"data": out})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
