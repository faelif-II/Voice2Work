"""Voice2Work — Unified AI Voice-to-Calendar Day Planner (FastAPI + Gemini API)."""

from __future__ import annotations

import asyncio
import base64
import os
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from planner import (
    auto_fit_tasks,
    compute_free_slots,
    generate_plan,
    validate_plan,
)
from storage import (
    EventStore,
    minutes_to_time,
    parse_time_to_minutes,
    validate_iso_date,
)
from transcriber import AudioDurationLimit, get_gemini_model_candidates, transcribe_audio

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
OUTPUT_DIR = BASE_DIR / "recordings"
OUTPUT_DIR.mkdir(exist_ok=True)
MAX_AUDIO_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB cap
MAX_REQUEST_BYTES = 256 * 1024
MULTIPART_OVERHEAD_BYTES = 64 * 1024

# Environment variables supplied by the deployment take precedence over .env.
load_dotenv(ENV_PATH, override=False)

app = FastAPI(title="Voice2Work AI — Voice-to-Calendar Day Planner")
store = EventStore(BASE_DIR / "data" / "calendar.json", seed_demo=True)
ai_task_lock = asyncio.Lock()


async def run_ai_task(function, **kwargs):
    async with ai_task_lock:
        return await run_in_threadpool(function, **kwargs)


class RequestBodyLimit:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in {"POST", "PUT", "PATCH"}:
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        is_audio = (
            scope["path"].rstrip("/") == "/api/transcribe"
            and headers.get("content-type", "").split(";", 1)[0].strip().lower() == "multipart/form-data"
        )
        limit = MAX_AUDIO_UPLOAD_BYTES + MULTIPART_OVERHEAD_BYTES if is_audio else MAX_REQUEST_BYTES
        detail = "Request body exceeds the size limit."
        content_length = headers.get("content-length")
        if content_length is not None:
            if not content_length.isascii() or not content_length.isdecimal():
                await JSONResponse({"detail": "Invalid Content-Length."}, status_code=400)(scope, receive, send)
                return
            size = content_length.lstrip("0") or "0"
            if len(size) > len(str(limit)) or int(size) > limit:
                await JSONResponse({"detail": detail}, status_code=413)(scope, receive, send)
                return

        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise HTTPException(status_code=413, detail=detail)
            return message

        await self.app(scope, limited_receive, send)


app.add_middleware(RequestBodyLimit)


@app.middleware("http")
async def protect_workspace(request, call_next):
    # One shared calendar. Require credentials outside a direct local session.
    host = request.headers.get("host", "").lower()
    origin = request.headers.get("origin")
    if origin and origin.lower() not in ("https://" + host, "http://" + host):
        return Response(status_code=403)
    if request.headers.get("sec-fetch-site") in ("cross-site", "same-site") and request.method != "GET":
        return Response(status_code=403)

    password = os.environ.get("VOICE2WORK_PASSWORD", "")
    if password:
        expected = b"Basic " + base64.b64encode(("owner:" + password).encode())
        if not secrets.compare_digest(request.headers.get("authorization", "").encode(), expected):
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="Voice2Work"'})
    else:
        local_host = re.fullmatch(r"(localhost|127[.]0[.]0[.]1|\[::1\])(:[0-9]+)?", host)
        peer = request.client.host if request.client else None
        forwarded = any(
            header in request.headers
            for header in ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip")
        )
        if not local_host or peer not in ("127.0.0.1", "::1", "testclient") or forwarded or os.getenv("K_SERVICE"):
            return Response("Remote access requires VOICE2WORK_PASSWORD.", status_code=403)

    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    return response


@app.exception_handler(RequestValidationError)
async def invalid_request(request, exc):
    # FastAPI's default validation details may echo the entire submitted body.
    return JSONResponse({"detail": "Invalid request. Check the required fields and formats."}, status_code=422)


def _resolve_gemini_key(user_key: str | None = None) -> str | None:
    """Use the request's key or the key loaded into the environment at startup."""
    if user_key and user_key.strip():
        return user_key.strip()
    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key and not env_key.startswith("your_"):
        return env_key
    return None


# ---------------------------------------------------------------------------
# Pydantic Request Models
# ---------------------------------------------------------------------------
class SettingsUpdate(BaseModel):
    wake_time: str | None = None
    sleep_time: str | None = None
    day_start: str | None = None
    day_end: str | None = None
    buffer_minutes: int | None = None


