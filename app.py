import os
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Query
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from planner import generate_action_plan, schedule_tasks_on_calendar, hhmm_to_min
from transcriber import transcribe_audio

app = FastAPI(title="Voice2Work Backend")

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "recordings"
OUTPUT_DIR.mkdir(exist_ok=True)


def _load_dotenv_key(key_name: str = "GEMINI_API_KEY") -> str | None:
    """Read an env var from OS environment or local .env file without extra deps."""
    val = os.environ.get(key_name)
    if val and val.strip():
        return val.strip()
    env_path = BASE_DIR / ".env"
    if env_path.exists():
        for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == key_name:
                cleaned = v.strip().strip('"').strip("'")
                if cleaned:
                    return cleaned
    return None


def _resolve_gemini_key(user_key: str | None) -> str | None:
    if user_key and user_key.strip():
        return user_key.strip()
    return _load_dotenv_key("GEMINI_API_KEY")


# ---------------------------------------------------------------------------
# Editable Multi-Day Calendar (Today & Tomorrow, in-memory for fast hackathon demos)
# ---------------------------------------------------------------------------
DEFAULT_CALENDARS: dict[str, list[dict]] = {
    "today": [
        {"id": "ev_1", "title": "Morning Lecture — Calculus", "start": "09:00", "end": "10:30", "source": "manual"},
        {"id": "ev_2", "title": "Lunch Break", "start": "12:30", "end": "13:30", "source": "manual"},
        {"id": "ev_3", "title": "Physics Lab Session", "start": "14:00", "end": "16:00", "source": "manual"},
        {"id": "ev_4", "title": "Team Project Sync", "start": "17:30", "end": "18:30", "source": "manual"},
    ],
    "tomorrow": [
        {"id": "ev_t1", "title": "Standup / Morning Sync", "start": "09:30", "end": "10:00", "source": "manual"},
        {"id": "ev_t2", "title": "Lunch", "start": "12:30", "end": "13:30", "source": "manual"},
        {"id": "ev_t3", "title": "CS Tutorial", "start": "15:00", "end": "16:30", "source": "manual"},
    ],
}

calendars: dict[str, list[dict]] = {
    day: [dict(ev) for ev in events] for day, events in DEFAULT_CALENDARS.items()
}


def _normalize_day(day: str | None) -> str:
    d = (day or "today").strip().lower()
    if d not in ("today", "tomorrow"):
        raise HTTPException(status_code=400, detail="day must be 'today' or 'tomorrow'.")
    return d


def _sorted_day_events(day: str) -> list[dict]:
    return sorted(calendars[day], key=lambda e: hhmm_to_min(e["start"]))


class TranscriptPayload(BaseModel):
    text: str
    filename: str | None = None


class CalendarEventCreate(BaseModel):
    title: str
    start: str  # "HH:MM"
    end: str    # "HH:MM"
    day: str = "today"
    source: str = "manual"


class CalendarEventUpdate(BaseModel):
    title: str | None = None
    start: str | None = None
    end: str | None = None
    day: str = "today"
    target_day: str | None = None


class PlanRequest(BaseModel):
    transcript: str
    day: str = "today"
    current_time: str = "09:00"
    gemini_api_key: str | None = None
    vocal_tone: dict | None = None


class RecheckPlanRequest(BaseModel):
    tasks: list[dict]
    mood_analysis: dict
    day: str = "today"
    current_time: str = "09:00"


class CommitPlanRequest(BaseModel):
    day: str = "today"
    tasks: list[dict]  # scheduled items with title, start, end


@app.get("/", response_class=HTMLResponse)
async def index():
    return FileResponse(BASE_DIR / "static" / "index.html")


@app.get("/api/config")
async def get_config():
    """Let the frontend know if a server-side .env GEMINI_API_KEY is configured."""
    return {"has_env_gemini_key": bool(_load_dotenv_key("GEMINI_API_KEY"))}


# ---------------------------------------------------------------------------
# Multi-Day Calendar Endpoints (Today & Tomorrow)
# ---------------------------------------------------------------------------
@app.get("/api/calendar")
async def get_calendar(day: str = Query(default="today")):
    d = _normalize_day(day)
    return {
        "day": d,
        "events": _sorted_day_events(d),
        "counts": {k: len(v) for k, v in calendars.items()},
    }


