"""
Unified 3-Stage AI Day-Planning Engine (Gemini API + Upgraded Offline Smart Engine):

When Gemini API Key is present (gemini-3.5-flash / gemini-3.5-flash-lite):
  Stage 1 (transcriber.py): Gemini Audio Speech-to-Text + vocal tone/mood analysis.
  Stage 2A (planner.py): Gemini Intent Understanding & Task Identification — cleans
      conversational speech, filters out venting/filler/feelings, detects skip/lighten
      intents, and extracts ONLY genuine actionable tasks with clean titles.
  Stage 2B (planner.py): Gemini Logical Scheduler & Realism Checker — slots tasks
      around existing events inside Wake..Sleep hours, evaluates both time math and
      human/energy realism, and prompts the user to confirm or rearrange.
  Stage 3 (planner.py): Deterministic Math Validator (`validate_plan`) — guarantees
      zero overlaps, zero sleep-time overflows, and exact free-time metrics.

When Offline (no API key or Wi-Fi drops):
  Mirrors the same pipeline locally: filler cleanup -> commentary/venting/negation
  filtering -> genuine action-only extraction & title normalization -> deduplication
  -> energy-aware auto-fit + deterministic realism validation.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
import difflib
import json
import os
import re
import uuid
from datetime import date, datetime
from typing import Any

GEMINI_PIPELINE_TIMEOUT_SEC = float(os.environ.get("GEMINI_TIMEOUT_SEC", "12"))

from pydantic import BaseModel, Field

from storage import (
    VALID_CATEGORIES,
    VALID_PRIORITIES,
    minutes_to_time,
    parse_time_to_minutes,
)
from transcriber import get_gemini_model_candidates


# ---------------------------------------------------------------------------
# Pydantic Schemas for Two-Step Gemini Reasoning (Stage 2A + Stage 2B)
# ---------------------------------------------------------------------------
class MoodAnalysisSchema(BaseModel):
    mood: str = Field(description="One of: tired, stressed, energetic, neutral")
    energy_level: str = Field(description="One of: low, medium, high")
    cues: list[str] = Field(default_factory=list, description="Short emotional or vocal cues")
    strategy: str = Field(description="1-sentence scheduling strategy tailored to their energy")


class IdentifiedTaskSchema(BaseModel):
    title: str = Field(description="Short, clean, calendar-ready title (2-6 words, e.g. 'Full-on Gym Session', 'Math Homework')")
    duration_minutes: int = Field(description="Realistic estimated duration in minutes (15..480)")
    category: str = Field(description="One of: work, study, health, personal, errand, meeting, break")
    priority: str = Field(default="medium", description="One of: high, medium, low")
    fixed: bool = Field(default=False, description="True ONLY if the user explicitly gave a clock time like 'at 3pm'")
    requested_start: str | None = Field(default=None, description="Explicit HH:MM start time if mentioned, else null")
    requested_end: str | None = Field(default=None, description="Explicit HH:MM end time if mentioned, else null")
    deadline: str | None = Field(default=None, description="Explicit HH:MM deadline if mentioned (e.g. 'before 5pm' -> '17:00'), else null")
    notes: str = Field(default="", description="Brief helpful context or reasoning")


class Stage2AIntentSchema(BaseModel):
    cleaned_intent: str = Field(
        description="Crisp 1-sentence summary of what the user actually wants to do (ignoring filler/stutters)"
    )
    mood_analysis: MoodAnalysisSchema
    wants_lighter_day: bool = Field(
        default=False,
        description="True if the user expressed wanting to skip, drop, or lighten existing activities today",
    )
    suggested_events_to_drop: list[str] = Field(
        default_factory=list,
        description="Titles of existing calendar events the user might want to skip/move if they asked for a lighter day",
    )
    tasks: list[IdentifiedTaskSchema] = Field(
        description="ONLY genuine actionable tasks/activities to schedule. Return empty list [] if the user only vented or gave no actionable activities."
    )


class ScheduledTaskSchema(BaseModel):
    title: str = Field(description="Clean task title")
    start_time: str = Field(description="24-hour HH:MM start time")
    end_time: str = Field(description="24-hour HH:MM end time")
    duration_minutes: int = Field(description="Duration in minutes")
    category: str = Field(description="One of: work, study, health, personal, errand, meeting, break")
    priority: str = Field(default="medium", description="One of: high, medium, low")
    fixed: bool = Field(default=False)
    deadline: str | None = Field(default=None)
    notes: str = Field(default="")


class Stage2BScheduleSchema(BaseModel):
    scheduled_tasks: list[ScheduledTaskSchema] = Field(
        description="ALL identified tasks placed on the schedule (if overbooked, still include overflow tasks placed past sleep time or at conflicting times so the user sees what overflows)"
    )
    qualitative_realistic: bool = Field(
        description="True if the plan is realistic both in time AND human energy/pacing; False if overbooked, conflicting, empty, or unhealthy for their mood"
    )
    ai_summary: str = Field(
        description="Warm, direct 1-2 sentence realism check addressing the user. If realistic, explicitly ask if they are okay with adding it. If not, explain why and ask them to rearrange."
    )
    suggestions: list[str] = Field(
        default_factory=list,
        description="Up to 3 concrete, actionable suggestions for rearranging or improving the day",
    )


# ---------------------------------------------------------------------------
# Formatting & Time Window Helpers
# ---------------------------------------------------------------------------
def format_duration(minutes: int) -> str:
    minutes = max(0, int(minutes))
    hours, mins = divmod(minutes, 60)
    if hours and mins:
        return f"{hours}h {mins}m"
    if hours:
        return f"{hours}h"
    return f"{mins}m"


def _round_up_5min(dt: datetime) -> int:
    total = dt.hour * 60 + dt.minute
    rem = total % 5
    return total if rem == 0 else min(23 * 60 + 55, total + (5 - rem))


def get_effective_window(
    target_date_str: str,
    settings: dict[str, Any],
    now: datetime | None = None,
    plan_from_override: str | None = None,
) -> tuple[int, int]:
    """Return (effective_start_min, sleep_min) respecting wake/sleep hours & current time."""
    now = now or datetime.now()
    target = date.fromisoformat(target_date_str)
    wake_min = parse_time_to_minutes(settings.get("wake_time", settings.get("day_start", "08:00")))
    sleep_min = parse_time_to_minutes(settings.get("sleep_time", settings.get("day_end", "22:00")))

    if plan_from_override and plan_from_override.strip():
        try:
            override_min = parse_time_to_minutes(plan_from_override)
            effective_start = max(wake_min, override_min)
            return (min(effective_start, sleep_min), sleep_min)
        except ValueError:
            pass

    if target < now.date():
        return (sleep_min, sleep_min)
    if target == now.date():
        effective_start = max(wake_min, _round_up_5min(now))
        if effective_start >= sleep_min:
            return (sleep_min, sleep_min)
        return (effective_start, sleep_min)
    return (wake_min, sleep_min)


def compute_free_slots(
    target_date_str: str,
    existing_events: list[dict[str, Any]],
    settings: dict[str, Any],
    now: datetime | None = None,
    plan_from_override: str | None = None,
) -> list[tuple[int, int]]:
    """Compute sorted non-overlapping free (start_min, end_min) intervals in the active window."""
    window_start, window_end = get_effective_window(
        target_date_str, settings, now=now, plan_from_override=plan_from_override
    )
    if window_start >= window_end:
        return []

    busy: list[tuple[int, int]] = []
    for ev in existing_events:
        try:
            s = parse_time_to_minutes(ev["start_time"])
            e = parse_time_to_minutes(ev["end_time"])
        except (KeyError, ValueError):
            continue
        if e <= window_start or s >= window_end:
            continue
        busy.append((max(s, window_start), min(e, window_end)))

    busy.sort()
    merged: list[tuple[int, int]] = []
    for s, e in busy:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))

    free: list[tuple[int, int]] = []
    cursor = window_start
    for s, e in merged:
        if s > cursor:
            free.append((cursor, s))
        cursor = max(cursor, e)
    if cursor < window_end:
        free.append((cursor, window_end))
    return free


# ---------------------------------------------------------------------------
# Normalization & Deterministic Realism Validator (Stage 3)
# ---------------------------------------------------------------------------
def _normalize_proposed_item(item: dict[str, Any]) -> dict[str, Any]:
    title = str(item.get("title", "Untitled Task")).strip() or "Untitled Task"

    category = str(item.get("category", "personal")).strip().lower()
    if category not in VALID_CATEGORIES:
        category = _guess_category(title)

    priority = str(item.get("priority", "medium")).strip().lower()
    if priority not in VALID_PRIORITIES:
        priority = "medium"

    start_str = str(item.get("start_time", "09:00")).strip()
    end_str = str(item.get("end_time", "10:00")).strip()

    try:
        start_min = parse_time_to_minutes(start_str)
    except ValueError:
        start_min = 9 * 60

    try:
        end_min = parse_time_to_minutes(end_str)
    except ValueError:
        dur = max(15, int(item.get("duration_minutes", 45) or 45))
        end_min = min(23 * 60 + 59, start_min + dur)

    if end_min <= start_min:
        dur = max(15, int(item.get("duration_minutes", 30) or 30))
        end_min = min(23 * 60 + 59, start_min + dur)

    deadline = item.get("deadline")
    if deadline in ("", "null", "None", None):
        deadline = None
    else:
        try:
            deadline = minutes_to_time(parse_time_to_minutes(str(deadline)))
        except ValueError:
            deadline = None

    return {
        "temp_id": str(item.get("temp_id") or uuid.uuid4().hex[:8]),
        "title": title,
        "start_time": minutes_to_time(start_min),
        "end_time": minutes_to_time(end_min),
        "duration_minutes": max(15, end_min - start_min),
        "category": category,
        "priority": priority,
        "fixed": bool(item.get("fixed", False)),
        "deadline": deadline,
        "notes": str(item.get("notes", "")).strip(),
        "source": "ai",
    }


def validate_plan(
    proposed_items: list[dict[str, Any]],
    existing_events: list[dict[str, Any]],
    target_date_str: str,
    settings: dict[str, Any],
    now: datetime | None = None,
    plan_from_override: str | None = None,
) -> dict[str, Any]:
    """Deterministically verify whether a proposed plan realistically fits the day."""
    now = now or datetime.now()
    window_start, window_end = get_effective_window(
        target_date_str, settings, now=now, plan_from_override=plan_from_override
    )
    free_slots = compute_free_slots(
        target_date_str,
        existing_events,
        settings,
        now=now,
        plan_from_override=plan_from_override,
    )
    available_minutes = sum(e - s for s, e in free_slots)

    normalized = [_normalize_proposed_item(item) for item in proposed_items]
    normalized.sort(key=lambda x: (x["start_time"], x["end_time"]))

    conflicts: list[str] = []
    item_issues: dict[str, list[str]] = {item["temp_id"]: [] for item in normalized}

    if not normalized:
        conflicts.append(
            "No actionable tasks were detected in what you said. Try mentioning specific activities like 'gym for 1 hour' or 'finish math homework'."
        )

    existing_intervals = []
    for ev in existing_events:
        try:
            existing_intervals.append(
                (
                    parse_time_to_minutes(ev["start_time"]),
                    parse_time_to_minutes(ev["end_time"]),
                    ev.get("title", "Existing event"),
                    ev["start_time"],
                    ev["end_time"],
                )
            )
        except (KeyError, ValueError):
            continue

    required_minutes = 0
    proposed_intervals: list[tuple[int, int, dict[str, Any]]] = []

    for item in normalized:
        s = parse_time_to_minutes(item["start_time"])
        e = parse_time_to_minutes(item["end_time"])
        dur = e - s
        required_minutes += dur
        tid = item["temp_id"]

        if window_start >= window_end:
            msg = (
                f"No remaining active time left before your sleep time "
                f"({minutes_to_time(window_end)}) on {target_date_str}."
            )
            item_issues[tid].append(msg)
            if msg not in conflicts:
                conflicts.append(msg)
        else:
            if s < window_start:
                msg = (
                    f"'{item['title']}' starts at {item['start_time']}, before your available "
                    f"start window ({minutes_to_time(window_start)})."
                )
                item_issues[tid].append(msg)
                conflicts.append(msg)
            if e > window_end:
                msg = (
                    f"'{item['title']}' ends at {item['end_time']}, past your sleep time "
                    f"({minutes_to_time(window_end)})."
                )
                item_issues[tid].append(msg)
                conflicts.append(msg)

        if item.get("deadline"):
            dl_min = parse_time_to_minutes(item["deadline"])
            if e > dl_min:
                msg = (
                    f"'{item['title']}' finishes at {item['end_time']}, past its {item['deadline']} deadline."
                )
                item_issues[tid].append(msg)
                conflicts.append(msg)

        for ex_s, ex_e, ex_title, ex_s_str, ex_e_str in existing_intervals:
            if s < ex_e and e > ex_s:
                msg = (
                    f"'{item['title']}' ({item['start_time']}–{item['end_time']}) overlaps with "
                    f"'{ex_title}' ({ex_s_str}–{ex_e_str})."
                )
                item_issues[tid].append(msg)
                conflicts.append(msg)

        proposed_intervals.append((s, e, item))

    # Pairwise overlap check among proposed tasks
    for i in range(len(proposed_intervals)):
        s1, e1, item1 = proposed_intervals[i]
        for j in range(i + 1, len(proposed_intervals)):
            s2, e2, item2 = proposed_intervals[j]
            if s1 < e2 and e1 > s2:
                msg = (
                    f"'{item1['title']}' ({item1['start_time']}–{item1['end_time']}) overlaps with "
                    f"'{item2['title']}' ({item2['start_time']}–{item2['end_time']})."
                )
                item_issues[item1["temp_id"]].append(msg)
                item_issues[item2["temp_id"]].append(msg)
                conflicts.append(msg)

    overflow_minutes = max(0, required_minutes - available_minutes)
    if overflow_minutes > 0:
        conflicts.insert(
            0,
            f"Your plan needs {format_duration(required_minutes)}, but only "
            f"{format_duration(available_minutes)} is free before sleep — "
            f"{format_duration(overflow_minutes)} over capacity.",
        )

    for item in normalized:
        item["issues"] = item_issues.get(item["temp_id"], [])
        item["has_conflict"] = len(item["issues"]) > 0

    is_realistic = len(normalized) > 0 and len(conflicts) == 0 and overflow_minutes == 0
    utilization_pct = (
        min(100, round((required_minutes / available_minutes) * 100))
        if available_minutes > 0
        else (100 if required_minutes > 0 else 0)
    )

    return {
        "is_realistic": is_realistic,
        "target_date": target_date_str,
        "window_start": minutes_to_time(window_start),
        "window_end": minutes_to_time(window_end),
        "available_minutes": available_minutes,
        "required_minutes": required_minutes,
        "remaining_after_plan_minutes": max(0, available_minutes - required_minutes),
        "overflow_minutes": overflow_minutes,
        "utilization_pct": utilization_pct,
        "conflicts": conflicts,
        "free_slots": [
            {
                "start_time": minutes_to_time(s),
                "end_time": minutes_to_time(e),
                "minutes": e - s,
            }
            for s, e in free_slots
        ],
        "tasks": normalized,
    }


# ---------------------------------------------------------------------------
# Energy & Fixed-Time Aware Auto-Fit Packer
# ---------------------------------------------------------------------------
def auto_fit_tasks(
    tasks: list[dict[str, Any]],
    existing_events: list[dict[str, Any]],
    target_date_str: str,
    settings: dict[str, Any],
    mood_analysis: dict[str, Any] | None = None,
    now: datetime | None = None,
    plan_from_override: str | None = None,
) -> list[dict[str, Any]]:
    """Pack tasks cleanly into free slots, respecting fixed times, deadlines, wake/sleep, and energy."""
    now = now or datetime.now()
    window_start, window_end = get_effective_window(
        target_date_str, settings, now=now, plan_from_override=plan_from_override
    )
    base_buffer = int(settings.get("buffer_minutes", 10))
    energy = (mood_analysis or {}).get("energy_level", "medium")
    buffer_min = max(base_buffer, 15) if energy == "low" else (0 if energy == "high" and base_buffer == 0 else base_buffer)

    free_slots = compute_free_slots(
        target_date_str,
        existing_events,
        settings,
        now=now,
        plan_from_override=plan_from_override,
    )

    fixed_tasks = [t for t in tasks if t.get("fixed")]
    flex_tasks = [t for t in tasks if not t.get("fixed")]

    prio_rank = {"high": 0, "medium": 1, "low": 2}

    def _flex_sort_key(t: dict[str, Any]):
        dl = parse_time_to_minutes(t["deadline"]) if t.get("deadline") else 9999
        pr = prio_rank.get(str(t.get("priority", "medium")).lower(), 1)
        dur = int(t.get("duration_minutes") or 45)
        dur_order = -dur if energy == "high" else dur
        return (0 if t.get("deadline") else 1, dl, pr, dur_order)

    flex_tasks.sort(key=_flex_sort_key)

    placed: list[dict[str, Any]] = []
    slots = list(free_slots)

    def reserve_interval(req_start: int, req_end: int) -> bool:
        for idx, (s, e) in enumerate(slots):
            if req_start >= s and req_end <= e:
                new_slots = []
                if req_start > s:
                    new_slots.append((s, req_start))
                if req_end < e:
                    new_slots.append((req_end, e))
                slots[idx : idx + 1] = new_slots
                return True
        return False

    for item in fixed_tasks:
        norm = _normalize_proposed_item(item)
        s = parse_time_to_minutes(norm["start_time"])
        e = parse_time_to_minutes(norm["end_time"])
        reserve_interval(s, e)
        placed.append(norm)

    overflow_cursor = window_end
    for item in flex_tasks:
        norm = _normalize_proposed_item(item)
        dur = max(15, int(item.get("duration_minutes") or norm["duration_minutes"]))
        deadline_min = parse_time_to_minutes(norm["deadline"]) if norm.get("deadline") else None
        pref_window = item.get("preferred_window")
        fit_found = False

        # Pass 1: Respect preferred time-of-day window (e.g. "in the evening" >= 18:00)
        if pref_window and len(pref_window) == 2:
            win_s, win_e = int(pref_window[0]), int(pref_window[1])
            for idx, (s, e) in enumerate(slots):
                eff_start = max(s, win_s)
                eff_end = min(e, win_e)
                if deadline_min:
                    eff_end = min(eff_end, deadline_min)
                if eff_end - eff_start >= dur:
                    start_m = eff_start
                    end_m = start_m + dur
                    norm["start_time"] = minutes_to_time(start_m)
                    norm["end_time"] = minutes_to_time(end_m)
                    norm["duration_minutes"] = dur
                    reserve_interval(start_m, min(e, end_m + buffer_min))
                    fit_found = True
                    break

        # Pass 2: Earliest available slot respecting deadline
        if not fit_found:
            for idx, (s, e) in enumerate(slots):
                effective_end = min(e, deadline_min) if deadline_min else e
                if effective_end - s >= dur:
                    start_m = s
                    end_m = s + dur
                    norm["start_time"] = minutes_to_time(start_m)
                    norm["end_time"] = minutes_to_time(end_m)
                    norm["duration_minutes"] = dur

                    next_s = min(e, end_m + buffer_min)
                    if next_s < e:
                        slots[idx] = (next_s, e)
                    else:
                        slots.pop(idx)
                    fit_found = True
                    break

        if not fit_found:
            start_m = min(23 * 60 + 40, overflow_cursor)
            end_m = min(23 * 60 + 59, start_m + dur)
            norm["start_time"] = minutes_to_time(start_m)
            norm["end_time"] = minutes_to_time(end_m)
            norm["duration_minutes"] = dur
            overflow_cursor = end_m + 5

        placed.append(norm)

    placed.sort(key=lambda x: (x["start_time"], x["end_time"]))
    return placed


# ---------------------------------------------------------------------------
# Incomprehensible Word / STT Mishearing Recovery & Gibberish Handler
# ---------------------------------------------------------------------------
STT_PHRASE_CORRECTIONS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\b(?:go|going|wanna|want\s+to)\s+dreaming\b", re.I), "go gymming"),
    (re.compile(r"\b(?:go|going)\s+(?:to\s+)?(?:jimmy|jimming|jim)\b", re.I), "go gymming"),
    (re.compile(r"\bhome\s+work\b", re.I), "homework"),
    (re.compile(r"\bwork\s+out\b", re.I), "workout"),
    (re.compile(r"\bhalf\s+an\s+hour\b", re.I), "30 minutes"),
    (re.compile(r"\ba\s+quarter\s+hour\b", re.I), "15 minutes"),
    (re.compile(r"\ban\s+hour\s+and\s+a\s+half\b", re.I), "1.5 hours"),
    (re.compile(r"\ba\s+couple\s+(?:of\s+)?hours\b", re.I), "2 hours"),
    (re.compile(r"\ban\s+hour\b", re.I), "1 hour"),
    (re.compile(r"\b(?:one|1)\s+and\s+a\s+half\s+hours?\b", re.I), "1.5 hours"),
    (re.compile(r"\btwo\s+hours?\b", re.I), "2 hours"),
    (re.compile(r"\bthree\s+hours?\b", re.I), "3 hours"),
    (re.compile(r"\bfour\s+hours?\b", re.I), "4 hours"),
    (re.compile(r"\bthirty\s+minutes?\b", re.I), "30 minutes"),
    (re.compile(r"\bforty[\s-]?five\s+minutes?\b", re.I), "45 minutes"),
    (re.compile(r"\btwenty\s+minutes?\b", re.I), "20 minutes"),
    (re.compile(r"\bfifteen\s+minutes?\b", re.I), "15 minutes"),
]

DOMAIN_VOCABULARY: tuple[str, ...] = (
    "homework", "assignment", "assignments", "calculus", "physics", "biology",
    "chemistry", "history", "algebra", "essay", "revision", "revise", "study",
    "studying", "lecture", "tutorial", "exam", "quiz", "notes", "reading",
    "gymming", "workout", "exercise", "running", "jogging", "swimming",
    "basketball", "badminton", "cycling", "stretching", "cardio", "meditate",
    "groceries", "shopping", "laundry", "cleaning", "cooking", "dentist",
    "doctor", "errand", "errands", "pharmacy", "haircut", "bank",
    "hackathon", "presentation", "slides", "project", "report", "backend",
    "frontend", "coding", "debugging", "design", "develop", "interview",
    "meeting", "standup", "email", "reply", "message", "video", "editing",
    "breakfast", "lunch", "dinner", "coffee", "relaxing", "chilling",
    "tomorrow", "evening", "afternoon", "morning", "tonight", "schedule",
    "cancel", "before", "finish", "submit", "prepare", "practice",
)

COMMON_SAFE_WORDS: set[str] = {
    "about", "actually", "after", "again", "already", "also", "always", "around",
    "back", "basically", "because", "been", "being", "better", "book", "break",
    "bring", "build", "busy", "call", "came", "cant", "chapter", "check", "class",
    "classes", "clean", "clear", "code", "come", "could", "cram", "damn", "date",
    "dead", "definitely", "desk", "didnt", "doing", "done", "dont", "down", "drained",
    "drop", "early", "easy", "edit", "else", "energy", "enough", "even", "event",
    "events", "ever", "every", "everything", "exam", "exhausted", "feel", "feeling",
    "felt", "film", "find", "fine", "first", "five", "focus", "focused", "forgot",
    "four", "free", "fresh", "fried", "friend", "friends", "from", "full", "game",
    "gaming", "gave", "give", "going", "gonna", "good", "gotta", "grab", "great",
    "group", "half", "hang", "hard", "hardest", "hate", "have", "head", "help",
    "here", "high", "home", "honestly", "hope", "horrible", "hour", "hours",
    "house", "hyped", "idea", "into", "item", "just", "keep", "kill", "kind",
    "knock", "know", "last", "late", "later", "least", "leave", "left", "less",
    "life", "lift", "light", "lighten", "like", "linear", "list", "literally",
    "little", "long", "look", "made", "make", "math", "maybe", "meal", "meet",
    "mind", "mine", "mins", "minute", "minutes", "miss", "mode", "more", "most",
    "motivated", "move", "movie", "much", "must", "myself", "need", "never",
    "next", "nice", "night", "nine", "none", "noon", "nothing", "okay", "once",
    "only", "open", "other", "over", "overwhelmed", "pack", "panic", "paper",
    "part", "pass", "past", "people", "pick", "pitch", "plan", "planning", "play",
    "please", "post", "prep", "pretty", "probably", "prof", "pumped", "push",
    "quick", "quite", "read", "ready", "really", "relax", "remind", "remove",
    "rest", "right", "room", "rough", "rush", "said", "same", "sarah", "save",
    "school", "send", "session", "seven", "shoot", "shop", "short", "should",
    "show", "sigh", "skip", "sleep", "sleepy", "slow", "small", "some", "someone",
    "something", "soon", "sort", "start", "still", "stop", "stressed", "stuff",
    "super", "sure", "swim", "sync", "take", "talk", "task", "tasks", "team",
    "tell", "test", "text", "than", "that", "their", "them", "then", "there",
    "these", "they", "thing", "things", "think", "thinking", "this", "three",
    "time", "tired", "tiring", "today", "told", "took", "totally", "train",
    "trimmed", "turn", "under", "until", "very", "wait", "wake", "walk", "wanna",
    "want", "wash", "watch", "water", "week", "well", "went", "were", "what",
    "when", "where", "which", "while", "whole", "will", "with", "wont", "work",
    "working", "worn", "would", "write", "writing", "yeah", "yesterday", "yoga",
    "your", "yourself", "zoom", "alex", "john", "mike", "lisa", "dave", "chen",
    "priya", "kevin", "emma", "ryan", "noah", "maya", "prof", "mom", "dad",
}


def _recover_incomprehensible_words(text: str) -> tuple[str, list[str]]:
    """
    Fix common STT mishearings and garbled/misspelled planning words by mapping
    unknown tokens to the most likely accurate domain word in context.
    Returns (corrected_text, list_of_correction_notes).
    """
    corrected = text
    notes: list[str] = []

    for pat, repl in STT_PHRASE_CORRECTIONS:
        if pat.search(corrected):
            before = corrected
            corrected = pat.sub(repl, corrected)
            if corrected != before:
                notes.append(f"interpreted phrase -> '{repl}'")

    # Token-level fuzzy recovery for garbled words (length >= 4, alphabetic)
    vocab_set = set(DOMAIN_VOCABULARY) | COMMON_SAFE_WORDS

    def _fix_token(match: re.Match) -> str:
        word = match.group(0)
        low = word.lower()
        if len(low) < 4 or low in vocab_set:
            return word
        # Preserve proper names (capitalized mid-sentence, e.g. "Prof Tan" or "Sarah")
        if word[0].isupper() and match.start() > 0 and corrected[match.start() - 1] == " ":
            return word
        # Check fuzzy match against domain vocabulary
        matches = difflib.get_close_matches(low, DOMAIN_VOCABULARY, n=1, cutoff=0.72)
        if matches:
            best = matches[0]
            notes.append(f"'{word}' -> '{best}'")
            return best.capitalize() if word[0].isupper() else best
        return word

    corrected = re.sub(r"\b[A-Za-z]{4,}\b", _fix_token, corrected)
    return corrected, notes


def _is_incomprehensible_gibberish(text: str) -> bool:
    """Detect pure keyboard-smash / unintelligible noise with no recognizable words."""
    tokens = re.findall(r"[A-Za-z]+", text.lower())
    if not tokens:
        return True
    known = set(DOMAIN_VOCABULARY) | COMMON_SAFE_WORDS | {
        "i", "a", "to", "do", "go", "my", "me", "in", "on", "at", "by", "or",
        "so", "if", "is", "it", "be", "we", "he", "no", "up", "of", "for",
        "and", "but", "the", "not", "all", "can", "get", "got", "run", "gym",
        "nap", "lab", "eat", "buy", "fix", "day", "now", "new", "one", "two",
        "six", "ten", "am", "pm", "ta", "ui", "ai", "cs", "hw", "kms", "kys",
    }
    recognized = sum(1 for t in tokens if t in known)
    if recognized == 0:
        return True
    # Also flag if > 70% of long tokens look like consonant-heavy keyboard smashes
    long_tokens = [t for t in tokens if len(t) >= 5]
    if long_tokens:
        smash = sum(1 for t in long_tokens if not re.search(r"[aeiouy]", t) or re.search(r"(.)\1\1\1", t))
        if smash / len(long_tokens) >= 0.7 and recognized < 2:
            return True
    return False


# ---------------------------------------------------------------------------
# Extract Wake-Up & Sleep Time Overrides from Natural Speech
# ---------------------------------------------------------------------------
def _parse_spoken_clock(raw: str) -> str | None:
    low = raw.lower().strip()
    if "midnight" in low or re.search(r"\b12(?::00)?\s*(?:am|midnight)\b", low):
        return "23:59"
    if "noon" in low:
        return "12:00"
    word_hours = {
        "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
        "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    }
    m = re.search(
        r"\b(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?|in\s+the\s+morning|at\s+night|o'?clock)?\b",
        low,
    )
    if not m:
        return None
    h_raw, min_raw, suffix = m.groups()
    h = word_hours.get(h_raw, int(h_raw) if h_raw.isdigit() else None)
    if h is None:
        return None
    mins = int(min_raw) if min_raw else 0
    suf = (suffix or "").replace(".", "").strip()
    if "pm" in suf or "night" in suf:
        if h < 12:
            h += 12
    elif "am" in suf or "morning" in suf:
        if h == 12:
            h = 0
    return f"{max(0, min(23, h)):02d}:{max(0, min(59, mins)):02d}"


def extract_wake_sleep_from_transcript(transcript: str) -> dict[str, str]:
    """Detect spoken wake-up and sleep/bedtime adjustments (e.g. 'wake up at 6:00', 'until 12 midnight and call it a day')."""
    out: dict[str, str] = {}
    wake_m = re.search(
        r"\b(?:wake\s+up|waking\s+up|get\s+up)\s+(?:at\s+|around\s+)?([a-z0-9:\.\s]{1,22}?)(?=\s+(?:and|after|then|,|\.|i\b)|$)",
        transcript,
        re.I,
    )
    if wake_m:
        parsed = _parse_spoken_clock(wake_m.group(1))
        if parsed:
            out["wake_time"] = parsed

    sleep_m = re.search(
        r"\b(?:sleep|bedtime|go\s+to\s+bed|call\s+it\s+a\s+day)\s+(?:at\s+|around\s+|by\s+)?([a-z0-9:\.\s]{1,22}?)(?=\s+(?:and|after|then|,|\.)|$)",
        transcript,
        re.I,
    )
    if sleep_m:
        parsed = _parse_spoken_clock(sleep_m.group(1))
        if parsed:
            if parsed < "04:00":
                parsed = "23:59"
            out["sleep_time"] = parsed

    if "sleep_time" not in out:
        mid_m = re.search(
            r"\b(?:until|till|to)\s+(?:12\s+)?(?:midnight|12(?::00)?\s*am)\b",
            transcript,
            re.I,
        )
        if mid_m:
            out["sleep_time"] = "23:59"
        else:
            late_sleep = re.search(
                r"\b(?:until|till)\s+(\d{1,2}(?::\d{2})?\s*(?:pm|at\s+night))\s+(?:and\s+)?(?:call\s+it\s+a\s+day|sleep|bed)\b",
                transcript,
                re.I,
            )
            if late_sleep:
                parsed = _parse_spoken_clock(late_sleep.group(1))
                if parsed:
                    out["sleep_time"] = parsed

    return out


# ---------------------------------------------------------------------------
# Upgraded Offline Semantic NLP & Intent Engine (Never creates garbage tasks!)
# ---------------------------------------------------------------------------
DISTRESS_PATTERNS = [
    re.compile(r"\b(?:kms|kys|kill\s+myself|want\s+to\s+die|wanna\s+die|self[\s-]?harm|suicid(?:e|al)|hurt\s+myself)\b", re.I),
]

NEGATED_TASK_PATTERNS = [
    re.compile(
        r"\b(?:don'?t|do\s+not|didn'?t|won'?t|no\s+longer|not\s+going\s+to|not\s+gonna)\s+"
        r"(?:need\s+to|have\s+to|want\s+to|wanna|gotta|go|do|bother)\b",
        re.I,
    ),
    re.compile(r"^\s*(?:skip|cancel|drop|remove|delete|never\s*mind)\b", re.I),
]

TIRED_KEYWORDS = [
    "tiring", "tired", "exhausted", "drain", "drained", "fried", "sleepy",
    "burnout", "burned out", "burnt out", "worn out", "no energy", "low energy",
    "fatigue", "ugh", "sigh", "rough day", "long day", "horrible day", "bad day",
    "dead tired",
]
STRESSED_KEYWORDS = [
    "stressed", "overwhelmed", "panic", "panicking", "rush", "rushing",
    "forgot", "oh shoot", "oh no", "cram", "urgent", "asap", "deadline", "anxious",
]
ENERGETIC_KEYWORDS = [
    "pumped", "excited", "motivated", "fresh", "energetic", "great", "ready",
    "focused", "productive", "hyped", "feeling good", "good mood",
]

# Patterns indicating the user wants to skip/cancel/lighten existing activities
LIGHTEN_DAY_PATTERNS = [
    r"\b(?:not\s+do|don'?t\s+(?:want\s+to\s+|wanna\s+)?do|skip|cancel|drop|clear|lighten)\b.*?\b(?:activit|task|plan|event|stuff|thing|class|meeting|schedule)",
    r"\bsome\s+activities\b.*?\bdon'?t\s+do\b",
    r"\btake\s+(?:it|today)\s+easy\b",
]

# Pure past-tense venting / commentary / emotional state — NEVER a task!
NON_TASK_COMMENTARY_PATTERNS = [
    r"^\s*(?:yesterday|last\s+night|earlier|this\s+morning)\s+was\b",
    r"^\s*i\s+(?:am|'m|was)\s+(?:feeling\s+)?(?:so\s+|quite\s+|really\s+|super\s+|very\s+)?(?:tired|exhausted|drained|stressed|overwhelmed|pumped|happy|sad|bored|burnt\s+out)\b",
    r"^\s*(?:damn|ugh|man|bro|honestly|basically|wait|um+|uh+)\s*$",
    r"^\s*i\s+(?:don'?t|do\s+not)\s+(?:want|wanna|feel\s+like)\b",
    r"^\s*(?:oh\s+no|oh\s+shoot|ugh|damn)\s+(?:my\s+)?(?:exam|quiz|test|deadline)\b",
    r"^\s*(?:and\s+)?call\s+it\s+a\s+day\s*$",
    r"^\s*(?:tomorrow\s+|today\s+)?i(?:'m|\s+am)?\s*(?:going\s+to\s+|gonna\s+)?wake\s+up\b",
]

# Genuine actionable verbs & nouns required for a clause to become a real task
ACTIONABLE_PATTERNS = re.compile(
    r"\b("
    r"gym|gymming|gyming|workout|work\s*out|exercise|run|running|jog|jogging|yoga|swim|swimming|walk|lift|train|cardio|basketball|badminton|cycling|stretching|"
    r"study|studying|revise|revision|homework|school\s*work|assignment|assignments|essay|exam|quiz|read|reading|lecture|tutorial|notes|math|physics|calculus|biology|chemistry|history|algebra|practice|prepare|"
    r"code|coding|program|build|design|develop|debug|debugging|bug|backend|frontend|hackathon|slides|presentation|pitch|report|project|write|writing|edit|editing|shoot|film|video|work|"
    r"email|reply|text|call(?!\s+it\s+a\s+day)|meet|meeting|sync|standup|interview|zoom|chat|"
    r"buy|shop|shopping|groceries|grocery|clean|cleaning|laundry|cook|cooking|meal\s*prep|errand|errands|bank|dentist|doctor|pharmacy|haircut|"
    r"lunch|dinner|breakfast|coffee|nap|rest|relax|relaxing|chill|chilling|scroll|doomscroll|fun\s+day|have\s+fun|hang\s*out|play|game|gaming|movie|watch|meditate|sleep"
    r")\b",
    re.IGNORECASE,
)


def analyze_mood_local(text: str) -> dict[str, Any]:
    lower = text.lower()
    if any(pat.search(text) for pat in DISTRESS_PATTERNS):
        return {
            "mood": "distressed",
            "energy_level": "low",
            "cues": ["high distress expression"],
            "strategy": "High distress detected — keeping schedule light and skipping harmful/venting phrases.",
        }

    tired_hits = [w for w in TIRED_KEYWORDS if w in lower]
    stressed_hits = [w for w in STRESSED_KEYWORDS if w in lower]
    energetic_hits = [w for w in ENERGETIC_KEYWORDS if w in lower]

    if tired_hits and not energetic_hits:
        return {
            "mood": "tired",
            "energy_level": "low",
            "cues": tired_hits[:4],
            "strategy": "Low energy detected — pacing with 15-min recovery buffers and lighter blocks.",
            "source": "text_analysis",
        }
    if stressed_hits:
        return {
            "mood": "stressed",
            "energy_level": "medium",
            "cues": stressed_hits[:4],
            "strategy": "Urgency detected — slotting deadline tasks first in clean focused chunks.",
            "source": "text_analysis",
        }
    if energetic_hits:
        return {
            "mood": "energetic",
            "energy_level": "high",
            "cues": energetic_hits[:4],
            "strategy": "High energy detected — tackling heaviest focus blocks in your earliest open slots.",
            "source": "text_analysis",
        }
    return {
        "mood": "neutral",
        "energy_level": "medium",
        "cues": [],
        "strategy": "Balanced pace — fitting tasks cleanly between your wake-up and sleep hours.",
        "source": "text_analysis",
    }


def _guess_category(text: str) -> str:
    lower = text.lower()
    if any(k in lower for k in ("gym", "run", "workout", "yoga", "walk", "exercise", "doctor", "dentist", "swim", "cardio", "lift")):
        return "health"
    if any(k in lower for k in ("study", "exam", "homework", "read", "lecture", "math", "physics", "biology", "revise", "essay", "calculus")):
        return "study"
    if any(k in lower for k in ("meeting", "call", "sync", "standup", "interview", "zoom")):
        return "meeting"
    if any(k in lower for k in ("work", "report", "slides", "email", "pitch", "client", "design", "build", "code", "coding", "backend", "hackathon", "video", "bug")):
        return "work"
    if any(k in lower for k in ("grocery", "groceries", "shop", "bank", "laundry", "clean", "errand", "buy")):
        return "errand"
    if any(k in lower for k in ("lunch", "dinner", "breakfast", "coffee", "nap", "break", "rest", "cook", "relax", "chill", "fun")):
        return "break"
    return "personal"


def _parse_clock_time(hour_str: str, minute_str: str | None, ampm: str | None) -> int | None:
    hour = int(hour_str)
    minute = int(minute_str) if minute_str else 0
    if ampm:
        ampm = ampm.lower()
        if ampm == "pm" and hour != 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
    elif hour < 8:
        hour += 12
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour * 60 + minute
    return None


def _strip_conversational_fillers(text: str) -> str:
    """Clean spoken filler words like 'so like', 'um', 'maybe', 'man', 'yeah definitely'."""
    cleaned = re.sub(r"\b(?:um+|uh+|erm+|hmm+|you\s+know|i\s+mean|sort\s+of|kind\s+of)\b", " ", text, flags=re.I)
    cleaned = re.sub(r"\b(?:so\s+right\s+like|so\s+like|like\s+maybe\s+like|like\s+just|just\s+like)\b", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"\b(?:like|man|bro|literally|basically|honestly|probably|maybe|yeah|yep|definitely|totally|actually)\b", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return cleaned.strip(" ,.;:-")


def _normalize_clean_title(raw_clause: str) -> str:
    """Turn messy spoken clauses into clean, concise calendar titles."""
    low = raw_clause.lower()

    # Recognize canonical casual spoken intents cleanly
    if re.search(r"\b(?:gym|gymming|gyming|work\s*out|workout)\b", low):
        if "full" in low or "hard" in low or "completely" in low:
            return "Full-on Gym Session"
        return "Gym Session"
    if re.search(r"\b(?:have\s+a\s+fun\s+day|have\s+fun|fun\s+day)\b", low):
        return "Relax & Fun Time"
    if re.search(r"\b(?:chill|relax|relaxing|take\s+a\s+break|rest)\b", low) and len(raw_clause.split()) <= 6:
        return "Rest & Recharge"
    if re.search(r"\b(?:do\s+scroll|doomscroll|scroll)\b", low):
        return "Scroll & Unwind"
    if re.search(r"\b(?:eat\s+)?breakfast\b", low) and len(raw_clause.split()) <= 6:
        return "Breakfast"
    if re.search(r"\b(?:go\s+for\s+|eat\s+|have\s+)?dinner\b", low) and len(raw_clause.split()) <= 14:
        return "Dinner"
    if re.search(r"\b(?:school\s*work|continue\s+(?:doing\s+)?work)\b", low):
        return "School Work"

    t = _strip_conversational_fillers(raw_clause)
    t = re.sub(
        r"^(?:today\s+|tomorrow\s+)?(?:i\s+)?(?:still\s+)?(?:just\s+)?(?:focus\s+on\s+)?"
        r"(?:need\s+to|want\s+to|wanna|have\s+to|gotta|must|should|go\s+to|do|complete|finish)?\s*",
        "",
        t,
        flags=re.IGNORECASE,
    )
    t = re.sub(r"\b(?:etc\.?|if i have time|today|tomorrow|later|completely|full-on)\b", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\s{2,}", " ", t).strip(" .,;:-")
    if not t:
        return ""
    return t[0].upper() + t[1:]


def _expand_compound_homework(clause: str) -> list[str]:
    m = re.search(
        r"^(.*?\b(?:homework|assignment|study|revision|notes)\b)\s+(?:for|on|in)\s+(.+)$",
        clause,
        re.I,
    )
    if m and " and " in m.group(2).lower():
        noun = re.search(r"\b(homework|assignment|study|revision|notes)\b", m.group(1), re.I)
        noun_word = noun.group(1).title() if noun else "Homework"
        subjects = [s.strip() for s in re.split(r"\s*,\s*|\s+and\s+", m.group(2)) if s.strip()]
        if len(subjects) >= 2:
            return [f"{subj.title()} {noun_word}" for subj in subjects]
    return [clause]


def _understand_and_extract_offline(
    transcript: str,
    existing_events: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    Smarter offline NLP stage:
    0. Recovers garbled / STT-misheard words to their most likely domain match,
       and gracefully rejects pure incomprehensible gibberish.
    1. Detects if user wants to skip/lighten existing activities.
    2. Splits into clauses & drops commentary/venting/negated clauses.
    3. Extracts ONLY genuine actionable tasks with clean titles & deduplication.
    """
    recovered_text, correction_notes = _recover_incomprehensible_words(transcript)
    if _is_incomprehensible_gibberish(recovered_text):
        return {
            "cleaned_intent": "Input sounded unclear or incomprehensible — please repeat what you'd like to schedule.",
            "wants_lighter_day": False,
            "suggested_events_to_drop": [],
            "tasks": [],
            "word_corrections": correction_notes,
        }

    transcript = recovered_text
    lower_full = transcript.lower()
    wants_lighter_day = any(re.search(pat, lower_full) for pat in LIGHTEN_DAY_PATTERNS)

    suggested_drops: list[str] = []
    if wants_lighter_day and existing_events:
        # Suggest lower-priority or afternoon non-break events to clear/move
        for ev in existing_events:
            if ev.get("category") != "break" and not ev.get("completed"):
                suggested_drops.append(ev["title"])
        suggested_drops = suggested_drops[:3]

    # Split transcript on natural clause boundaries (including run-on spoken transitions!)
    raw_clauses = re.split(
        r"(?:,\s*(?:and\s+)?|\band\s+after\s+that\b|\bafter\s+that\b|\band\s+after\b|\bafter\s+(?=i\s)|\bnow\s+(?:if\s+that'?ll\s+|start\s+to\s+)|\bthen\b|\band\s+also\b|\balso\b|\bbut\b|\bso\s+(?=i\s)|\bso\s+that\b|;|\n+|(?<!\d)\.(?!\d)\s*|[!\?]+)",
        transcript.strip(),
        flags=re.IGNORECASE,
    )

    # Further split "X and Y" when both sides are actionable OR when one side is a lighten/skip clause
    expanded_clauses: list[str] = []
    for cl in raw_clauses:
        cl = cl.strip(" .,;:-")
        if not cl:
            continue
        for comp in _expand_compound_homework(cl):
            and_parts = re.split(r"\s+\band\b\s+", comp, flags=re.IGNORECASE)
            if len(and_parts) > 1 and (
                sum(1 for p in and_parts if ACTIONABLE_PATTERNS.search(p)) >= 2
                or any(re.search(pat, p.lower()) for p in and_parts for pat in LIGHTEN_DAY_PATTERNS)
            ):
                expanded_clauses.extend(and_parts)
            else:
                expanded_clauses.append(comp)

    tasks: list[dict[str, Any]] = []
    seen_titles: set[str] = set()

    for raw in expanded_clauses:
        cleaned_check = _strip_conversational_fillers(raw)
        if len(cleaned_check) < 3:
            continue

        # Never turn distress / self-harm phrases into tasks
        if any(pat.search(raw) for pat in DISTRESS_PATTERNS):
            continue

        # Filter out venting / commentary / emotional reflections
        if any(re.search(pat, cleaned_check, re.IGNORECASE) for pat in NON_TASK_COMMENTARY_PATTERNS):
            continue

        # Detect explicit "skip / cancel / drop <event>" targeting an existing calendar event
        skip_match = re.search(r"\b(?:skip|cancel|drop|remove|delete)\s+(.+)", raw, flags=re.IGNORECASE)
        if skip_match:
            target_phrase = skip_match.group(1).lower()
            for ev in existing_events:
                ev_low = ev["title"].lower()
                if any(tok in ev_low for tok in re.findall(r"[a-z]{4,}", target_phrase)):
                    if ev["title"] not in suggested_drops:
                        suggested_drops.append(ev["title"])
                        wants_lighter_day = True
            continue

        # Filter out negated tasks ("don't need to go to the gym") & lighten-day clauses
        if any(pat.search(raw) for pat in NEGATED_TASK_PATTERNS):
            continue
        if any(re.search(pat, raw.lower()) for pat in LIGHTEN_DAY_PATTERNS):
            continue

        # Must contain a genuine actionable verb or activity noun!
        if not ACTIONABLE_PATTERNS.search(raw):
            continue

        part = raw
        duration = 60
        fixed = False
        start_min: int | None = None
        end_min: int | None = None
        deadline: str | None = None

        # Deadline: "before 5pm", "by 17:00", "until six o'clock", "until 12 midnight"
        dl_match = re.search(
            r"\b(?:before|by|until|till)\s+(?:all\s+the\s+way\s+)?(?:like\s+)?"
            r"(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|midnight|noon)"
            r"(?::(\d{2}))?\s*(am|pm|o'?clock|midnight)?\b",
            part,
            flags=re.IGNORECASE,
        )
        if dl_match:
            raw_dl = dl_match.group(0)
            parsed_hhmm = _parse_spoken_clock(raw_dl)
            if parsed_hhmm:
                dl_m = parse_time_to_minutes(parsed_hhmm)
                # Spoken "until six o'clock" after lunch means 18:00
                if dl_m <= 7 * 60 and "am" not in raw_dl.lower() and "morning" not in raw_dl.lower():
                    dl_m += 12 * 60
                deadline = minutes_to_time(dl_m)
                part = (part[: dl_match.start()] + part[dl_match.end() :]).strip()

        # Clock range: "from 2pm to 4pm"
        range_match = re.search(
            r"\b(?:from\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*(?:to|-)\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b",
            part,
            flags=re.IGNORECASE,
        )
        if range_match:
            h1, m1, ap1, h2, m2, ap2 = range_match.groups()
            s_m = _parse_clock_time(h1, m1, ap1 or ap2)
            e_m = _parse_clock_time(h2, m2, ap2 or ap1)
            if s_m is not None and e_m is not None and e_m > s_m:
                start_min, end_min = s_m, e_m
                duration = e_m - s_m
                fixed = True
                part = (part[: range_match.start()] + part[range_match.end() :]).strip()

        # Explicit duration: "2 hours", "1.5 hrs", "45 mins", "3 hour"
        dur_match = re.search(
            r"\b(?:for\s+)?(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m)\b",
            part,
            flags=re.IGNORECASE,
        )
        if dur_match and not fixed:
            val = float(dur_match.group(1))
            unit = dur_match.group(2).lower()
            duration = int(round(val * 60)) if unit.startswith("h") else int(round(val))
            duration = max(15, min(480, duration))
            part = (part[: dur_match.start()] + part[dur_match.end() :]).strip()
        elif not fixed:
            low = part.lower()
            if any(k in low for k in ("email", "reply", "text", "call", "message")):
                duration = 20
            elif any(k in low for k in ("grocery", "groceries", "clean", "laundry", "cook")):
                duration = 45
            elif any(k in low for k in ("nap", "coffee")):
                duration = 30

        # Single fixed time: "at 3pm"
        if not fixed:
            at_match = re.search(
                r"\b(?:at|@)\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b",
                part,
                flags=re.IGNORECASE,
            )
            if at_match:
                s_m = _parse_clock_time(*at_match.groups())
                if s_m is not None:
                    start_min = s_m
                    end_min = min(23 * 60 + 59, s_m + duration)
                    fixed = True
                    part = (part[: at_match.start()] + part[at_match.end() :]).strip()

        # Time-of-day window preference: "in the evening", "tonight", "after lunch", "in the morning"
        preferred_window: tuple[int, int] | None = None
        low_part = part.lower()
        if any(p in low_part for p in ("in the evening", "this evening", "tonight", "at night")):
            preferred_window = (18 * 60, 22 * 60)
        elif any(p in low_part for p in ("in the afternoon", "this afternoon", "after lunch")):
            preferred_window = (13 * 60 + 30, 18 * 60)
        elif any(p in low_part for p in ("in the morning", "this morning")):
            preferred_window = (8 * 60, 12 * 60 + 30)

        title = _normalize_clean_title(part)
        if not title or len(title) < 3:
            continue

        # Deduplicate repeated spoken mentions (e.g. saying "gym" twice in one ramble)
        norm_key = re.sub(r"[^a-z0-9]+", "", title.lower())
        if norm_key in seen_titles:
            continue
        seen_titles.add(norm_key)

        low_t = title.lower()
        if deadline or any(k in low_t for k in ("urgent", "submit", "exam", "slides", "hackathon", "pitch")):
            priority = "high"
        elif any(k in low_t for k in ("groceries", "clean", "laundry", "relax", "fun")):
            priority = "low"
        else:
            priority = "medium"

        tasks.append(
            {
                "temp_id": uuid.uuid4().hex[:8],
                "title": title,
                "start_time": minutes_to_time(start_min) if start_min is not None else "09:00",
                "end_time": minutes_to_time(end_min) if end_min is not None else minutes_to_time(9 * 60 + duration),
                "duration_minutes": duration,
                "category": _guess_category(title),
                "priority": priority,
                "fixed": fixed,
                "deadline": deadline,
                "preferred_window": preferred_window,
                "notes": f"Deadline {deadline}" if deadline else "",
                "source": "ai",
            }
        )

    if tasks:
        titles_str = ", ".join(t["title"] for t in tasks)
        cleaned_intent = (
            f"Focus on {titles_str}" + (" while lightening other activities." if wants_lighter_day else ".")
        )
    elif wants_lighter_day:
        cleaned_intent = "You want to lighten or skip some activities today and take it easy."
    else:
        cleaned_intent = "No specific actionable tasks were detected in that input."

    return {
        "cleaned_intent": cleaned_intent,
        "wants_lighter_day": wants_lighter_day,
        "suggested_events_to_drop": suggested_drops,
        "tasks": tasks,
        "word_corrections": correction_notes,
    }


