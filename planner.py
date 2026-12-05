"""
Hybrid Voice-to-Plan engine:
1. Detects mood/energy & tone from transcript text (e.g., tired, stressed, energetic).
2. Extracts actionable tasks, estimated durations, priority, and deadlines.
3. Supports optional BYOK (Bring Your Own Key) Gemini API for smarter extraction,
   with a zero-dependency local rule-based engine as the default/fallback.
4. Slots tasks into free gaps in the user's calendar while respecting energy level
   (e.g., adding rest buffers when tired, prioritizing deadlines, flagging overflow).
"""

from __future__ import annotations

import json
import re
import urllib.request
import urllib.error
from dataclasses import dataclass, asdict
from typing import Any


DAY_START_MIN = 8 * 60   # 08:00
DAY_END_MIN = 22 * 60    # 22:00


def hhmm_to_min(hhmm: str) -> int:
    h, m = hhmm.strip().split(":")
    return int(h) * 60 + int(m)


def min_to_hhmm(minutes: int) -> str:
    h = minutes // 60
    m = minutes % 60
    return f"{h:02d}:{m:02d}"


# ---------------------------------------------------------------------------
# 1. Local Rule-Based Mood / Intonation Analyzer
# ---------------------------------------------------------------------------
TIRED_KEYWORDS = [
    "tiring", "tired", "exhausted", "drain", "drained", "fried", "sleepy",
    "burnout", "burned out", "burnt out", "worn out", "no energy", "low energy",
    "dead", "fatigue", "ugh", "damn", "damm", "sigh", "rough day", "long day",
]
STRESSED_KEYWORDS = [
    "stressed", "overwhelmed", "panic", "panicking", "rush", "rushing",
    "forgot", "oh shoot", "oh no", "cram", "cramming", "urgent", "asap",
    "deadline", "freaking out", "anxious",
]
ENERGETIC_KEYWORDS = [
    "pumped", "excited", "motivated", "fresh", "energetic", "great", "ready",
    "focused", "productive", "hyped", "feeling good", "good mood",
]


def analyze_mood_local(text: str) -> dict[str, Any]:
    lower = text.lower()
    tired_hits = [w for w in TIRED_KEYWORDS if w in lower]
    stressed_hits = [w for w in STRESSED_KEYWORDS if w in lower]
    energetic_hits = [w for w in ENERGETIC_KEYWORDS if w in lower]

    if tired_hits and not energetic_hits:
        return {
            "mood": "tired",
            "energy_level": "low",
            "cues": tired_hits,
            "strategy": "Low energy detected — adding 15-min rest buffers between tasks and avoiding marathon blocks.",
        }
    if stressed_hits:
        return {
            "mood": "stressed",
            "energy_level": "medium",
            "cues": stressed_hits,
            "strategy": "Urgency/stress detected — prioritizing deadline tasks first and breaking work into clear chunks.",
        }
    if energetic_hits:
        return {
            "mood": "energetic",
            "energy_level": "high",
            "cues": energetic_hits,
            "strategy": "High energy detected — scheduling the heaviest focus task in your earliest open block.",
        }
    return {
        "mood": "neutral",
        "energy_level": "medium",
        "cues": [],
        "strategy": "Balanced pace — fitting tasks cleanly into available calendar gaps.",
    }


# ---------------------------------------------------------------------------
# 2. Local Rule-Based Task Extractor
# ---------------------------------------------------------------------------
DURATION_HINTS = {
    "email": 15,
    "reply": 15,
    "text": 15,
    "call": 20,
    "message": 15,
    "groceries": 45,
    "shop": 45,
    "buy": 30,
    "clean": 45,
    "laundry": 30,
    "gym": 60,
    "workout": 60,
    "run": 45,
    "exercise": 45,
    "homework": 60,
    "assignment": 60,
    "study": 60,
    "revise": 60,
    "slides": 60,
    "presentation": 60,
    "report": 60,
    "essay": 90,
    "code": 60,
    "coding": 60,
    "bug": 45,
    "video": 60,
    "edit": 60,
    "read": 45,
}