@app.post("/api/calendar")
async def add_calendar_event(event: CalendarEventCreate):
    d = _normalize_day(event.day)
    try:
        s = hhmm_to_min(event.start)
        e = hhmm_to_min(event.end)
    except Exception:
        raise HTTPException(status_code=400, detail="Start and end must be in HH:MM format.")
    if e <= s:
        raise HTTPException(status_code=400, detail="End time must be after start time.")

    new_event = {
        "id": f"ev_{uuid4().hex[:6]}",
        "title": event.title.strip() or "Busy Block",
        "start": event.start.strip(),
        "end": event.end.strip(),
        "source": event.source if event.source in ("manual", "ai_plan") else "manual",
    }
    calendars[d].append(new_event)
    return {
        "status": "added",
        "day": d,
        "event": new_event,
        "events": _sorted_day_events(d),
        "counts": {k: len(v) for k, v in calendars.items()},
    }


@app.put("/api/calendar/{event_id}")
async def update_calendar_event(event_id: str, update: CalendarEventUpdate):
    d = _normalize_day(update.day)
    target_d = _normalize_day(update.target_day) if update.target_day else d

    found = None
    for ev in calendars[d]:
        if ev["id"] == event_id:
            found = ev
            break
    if not found:
        raise HTTPException(status_code=404, detail="Event not found.")

    new_start = (update.start or found["start"]).strip()
    new_end = (update.end or found["end"]).strip()
    try:
        s = hhmm_to_min(new_start)
        e = hhmm_to_min(new_end)
    except Exception:
        raise HTTPException(status_code=400, detail="Start and end must be in HH:MM format.")
    if e <= s:
        raise HTTPException(status_code=400, detail="End time must be after start time.")

    found["title"] = (update.title if update.title is not None else found["title"]).strip() or found["title"]
    found["start"] = new_start
    found["end"] = new_end

    if target_d != d:
        calendars[d] = [ev for ev in calendars[d] if ev["id"] != event_id]
        calendars[target_d].append(found)

    return {
        "status": "updated",
        "day": d,
        "event": found,
        "events": _sorted_day_events(d),
        "counts": {k: len(v) for k, v in calendars.items()},
    }


@app.delete("/api/calendar/{event_id}")
async def delete_calendar_event(event_id: str, day: str = Query(default="today")):
    d = _normalize_day(day)
    before = len(calendars[d])
    calendars[d] = [ev for ev in calendars[d] if ev["id"] != event_id]
    if len(calendars[d]) == before:
        raise HTTPException(status_code=404, detail="Event not found.")
    return {
        "status": "deleted",
        "day": d,
        "events": _sorted_day_events(d),
        "counts": {k: len(v) for k, v in calendars.items()},
    }


@app.post("/api/calendar/reset")
async def reset_calendar(day: str = Query(default="today")):
    d = _normalize_day(day)
    calendars[d] = [dict(ev) for ev in DEFAULT_CALENDARS[d]]
    return {
        "status": "reset",
        "day": d,
        "events": _sorted_day_events(d),
        "counts": {k: len(v) for k, v in calendars.items()},
    }


# ---------------------------------------------------------------------------
# Voice Transcript -> Calendar-Aware Action Plan + Realism Check Endpoints
# ---------------------------------------------------------------------------
@app.post("/api/plan")
async def create_plan(req: PlanRequest):
    if not req.transcript.strip():
        raise HTTPException(status_code=400, detail="Transcript cannot be empty.")

    d = _normalize_day(req.day)
    effective_start = "08:00" if d == "tomorrow" and req.current_time == "auto" else req.current_time
    if effective_start == "auto":
        effective_start = "09:00"

    try:
        hhmm_to_min(effective_start)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    result = generate_action_plan(
        transcript=req.transcript,
        calendar_events=calendars[d],
        current_time_hhmm=effective_start,
        gemini_api_key=_resolve_gemini_key(req.gemini_api_key),
        vocal_tone_override=req.vocal_tone,
    )
    result["day"] = d
    return result


@app.post("/api/plan/recheck")
async def recheck_plan(req: RecheckPlanRequest):
    """Re-evaluate realism after the user rearranges, shortens, or drops tasks."""
    d = _normalize_day(req.day)
    schedule_result = schedule_tasks_on_calendar(
        tasks=req.tasks,
        mood_analysis=req.mood_analysis,
        calendar_events=calendars[d],
        current_time_hhmm=req.current_time,
    )
    return {
        "day": d,
        "mood_analysis": req.mood_analysis,
        "extracted_tasks": req.tasks,
        **schedule_result,
    }


