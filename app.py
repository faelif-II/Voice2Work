from datetime import datetime
from pathlib import Path
from uuid import uuid4
from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from planner import generate_action_plan, hhmm_to_min
from transcriber import transcribe_audio

app = FastAPI(title="Voice2Work Backend")

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "recordings"
OUTPUT_DIR.mkdir(exist_ok=True)


# ---------------------------------------------------------------------------
# Editable Mock Calendar (in-memory for fast prototyping & demos)
# ---------------------------------------------------------------------------
DEFAULT_MOCK_CALENDAR = [
    {"id": "ev_1", "title": "Morning Lecture — Calculus", "start": "09:00", "end": "10:30"},
    {"id": "ev_2", "title": "Lunch Break", "start": "12:30", "end": "13:30"},
    {"id": "ev_3", "title": "Physics Lab Session", "start": "14:00", "end": "16:00"},
    {"id": "ev_4", "title": "Team Project Sync", "start": "17:30", "end": "18:30"},
]

mock_calendar: list[dict] = [dict(ev) for ev in DEFAULT_MOCK_CALENDAR]


class TranscriptPayload(BaseModel):
    text: str
    filename: str | None = None


class CalendarEventCreate(BaseModel):
    title: str
    start: str  # "HH:MM"
    end: str    # "HH:MM"


class PlanRequest(BaseModel):
    transcript: str
    current_time: str = "09:00"
    gemini_api_key: str | None = None
    vocal_tone: dict | None = None


@app.get("/", response_class=HTMLResponse)
async def index():
    return FileResponse(BASE_DIR / "static" / "index.html")


# ---------------------------------------------------------------------------
# Mock Calendar Endpoints (for teammate UI + test page)
# ---------------------------------------------------------------------------
@app.get("/api/calendar")
async def get_calendar():
    sorted_events = sorted(mock_calendar, key=lambda e: hhmm_to_min(e["start"]))
    return {"events": sorted_events}


@app.post("/api/calendar")
async def add_calendar_event(event: CalendarEventCreate):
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
    }
    mock_calendar.append(new_event)
    sorted_events = sorted(mock_calendar, key=lambda ev: hhmm_to_min(ev["start"]))
    return {"status": "added", "event": new_event, "events": sorted_events}


@app.delete("/api/calendar/{event_id}")
async def delete_calendar_event(event_id: str):
    global mock_calendar
    before = len(mock_calendar)
    mock_calendar = [ev for ev in mock_calendar if ev["id"] != event_id]
    if len(mock_calendar) == before:
        raise HTTPException(status_code=404, detail="Event not found.")
    sorted_events = sorted(mock_calendar, key=lambda ev: hhmm_to_min(ev["start"]))
    return {"status": "deleted", "events": sorted_events}


@app.post("/api/calendar/reset")
async def reset_calendar():
    global mock_calendar
    mock_calendar = [dict(ev) for ev in DEFAULT_MOCK_CALENDAR]
    return {"status": "reset", "events": mock_calendar}


# ---------------------------------------------------------------------------
# Voice Transcript -> Calendar-Aware Action Plan Endpoint
# ---------------------------------------------------------------------------
@app.post("/api/plan")
async def create_plan(req: PlanRequest):
    if not req.transcript.strip():
        raise HTTPException(status_code=400, detail="Transcript cannot be empty.")

    result = generate_action_plan(
        transcript=req.transcript,
        calendar_events=mock_calendar,
        current_time_hhmm=req.current_time,
        gemini_api_key=req.gemini_api_key,
        vocal_tone_override=req.vocal_tone,
    )
    return result


# ---------------------------------------------------------------------------
# High-Accuracy Audio Transcription Endpoint (Live Mic or Pre-recorded File)
# ---------------------------------------------------------------------------
@app.post("/api/transcribe")
async def transcribe_endpoint(
    audio: UploadFile = File(...),
    gemini_api_key: str | None = Form(default=None),
    model_size: str = Form(default="base"),
    auto_plan: bool = Form(default=False),
    current_time: str = Form(default="09:00"),
):
    """
    Transcribes recorded or uploaded audio using BYOK Gemini Audio (if key given)
    or local faster-whisper. Optionally generates the calendar plan in one call.
    """
    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Audio file is empty.")

    try:
        result = transcribe_audio(
            audio_bytes=audio_bytes,
            filename=audio.filename or "recording.webm",
            content_type=audio.content_type,
            gemini_api_key=gemini_api_key,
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
        result["plan"] = generate_action_plan(
            transcript=result["transcript"],
            calendar_events=mock_calendar,
            current_time_hhmm=current_time,
            gemini_api_key=gemini_api_key,
            vocal_tone_override=result.get("vocal_tone"),
        )

    return result


# ---------------------------------------------------------------------------
# Existing Save Transcript & Upload Audio Endpoints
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