# Filler / lead-in phrases to strip from the beginning of a task clause
LEAD_IN_PATTERNS = [
    r"^(?:today\s+)?i\s+(?:still\s+)?(?:need\s+to|have\s+to|gotta|got\s+to|must|should|want\s+to|wanna)\s+",
    r"^(?:also\s+)?(?:need\s+to|have\s+to|gotta|must|should|want\s+to|wanna)\s+",
    r"^(?:oh\s+shoot|oh\s+no|damn|damm|ugh|so|like|and|but|also|maybe|probably|hopefully|still)\s+",
    r"^i\s+totally\s+forgot\s+(?:that\s+)?i\s+(?:have\s+to|need\s+to)\s+",
]


def _parse_explicit_duration(clause: str) -> int | None:
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\b", clause, re.I)
    if m:
        return max(15, int(round(float(m.group(1)) * 60)))
    m = re.search(r"(\d+)\s*(?:minutes?|mins?)\b", clause, re.I)
    if m:
        return max(15, int(m.group(1)))
    return None


def _parse_deadline(clause: str) -> str | None:
    # Matches "before 5pm", "by 5:30 pm", "by 17:00", "before 3"
    m = re.search(
        r"\b(?:before|by|until)\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b",
        clause,
        re.I,
    )
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    ampm = (m.group(3) or "").lower()
    if ampm == "pm" and hour < 12:
        hour += 12
    elif ampm == "am" and hour == 12:
        hour = 0
    elif not ampm and hour < 8:
        hour += 12
    hour = min(23, max(0, hour))
    return f"{hour:02d}:{minute:02d}"


def _clean_clause(raw: str) -> str:
    text = raw.strip(" .,!?;:-")
    # Iteratively strip lead-in filler phrases
    for _ in range(4):
        prev = text
        for pat in LEAD_IN_PATTERNS:
            text = re.sub(pat, "", text, flags=re.I).strip(" ,")
        if text == prev:
            break
    # Remove trailing filler like "etc", "today", "later if i have time"
    text = re.sub(r"\b(?:etc\.?|if i have time|today)\b", "", text, flags=re.I).strip(" .,")
    return text


def _expand_compound_homework(clause: str) -> list[str]:
    """
    Expand phrases like 'do my homework for math and physics' or
    'finish my math and physics homework' into separate actionable tasks.
    """
    # Pattern A: "do my homework for math and physics"
    m = re.search(
        r"^(.*?\b(?:homework|assignment|study|revision|notes|quiz|exam)\b)\s+(?:for|on|in)\s+(.+)$",
        clause,
        re.I,
    )
    if m and " and " in m.group(2).lower():
        base = m.group(1).strip()
        subjects = [s.strip() for s in re.split(r"\s*,\s*|\s+and\s+", m.group(2)) if s.strip()]
        if len(subjects) >= 2:
            return [f"{base} ({subj})" for subj in subjects]

    # Pattern B: "finish my math and physics homework"
    m2 = re.search(
        r"^(?:do|finish|complete|work on)?\s*(?:my\s+)?([a-zA-Z0-9\s]+?\s+and\s+[a-zA-Z0-9\s]+?)\s+(homework|assignments?|studying|revision|readings?)\b(.*)$",
        clause,
        re.I,
    )
    if m2:
        subjects = [s.strip() for s in re.split(r"\s*,\s*|\s+and\s+", m2.group(1)) if s.strip()]
        noun = m2.group(2).strip()
        tail = m2.group(3).strip()
        if len(subjects) >= 2:
            return [f"{subj.title()} {noun} {tail}".strip() for subj in subjects]

    return [clause]


