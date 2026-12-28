<div align="center">

# 🤖 SAMYRA AI — Personal Assistant

**Live Web App:** [https://samyraai.onrender.com](https://samyraai.onrender.com)

[![Live Status](https://img.shields.io/badge/Status-Live-success?style=for-the-badge)](https://samyraai.onrender.com)
[![Python](https://img.shields.io/badge/Python-3.12+-blue?style=for-the-badge&logo=python)](https://www.python.org/)
[![Flask](https://img.shields.io/badge/Flask-3.1+-black?style=for-the-badge&logo=flask)](https://flask.palletsprojects.com/)
[![Groq](https://img.shields.io/badge/AI-Groq%20Cloud-orange?style=for-the-badge)](https://groq.com/)
[![Ollama](https://img.shields.io/badge/Local%20AI-Ollama-green?style=for-the-badge)](https://ollama.com/)
[![Turso](https://img.shields.io/badge/Database-Turso%20Cloud-blue?style=for-the-badge)](https://turso.tech/)
[![License](https://img.shields.io/badge/License-MIT-yellow?style=for-the-badge)](LICENSE)

</div>

---

## 🌐 Live Demo

👉 **Try SAMYRA AI Online:** [https://samyraai.onrender.com](https://samyraai.onrender.com)

> **Note:** Hosted on Render Free Tier. After 15 minutes of inactivity, the instance spins down and the first request may take ~30–50 seconds to wake up.

---

## 📖 About SAMYRA AI

**SAMYRA AI** is a full-stack, Hinglish-first personal AI assistant built with **Flask**, **Groq Cloud**, and **Ollama**. It is designed to be a daily-driver AI companion that works both **online** (fast cloud responses) and **offline** (local LLM fallback), with persistent user accounts and chat history backed by **Turso Cloud Database**.

---

## ✨ Key Features

- ⚡ **Dual AI Engine:** Groq (`openai/gpt-oss-20b`) for fast cloud responses + Ollama (`qwen3:4b`) for offline/local fallback.
- 🧠 **7-Day Context Memory:** Remembers conversation context per session (up to 200 messages / 20 context window).
- 🎤 **Voice Assistant:** Speech-to-text input (Web Speech API) & natural Hinglish/Hindi/English voice replies.
- 🖼️ **Vision AI:** Analyze uploaded images via Groq Vision (`qwen/qwen3.8-27b`) with Ollama Vision (`qwen3-vl:4b`) fallback.
- 📄 **Document Reader:** Upload PDF, DOCX, XLSX, CSV, TXT, PY, JS, HTML, CSS, JSON, and ZIP files (up to 50 MB) and ask questions.
- 🎨 **Image Studio:** Generate HD images using Pollinations AI (Flux model) with live progress bar, download & copy options.
- 💻 **Code Runner & Live Preview:** Run Python code and preview HTML/CSS/JS inside the chat with highlighted code blocks.
- 📊 **Smart Tables:** Auto-formats markdown tables with one-click Copy and Download CSV.
- 🧩 **Smart System Commands:** Open installed Windows apps, websites, search, play media, lock/shutdown PC (on local Windows PC).
- 💬 **Chat Management:** Continuous chat sessions, 50-message session quota with auto-new-chat, recent history, and image history preview.
- 🎭 **9 Built-in Themes:** Dark, Light, Monokai, VS Code, Dracula, Nord, One Dark, Solarized, GitHub.
- 🔐 **Authentication:** Secure Login/Register + Email OTP Password Reset with professional HTML emails.
- ☁️ **Persistent Cloud Database:** Turso HTTP API integration so data survives Render restarts/sleeps.
- 📱 **Mobile Responsive:** Clean sidebar and settings panel that auto-close on tap for mobile-friendly UX.

---

## 🛠️ Tech Stack

| Layer | Technology |
|---|---|
| **Frontend** | HTML5, CSS3, Vanilla JS, Marked.js, Highlight.js, html2pdf.js |
| **Backend** | Python, Flask, Flask-CORS, Gunicorn |
| **Cloud AI** | Groq API (`openai/gpt-oss-20b`, `qwen/qwen3.8-27b`) |
| **Local AI** | Ollama (`qwen3:4b`, `qwen3-vl:4b`) |
| **Image Generation** | Pollinations.ai |
| **Database** | Turso (Cloud SQLite via HTTP API) + local SQLite fallback |
| **TTS / STT** | Edge-TTS + Web Speech API |
| **Hosting** | Render |

---

## 📁 Project Structure

```text
Jarvis-Ai/
├── backend/
│   ├── app.py               # Main Flask backend + Turso HTTP connector + AI routes
│   ├── db.py                # Database helper
│   ├── requirements.txt     # Python dependencies
│   ├── Procfile             # Render start command
│   ├── .env.example         # Environment variable template
│   └── .python-version      # Python version pin (3.12.8)
└── frontend/
    ├── chat.html            # Main chat UI (9 themes, voice, image studio, code runner)
    ├── login.html           # Login page
    ├── register.html        # Signup page
    ├── forgot_password.html # Forgot password / OTP flow
    ├── logo.svg             # SAMYRA AI logo
    └── assets/              # Backgrounds, images
