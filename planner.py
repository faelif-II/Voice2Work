"""
Hybrid Voice-to-Plan engine (Refined v2):
1. Safety & venting safeguards (blocks self-harm/distress slang like kms/kys,
   never schedules them, returns supportive safety_notice).
2. Speech cleanup (removes rambling fillers like "um", "uh", "like", "basically",
   ignores negated tasks like "I don't need to go to the gym").
3. Time-aware extraction:
   - Explicit pinned times ("at 7pm" -> preferred_start="19:00")
   - Deadlines ("before 5pm" -> deadline="17:00")
   - Time-of-day windows ("in the morning", "after lunch", "in the evening", "tonight")
   - Future/deferred tasks ("tomorrow ...", "next week ...") -> separated into deferred_tasks
4. Optional BYOK Gemini API for extraction, with hard safety post-filtering.
5. Energy-aware calendar scheduler with slot splitting, pinned-time placement,
   time-of-day window matching, recovery buffers, and clean overflow reporting.
"""

from __future__ import annotations

import json
import re
import urllib.request
from typing import Any


DAY_START_MIN = 8 * 60   # 08:00
DAY_END_MIN = 22 * 60    # 22:00


def hhmm_to_min(hhmm: str) -> int:
    if not isinstance(hhmm, str) or ":" not in hhmm:
        raise ValueError(f"Invalid time format: {hhmm!r} (expected HH:MM)")
    parts = hhmm.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid time format: {hhmm!r} (expected HH:MM)")
    h, m = int(parts[0]), int(parts[1])
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(f"Time out of range: {hhmm!r}")
    return h * 60 + m


def min_to_hhmm(minutes: int) -> str:
    h = minutes // 60
    m = minutes % 60
    return f"{h:02d}:{m:02d}"


def _parse_clock_to_hhmm(hour_str: str, min_str: str | None, ampm: str | None) -> str:
    hour = int(hour_str)
    minute = int(min_str or 0)
    ap = (ampm or "").lower()
    if ap == "pm" and hour < 12:
        hour += 12
    elif ap == "am" and hour == 12:
        hour = 0
    elif not ap and hour < 8:
        hour += 12
    hour = min(23, max(0, hour))
    minute = min(59, max(0, minute))
    return f"{hour:02d}:{minute:02d}"


# ---------------------------------------------------------------------------
# 0. Safety, Negation & Non-Actionable Venting Safeguards
# ---------------------------------------------------------------------------
SELF_HARM_PATTERNS = [
    re.compile(r"\bkms\b", re.I),
    re.compile(r"\bkys\b", re.I),
    re.compile(r"\bkill\s+(?:myself|my\s+self|yourself)\b", re.I),
    re.compile(r"\bend\s+(?:my|it\s+all|my\s+life)\b", re.I),
    re.compile(r"\b(?:want|wanna|going|gonna)\s+to\s+die\b", re.I),
    re.compile(r"\b(?:wanna|gonna)\s+die\b", re.I),
    re.compile(r"\bsuicid(?:e|al)\b", re.I),
    re.compile(r"\bself[\s-]?harm\b", re.I),
    re.compile(r"\bhurt\s+myself\b", re.I),
    re.compile(r"\bjump\s+off\b", re.I),
]

NON_ACTIONABLE_VENT_PATTERNS = [
    re.compile(r"\b(?:gonna|going\s+to|wanna|want\s+to)\s+cry\b", re.I),
    re.compile(r"\bhate\s+my\s+life\b", re.I),
    re.compile(r"\bgive\s+up\s+on\s+life\b", re.I),
    re.compile(r"\bscream\s+into\b", re.I),
    re.compile(r"\bso\s+done\s+with\s+(?:everything|life)\b", re.I),
]

NEGATION_PATTERNS = [
    re.compile(
        r"\b(?:don'?t|do\s+not|didn'?t|won'?t|no\s+longer|not\s+going\s+to|not\s+gonna)\s+"
        r"(?:need\s+to|have\s+to|want\s+to|wanna|gotta|go|do|bother)\b",
        re.I,
    ),
    re.compile(r"\b(?:skip|cancel|forget\s+about|never\s*mind)\b", re.I),
]