def extract_tasks_local(text: str) -> list[dict[str, Any]]:
    # Split on sentence boundaries (avoiding decimals like 1.5), "but", "then", "also"
    raw_segments = re.split(r"(?<!\d)\.(?!\d)|[!\?\n]+|\b(?:but|then|also)\b", text, flags=re.I)

    action_pattern = re.compile(
        r"\b(need|have to|gotta|got to|must|should|want|wanna|finish|do|submit|email|reply|buy|clean|study|edit|gym|workout|call|read|write|prepare|make|homework|assignment|project|slides|report|bug|code|revise|knock out)\b",
        re.I,
    )

    candidates: list[str] = []
    for seg in raw_segments:
        seg = seg.strip(" ,;")
        if not seg or not action_pattern.search(seg):
            continue

        # Split comma-separated lists if they look like multiple tasks
        sub_parts = [p.strip() for p in re.split(r",(?=\s*(?:and\s+)?(?:to\s+)?[a-z])", seg, flags=re.I) if p.strip()]
        for part in sub_parts:
            if not action_pattern.search(part):
                continue
            cleaned = _clean_clause(part)
            if not cleaned or len(cleaned) < 4 or cleaned.lower() in {"and", "or", "so", "but", "also"}:
                continue

            # Expand compound "math and physics homework" first
            expanded = _expand_compound_homework(cleaned)
            for item in expanded:
                # If still contains " and " connecting two distinct verbs, split it
                verb_split = re.split(
                    r"\s+and\s+(?=(?:to\s+)?(?:do|finish|submit|email|reply|buy|clean|study|revise|edit|hit|go|call|read|write|prepare|make|check|work|knock)\b)",
                    item,
                    flags=re.I,
                )
                for v in verb_split:
                    v_clean = _clean_clause(v)
                    if len(v_clean) >= 4 and v_clean.lower() not in {"and", "or", "so", "but", "also"}:
                        candidates.append(v_clean)

    if not candidates and text.strip():
        candidates = [_clean_clause(text) or text.strip()[:80]]

    tasks: list[dict[str, Any]] = []
    for idx, clause in enumerate(candidates, start=1):
        lower = clause.lower()
        duration = _parse_explicit_duration(clause)
        if duration is None:
            duration = 45  # sensible default
            for kw, mins in DURATION_HINTS.items():
                if kw in lower:
                    duration = mins
                    break

        deadline = _parse_deadline(clause)

        # Priority heuristic
        if deadline or any(w in lower for w in ["urgent", "asap", "submit", "deadline", "forgot", "hardest", "exam"]):
            priority = "high"
        elif any(w in lower for w in ["maybe", "later", "groceries", "clean", "optional"]):
            priority = "low"
        else:
            priority = "medium"

        # Capitalize nicely
        title = clause[0].upper() + clause[1:] if clause else f"Task {idx}"

        tasks.append({
            "id": f"task_{idx}",
            "title": title,
            "duration_min": duration,
            "priority": priority,
            "deadline": deadline,  # "HH:MM" or None
            "effort": "high" if duration >= 60 else ("low" if duration <= 25 else "medium"),
        })

    return tasks


# ---------------------------------------------------------------------------
# 3. Optional BYOK Gemini API Extraction (user provides their own API key)
# ---------------------------------------------------------------------------
def analyze_with_gemini(text: str, api_key: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-2.5-flash:generateContent?key={api_key.strip()}"
    )
    prompt = f"""
You are a voice-to-action-plan assistant. Analyze the user's spoken transcript below.
Extract:
1. Their mood/intonation from word choice ("tired", "stressed", "energetic", or "neutral"),
   energy_level ("low", "medium", or "high"), cues (list of words), and a short 1-sentence scheduling strategy.
2. Concrete actionable tasks mentioned. Split multi-subject tasks (e.g., "math and physics homework" -> two tasks).
   Estimate duration_min (integer: 15, 20, 30, 45, 60, 90, 120), priority ("high", "medium", "low"),
   deadline ("HH:MM" in 24h format or null), and effort ("low", "medium", "high").

Return ONLY valid JSON with this exact schema:
{{
  "mood_analysis": {{
    "mood": "tired|stressed|energetic|neutral",
    "energy_level": "low|medium|high",
    "cues": ["..."],
    "strategy": "..."
  }},
  "tasks": [
    {{
      "title": "...",
      "duration_min": 45,
      "priority": "high|medium|low",
      "deadline": "17:00 or null",
      "effort": "low|medium|high"
    }}
  ]
}}

Transcript:
\"\"\"{text}\"\"\"
""".strip()

    body = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
    parsed = json.loads(raw_text)

    mood_analysis = parsed.get("mood_analysis", analyze_mood_local(text))
    raw_tasks = parsed.get("tasks", [])
    tasks = []
    for i, t in enumerate(raw_tasks, start=1):
        deadline = t.get("deadline")
        if deadline in ("null", "", "None"):
            deadline = None
        tasks.append({
            "id": f"task_{i}",
            "title": str(t.get("title", f"Task {i}")).strip(),
            "duration_min": max(15, int(t.get("duration_min", 45))),
            "priority": t.get("priority", "medium"),
            "deadline": deadline,
            "effort": t.get("effort", "medium"),
        })

    return mood_analysis, tasks