class EventCreate(BaseModel):
    date: str | None = None
    title: str
    start_time: str
    end_time: str
    category: str = "personal"
    priority: str = "medium"
    notes: str = ""
    source: str = "manual"
    completed: bool = False


class EventUpdate(BaseModel):
    date: str | None = None
    target_date: str | None = None
    title: str | None = None
    start_time: str | None = None
    end_time: str | None = None
    category: str | None = None
    priority: str | None = None
    notes: str | None = None
    completed: bool | None = None


class PlanGenerateRequest(BaseModel):
    transcript: str
    target_date: str | None = None
    gemini_api_key: str | None = None
    vocal_tone: dict[str, Any] | None = None
    plan_from_override: str | None = None
    force_offline: bool = False


class PlanValidateRequest(BaseModel):
    target_date: str | None = None
    tasks: list[dict[str, Any]]
    mood_analysis: dict[str, Any] | None = None
    plan_from_override: str | None = None
    cancel_event_ids: list[str] = []
    settings_override: dict[str, Any] | None = None


class PlanCommitRequest(BaseModel):
    target_date: str | None = None
    tasks: list[dict[str, Any]] = []
    deferred_tomorrow: list[dict[str, Any]] = []
    cancel_event_ids: list[str] = []
    settings_override: dict[str, Any] | None = None
    force: bool = False
    plan_from_override: str | None = None


class TranscriptPayload(BaseModel):
    text: str
    filename: str | None = None


# ---------------------------------------------------------------------------
# Frontend & Health / Config
# ---------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
async def index():
    return FileResponse(BASE_DIR / "static" / "index.html")


@app.get("/api/health")
async def health():
    key = _resolve_gemini_key()
    today_iso = date.today().isoformat()
    tomorrow_iso = (date.today() + timedelta(days=1)).isoformat()
    return {
        "status": "ok",
        "gemini_configured": bool(key),
        "gemini_model": get_gemini_model_candidates()[0],
        "today": today_iso,
        "tomorrow": tomorrow_iso,
        "settings": store.get_settings(),
        "counts": store.get_counts([today_iso, tomorrow_iso]),
    }


# ---------------------------------------------------------------------------
# Wake-up & Sleep Time Settings
# ---------------------------------------------------------------------------
@app.get("/api/settings")
async def get_settings():
    return store.get_settings()