@app.post("/api/plan/commit")
async def commit_plan(req: CommitPlanRequest):
    """Commit the approved AI-planned tasks onto the user's calendar."""
    d = _normalize_day(req.day)
    added = []
    for item in req.tasks:
        start = str(item.get("start", "")).strip()
        end = str(item.get("end", "")).strip()
        title = str(item.get("title", "Planned Task")).strip()
        if not start or not end:
            continue
        if hhmm_to_min(end) <= hhmm_to_min(start):
            continue
        ev = {
            "id": f"ai_{uuid4().hex[:6]}",
            "title": title,
            "start": start,
            "end": end,
            "source": "ai_plan",
        }
        calendars[d].append(ev)
        added.append(ev)

    return {
        "status": "committed",
        "day": d,
        "added_count": len(added),
        "added": added,
        "events": _sorted_day_events(d),
        "counts": {k: len(v) for k, v in calendars.items()},
    }


# ---------------------------------------------------------------------------
# High-Accuracy Audio Transcription Endpoint (Live Mic or Pre-recorded File)
# ---------------------------------------------------------------------------
@app.post("/api/transcribe")
async def transcribe_endpoint(
    audio: UploadFile = File(...),
    gemini_api_key: str | None = Form(default=None),
    model_size: str = Form(default="base"),
    auto_plan: bool = Form(default=False),
    day: str = Form(default="today"),
    current_time: str = Form(default="09:00"),
):
    """
    Transcribes recorded or uploaded audio using BYOK Gemini Audio (if key given or in .env)
    or local faster-whisper. Optionally generates the calendar plan in one call.
    """
    d = _normalize_day(day)
    resolved_key = _resolve_gemini_key(gemini_api_key)
    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Audio file is empty.")

    try:
        result = transcribe_audio(
            audio_bytes=audio_bytes,
            filename=audio.filename or "recording.webm",
            content_type=audio.content_type,
            gemini_api_key=resolved_key,
            model_size=model_size,
        )
    except ImportError:
        raise HTTPException(
            status_code=500,
            detail="faster-whisper is not installed yet. Run: python -m pip install -r requirements.txt",
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Transcription failed: {exc}")

    if auto_plan and result.get("transcript"):
        plan = generate_action_plan(
            transcript=result["transcript"],
            calendar_events=calendars[d],
            current_time_hhmm=current_time,
            gemini_api_key=resolved_key,
            vocal_tone_override=result.get("vocal_tone"),
        )
        plan["day"] = d
        result["plan"] = plan

    return result


# ---------------------------------------------------------------------------
# Save Transcript & Upload Audio Endpoints
# ---------------------------------------------------------------------------
@app.post("/api/save-transcript")
async def save_transcript(payload: TranscriptPayload):
    """Save transcribed text directly to a .txt file."""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_name = payload.filename or f"transcript_{timestamp}.txt"
    if not safe_name.endswith(".txt"):
        safe_name += ".txt"

    file_path = OUTPUT_DIR / safe_name
    file_path.write_text(payload.text.strip(), encoding="utf-8")

    return {
        "status": "success",
        "filename": safe_name,
        "path": str(file_path),
        "text": payload.text.strip(),
    }


@app.post("/api/upload-audio")
async def upload_audio(
    audio: UploadFile = File(...),
    transcript: str = Form(default=""),
):
    """Receive a pre-recorded or recorded audio file and optional transcript text."""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    ext = Path(audio.filename or "audio.webm").suffix or ".webm"
    audio_filename = f"voice_{timestamp}{ext}"
    audio_path = OUTPUT_DIR / audio_filename

    content = await audio.read()
    audio_path.write_bytes(content)

    txt_filename = None
    if transcript.strip():
        txt_filename = f"voice_{timestamp}.txt"
        txt_path = OUTPUT_DIR / txt_filename
        txt_path.write_text(transcript.strip(), encoding="utf-8")

    return {
        "status": "success",
        "audio_file": audio_filename,
        "transcript_file": txt_filename,
        "transcript": transcript.strip(),
    }


app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=True)