# ---------------------------------------------------------------------------
# 4. Calendar Gap-Finder & Energy-Aware Scheduler
# ---------------------------------------------------------------------------
def compute_free_slots(
    events: list[dict[str, Any]],
    day_start: int = DAY_START_MIN,
    day_end: int = DAY_END_MIN,
) -> list[list[int]]:
    busy = []
    for ev in events:
        s = max(day_start, hhmm_to_min(ev["start"]))
        e = min(day_end, hhmm_to_min(ev["end"]))
        if e > s:
            busy.append([s, e])
    busy.sort(key=lambda x: x[0])

    # Merge overlapping busy blocks
    merged: list[list[int]] = []
    for s, e in busy:
        if not merged or s > merged[-1][1]:
            merged.append([s, e])
        else:
            merged[-1][1] = max(merged[-1][1], e)

    free: list[list[int]] = []
    cursor = day_start
    for s, e in merged:
        if s > cursor:
            free.append([cursor, s])
        cursor = max(cursor, e)
    if cursor < day_end:
        free.append([cursor, day_end])
    return free


def schedule_tasks_on_calendar(
    tasks: list[dict[str, Any]],
    mood_analysis: dict[str, Any],
    calendar_events: list[dict[str, Any]],
    current_time_hhmm: str = "09:00",
) -> dict[str, Any]:
    energy = mood_analysis.get("energy_level", "medium")
    # Add rest buffer between scheduled tasks when user is tired
    buffer_min = 15 if energy == "low" else (10 if energy == "medium" else 0)

    start_cursor = max(DAY_START_MIN, hhmm_to_min(current_time_hhmm))
    free_slots = compute_free_slots(calendar_events, day_start=start_cursor, day_end=DAY_END_MIN)

    # Sort tasks:
    # 1. Deadlines first (earliest deadline first)
    # 2. Priority (high > medium > low)
    # 3. If high energy -> heaviest tasks first; if low energy -> lighter/shorter tasks first
    priority_rank = {"high": 0, "medium": 1, "low": 2}

    def sort_key(t: dict[str, Any]):
        dl = hhmm_to_min(t["deadline"]) if t.get("deadline") else 9999
        pr = priority_rank.get(t.get("priority", "medium"), 1)
        dur = t.get("duration_min", 45)
        dur_order = -dur if energy == "high" else dur
        return (0 if t.get("deadline") else 1, dl, pr, dur_order)

    ordered_tasks = sorted(tasks, key=sort_key)

    scheduled: list[dict[str, Any]] = []
    unscheduled: list[dict[str, Any]] = []

    for task in ordered_tasks:
        dur = task["duration_min"]
        # If low energy and task is >= 60m, cap block nicely or keep note
        deadline_min = hhmm_to_min(task["deadline"]) if task.get("deadline") else None

        placed = False
        for i, slot in enumerate(free_slots):
            slot_start, slot_end = slot
            effective_end = min(slot_end, deadline_min) if deadline_min else slot_end
            if effective_end - slot_start >= dur:
                task_start = slot_start
                task_end = task_start + dur

                reason_parts = []
                if task.get("deadline"):
                    reason_parts.append(f"before {task['deadline']} deadline")
                if energy == "low":
                    reason_parts.append("paced with 15-min recovery buffer")
                elif energy == "high":
                    reason_parts.append("slotted early for peak focus")
                else:
                    reason_parts.append("fits cleanly in open gap")

                scheduled.append({
                    **task,
                    "start": min_to_hhmm(task_start),
                    "end": min_to_hhmm(task_end),
                    "type": "planned_task",
                    "reason": "; ".join(reason_parts),
                })

                # Advance the free slot (including optional rest buffer)
                next_free_start = task_end + buffer_min
                if next_free_start < slot_end:
                    free_slots[i] = [next_free_start, slot_end]
                else:
                    free_slots.pop(i)
                placed = True
                break

        if not placed:
            unscheduled.append({
                **task,
                "reason": (
                    f"No {dur}-min slot available before {task['deadline']}."
                    if task.get("deadline")
                    else f"Not enough free time left today ({dur} min needed) — consider moving to tomorrow."
                ),
            })

    # Combine fixed calendar events + newly planned tasks into one chronological timeline
    combined_timeline = [
        {**ev, "type": "fixed_event"} for ev in calendar_events
    ] + scheduled
    combined_timeline.sort(key=lambda x: hhmm_to_min(x["start"]))

    # Realism evaluation
    total_free_before = sum(
        e - s for s, e in compute_free_slots(calendar_events, day_start=start_cursor, day_end=DAY_END_MIN)
    )
    total_requested_min = sum(t.get("duration_min", 45) for t in tasks)
    total_buffer_min = buffer_min * max(0, len(tasks) - 1)
    total_needed_min = total_requested_min + total_buffer_min
    unscheduled_min = sum(t.get("duration_min", 45) for t in unscheduled)
    is_realistic = len(unscheduled) == 0 and len(tasks) > 0
    utilization_pct = (
        min(100, round((total_requested_min / total_free_before) * 100))
        if total_free_before > 0
        else (100 if total_requested_min > 0 else 0)
    )

    if len(tasks) == 0:
        realism_summary = "No actionable tasks were detected. Try describing what you need to get done."
    elif is_realistic:
        if utilization_pct >= 85:
            realism_summary = (
                f"Realistic, though tight ({utilization_pct}% of your free time used). "
                "Ready to add to your calendar!"
            )
        else:
            realism_summary = (
                f"Realistic! All {len(scheduled)} task(s) fit comfortably into your open slots "
                f"({total_requested_min} min needed out of {total_free_before} min free)."
            )
    else:
        deficit = max(unscheduled_min, total_needed_min - total_free_before)
        realism_summary = (
            f"Not realistic as-is — {len(unscheduled)} task(s) ({unscheduled_min} min) can't fit "
            f"in the remaining open slots (~{deficit} min short). "
            "Rearrange your tasks, shorten durations, push overflow to Tomorrow, or free up an existing event."
        )

    return {
        "is_realistic": is_realistic,
        "realism_summary": realism_summary,
        "stats": {
            "total_free_min": total_free_before,
            "total_requested_min": total_requested_min,
            "unscheduled_min": unscheduled_min,
            "utilization_pct": utilization_pct,
            "buffer_min": buffer_min,
        },
        "scheduled_tasks": scheduled,
        "unscheduled_tasks": unscheduled,
        "combined_timeline": combined_timeline,
        "remaining_free_slots": [
            {"start": min_to_hhmm(s), "end": min_to_hhmm(e), "duration_min": e - s}
            for s, e in free_slots
        ],
    }


