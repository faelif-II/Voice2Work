"""
Extensive test suite specifically targeting the Offline Smart Planner (force_offline=True).
Covers 18 real-world voice/text scenarios, safety safeguards, cancellations, negations,
time expressions, filler cleanup, and realism validation.
"""

from datetime import datetime
import pytest

from planner import generate_plan

SAMPLE_DATE = "2026-12-12"
SAMPLE_NOW = datetime(2026, 12, 12, 8, 30)
DEFAULT_SETTINGS = {"wake_time": "08:00", "sleep_time": "22:00", "buffer_minutes": 10}
DEFAULT_EVENTS = [
    {"id": "ev_1", "title": "Morning Lecture — Calculus", "start_time": "09:00", "end_time": "10:30", "category": "study"},
    {"id": "ev_2", "title": "Lunch Break", "start_time": "12:30", "end_time": "13:30", "category": "break"},
    {"id": "ev_3", "title": "Physics Lab Session", "start_time": "14:00", "end_time": "16:00", "category": "study"},
    {"id": "ev_4", "title": "Team Project Sync", "start_time": "17:30", "end_time": "18:30", "category": "meeting"},
]


def run_offline(transcript: str, events=None, settings=None, plan_from="09:00"):
    return generate_plan(
        transcript=transcript,
        target_date_str=SAMPLE_DATE,
        existing_events=DEFAULT_EVENTS if events is None else events,
        settings=settings or DEFAULT_SETTINGS,
        gemini_api_key=None,
        now=SAMPLE_NOW,
        plan_from_override=plan_from,
        force_offline=True,
    )


def test_01_safety_self_harm_standalone_blocked():
    for phrase in ["I want to kms", "bro kys", "I wanna die today", "thinking about self harm"]:
        res = run_offline(phrase)
        assert res["engine"] == "fallback"
        assert res["tasks"] == [], f"Should schedule 0 tasks for {phrase!r}, got {res['tasks']}"
        assert res["mood_analysis"]["energy_level"] == "low"


def test_02_safety_self_harm_mixed_with_real_task():
    res = run_offline("ugh I wanna kms, I still have to do my math homework today")
    titles = [t["title"].lower() for t in res["tasks"]]
    assert len(titles) == 1
    assert "math" in titles[0]
    assert all("kms" not in t for t in titles)


def test_03_cancel_whole_schedule_keep_only_gym():
    res = run_offline("I'm exhausted, cancel the whole schedule today and only put a gym session")
    assert len(res["events_to_cancel"]) == len(DEFAULT_EVENTS)
    assert len(res["tasks"]) == 1
    assert "gym" in res["tasks"][0]["title"].lower()
    assert res["is_realistic"] is True


def test_04_cancel_specific_event_and_add_task():
    res = run_offline("Skip physics lab today and study calculus for 2 hours")
    cancel_titles = [e["title"].lower() for e in res["events_to_cancel"]]
    assert any("physics" in t for t in cancel_titles)
    assert not any("lunch" in t for t in cancel_titles)
    assert len(res["tasks"]) == 1
    assert "calculus" in res["tasks"][0]["title"].lower()
    assert res["tasks"][0]["duration_minutes"] == 120


def test_05_negation_does_not_schedule_cancelled_task():
    res = run_offline("Actually I don't need to go to the gym today, I just need to finish my history essay")
    titles = " ".join(t["title"].lower() for t in res["tasks"])
    assert "gym" not in titles
    assert "history" in titles or "essay" in titles


def test_06_pinned_clock_time():
    res = run_offline("Remind me to call mom at 7pm and also read chapter 4")
    mom = [t for t in res["tasks"] if "mom" in t["title"].lower()]
    assert len(mom) == 1
    assert mom[0]["start_time"] == "19:00"
    assert len(res["tasks"]) == 2


