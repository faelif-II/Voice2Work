<div align="center">

# ⚡ Voice2Work AI

### **Speak your day. Check realism. Own your schedule.**

*An AI-powered voice-to-calendar day planner built for **Google's Just Build Lah** Hackathon.*

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.110%2B-009688?style=for-the-badge&logo=fastapi&logoColor=white)
![Google Gemini](https://img.shields.io/badge/Google_Gemini-3.5_Flash-4285F4?style=for-the-badge&logo=google&logoColor=white)
![UI](https://img.shields.io/badge/UI-Bento_Light_%26_Dark-F4C430?style=for-the-badge)

</div>

---

## ✨ What is Voice2Work?

Planning your day shouldn't feel like filling out a spreadsheet—and AI planners shouldn't blindly cram 14 hours of work into 4 hours of free time.

**Voice2Work** lets you speak naturally about what you want to do **Today** or **Tomorrow** (or manage events manually). Powered by **Google Gemini (`gemini-3.5-flash`)** and a **deterministic realism validator**, it:
1. **Transcribes your voice** and detects your **vocal tone & energy level**.
2. **Filters out ramble, venting, and filler** to extract only genuine, calendar-ready tasks (and even notices if you want a lighter day!).
3. **Checks if your plan is realistic** against your existing schedule, current clock time, and custom **Wake-Up & Sleep hours**.
   - **✅ Realistic?** Prompts you to confirm and adds everything to your calendar in one click.
   - **⚠️ Overbooked or Conflicting?** Highlights exact overlaps/shortages and lets you shorten blocks, edit times, **Auto-Fit Into Free Slots**, or push overflow tasks to **Tomorrow**.

---

## 🚀 Key Features

| Feature | Description |
| :--- | :--- |
| **🎙️ 3D AI Voice Orb & Audio STT** | Tap the glowing orb to speak (or upload pre-recorded audio). Uses **Gemini Audio** for context-aware transcription + vocal tone/energy analysis, with local `faster-whisper` offline fallback. |
| **🧠 3-Stage AI Reasoning Pipeline** | **Stage 1:** Audio STT + Tone → **Stage 2A:** Intent Cleanup & Task Identification → **Stage 2B + 3:** Energy-Aware Scheduling & Deterministic Conflict Math. |
| **⚖️ Realism Check & Interactive Rearrange** | Guarantees zero overlaps and zero scheduling past bedtime. Shorten (`−15m` / `+15m`), edit times inline, click **✨ Auto-Fit**, or defer overflow to **Tomorrow**. |
| **🌅 Custom Wake-Up & Sleep Hours** | Set your personal awake window and break buffers right from the dashboard—the timeline shades rest hours and the AI never schedules outside them. |
| **🌗 Modern Bento UI (Light & Dark Mode)** | Inspired by modern bento dashboards with a radial day-capacity gauge, segmented allocation bar, hourly visual timeline, obsidian checklist card, and instant **Light / Dark mode** toggle. |
| **💾 Persistent Multi-Day Calendar** | Plan Today, Tomorrow, or any date with local JSON persistence (`data/calendar.json`), manual event CRUD, task completion checkboxes, and 1-click Demo Reset / Clear. |
| **🧪 Resilient Offline Smart Mode** | Works even if hackathon Wi-Fi drops—falls back seamlessly to an upgraded local NLP filter & scheduler. |

---

## 🏗️ How It Works

```mermaid
flowchart LR
    A["🎙️ Voice / Text Input"] --> B["Stage 1: Gemini Audio STT + Vocal Tone"]
    B --> C["Stage 2A: Intent Cleanup & Task ID"]
    C --> D["Stage 2B: Energy-Aware AI Scheduler"]
    D --> E["Stage 3: Deterministic Realism Validator"]
    E -->|"✅ Realistic"| F["Prompt User & Commit to Calendar"]
    E -->|"⚠️ Overbooked / Conflict"| G["Rearrange / Auto-Fit / Defer to Tomorrow"]
    G --> E
```

---

## ⚡ Quick Start (Localhost)

### 1. Clone the repository
```bash
git clone https://github.com/faelif-II/Voice2Work.git
cd Voice2Work
```

### 2. Configure your Gemini API key
Copy `.env.example` to `.env` and add your API key from [Google AI Studio](https://aistudio.google.com/apikey):

```powershell
Copy-Item .env.example .env
```

```env
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-3.5-flash
```

> **Tip:** You can also paste an API key anytime inside the in-app **⚙️ Settings** modal—or leave it blank to test **Offline Smart Mode**.

### 3. Install dependencies
```bash
pip install -r requirements.txt
```

### 4. Run the web app
```bash
uvicorn app:app --host 127.0.0.1 --port 8000 --reload
```

Open **http://localhost:8000** in Chrome or Edge!

---

## 🎯 Hackathon Demo Scenarios

Built right into the AI Voice Orb card for effortless live pitching:

- **😴 Tired Student:** *"Ugh yesterday was really exhausting, today I still need to do my homework for math and physics and email Prof Tan before 5pm."* → Detects low energy, splits compound homework, adds 15-min recovery buffers, and respects the 5pm deadline.
- **✅ Realistic Plan:** *"I need to finish the hackathon pitch slides for 1.5 hours, hit the gym for 1 hour, and grab groceries for 30 minutes."* → Slots cleanly into open gaps and prompts for one-click confirmation.
- **🔥 Overbooked Test:** *"Build backend for 4 hours, design UI for 3 hours, study calculus for 3 hours, shoot demo video for 2 hours…"* → Flags exact capacity overflow and showcases live rearrangement, **→ Tomorrow** deferring, and **✨ Auto-Fit**.

---

## 📁 Project Structure

```text
Voice2Work/
├── app.py                   # FastAPI server & REST API endpoints
├── planner.py               # 3-stage Gemini AI planner, deterministic validator & offline NLP
├── transcriber.py           # Gemini Audio STT + vocal tone & faster-whisper fallback
├── storage.py               # Atomic JSON EventStore for multi-date events & wake/sleep settings
├── requirements.txt         # Python dependencies
├── .env.example             # Environment variable template (safe for Git)
├── static/
│   ├── index.html           # Bento dashboard layout & modals
│   ├── styles.css           # Warm Cream Light / Obsidian Dark theme & 3D AI Orb styling
│   ├── app.js               # Interactive timeline, realism review modal & theme controller
│   └── recorder.js          # MediaRecorder + Web Speech live preview module
└── tests/
    └── test_voice2work.py   # Pytest suite for persistence, realism math & NLP edge cases
```

---

## 🔌 API Overview

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/health` | Check Gemini readiness, active model, and Today/Tomorrow counts |
| `GET` / `PUT` | `/api/settings` | Read or update `wake_time`, `sleep_time`, and `buffer_minutes` |
| `GET` / `POST` | `/api/events` | List events + free slots for any date, or add a manual event |
| `PUT` / `DELETE` | `/api/events/{id}` | Edit, toggle completion, move across dates, or delete an event |
| `POST` | `/api/transcribe` | Transcribe voice audio via Gemini Audio (or Whisper) & auto-plan |
| `POST` | `/api/plan/generate` | Run full AI intent extraction, scheduling & realism check |
| `POST` | `/api/plan/validate` | Re-validate realism live after user edits/rearrangements |
| `POST` | `/api/plan/autofit` | Auto-pack remaining tasks cleanly into open free slots |
| `POST` | `/api/plan/commit` | Commit approved tasks to the calendar (and deferred items to Tomorrow) |

---

## 🧪 Running Tests

```bash
pytest -v tests/test_voice2work.py
```

---

<div align="center">
  <sub>Built with ☕ & ⚡ for Google's Just Build Lah Hackathon</sub>
</div>