def generate_action_plan(
    transcript: str,
    calendar_events: list[dict[str, Any]],
    current_time_hhmm: str = "09:00",
    gemini_api_key: str | None = None,
    vocal_tone_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    engine_used = "local_rules"
    gemini_warning = None

    if gemini_api_key and gemini_api_key.strip():
        try:
            mood_analysis, tasks = analyze_with_gemini(transcript, gemini_api_key)
            engine_used = "gemini_byok"
        except Exception as exc:
            gemini_warning = f"Gemini API call failed ({exc}); fell back to local rule engine."
            mood_analysis = analyze_mood_local(transcript)
            tasks = extract_tasks_local(transcript)
    else:
        mood_analysis = analyze_mood_local(transcript)
        tasks = extract_tasks_local(transcript)

    # Prefer real vocal tone detected from audio when available
    if vocal_tone_override and isinstance(vocal_tone_override, dict) and vocal_tone_override.get("mood"):
        mood_analysis = {
            **mood_analysis,
            **vocal_tone_override,
            "source": "audio_intonation",
        }

    schedule_result = schedule_tasks_on_calendar(
        tasks=tasks,
        mood_analysis=mood_analysis,
        calendar_events=calendar_events,
        current_time_hhmm=current_time_hhmm,
    )

    return {
        "engine_used": engine_used,
        "warning": gemini_warning,
        "mood_analysis": mood_analysis,
        "extracted_tasks": tasks,
        **schedule_result,
    }