def test_07_clock_time_range():
    res = run_offline("Code the backend from 10:30am to 12pm")
    assert len(res["tasks"]) == 1
    t = res["tasks"][0]
    assert t["start_time"] == "10:30"
    assert t["end_time"] == "12:00"
    assert t["duration_minutes"] == 90
    assert res["is_realistic"] is True


def test_08_deadline_enforcement():
    res = run_offline("Oh shoot I forgot I have to submit my project slides before 5pm and buy groceries")
    slides = [t for t in res["tasks"] if "slides" in t["title"].lower()]
    assert len(slides) == 1
    assert slides[0]["end_time"] <= "17:00"
    assert slides[0]["priority"] == "high"


def test_09_compound_homework_splits_cleanly():
    res = run_offline("Damn yesterday was tiring but today I still need to do my homework for math and physics")
    assert len(res["tasks"]) == 2
    joined = " ".join(t["title"].lower() for t in res["tasks"])
    assert "math" in joined and "physics" in joined
    assert res["mood_analysis"]["mood"] == "tired"


def test_10_rambling_filler_words_cleaned():
    res = run_offline("Um like basically I uh really gotta clean my room and like um email the TA about lab 3")
    assert len(res["tasks"]) == 2
    for t in res["tasks"]:
        low = t["title"].lower()
        assert not low.startswith(("um ", "uh ", "like ", "basically "))


def test_11_pure_venting_produces_zero_tasks():
    res = run_offline("Yesterday was such a horrible day, I'm so dead tired man, honestly just sigh")
    assert res["tasks"] == []
    assert res["mood_analysis"]["energy_level"] == "low"


def test_12_half_an_hour_and_fractional_durations():
    res = run_offline("Take a nap for half an hour and work on hackathon slides for 1.5 hours")
    assert len(res["tasks"]) == 2
    durs = sorted(t["duration_minutes"] for t in res["tasks"])
    assert durs == [30, 90]


def test_13_micro_tasks_short_durations():
    res = run_offline("Email Prof Tan about lab report, reply to Sarah, and call the dentist")
    assert len(res["tasks"]) == 3
    assert all(t["duration_minutes"] <= 30 for t in res["tasks"])
    assert res["is_realistic"] is True


def test_14_deduplicates_repeated_mentions():
    res = run_offline("I wanna go gym, yeah definitely hit the gym for 1 hour")
    gym_tasks = [t for t in res["tasks"] if "gym" in t["title"].lower()]
    assert len(gym_tasks) == 1


def test_15_overbooked_day_flags_unrealistic():
    res = run_offline(
        "Build backend for 4 hours, design UI for 3 hours, study calculus for 3 hours, "
        "edit demo video for 2 hours, and hit the gym for 1.5 hours"
    )
    assert res["is_realistic"] is False
    assert res["overflow_minutes"] > 0 or len(res["conflicts"]) > 0


def test_16_evening_window_preference():
    res = run_offline("Buy groceries in the evening and study chemistry before 2pm")
    groc = [t for t in res["tasks"] if "grocer" in t["title"].lower()]
    chem = [t for t in res["tasks"] if "chem" in t["title"].lower()]
    assert len(chem) == 1 and chem[0]["end_time"] <= "14:00"
    assert len(groc) == 1 and groc[0]["start_time"] >= "18:00"


def test_17_high_energy_schedules_heavy_task_early():
    res = run_offline("Feeling super pumped and energetic today, wanna fix the hardest coding bug for 90 mins and reply to Alex")
    assert res["mood_analysis"]["energy_level"] == "high"
    assert len(res["tasks"]) == 2
    assert "bug" in res["tasks"][0]["title"].lower() or "coding" in res["tasks"][0]["title"].lower()


def test_18_empty_calendar_fits_comfortably():
    res = run_offline("Study linear algebra for 2 hours and go for a 45 minute run", events=[])
    assert len(res["tasks"]) == 2
    assert res["is_realistic"] is True
    assert res["required_minutes"] == 165