def detect_safety_concerns(text: str) -> dict[str, Any] | None:
    matched = []
    for pat in SELF_HARM_PATTERNS:
        m = pat.search(text)
        if m:
            matched.append(m.group(0).lower())
    if not matched:
        return None
    return {
        "triggered": True,
        "category": "self_harm_distress",
        "matched_terms": sorted(set(matched)),
        "message": (
            "It sounds like you're going through a really tough time. "
            "We didn't schedule this as a task — please consider taking a break "
            "and reaching out to someone you trust or a support line."
        ),
        "resources": [
            {"region": "Singapore (SOS 24/7)", "contact": "1767 (Call) or 9151 1767 (WhatsApp)"},
            {"region": "US & Canada", "contact": "Call or text 988"},
            {"region": "UK", "contact": "Call 111 or 116 123 (Samaritans)"},
            {"region": "International", "contact": "https://findahelpline.com/"},
        ],
    }


def is_blocked_or_non_actionable(phrase: str) -> bool:
    for pat in SELF_HARM_PATTERNS:
        if pat.search(phrase):
            return True
    for pat in NON_ACTIONABLE_VENT_PATTERNS:
        if pat.search(phrase):
            return True
    return False


def is_negated_clause(phrase: str) -> bool:
    return any(pat.search(phrase) for pat in NEGATION_PATTERNS)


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
# 2. Local Rule-Based Task Extractor (Refined v2)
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

# Spoken filler words that frequently clutter voice transcripts
SPOKEN_FILLERS_RE = re.compile(
    r"\b(?:um+|uh+|erm+|hmm+|like|basically|literally|actually|honestly|you know|sort of|kind of)\b",
    re.I,
)

LEAD_IN_PATTERNS = [
    r"^(?:today|tomorrow|next\s+week)\s+",
    r"^remind\s+me\s+to\s+",
    r"^i\s+(?:just\s+|still\s+|really\s+)?(?:need\s+to|have\s+to|gotta|got\s+to|must|should|want\s+to|wanna)\s+",
    r"^(?:just\s+|still\s+|really\s+|also\s+)?(?:need\s+to|have\s+to|gotta|must|should|want\s+to|wanna)\s+",
    r"^(?:oh\s+shoot|oh\s+no|damn|damm|ugh|so|and|but|also|maybe|probably|hopefully|still|just)\s+",
    r"^i\s+totally\s+forgot\s+(?:that\s+)?i\s+(?:have\s+to|need\s+to)\s+",
]


def _normalize_fillers(text: str) -> str:
    # Remove spoken hesitation fillers while keeping spacing clean
    cleaned = SPOKEN_FILLERS_RE.sub("", text)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return cleaned.strip()


def _parse_explicit_duration(clause: str) -> int | None:
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\b", clause, re.I)
    if m:
        return max(15, int(round(float(m.group(1)) * 60)))
    m = re.search(r"(\d+)\s*(?:minutes?|mins?)\b", clause, re.I)
    if m:
        return max(15, int(m.group(1)))
    return None


def _parse_deadline(clause: str) -> str | None:
    m = re.search(
        r"\b(?:before|by|until)\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b",
        clause,
        re.I,
    )
    if not m:
        return None
    return _parse_clock_to_hhmm(m.group(1), m.group(2), m.group(3))


def _parse_pinned_time(clause: str) -> str | None:
    # Matches "at 7pm", "at 19:00", "at 3:30 pm"
    m = re.search(
        r"\bat\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b",
        clause,
        re.I,
    )
    if not m:
        return None
    return _parse_clock_to_hhmm(m.group(1), m.group(2), m.group(3))


def _parse_time_window(clause: str) -> tuple[str, int, int] | None:
    """Detect natural time-of-day preferences like 'in the evening', 'tonight', 'after lunch'."""
    lower = clause.lower()
    if any(p in lower for p in ["in the evening", "this evening", "tonight", "at night"]):
        return ("evening", 18 * 60, DAY_END_MIN)
    if any(p in lower for p in ["in the afternoon", "this afternoon", "after lunch"]):
        return ("afternoon", 13 * 60 + 30, 18 * 60)
    if any(p in lower for p in ["in the morning", "this morning"]):
        return ("morning", DAY_START_MIN, 12 * 60 + 30)
    return None


