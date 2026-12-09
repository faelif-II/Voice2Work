<div align="center">

## Protect your calendar

For personal use bind to 127.0.0.1 and open http://localhost:8000.
Keep your local .env private. For remote hosting, including behind a reverse
proxy, set VOICE2WORK_PASSWORD to a long random password in your deployment
secrets and use HTTPS. The username is owner. Everyone with that password
shares calendar access and can use the server's Gemini quota.
Deployment environment variables take precedence over .env. Restart or redeploy
after changing credentials. Use a separate password from your Gemini key.
Keep credentials out of demo recordings and build uploads.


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

## 🧭 How to Use the App

1. **Pick Your Day & Theme:**
   - Switch between **Today**, **Tomorrow**, or any date using the top pill navigation bar.
   - Toggle between **Warm Cream Light Mode** and **Obsidian Dark Mode** anytime using the **🌙 / ☀️** switch at the top right.
2. **Set Your Wake-Up & Sleep Hours:**
   - Adjust **🌅 Wake Up**, **🌙 Sleep Time**, and **☕ Break Buffer** right on the dashboard.
   - The visual timeline automatically shades your rest hours, and the AI will **never** schedule tasks outside your awake window (or in the past when planning Today).
3. **Plan by Voice, Text, or Manually:**
   - **🎙️ Voice (Recommended):** Tap the glowing **3D AI Voice Orb** (or **🎤 Record**), speak naturally about your day, and tap again to stop. You can also upload a pre-recorded voice memo via **📁 Audio** or click one of the built-in **Demo Chips**.
   - **⌨️ Type:** Edit or type your plan directly in the prompt box and click **✨ Plan & Check Realism**.
   - **➕ Manual:** Click **+ Add Manual Event** (or **+ New Block**) to add events yourself, or click any block on the timeline to edit, reschedule, move across dates, or delete it.
4. **Review the AI Realism Check:**
   - **✅ If Realistic:** The modal shows what the AI understood (`🧠 Understood`), your detected mood/energy, and remaining breathing room, then asks if you're okay with adding it—click **✅ Yes, Add Plan to Calendar**.
   - **⚠️ If Overbooked or Conflicting:** Exact overlaps and time shortages are highlighted alongside AI tips. Adjust start/end times inline, tap **`−15m` / `+15m`**, click **→ Tomorrow** to defer overflow tasks, or hit **✨ Auto-Fit Into Free Slots** until it turns green.
5. **Track & Export Your Day:**
   - Tick off completed events on the **Day Checklist** card or timeline, and export your schedule to **`.ics` / Google Calendar** whenever you're ready.

---

## 🔑 How to Add Your Own Gemini API Key

Voice2Work uses a **single `GEMINI_API_KEY`** for voice recognition (Gemini Audio STT + vocal tone), intent understanding, and logical realism checking. Get a free key from **[Google AI Studio](https://aistudio.google.com/apikey)**, then choose either method:

### Option A — `.env` File (Recommended for Local Development)
1. Copy the template file:
   ```powershell
   Copy-Item .env.example .env
   ```
   *(On macOS/Linux: `cp .env.example .env`)*
2. Open `.env` and paste your key:
   ```env
   GEMINI_API_KEY=your_real_gemini_api_key_here
   GEMINI_MODEL=gemini-3.5-flash
   ```
3. Restart/refresh the app—the top-right status pill will turn green (**`Gemini AI Ready`**).
   > **Privacy note:** `.gitignore` excludes `.env` from normal staging. Keep the file local and restart the app after changing the key.

### Option B — In-App ⚙️ Settings (Great for Shared Demo Laptops)
1. Click the **⚙️** icon in the top-right corner of the app.
2. Paste your key into **🔑 Gemini API Key (optional browser override)** and click **Save Settings**.
3. Your key is stored only in browser **`sessionStorage`**, so it automatically clears as soon as you close the tab.

> **No API Key?** Leave it blank—Voice2Work automatically runs in **Offline Smart Mode** using local `faster-whisper` (audio) and our upgraded offline NLP planner.

Audio uploads support files up to 25 MiB. Offline transcription supports recordings up to 10 minutes.

---

## ⚡ Quick Start (Localhost)

### 1. Clone the repository
```bash
git clone https://github.com/faelif-II/Voice2Work.git
cd Voice2Work
```

### 2. Install dependencies
```bash
pip install -r requirements.txt
```

### 3. Configure your API key (optional)
Follow [How to Add Your Own Gemini API Key](#-how-to-add-your-own-gemini-api-key) above.

### 4. Run the web app
```bash
uvicorn app:app --host 127.0.0.1 --port 8000 --reload
```

Open **http://localhost:8000** in Chrome or Edge!

---

## 🛠️ Challenges We Faced & How Gemini 4.0 Helped Us Solve Them

Building a reliable voice-to-calendar app under hackathon time pressure surfaced several real engineering hurdles—here is how **Gemini 4.0** helped us diagnose and fix them:

| Challenge We Faced | How Gemini 4.0 Helped Solve It |
| :--- | :--- |
| **1. Unifying Two Separate Prototypes** | We started with two separate prototypes (`Voice2Work` for FastAPI voice transcription and `DayFlow AI` for Flask calendar realism). Gemini 4.0 compared both codebases side-by-side and merged the best of both into one cohesive FastAPI app with persistent JSON storage, wake/sleep settings, and a modern bento UI. |
| **2. Silent `404 ClientError` Breaking Gemini Calls** | Even with a valid API key in `.env`, the app kept falling back to offline mode because `gemini-2.5-flash` was retired (`404 NOT_FOUND`). Gemini 4.0 diagnosed the exact API error, verified live audio + structured JSON support on `gemini-3.5-flash` / `gemini-3.5-flash-lite`, and added automatic model fallback. |
| **3. Casual Speech & Venting Turned Into Fake Tasks** | Conversational rambles like *"Like yesterday was such a horrible day, I'm feeling tired so I wanna maybe skip some activities and focus on full-on gymming"* were being split into nonsense tasks. Gemini 4.0 redesigned both the AI prompt (filtering venting, detecting "lighter day" intents, and producing clean calendar titles) and the offline NLP fallback, verified by automated regression tests. |
| **4. Slow Multi-Call Latency & Echoed Existing Events** | Sequential LLM calls took ~10s and occasionally echoed existing events back as new tasks (triggering false overlap warnings). Gemini 4.0 caught the bug through live API testing, added a defensive duplicate-event guard, consolidated reasoning into a faster single structured call, and hardened the app with thread-safe `RLock` storage, upload/path guards, and side-by-side overlap columns. |
| **5. GitHub Push Protection Blocking `.env` Secret** | After `.env` was accidentally staged in an unpushed commit, GitHub rejected `git push`. Gemini 4.0 safely removed `.env` from Git tracking (`git rm --cached .env`) without deleting our local key, amended the commit cleanly, and added `.env.example`. |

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
├── LICENSE                  # MIT License
├── static/
│   ├── index.html           # Bento dashboard layout & modals
│   ├── styles.css           # Warm Cream Light / Obsidian Dark theme & 3D AI Orb styling
│   ├── app.js               # Interactive timeline, realism review modal & theme controller
│   └── recorder.js          # MediaRecorder + Web Speech live preview module
└── tests/                   # Pytest suite for persistence, realism math & offline NLP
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
pytest -v
```

---

<div align="center">
  <sub>Built with ☕ & ⚡ for Google's Just Build Lah Hackathon</sub>
</div>