# ---------------------------------------------------------------------------
# True Multi-Stage Gemini API Execution (Stage 2A -> Stage 2B)
# ---------------------------------------------------------------------------
def _run_gemini_pipeline(
    transcript: str,
    target_date_str: str,
    existing_events: list[dict[str, Any]],
    free_slots: list[tuple[int, int]],
    settings: dict[str, Any],
    api_key: str,
    now: datetime,
    vocal_tone_override: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """
    Runs true 2-call Gemini reasoning:
      Call 1 (Stage 2A): Process raw speech/text -> clean intent, filter out commentary/venting,
                         identify ONLY genuine tasks & any request to drop existing events.
      Call 2 (Stage 2B): Logical scheduling & realism check against existing events,
                         free slots, wake/sleep hours, and user energy.
    """
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key.strip())
    candidates = get_gemini_model_candidates()

    existing_json = json.dumps(
        [
            {
                "title": e["title"],
                "start_time": e["start_time"],
                "end_time": e["end_time"],
                "category": e.get("category", "personal"),
            }
            for e in existing_events
        ],
        indent=2,
    ) if existing_events else "None"

    slots_json = json.dumps(
        [
            {
                "start_time": minutes_to_time(s),
                "end_time": minutes_to_time(e),
                "minutes": e - s,
            }
            for s, e in free_slots
        ],
        indent=2,
    ) if free_slots else "None (awake window is completely full or already passed)"

    vocal_ctx = (
        f"Vocal tone detected directly from audio: {json.dumps(vocal_tone_override)}"
        if vocal_tone_override
        else "No audio vocal tone available — infer mood/energy from word choice."
    )

    stage2a_prompt = f"""You are Stage 2A (Intent Understanding & Task Identification) of Voice2Work AI.
The user just spoke or typed casually about their day. Raw speech often has stutters, filler words ("so like", "um"), venting about yesterday, or minor speech-to-text typos (e.g., "dreaming" when talking about "gymming").

Existing calendar events on {target_date_str}:
{existing_json}

{vocal_ctx}

User's raw input:
\"\"\"{transcript}\"\"\"

Your job:
1. Understand what the user ACTUALLY means (write a crisp 1-sentence `cleaned_intent`).
2. STRICTLY filter out venting, past-tense remarks, feelings, and filler (e.g. "yesterday was such a horrible day", "I'm so tired man", "so right like wait"). NEVER turn feelings, venting, or vague commentary into a calendar task!
3. If the user says they want to skip, cancel, or not do some existing activities today, set `wants_lighter_day=true` and list which existing events from their calendar they might want to skip/move in `suggested_events_to_drop`.
4. Extract ONLY genuine, concrete actionable tasks or activities the user wants to schedule (split multi-subject tasks like "math and physics homework" into separate tasks; merge repeated mentions of the same activity into one clean task with a concise 2-5 word title like "Full-on Gym Session" or "Relax & Fun Time").
5. If the user mentioned NO actionable activities at all, return `tasks: []`.
"""

    last_exc: Exception | None = None
    active_model = candidates[0]
    intent_parsed: Stage2AIntentSchema | None = None

    for candidate in candidates:
        try:
            resp_a = client.models.generate_content(
                model=candidate,
                contents=stage2a_prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=Stage2AIntentSchema,
                    temperature=0.2,
                ),
            )
            intent_parsed = Stage2AIntentSchema.model_validate_json(resp_a.text)
            active_model = candidate
            break
        except Exception as exc:
            last_exc = exc
            continue

    if intent_parsed is None:
        raise last_exc or RuntimeError("Gemini Stage 2A failed on all candidate models.")

    mood_dict = intent_parsed.mood_analysis.model_dump()
    if vocal_tone_override and vocal_tone_override.get("mood"):
        mood_dict.update(vocal_tone_override)

    # Short-circuit cleanly if Stage 2A found zero actionable tasks
    if not intent_parsed.tasks:
        summary = (
            f"I understood: \"{intent_parsed.cleaned_intent}\" — I didn't add any random tasks because no specific new activity was requested."
            if intent_parsed.wants_lighter_day
            else f"I didn't find any actionable tasks to schedule ({intent_parsed.cleaned_intent}). Tell me what activities you want to fit into your day!"
        )
        suggestions = []
        if intent_parsed.suggested_events_to_drop:
            suggestions.append(
                f"To lighten your day, consider moving or deleting: {', '.join(intent_parsed.suggested_events_to_drop)}."
            )
        else:
            suggestions.append("Try speaking concrete tasks like 'gym for 1 hour and math homework for 45 mins'.")

        return active_model, {
            "cleaned_intent": intent_parsed.cleaned_intent,
            "wants_lighter_day": intent_parsed.wants_lighter_day,
            "suggested_events_to_drop": intent_parsed.suggested_events_to_drop,
            "mood_analysis": mood_dict,
            "proposed_tasks": [],
            "qualitative_realistic": False,
            "ai_summary": summary,
            "suggestions": suggestions,
        }

    # Stage 2B: Logical Scheduling & Realism Reasoning
    identified_json = json.dumps([t.model_dump() for t in intent_parsed.tasks], indent=2)
    stage2b_prompt = f"""You are Stage 2B (Logical Scheduler & Realism Checker) of Voice2Work AI.
Schedule the identified tasks realistically into the user's day and check if the plan is realistic.

Context:
- Current local time: {now.strftime('%Y-%m-%d %H:%M')}
- Target planning date: {target_date_str}
- User's wake-up time: {settings.get('wake_time', '08:00')}
- User's sleep time: {settings.get('sleep_time', '22:00')}
- Preferred break buffer between tasks: {settings.get('buffer_minutes', 10)} minutes
- User's cleaned intent: {intent_parsed.cleaned_intent}
- User's mood/energy: {json.dumps(mood_dict)}
- Wants lighter day: {intent_parsed.wants_lighter_day}
- Existing events already on {target_date_str}:
{existing_json}
- Available free slots on {target_date_str}:
{slots_json}

Identified tasks to schedule:
{identified_json}

Scheduling & Realism Logic:
1. Return ONLY the NEW identified tasks listed above in `scheduled_tasks`. DO NOT include or copy the existing calendar events into `scheduled_tasks` — they are already on the calendar!
2. Never silently drop any identified task.
3. Respect `fixed=true` clock times (`requested_start`/`requested_end`) and `deadline` ("before HH:MM").
4. Place flexible tasks into the available `free_slots` without overlapping existing events, leaving at least {settings.get('buffer_minutes', 10)} min buffer (or 15 min if energy is low).
5. If the tasks do NOT fit in `free_slots` before sleep time ({settings.get('sleep_time', '22:00')}), place overflow tasks after sleep time (or at their conflicting requested time), set `qualitative_realistic=false`, explain the exact time crunch in `ai_summary`, and give up to 3 concrete rearrangement `suggestions`.
6. Also check human realism: if the user is tired/low energy and trying to cram 5+ hours of intense work, warn them gently and suggest trimming or deferring to Tomorrow.
7. If everything fits realistically, set `qualitative_realistic=true` and in `ai_summary` summarize the schedule warmly and explicitly ask: "Are you okay with adding this to your calendar?"
8. Use strictly 24-hour HH:MM format for start_time, end_time, and deadline.
"""

    resp_b = client.models.generate_content(
        model=active_model,
        contents=stage2b_prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=Stage2BScheduleSchema,
            temperature=0.2,
        ),
    )
    sched_parsed = Stage2BScheduleSchema.model_validate_json(resp_b.text)

    # Defensive guard: never allow echoed existing calendar events into proposed new tasks
    existing_sigs = {
        (str(e.get("title", "")).strip().lower(), str(e.get("start_time", "")).strip(), str(e.get("end_time", "")).strip())
        for e in existing_events
    }
    proposed_new = [
        t.model_dump()
        for t in sched_parsed.scheduled_tasks
        if (t.title.strip().lower(), t.start_time.strip(), t.end_time.strip()) not in existing_sigs
    ]

    suggestions = [s.strip() for s in sched_parsed.suggestions[:3] if s.strip()]
    if intent_parsed.wants_lighter_day and intent_parsed.suggested_events_to_drop:
        drop_tip = f"Since you want a lighter day, consider clearing or moving: {', '.join(intent_parsed.suggested_events_to_drop)}."
        if drop_tip not in suggestions:
            suggestions.insert(0, drop_tip)

    return active_model, {
        "cleaned_intent": intent_parsed.cleaned_intent,
        "wants_lighter_day": intent_parsed.wants_lighter_day,
        "suggested_events_to_drop": intent_parsed.suggested_events_to_drop,
        "mood_analysis": mood_dict,
        "proposed_tasks": proposed_new,
        "qualitative_realistic": sched_parsed.qualitative_realistic,
        "ai_summary": sched_parsed.ai_summary.strip(),
        "suggestions": suggestions[:3],
    }