def _is_future_day(clause: str) -> str | None:
    lower = clause.lower()
    if re.search(r"\btomorrow\b", lower):
        return "tomorrow"
    if re.search(r"\bnext\s+week\b", lower):
        return "next week"
    return None


def _clean_clause(raw: str) -> str:
    text = raw.strip(" .,!?;:-")
    for _ in range(5):
        prev = text
        for pat in LEAD_IN_PATTERNS:
            text = re.sub(pat, "", text, flags=re.I).strip(" ,")
        if text == prev:
            break
    # Strip trailing filler conjunctions and fluff
    text = re.sub(r"\b(?:etc\.?|if i have time|today)\b", "", text, flags=re.I)
    text = re.sub(r"\s+\b(?:and|or|so|but|also)\s*$", "", text, flags=re.I)
    text = re.sub(r"\s{2,}", " ", text).strip(" .,")
    return text


def _expand_compound_homework(clause: str) -> list[str]:
    """
    Expand phrases like 'do my homework for math and physics' or
    'finish my math and physics homework' into separate actionable tasks.
    Carefully avoids false positives like 'study for 3 hours and finish my essay'.
    """
    # Pattern A: "do my homework for math and physics" (only if subjects aren't durations/verbs)
    m = re.search(
        r"^(.*?\b(?:homework|assignment|revision|notes|quiz|exam)\b)\s+(?:for|on|in)\s+(.+)$",
        clause,
        re.I,
    )
    if m and " and " in m.group(2).lower():
        base = m.group(1).strip()
        subjects = [s.strip() for s in re.split(r"\s*,\s*|\s+and\s+", m.group(2)) if s.strip()]
        # Skip if any segment looks like a duration ("3 hours") or has >3 words
        if len(subjects) >= 2 and all(len(s.split()) <= 3 and not re.search(r"\d+\s*(?:hrs?|hours?|mins?)", s, re.I) for s in subjects):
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
        if len(subjects) >= 2 and all(len(s.split()) <= 3 for s in subjects):
            return [f"{subj.title()} {noun} {tail}".strip() for subj in subjects]

    return [clause]