@app.put("/api/settings")
async def update_settings(payload: SettingsUpdate):
    try:
        return store.update_settings(payload.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ---------------------------------------------------------------------------
# Multi-Date Calendar Event CRUD
# ---------------------------------------------------------------------------
@app.get("/api/events")
async def list_events(
    date_str: str | None = Query(default=None, alias="date"),
    plan_from: str | None = Query(default=None),
):
    raw_date = date_str or date.today().isoformat()
    try:
        iso_date = validate_iso_date(raw_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format, expected YYYY-MM-DD")

    settings = store.get_settings()
    events = store.list_events(iso_date)
    free_slots = compute_free_slots(
        iso_date, events, settings, now=datetime.now(), plan_from_override=plan_from
    )
    available_minutes = sum(e - s for s, e in free_slots)
    scheduled_minutes = sum(
        max(0, parse_time_to_minutes(e["end_time"]) - parse_time_to_minutes(e["start_time"]))
        for e in events
    )
    completed_count = sum(1 for e in events if e.get("completed"))
    today_iso = date.today().isoformat()
    tomorrow_iso = (date.today() + timedelta(days=1)).isoformat()

    wake_min = parse_time_to_minutes(settings["wake_time"])
    sleep_min = parse_time_to_minutes(settings["sleep_time"])
    total_awake_minutes = max(1, sleep_min - wake_min)

    return {
        "date": iso_date,
        "events": events,
        "settings": settings,
        "available_minutes": available_minutes,
        "scheduled_minutes": scheduled_minutes,
        "total_awake_minutes": total_awake_minutes,
        "completed_count": completed_count,
        "counts": store.get_counts([today_iso, tomorrow_iso]),
        "free_slots": [
            {
                "start_time": minutes_to_time(s),
                "end_time": minutes_to_time(e),
                "minutes": e - s,
            }
            for s, e in free_slots
        ],
    }


@app.get("/api/events/range")
async def list_events_range(
    start: str = Query(..., description="Start date YYYY-MM-DD"),
    end: str = Query(..., description="End date YYYY-MM-DD"),
):
    try:
        start_iso = validate_iso_date(start)
        end_iso = validate_iso_date(end)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid start/end date format, expected YYYY-MM-DD")

    d_start = date.fromisoformat(start_iso)
    d_end = date.fromisoformat(end_iso)
    if d_end < d_start or (d_end - d_start).days > 45:
        raise HTTPException(status_code=400, detail="Date range must be 0 to 45 days.")

    events_by_date: dict[str, list[dict[str, Any]]] = {}
    cur = d_start
    while cur <= d_end:
        iso = cur.isoformat()
        events_by_date[iso] = store.list_events(iso)
        cur += timedelta(days=1)

    return {
        "start": start_iso,
        "end": end_iso,
        "events_by_date": events_by_date,
    }


def _ics_escape(text: str) -> str:
    return (
        str(text or "")
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\r", "\\n")
        .replace("\n", "\\n")
    )


def _build_ics_calendar(events_by_date: dict[str, list[dict[str, Any]]], cal_name: str = "Voice2Work Schedule") -> str:
    """Build a valid RFC-5545 .ics calendar file compatible with Google Calendar, Apple Calendar & Outlook."""
    dtstamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Voice2Work AI//Schedule Export//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_ics_escape(cal_name)}",
    ]

    for iso_date in sorted(events_by_date.keys()):
        ymd = iso_date.replace("-", "")
        for ev in events_by_date[iso_date]:
            st = ev["start_time"].replace(":", "") + "00"
            et = ev["end_time"].replace(":", "") + "00"
            uid = f"{ev.get('id', 'evt')}-{ymd}@voice2work.local"
            summary = _ics_escape(ev.get("title", "Scheduled Event"))
            notes = ev.get("notes", "")
            cat = ev.get("category", "personal")
            src = "AI Planned" if ev.get("source") == "ai" else "Manual"
            desc = f"{notes} ({src} via Voice2Work)".strip() if notes else f"{src} via Voice2Work"

            lines.extend([
                "BEGIN:VEVENT",
                f"UID:{uid}",
                f"DTSTAMP:{dtstamp}",
                f"DTSTART:{ymd}T{st}",
                f"DTEND:{ymd}T{et}",
                f"SUMMARY:{summary}",
                f"DESCRIPTION:{_ics_escape(desc)}",
                f"CATEGORIES:{_ics_escape(cat.upper())}",
                "END:VEVENT",
            ])

    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


@app.get("/api/events/export.ics")
async def export_events_ics(
    date_str: str | None = Query(default=None, alias="date"),
    scope: str = Query(default="day", description="'day' or 'all'"),
):
    """Download an RFC-5545 .ics file ready to import into Google Calendar, Apple Calendar, or Outlook."""
    if scope.strip().lower() == "all":
        events_by_date = store.list_all_events()
        filename = "voice2work_all_events.ics"
        cal_name = "Voice2Work Full Schedule"
    else:
        raw_date = date_str or date.today().isoformat()
        try:
            iso_date = validate_iso_date(raw_date)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid date format, expected YYYY-MM-DD")
        events_by_date = {iso_date: store.list_events(iso_date)}
        filename = f"voice2work_{iso_date}.ics"
        cal_name = f"Voice2Work ({iso_date})"

    ics_content = _build_ics_calendar(events_by_date, cal_name=cal_name)
    return Response(
        content=ics_content,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/events", status_code=201)
async def create_event(payload: EventCreate):
    raw_date = payload.date or date.today().isoformat()
    try:
        iso_date = validate_iso_date(raw_date)
        event = store.add_event(iso_date, payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"date": iso_date, "event": event}


@app.put("/api/events/{event_id}")
async def update_event(event_id: str, payload: EventUpdate):
    raw_date = payload.date or date.today().isoformat()
    try:
        iso_date = validate_iso_date(raw_date)
        updated = store.update_event(
            iso_date,
            event_id,
            payload.model_dump(exclude_none=True),
            target_date_str=payload.target_date,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not updated:
        raise HTTPException(status_code=404, detail="Event not found")
    return {"date": iso_date, "event": updated}


@app.delete("/api/events/{event_id}")
async def delete_event(
    event_id: str,
    date_str: str | None = Query(default=None, alias="date"),
):
    raw_date = date_str or date.today().isoformat()
    try:
        iso_date = validate_iso_date(raw_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format")
    deleted = store.delete_event(iso_date, event_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Event not found")
    return {"deleted": True, "id": event_id}


@app.post("/api/events/reset")
async def reset_demo_day(date_str: str | None = Query(default=None, alias="date")):
    raw_date = date_str or date.today().isoformat()
    try:
        iso_date = validate_iso_date(raw_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format")
    events = store.reset_demo_day(iso_date)
    return {"status": "reset", "date": iso_date, "events": events}


@app.post("/api/events/clear")
async def clear_day(date_str: str | None = Query(default=None, alias="date")):
    raw_date = date_str or date.today().isoformat()
    try:
        iso_date = validate_iso_date(raw_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format")
    events = store.clear_day(iso_date)
    return {"status": "cleared", "date": iso_date, "events": events}


# ---------------------------------------------------------------------------
# AI Planning, Realism Validation, Auto-Fit, and Commit Endpoints
# ---------------------------------------------------------------------------
@app.post("/api/plan/generate")
async def api_generate_plan(req: PlanGenerateRequest):
    raw_date = req.target_date or date.today().isoformat()
    try:
        iso_date = validate_iso_date(raw_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid target_date format, expected YYYY-MM-DD")

    if not req.transcript.strip():
        raise HTTPException(status_code=400, detail="Please speak or type your plan first.")

    settings = store.get_settings()
    existing = store.list_events(iso_date)
    try:
        return await run_ai_task(
            generate_plan,
            transcript=req.transcript,
            target_date_str=iso_date,
            existing_events=existing,
            settings=settings,
            gemini_api_key=_resolve_gemini_key(req.gemini_api_key),
            vocal_tone_override=req.vocal_tone,
            now=datetime.now(),
            plan_from_override=req.plan_from_override,
            force_offline=req.force_offline,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/plan/validate")
async def api_validate_plan(req: PlanValidateRequest):
    raw_date = req.target_date or date.today().isoformat()
    try:
        iso_date = validate_iso_date(raw_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid target_date format")

    settings = dict(store.get_settings())
    if req.settings_override:
        for k in ("wake_time", "sleep_time"):
            if req.settings_override.get(k):
                settings[k] = req.settings_override[k]
    cancel_set = set(req.cancel_event_ids or [])
    existing = [e for e in store.list_events(iso_date) if e["id"] not in cancel_set]
    result = validate_plan(
        proposed_items=req.tasks,
        existing_events=existing,
        target_date_str=iso_date,
        settings=settings,
        now=datetime.now(),
        plan_from_override=req.plan_from_override,
    )
    if req.mood_analysis:
        result["mood_analysis"] = req.mood_analysis
    return result


@app.post("/api/plan/autofit")
async def api_autofit_plan(req: PlanValidateRequest):
    raw_date = req.target_date or date.today().isoformat()
    try:
        iso_date = validate_iso_date(raw_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid target_date format")

    settings = dict(store.get_settings())
    if req.settings_override:
        for k in ("wake_time", "sleep_time"):
            if req.settings_override.get(k):
                settings[k] = req.settings_override[k]
    cancel_set = set(req.cancel_event_ids or [])
    existing = [e for e in store.list_events(iso_date) if e["id"] not in cancel_set]
    packed = auto_fit_tasks(
        tasks=req.tasks,
        existing_events=existing,
        target_date_str=iso_date,
        settings=settings,
        mood_analysis=req.mood_analysis,
        now=datetime.now(),
        plan_from_override=req.plan_from_override,
    )
    result = validate_plan(
        proposed_items=packed,
        existing_events=existing,
        target_date_str=iso_date,
        settings=settings,
        now=datetime.now(),
        plan_from_override=req.plan_from_override,
    )
    if req.mood_analysis:
        result["mood_analysis"] = req.mood_analysis
    return result


@app.post("/api/plan/commit", status_code=201)
async def api_commit_plan(req: PlanCommitRequest):
    raw_date = req.target_date or date.today().isoformat()
    try:
        iso_date = validate_iso_date(raw_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid target_date format")

    settings = store.get_settings()
    settings_updated = False
    if req.settings_override:
        clean_ov = {
            k: v for k, v in req.settings_override.items()
            if k in ("wake_time", "sleep_time") and v
        }
        if clean_ov:
            try:
                settings = store.update_settings(clean_ov)
                settings_updated = True
            except ValueError:
                pass
    cancel_set = set(req.cancel_event_ids or [])
    existing_after_cancel = [e for e in store.list_events(iso_date) if e["id"] not in cancel_set]
    added_main: list[dict[str, Any]] = []

    check = None
    if req.tasks:
        check = validate_plan(
            proposed_items=req.tasks,
            existing_events=existing_after_cancel,
            target_date_str=iso_date,
            settings=settings,
            now=datetime.now(),
            plan_from_override=req.plan_from_override,
        )
        if not check["is_realistic"] and not req.force:
            raise HTTPException(
                status_code=400,
                detail="Plan still has conflicts or exceeds your wake-to-sleep window. Rearrange or click Auto-Fit first.",
            )

    cancelled_count = 0
    for ev_id in cancel_set:
        if store.delete_event(iso_date, ev_id):
            cancelled_count += 1

    if check is not None:
        added_main = store.add_events_bulk(iso_date, check["tasks"])

    added_tomorrow: list[dict[str, Any]] = []
    tomorrow_iso = (date.fromisoformat(iso_date) + timedelta(days=1)).isoformat()
    if req.deferred_tomorrow:
        existing_tomorrow = store.list_events(tomorrow_iso)
        packed_tomorrow = auto_fit_tasks(
            tasks=[{**item, "fixed": False} for item in req.deferred_tomorrow],
            existing_events=existing_tomorrow,
            target_date_str=tomorrow_iso,
            settings=settings,
            now=datetime.now(),
        )
        added_tomorrow = store.add_events_bulk(tomorrow_iso, packed_tomorrow)

    return {
        "committed_date": iso_date,
        "cancelled_count": cancelled_count,
        "settings_updated": settings_updated,
        "settings": settings,
        "added_count": len(added_main),
        "added_events": added_main,
        "deferred_date": tomorrow_iso,
        "deferred_count": len(added_tomorrow),
        "deferred_events": added_tomorrow,
    }


# ---------------------------------------------------------------------------
# Unified Voice Recognition + Vocal Tone + Optional Auto-Plan Endpoint
# ---------------------------------------------------------------------------
@app.post("/api/transcribe")
async def transcribe_endpoint(
    audio: UploadFile = File(...),
    gemini_api_key: str | None = Form(default=None),
    model_size: str = Form(default="base"),
    auto_plan: bool = Form(default=True),
    target_date: str | None = Form(default=None),
    plan_from_override: str | None = Form(default=None),
    force_offline: bool = Form(default=False),
):
    if model_size not in {"tiny", "base", "small", "medium", "large", "large-v2", "large-v3", "turbo"}:
        raise HTTPException(status_code=400, detail="Unsupported transcription model.")
    resolved_key = None if force_offline else _resolve_gemini_key(gemini_api_key)
    raw_date = target_date or date.today().isoformat()
    try:
        iso_date = validate_iso_date(raw_date)
    except ValueError:
        iso_date = date.today().isoformat()

    audio_bytes = await audio.read(MAX_AUDIO_UPLOAD_BYTES + 1)
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Audio file is empty.")
    if len(audio_bytes) > MAX_AUDIO_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail="Audio file is too large (maximum allowed size is 25 MB).",
        )

    try:
        result = await run_ai_task(
            transcribe_audio,
            audio_bytes=audio_bytes,
            filename=audio.filename or "recording.webm",
            content_type=audio.content_type,
            gemini_api_key=resolved_key,
            model_size=model_size,
        )
    except AudioDurationLimit:
        raise HTTPException(status_code=413, detail="Offline transcription supports recordings up to 10 minutes.") from None
    except ImportError:
        raise HTTPException(
            status_code=500,
            detail="No Gemini API key configured and faster-whisper is not installed.",
        )
    except Exception:
        raise HTTPException(status_code=500, detail="Transcription failed. Check the audio and service configuration.") from None

    if auto_plan and result.get("transcript"):
        settings = store.get_settings()
        existing = store.list_events(iso_date)
        result["plan"] = await run_ai_task(
            generate_plan,
            transcript=result["transcript"],
            target_date_str=iso_date,
            existing_events=existing,
            settings=settings,
            gemini_api_key=resolved_key,
            vocal_tone_override=result.get("vocal_tone"),
            now=datetime.now(),
            plan_from_override=plan_from_override,
            force_offline=force_offline,
        )

    return result


@app.post("/api/save-transcript")
async def save_transcript(payload: TranscriptPayload):
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    raw_name = Path(payload.filename).name if payload.filename else f"transcript_{timestamp}.txt"
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(raw_name).stem).strip("._") or f"transcript_{timestamp}"
    safe_name = f"{safe_stem}.txt"
    file_path = (OUTPUT_DIR / safe_name).resolve()
    if file_path.parent != OUTPUT_DIR.resolve():
        raise HTTPException(status_code=400, detail="Invalid filename.")
    file_path.write_text(payload.text.strip(), encoding="utf-8")
    return {"status": "success", "filename": safe_name, "text": payload.text.strip()}


app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=True)
