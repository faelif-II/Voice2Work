"""JSON-backed persistence layer for Voice2Work calendar events and wake/sleep settings."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

DEFAULT_SETTINGS: dict[str, Any] = {
    "wake_time": "08:00",
    "sleep_time": "22:00",
    "buffer_minutes": 10,
}

VALID_CATEGORIES = {"work", "study", "health", "personal", "errand", "meeting", "break"}
VALID_PRIORITIES = {"high", "medium", "low"}


def parse_time_to_minutes(time_str: str) -> int:
    """Convert HH:MM (24-hour) string to minutes since midnight."""
    parts = str(time_str).strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid time format '{time_str}', expected HH:MM")
    hours, minutes = int(parts[0]), int(parts[1])
    if not (0 <= hours <= 23 and 0 <= minutes <= 59):
        raise ValueError(f"Time out of range: '{time_str}'")
    return hours * 60 + minutes


def minutes_to_time(total_minutes: int) -> str:
    """Convert minutes since midnight (clamped 0..1439) to HH:MM."""
    clamped = max(0, min(23 * 60 + 59, int(total_minutes)))
    hours, minutes = divmod(clamped, 60)
    return f"{hours:02d}:{minutes:02d}"


def validate_iso_date(date_str: str) -> str:
    """Validate YYYY-MM-DD date string and return normalized ISO date."""
    parsed = date.fromisoformat(str(date_str).strip())
    return parsed.isoformat()


def _demo_events_for_kind(kind: str) -> list[dict[str, Any]]:
    if kind == "tomorrow":
        raw = [
            {
                "title": "Morning Standup Sync",
                "start_time": "09:30",
                "end_time": "10:15",
                "category": "meeting",
                "priority": "medium",
                "notes": "Quick alignment with team",
                "source": "manual",
            },
            {
                "title": "Lunch & Recharge",
                "start_time": "12:30",
                "end_time": "13:30",
                "category": "break",
                "priority": "low",
                "notes": "",
                "source": "manual",
            },
            {
                "title": "Hackathon Mentor Check-in",
                "start_time": "15:00",
                "end_time": "16:30",
                "category": "work",
                "priority": "high",
                "notes": "Review demo flow & pitch",
                "source": "manual",
            },
        ]
    else:
        raw = [
            {
                "title": "Morning Lecture — Calculus",
                "start_time": "09:00",
                "end_time": "10:30",
                "category": "study",
                "priority": "high",
                "notes": "Lecture Theatre 2",
                "source": "manual",
                "completed": True,
            },
            {
                "title": "Lunch Break",
                "start_time": "12:30",
                "end_time": "13:30",
                "category": "break",
                "priority": "low",
                "notes": "",
                "source": "manual",
            },
            {
                "title": "Physics Lab Session",
                "start_time": "14:00",
                "end_time": "15:30",
                "category": "study",
                "priority": "high",
                "notes": "Bring lab worksheet",
                "source": "manual",
            },
            {
                "title": "Team Project Sync",
                "start_time": "17:30",
                "end_time": "18:30",
                "category": "meeting",
                "priority": "medium",
                "notes": "Sync UI & backend",
                "source": "manual",
            },
        ]
    return raw


class EventStore:
    """Reliable JSON store for multi-date calendar events and wake/sleep preferences."""

    def __init__(self, file_path: Path, seed_demo: bool = True) -> None:
        self.file_path = file_path
        self._lock = threading.RLock()
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            if not self.file_path.exists():
                initial: dict[str, Any] = {
                    "settings": dict(DEFAULT_SETTINGS),
                    "events": {},
                }
                if seed_demo:
                    today_iso = date.today().isoformat()
                    tomorrow_iso = (date.today() + timedelta(days=1)).isoformat()
                    initial["events"][today_iso] = [
                        self._normalize_event(ev) for ev in _demo_events_for_kind("today")
                    ]
                    initial["events"][tomorrow_iso] = [
                        self._normalize_event(ev) for ev in _demo_events_for_kind("tomorrow")
                    ]
                self._write(initial)

    def _read(self) -> dict[str, Any]:
        with self._lock:
            if not self.file_path.exists():
                return {"settings": dict(DEFAULT_SETTINGS), "events": {}}
            raw = self.file_path.read_text(encoding="utf-8").strip()
            if not raw:
                return {"settings": dict(DEFAULT_SETTINGS), "events": {}}
            data = json.loads(raw)
            data.setdefault("settings", dict(DEFAULT_SETTINGS))
            data.setdefault("events", {})
            return data

    def _write(self, data: dict[str, Any]) -> None:
        with self._lock:
            tmp_path = self.file_path.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            tmp_path.replace(self.file_path)

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            data = self._read()
            merged = dict(DEFAULT_SETTINGS)
            stored = data.get("settings", {})
            # Support legacy day_start/day_end keys gracefully
            if "day_start" in stored and "wake_time" not in stored:
                stored["wake_time"] = stored["day_start"]
            if "day_end" in stored and "sleep_time" not in stored:
                stored["sleep_time"] = stored["day_end"]
            merged.update(stored)
            merged["day_start"] = merged["wake_time"]
            merged["day_end"] = merged["sleep_time"]
            return merged

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = self._read()
            settings = self.get_settings()

            raw_wake = updates.get("wake_time", updates.get("day_start"))
            raw_sleep = updates.get("sleep_time", updates.get("day_end"))

            if raw_wake is not None:
                settings["wake_time"] = minutes_to_time(parse_time_to_minutes(str(raw_wake)))
            if raw_sleep is not None:
                settings["sleep_time"] = minutes_to_time(parse_time_to_minutes(str(raw_sleep)))
            if "buffer_minutes" in updates and updates["buffer_minutes"] is not None:
                buf = int(updates["buffer_minutes"])
                if not (0 <= buf <= 60):
                    raise ValueError("buffer_minutes must be between 0 and 60")
                settings["buffer_minutes"] = buf

            if parse_time_to_minutes(settings["wake_time"]) >= parse_time_to_minutes(settings["sleep_time"]):
                raise ValueError("Wake-up time must be earlier than sleep time.")

            settings["day_start"] = settings["wake_time"]
            settings["day_end"] = settings["sleep_time"]

            data["settings"] = {
                "wake_time": settings["wake_time"],
                "sleep_time": settings["sleep_time"],
                "buffer_minutes": settings["buffer_minutes"],
            }
            self._write(data)
            return self.get_settings()

    def list_events(self, date_str: str) -> list[dict[str, Any]]:
        iso = validate_iso_date(date_str)
        with self._lock:
            data = self._read()
            events = list(data["events"].get(iso, []))
            events.sort(key=lambda e: (e.get("start_time", "00:00"), e.get("end_time", "00:00")))
            return events

    def get_counts(self, dates: list[str]) -> dict[str, int]:
        with self._lock:
            data = self._read()
            return {d: len(data["events"].get(d, [])) for d in dates}

    def add_event(self, date_str: str, payload: dict[str, Any]) -> dict[str, Any]:
        iso = validate_iso_date(date_str)
        event = self._normalize_event(payload)
        with self._lock:
            data = self._read()
            day_events = data["events"].setdefault(iso, [])
            day_events.append(event)
            day_events.sort(key=lambda e: (e["start_time"], e["end_time"]))
            self._write(data)
            return event

    def add_events_bulk(self, date_str: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        iso = validate_iso_date(date_str)
        normalized = [self._normalize_event(item) for item in items]
        with self._lock:
            data = self._read()
            day_events = data["events"].setdefault(iso, [])
            day_events.extend(normalized)
            day_events.sort(key=lambda e: (e["start_time"], e["end_time"]))
            self._write(data)
            return normalized

    def update_event(
        self,
        date_str: str,
        event_id: str,
        updates: dict[str, Any],
        target_date_str: str | None = None,
    ) -> dict[str, Any] | None:
        iso = validate_iso_date(date_str)
        target_iso = validate_iso_date(target_date_str) if target_date_str else iso
        with self._lock:
            data = self._read()
            day_events = data["events"].get(iso, [])
            for idx, existing in enumerate(day_events):
                if existing.get("id") == event_id:
                    merged = dict(existing)
                    merged.update({k: v for k, v in updates.items() if k not in ("id", "date", "target_date") and v is not None})
                    normalized = self._normalize_event(merged, existing_id=event_id)
                    if target_iso == iso:
                        day_events[idx] = normalized
                        day_events.sort(key=lambda e: (e["start_time"], e["end_time"]))
                    else:
                        day_events.pop(idx)
                        dest_events = data["events"].setdefault(target_iso, [])
                        dest_events.append(normalized)
                        dest_events.sort(key=lambda e: (e["start_time"], e["end_time"]))
                    self._write(data)
                    return normalized
            return None

    def delete_event(self, date_str: str, event_id: str) -> bool:
        iso = validate_iso_date(date_str)
        with self._lock:
            data = self._read()
            day_events = data["events"].get(iso, [])
            new_events = [e for e in day_events if e.get("id") != event_id]
            if len(new_events) == len(day_events):
                return False
            data["events"][iso] = new_events
            self._write(data)
            return True

    def clear_day(self, date_str: str) -> list[dict[str, Any]]:
        iso = validate_iso_date(date_str)
        with self._lock:
            data = self._read()
            data["events"][iso] = []
            self._write(data)
            return []

    def reset_demo_day(self, date_str: str) -> list[dict[str, Any]]:
        iso = validate_iso_date(date_str)
        tomorrow_iso = (date.today() + timedelta(days=1)).isoformat()
        kind = "tomorrow" if iso == tomorrow_iso else "today"
        demo = [self._normalize_event(ev) for ev in _demo_events_for_kind(kind)]
        with self._lock:
            data = self._read()
            data["events"][iso] = demo
            self._write(data)
            return demo

    def _normalize_event(self, payload: dict[str, Any], existing_id: str | None = None) -> dict[str, Any]:
        title = str(payload.get("title", "")).strip()
        if not title:
            raise ValueError("Event title is required")

        start_min = parse_time_to_minutes(str(payload.get("start_time", "")))
        end_min = parse_time_to_minutes(str(payload.get("end_time", "")))
        if end_min <= start_min:
            raise ValueError("End time must be after start time")

        category = str(payload.get("category", "personal")).strip().lower()
        if category not in VALID_CATEGORIES:
            category = "personal"

        priority = str(payload.get("priority", "medium")).strip().lower()
        if priority not in VALID_PRIORITIES:
            priority = "medium"

        notes = str(payload.get("notes", "")).strip()
        source = str(payload.get("source", "manual")).strip().lower()
        if source not in {"manual", "ai"}:
            source = "manual"

        return {
            "id": existing_id or f"ev_{uuid.uuid4().hex[:8]}",
            "title": title,
            "start_time": minutes_to_time(start_min),
            "end_time": minutes_to_time(end_min),
            "duration_minutes": end_min - start_min,
            "category": category,
            "priority": priority,
            "notes": notes,
            "source": source,
            "completed": bool(payload.get("completed", False)),
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }

    def list_all_events(self) -> dict[str, list[dict[str, Any]]]:
        """Return all stored events grouped by sorted ISO date."""
        data = self._read()
        raw_map = data.get("events", {})
        result: dict[str, list[dict[str, Any]]] = {}
        for iso_date in sorted(raw_map.keys()):
            evs = raw_map.get(iso_date, [])
            if evs:
                result[iso_date] = sorted(evs, key=lambda e: (e["start_time"], e["end_time"]))
        return result