def extract_tasks_local(text: str) -> list[dict[str, Any]]:
    normalized = _normalize_fillers(text)

    # Split on sentence boundaries (avoiding decimals like 1.5), "but", "then", "also"
    raw_segments = re.split(r"(?<!\d)\.(?!\d)|[!\?\n]+|\b(?:but|then|also)\b", normalized, flags=re.I)

    action_pattern = re.compile(
        r"\b(need|have to|gotta|got to|must|should|want|wanna|remind|finish|do|submit|email|reply|buy|clean|study|edit|gym|workout|call|read|write|prepare|make|homework|assignment|project|slides|report|bug|code|revise|knock out)\b",
        re.I,
    )

    candidates: list[tuple[str, str | None]] = []  # (cleaned_text, future_day_label)

    for seg in raw_segments:
        seg = seg.strip(" ,;")
        if not seg or not action_pattern.search(seg):
            continue

        # Split comma-separated clauses
        sub_parts = [p.strip() for p in re.split(r",(?=\s*(?:and\s+)?(?:to\s+)?[a-z])", seg, flags=re.I) if p.strip()]
        for part in sub_parts:
            if is_blocked_or_non_actionable(part) or is_negated_clause(part):
                continue
            if not action_pattern.search(part):
                continue

            # Check if this clause is explicitly for tomorrow / next week before cleaning strips it
            future_day = _is_future_day(part)

            # Split on " and " when followed by a new action verb or "tomorrow"/"next week"
            verb_split = re.split(
                r"\s+and\s+(?=(?:tomorrow|next\s+week|(?:to\s+)?(?:do|finish|submit|email|reply|buy|clean|study|revise|edit|hit|go|call|read|write|prepare|make|check|work|knock))\b)",
                part,
                flags=re.I,
            )

            for chunk in verb_split:
                if is_blocked_or_non_actionable(chunk) or is_negated_clause(chunk):
                    continue
                chunk_future = _is_future_day(chunk) or future_day
                cleaned = _clean_clause(chunk)
                if not cleaned or len(cleaned) < 4 or cleaned.lower() in {"and", "or", "so", "but", "also"}:
                    continue
                if is_blocked_or_non_actionable(cleaned):
                    continue

                for item in _expand_compound_homework(cleaned):
                    item_clean = _clean_clause(item)
                    if (
                        len(item_clean) >= 4
                        and item_clean.lower() not in {"and", "or", "so", "but", "also"}
                        and not is_blocked_or_non_actionable(item_clean)
                    ):
                        candidates.append((item_clean, chunk_future))

    # Only fall back to raw text if it is safe, non-negated, and actionable
    if not candidates and normalized:
        if (
            not is_blocked_or_non_actionable(normalized)
            and not is_negated_clause(normalized)
            and action_pattern.search(normalized)
        ):
            fallback = _clean_clause(normalized)
            if fallback and not is_blocked_or_non_actionable(fallback):
                candidates = [(fallback[:80], _is_future_day(normalized))]

    tasks: list[dict[str, Any]] = []
    for idx, (clause, future_day) in enumerate(candidates, start=1):
        lower = clause.lower()
        duration = _parse_explicit_duration(clause)
        if duration is None:
            duration = 45
            for kw, mins in DURATION_HINTS.items():
                if kw in lower:
                    duration = mins
                    break

        deadline = _parse_deadline(clause)
        pinned_time = _parse_pinned_time(clause)
        window = _parse_time_window(clause)

        if deadline or pinned_time or any(w in lower for w in ["urgent", "asap", "submit", "deadline", "forgot", "hardest", "exam"]):
            priority = "high"
        elif any(w in lower for w in ["maybe", "later", "groceries", "clean", "optional"]):
            priority = "low"
        else:
            priority = "medium"

        title = clause[0].upper() + clause[1:] if clause else f"Task {idx}"

        tasks.append({
            "id": f"task_{idx}",
            "title": title,
            "duration_min": duration,
            "priority": priority,
            "deadline": deadline,
            "preferred_start": pinned_time,
            "time_window": window[0] if window else None,
            "window_range": [window[1], window[2]] if window else None,
            "defer_to": future_day,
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
1. Their mood/intonation ("tired", "stressed", "energetic", or "neutral"),
   energy_level ("low", "medium", or "high"), cues (list of words), and a short 1-sentence scheduling strategy.
2. Concrete actionable tasks mentioned. Split multi-subject tasks (e.g., "math and physics homework" -> two tasks).
   IMPORTANT RULES:
   - NEVER create tasks for self-harm, violent, or purely emotional venting phrases (e.g. "kms", "kys", "want to die", "gonna cry").
   - NEVER create tasks for negated/cancelled items (e.g. "I don't need to go to the gym").
   - If a task has an exact time ("call mom at 7pm"), set preferred_start to "19:00".
   - If a task has a time-of-day preference ("in the evening"), set time_window to "morning", "afternoon", or "evening".
   - If a task is explicitly for tomorrow or next week, set defer_to to "tomorrow" or "next week".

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
      "preferred_start": "19:00 or null",
      "time_window": "morning|afternoon|evening|null",
      "defer_to": "tomorrow|next week|null",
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

    window_bounds = {
        "morning": [DAY_START_MIN, 12 * 60 + 30],
        "afternoon": [13 * 60 + 30, 18 * 60],
        "evening": [18 * 60, DAY_END_MIN],
    }

    mood_analysis = parsed.get("mood_analysis", analyze_mood_local(text))
    raw_tasks = parsed.get("tasks", [])
    tasks = []
    for i, t in enumerate(raw_tasks, start=1):
        def _clean_null(val):
            return None if val in (None, "null", "", "None") else val

        tw = _clean_null(t.get("time_window"))
        tasks.append({
            "id": f"task_{i}",
            "title": str(t.get("title", f"Task {i}")).strip(),
            "duration_min": max(15, int(t.get("duration_min", 45))),
            "priority": t.get("priority", "medium"),
            "deadline": _clean_null(t.get("deadline")),
            "preferred_start": _clean_null(t.get("preferred_start")),
            "time_window": tw,
            "window_range": window_bounds.get(tw) if tw else None,
            "defer_to": _clean_null(t.get("defer_to")),
            "effort": t.get("effort", "medium"),
        })

    return mood_analysis, tasks


# ---------------------------------------------------------------------------
# 4. Calendar Gap-Finder & Energy-Aware Scheduler (with Pinned Times & Windows)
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


def _carve_slot(
    free_slots: list[list[int]],
    slot_idx: int,
    task_start: int,
    task_end: int,
    buffer_min: int,
) -> None:
    """Split/shrink free_slots[slot_idx] around [task_start, task_end + buffer_min]."""
    slot_start, slot_end = free_slots[slot_idx]
    replacements: list[list[int]] = []
    if task_start - buffer_min > slot_start:
        replacements.append([slot_start, task_start])
    elif task_start > slot_start:
        replacements.append([slot_start, task_start])

    after_start = task_end + buffer_min
    if after_start < slot_end:
        replacements.append([after_start, slot_end])

    free_slots[slot_idx : slot_idx + 1] = replacements


def schedule_tasks_on_calendar(
    tasks: list[dict[str, Any]],
    mood_analysis: dict[str, Any],
    calendar_events: list[dict[str, Any]],
    current_time_hhmm: str = "09:00",
) -> dict[str, Any]:
    energy = mood_analysis.get("energy_level", "medium")
    buffer_min = 15 if energy == "low" else (10 if energy == "medium" else 0)

    start_cursor = max(DAY_START_MIN, hhmm_to_min(current_time_hhmm))
    free_slots = compute_free_slots(calendar_events, day_start=start_cursor, day_end=DAY_END_MIN)

    # Separate deferred future-day tasks ("tomorrow", "next week")
    today_tasks: list[dict[str, Any]] = []
    deferred_tasks: list[dict[str, Any]] = []
    for t in tasks:
        if t.get("defer_to"):
            deferred_tasks.append({
                **t,
                "reason": f"Mentioned for {t['defer_to']} — kept out of today's schedule.",
            })
        else:
            today_tasks.append(t)

    # Sort today's tasks:
    # 1. Pinned exact times first (so they claim their exact spot)
    # 2. Deadlines next (earliest deadline first)
    # 3. Priority (high > medium > low)
    # 4. Energy pacing (high energy -> longest first; low energy -> shorter first)
    priority_rank = {"high": 0, "medium": 1, "low": 2}

    def sort_key(t: dict[str, Any]):
        has_pin = 0 if t.get("preferred_start") else 1
        has_dl = 0 if t.get("deadline") else 1
        dl = hhmm_to_min(t["deadline"]) if t.get("deadline") else 9999
        pr = priority_rank.get(t.get("priority", "medium"), 1)
        dur = t.get("duration_min", 45)
        dur_order = -dur if energy == "high" else dur
        return (has_pin, has_dl, dl, pr, dur_order)

    ordered_tasks = sorted(today_tasks, key=sort_key)

    scheduled: list[dict[str, Any]] = []
    unscheduled: list[dict[str, Any]] = []

    for task in ordered_tasks:
        dur = task["duration_min"]
        deadline_min = hhmm_to_min(task["deadline"]) if task.get("deadline") else None
        pinned_min = hhmm_to_min(task["preferred_start"]) if task.get("preferred_start") else None
        window_range = task.get("window_range")  # [win_start, win_end] or None

        placed = False

        # Pass 1: Exact pinned time (e.g., "call mom at 7pm")
        if pinned_min is not None:
            for i, (slot_start, slot_end) in enumerate(free_slots):
                if slot_start <= pinned_min and pinned_min + dur <= slot_end:
                    task_start = pinned_min
                    task_end = pinned_min + dur
                    scheduled.append({
                        **task,
                        "start": min_to_hhmm(task_start),
                        "end": min_to_hhmm(task_end),
                        "type": "planned_task",
                        "reason": f"pinned at requested time ({task['preferred_start']})",
                    })
                    _carve_slot(free_slots, i, task_start, task_end, buffer_min)
                    placed = True
                    break

        # Pass 2: Time-of-day window preference (e.g., "in the evening" >= 18:00)
        if not placed and window_range:
            win_start, win_end = window_range
            for i, (slot_start, slot_end) in enumerate(free_slots):
                eff_start = max(slot_start, win_start)
                eff_end = min(slot_end, win_end)
                if deadline_min:
                    eff_end = min(eff_end, deadline_min)
                if eff_end - eff_start >= dur:
                    task_start = eff_start
                    task_end = task_start + dur
                    scheduled.append({
                        **task,
                        "start": min_to_hhmm(task_start),
                        "end": min_to_hhmm(task_end),
                        "type": "planned_task",
                        "reason": f"matched preferred {task['time_window']} window",
                    })
                    _carve_slot(free_slots, i, task_start, task_end, buffer_min)
                    placed = True
                    break

        # Pass 3: General earliest open slot respecting deadline
        if not placed:
            for i, (slot_start, slot_end) in enumerate(free_slots):
                eff_end = min(slot_end, deadline_min) if deadline_min else slot_end
                if eff_end - slot_start >= dur:
                    task_start = slot_start
                    task_end = task_start + dur

                    reason_parts = []
                    if task.get("deadline"):
                        reason_parts.append(f"before {task['deadline']} deadline")
                    if pinned_min is not None:
                        reason_parts.append(f"requested {task['preferred_start']} was busy, moved to nearest gap")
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
                    _carve_slot(free_slots, i, task_start, task_end, buffer_min)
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

    combined_timeline = [
        {**ev, "type": "fixed_event"} for ev in calendar_events
    ] + scheduled
    combined_timeline.sort(key=lambda x: hhmm_to_min(x["start"]))

    # Realism evaluation (compatible with teammate's new UI)
    total_free_before = sum(
        e - s for s, e in compute_free_slots(calendar_events, day_start=start_cursor, day_end=DAY_END_MIN)
    )
    total_requested_min = sum(t.get("duration_min", 45) for t in today_tasks)
    total_buffer_min = buffer_min * max(0, len(today_tasks) - 1)
    total_needed_min = total_requested_min + total_buffer_min
    unscheduled_min = sum(t.get("duration_min", 45) for t in unscheduled)
    is_realistic = len(unscheduled) == 0 and len(today_tasks) > 0
    utilization_pct = (
        min(100, round((total_requested_min / total_free_before) * 100))
        if total_free_before > 0
        else (100 if total_requested_min > 0 else 0)
    )

    if len(today_tasks) == 0:
        if deferred_tasks:
            realism_summary = (
                f"No tasks for today — {len(deferred_tasks)} task(s) noted for later (Tomorrow / Next Week)."
            )
        else:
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
        "deferred_tasks": deferred_tasks,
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
    # Validate current_time_hhmm up front
    hhmm_to_min(current_time_hhmm)

    engine_used = "local_rules"
    gemini_warning = None
    safety_notice = detect_safety_concerns(transcript)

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

    # Hard safeguard: strip any blocked / self-harm / non-actionable tasks regardless of engine
    filtered_tasks = [t for t in tasks if not is_blocked_or_non_actionable(t.get("title", ""))]
    ignored_count = len(tasks) - len(filtered_tasks)
    tasks = filtered_tasks

    if vocal_tone_override and isinstance(vocal_tone_override, dict) and vocal_tone_override.get("mood"):
        mood_analysis = {
            **mood_analysis,
            **vocal_tone_override,
            "source": "audio_intonation",
        }

    if safety_notice:
        mood_analysis = {
            **mood_analysis,
            "mood": "distressed",
            "energy_level": "low",
            "strategy": (
                "High distress detected — ignoring harmful/venting phrases, keeping the schedule light, "
                "and adding extra recovery buffers."
            ),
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
        "safety_notice": safety_notice,
        "ignored_unsafe_tasks": ignored_count,
        "mood_analysis": mood_analysis,
        "extracted_tasks": tasks,
        **schedule_result,
    }