# ---------------------------------------------------------------------------
# Resolve Existing Events to Cancel / Remove from Timetable
# ---------------------------------------------------------------------------
CANCEL_ALL_PATTERNS = [
    re.compile(r"\bcancel\s+(?:everything|all|the\s+whole\s+schedule|my\s+schedule|today'?s\s+schedule|today)\b", re.I),
    re.compile(r"\bclear\s+(?:everything|all|my\s+schedule|the\s+schedule|my\s+day|today)\b", re.I),
    re.compile(r"\bskip\s+(?:everything|all|today'?s\s+classes|all\s+my\s+classes)\b", re.I),
    re.compile(r"\bdrop\s+(?:everything|all)\b", re.I),
    re.compile(r"\b(?:only|just)\s+(?:want\s+to\s+|wanna\s+)?(?:do\s+|have\s+|put\s+)?(?:a\s+)?(?:gym|workout|rest|sleep|relax)\b", re.I),
    re.compile(r"\bnothing\s+(?:else\s+)?(?:except|besides|but)\b", re.I),
]


def _resolve_events_to_cancel(
    transcript: str,
    wants_lighter_day: bool,
    suggested_events_to_drop: list[str],
    existing_events: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Match AI drop suggestions or 'cancel everything' intent to actual existing calendar events."""
    if not existing_events:
        return []

    cancel_all = any(pat.search(transcript) for pat in CANCEL_ALL_PATTERNS)
    if cancel_all:
        return [
            {
                "id": ev.get("id", ""),
                "title": ev["title"],
                "start_time": ev["start_time"],
                "end_time": ev["end_time"],
                "category": ev.get("category", "personal"),
            }
            for ev in existing_events
            if ev.get("id")
        ]

    if not wants_lighter_day and not suggested_events_to_drop:
        return []

    matched: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for drop_name in suggested_events_to_drop:
        drop_low = drop_name.lower().strip()
        if not drop_low:
            continue
        for ev in existing_events:
            ev_id = ev.get("id")
            if not ev_id or ev_id in seen_ids:
                continue
            ev_low = ev["title"].lower()
            if drop_low in ev_low or ev_low in drop_low or any(
                tok in ev_low for tok in re.findall(r"[a-z]{4,}", drop_low)
            ):
                seen_ids.add(ev_id)
                matched.append(
                    {
                        "id": ev_id,
                        "title": ev["title"],
                        "start_time": ev["start_time"],
                        "end_time": ev["end_time"],
                        "category": ev.get("category", "personal"),
                    }
                )
    return matched


# ---------------------------------------------------------------------------
# Main Entry Point: generate_plan
# ---------------------------------------------------------------------------
def generate_plan(
    transcript: str,
    target_date_str: str,
    existing_events: list[dict[str, Any]],
    settings: dict[str, Any],
    gemini_api_key: str | None = None,
    vocal_tone_override: dict[str, Any] | None = None,
    now: datetime | None = None,
    plan_from_override: str | None = None,
    force_offline: bool = False,
) -> dict[str, Any]:
    """Run full AI pipeline (Gemini 2-stage reasoning -> deterministic validator) with timeout & offline fallback."""
    now = now or datetime.now()
    transcript = transcript.strip()
    if not transcript:
        raise ValueError("Please speak or type what you want to plan.")

    # Detect spoken wake-up / sleep-time adjustments and apply to effective_settings
    suggested_settings = extract_wake_sleep_from_transcript(transcript)
    effective_settings = dict(settings)
    if suggested_settings.get("wake_time"):
        effective_settings["wake_time"] = suggested_settings["wake_time"]
    if suggested_settings.get("sleep_time"):
        effective_settings["sleep_time"] = suggested_settings["sleep_time"]

    # Ensure wake < sleep
    if parse_time_to_minutes(effective_settings.get("sleep_time", "22:00")) <= parse_time_to_minutes(
        effective_settings.get("wake_time", "08:00")
    ):
        effective_settings = dict(settings)
        suggested_settings = {}

    free_slots = compute_free_slots(
        target_date_str,
        existing_events,
        effective_settings,
        now=now,
        plan_from_override=plan_from_override,
    )
    api_key = (gemini_api_key or os.environ.get("GEMINI_API_KEY", "")).strip()

    engine = "fallback"
    model_used = "offline-smart-planner"
    fallback_reason = ""
    cleaned_intent = ""
    wants_lighter_day = False
    suggested_events_to_drop: list[str] = []
    ai_summary = ""
    suggestions: list[str] = []
    mood_analysis: dict[str, Any] = vocal_tone_override or analyze_mood_local(transcript)
    proposed_tasks: list[dict[str, Any]] = []

    if not force_offline and api_key and not api_key.startswith("your_"):
        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(
            _run_gemini_pipeline,
            transcript=transcript,
            target_date_str=target_date_str,
            existing_events=existing_events,
            free_slots=free_slots,
            settings=settings,
            api_key=api_key,
            now=now,
            vocal_tone_override=vocal_tone_override,
        )
        try:
            model_used, ai_out = future.result(timeout=GEMINI_PIPELINE_TIMEOUT_SEC)
            cleaned_intent = ai_out["cleaned_intent"]
            wants_lighter_day = ai_out["wants_lighter_day"]
            suggested_events_to_drop = ai_out["suggested_events_to_drop"]
            mood_analysis = ai_out["mood_analysis"]
            proposed_tasks = ai_out["proposed_tasks"]
            ai_summary = ai_out["ai_summary"]
            suggestions = ai_out["suggestions"]
            engine = "gemini"
        except FuturesTimeoutError:
            future.cancel()
            fallback_reason = (
                f"Gemini took longer than {int(GEMINI_PIPELINE_TIMEOUT_SEC)}s — switched to fast offline smart planner."
            )
        except Exception as exc:
            fallback_reason = f"Gemini API error ({type(exc).__name__}: {str(exc)[:140]}); used offline smart planner."
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
    elif force_offline:
        fallback_reason = "Running fast offline smart planner."
    else:
        fallback_reason = "Add GEMINI_API_KEY in .env or Settings to enable Gemini AI (running offline smart planner)."

    word_corrections: list[str] = []
    if engine == "fallback":
        offline_out = _understand_and_extract_offline(transcript, existing_events)
        cleaned_intent = offline_out["cleaned_intent"]
        wants_lighter_day = offline_out["wants_lighter_day"]
        suggested_events_to_drop = offline_out["suggested_events_to_drop"]
        word_corrections = offline_out.get("word_corrections", [])
        events_to_cancel = _resolve_events_to_cancel(
            transcript, wants_lighter_day, suggested_events_to_drop, existing_events
        )
        cancel_ids = {ev["id"] for ev in events_to_cancel if ev.get("id")}
        effective_existing = [ev for ev in existing_events if ev.get("id") not in cancel_ids]
        proposed_tasks = auto_fit_tasks(
            offline_out["tasks"],
            existing_events=effective_existing,
            target_date_str=target_date_str,
            settings=effective_settings,
            mood_analysis=mood_analysis,
            now=now,
            plan_from_override=plan_from_override,
        )
    else:
        events_to_cancel = _resolve_events_to_cancel(
            transcript, wants_lighter_day, suggested_events_to_drop, existing_events
        )
        cancel_ids = {ev["id"] for ev in events_to_cancel if ev.get("id")}
        effective_existing = [ev for ev in existing_events if ev.get("id") not in cancel_ids]

    # Stage 3: Deterministic realism math validation against remaining (non-cancelled) events
    validation = validate_plan(
        proposed_items=proposed_tasks,
        existing_events=effective_existing,
        target_date_str=target_date_str,
        settings=effective_settings,
        now=now,
        plan_from_override=plan_from_override,
    )

    # Sync summary & suggestions with deterministic validation truth
    if len(validation["tasks"]) == 0:
        if not ai_summary:
            ai_summary = (
                "No actionable tasks were found in that message. "
                "Tell me what activities you'd like to schedule (for example: 'gym for 1 hour and math homework')."
            )
        if wants_lighter_day and suggested_events_to_drop:
            suggestions.insert(
                0,
                f"You mentioned wanting a lighter day — you can remove or move: {', '.join(suggested_events_to_drop)}.",
            )
    elif validation["is_realistic"]:
        if not ai_summary or engine == "fallback":
            extra = (
                f" Since you mentioned wanting a lighter day, you can also clear or move: {', '.join(suggested_events_to_drop)}."
                if wants_lighter_day and suggested_events_to_drop
                else ""
            )
            ai_summary = (
                f"This plan looks realistic! All {len(validation['tasks'])} task(s) take "
                f"{format_duration(validation['required_minutes'])} out of "
                f"{format_duration(validation['available_minutes'])} free before your "
                f"{settings.get('sleep_time', '22:00')} sleep time "
                f"({format_duration(validation['remaining_after_plan_minutes'])} breathing room).{extra} "
                "Are you okay with adding this to your calendar?"
            )
    else:
        if not ai_summary or engine == "fallback":
            ai_summary = (
                f"Hold on — this schedule isn't realistic yet. You're asking for "
                f"{format_duration(validation['required_minutes'])} with "
                f"{format_duration(validation['available_minutes'])} available before sleep "
                f"({len(validation['conflicts'])} issue(s)). Please rearrange, shorten durations, "
                "or defer overflow tasks to Tomorrow."
            )
        if not suggestions:
            suggestions = [
                "Move 1–2 lower-priority tasks to Tomorrow with the '→ Tomorrow' button.",
                "Shorten longer blocks by 15–30 minutes using the −15m button.",
                "Click '✨ Auto-Fit Into Free Slots' or adjust your wake/sleep hours.",
            ]

    validation["engine"] = engine
    validation["model"] = model_used
    validation["fallback_reason"] = fallback_reason
    validation["cleaned_intent"] = cleaned_intent
    validation["wants_lighter_day"] = wants_lighter_day
    validation["suggested_events_to_drop"] = suggested_events_to_drop
    validation["events_to_cancel"] = events_to_cancel
    validation["word_corrections"] = word_corrections
    validation["suggested_settings"] = suggested_settings
    validation["mood_analysis"] = mood_analysis
    validation["ai_summary"] = ai_summary
    validation["suggestions"] = suggestions[:3]
    return validation
