"""Unit tests for Voice2Work storage, wake/sleep window, realism validation, and auto-fit."""

from datetime import date, datetime, timedelta
from pathlib import Path

from planner import auto_fit_tasks, generate_plan, validate_plan
from storage import EventStore


def test_event_store_persistence_and_wake_sleep(tmp_path: Path):
    store = EventStore(tmp_path / "calendar.json", seed_demo=True)
    today = date.today().isoformat()
    tomorrow = (date.today() + timedelta(days=1)).isoformat()

    assert len(store.list_events(today)) == 4
    assert len(store.list_events(tomorrow)) == 3

    updated = store.update_settings({"wake_time": "07:00", "sleep_time": "23:00", "buffer_minutes": 15})
    assert updated["wake_time"] == "07:00"
    assert updated["sleep_time"] == "23:00"
    assert updated["buffer_minutes"] == 15

    # Reload from disk to verify persistence
    store2 = EventStore(tmp_path / "calendar.json", seed_demo=False)
    assert store2.get_settings()["wake_time"] == "07:00"
    assert store2.get_settings()["sleep_time"] == "23:00"

    # Toggle completion & move across dates
    ev = store2.list_events(today)[0]
    moved = store2.update_event(today, ev["id"], {"completed": False}, target_date_str=tomorrow)
    assert moved is not None
    assert len(store2.list_events(today)) == 3
    assert len(store2.list_events(tomorrow)) == 4


def test_realism_validator_catches_overlaps_and_sleep_overflow():
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    settings = {"wake_time": "08:00", "sleep_time": "20:00", "buffer_minutes": 10}
    existing = [
        {"title": "Standup", "start_time": "10:00", "end_time": "11:00"},
    ]

    # Realistic plan inside wake..sleep with no overlap
    ok_res = validate_plan(
        proposed_items=[
            {"title": "Study", "start_time": "08:30", "end_time": "09:30", "duration_minutes": 60},
            {"title": "Gym", "start_time": "18:00", "end_time": "19:00", "duration_minutes": 60},
        ],
        existing_events=existing,
        target_date_str=tomorrow,
        settings=settings,
    )
    assert ok_res["is_realistic"] is True
    assert ok_res["conflicts"] == []

    # Unrealistic plan: overlaps Standup + goes past 20:00 sleep time
    bad_res = validate_plan(
        proposed_items=[
            {"title": "Overlap Work", "start_time": "10:30", "end_time": "11:30", "duration_minutes": 60},
            {"title": "Late Study", "start_time": "19:30", "end_time": "21:30", "duration_minutes": 120},
        ],
        existing_events=existing,
        target_date_str=tomorrow,
        settings=settings,
    )
    assert bad_res["is_realistic"] is False
    assert len(bad_res["conflicts"]) >= 2
    assert all(t["has_conflict"] for t in bad_res["tasks"])

    # Auto-fit should resolve both into open slots before 20:00!
    packed = auto_fit_tasks(bad_res["tasks"], existing, tomorrow, settings)
    fixed_res = validate_plan(packed, existing, tomorrow, settings)
    assert fixed_res["is_realistic"] is True


def test_generate_plan_offline_realistic_vs_overbooked(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    settings = {"wake_time": "09:00", "sleep_time": "18:00", "buffer_minutes": 10}
    existing = [
        {"title": "Lecture", "start_time": "09:00", "end_time": "12:00"},
        {"title": "Lab", "start_time": "13:00", "end_time": "16:00"},
    ]
    # Free time: 12:00-13:00 (1h) + 16:00-18:00 (2h) = 3h total

    realistic = generate_plan(
        transcript="I need to finish slides for 1 hour and email Prof Tan",
        target_date_str=tomorrow,
        existing_events=existing,
        settings=settings,
        gemini_api_key=None,
        now=datetime(2026, 12, 5, 10, 0),
    )
    assert realistic["is_realistic"] is True

    overbooked = generate_plan(
        transcript="Tomorrow I need to write a 3 hour essay, build backend for 3 hours, and edit video for 2 hours",
        target_date_str=tomorrow,
        existing_events=existing,
        settings=settings,
        gemini_api_key=None,
        now=datetime(2026, 12, 5, 10, 0),
    )
    assert overbooked["is_realistic"] is False
    assert overbooked["overflow_minutes"] > 0


def test_offline_filters_venting_commentary_and_non_tasks(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    settings = {"wake_time": "08:00", "sleep_time": "22:00", "buffer_minutes": 10}
    existing = [
        {"title": "Physics Lab Session", "start_time": "14:00", "end_time": "15:30", "category": "study"},
    ]

    # Fail case 1: Pure filler/incomplete remark -> 0 tasks, NOT a fake task
    res1 = generate_plan(
        transcript="So right like yesterday was such a wait",
        target_date_str=tomorrow,
        existing_events=existing,
        settings=settings,
        gemini_api_key=None,
    )
    assert res1["tasks"] == []
    assert res1["is_realistic"] is False

    # Fail case 2: Venting + skip activities + focus on full-on gymming -> ONLY 1 clean Gym task!
    res2 = generate_plan(
        transcript=(
            "Like yesterday was such a horrible day, I'm feeling like quite tired "
            "so I wanna like maybe like not do some of my activities and focus on "
            "just dreaming like just full-on gymming"
        ),
        target_date_str=tomorrow,
        existing_events=existing,
        settings=settings,
        gemini_api_key=None,
    )
    assert len(res2["tasks"]) == 1
    assert "Gym" in res2["tasks"][0]["title"]
    assert res2["wants_lighter_day"] is True
    assert res2["mood_analysis"]["mood"] == "tired"

    # Fail case 3: Deduplicates repeated gym mention + captures fun day, ignores venting
    res3 = generate_plan(
        transcript=(
            "So like yesterday I was so tired man I wanna like maybe like some activities today "
            "I don't do and I just focus on dreaming today like completely gym today "
            "I just want to dream of heart and like have a fun day"
        ),
        target_date_str=tomorrow,
        existing_events=existing,
        settings=settings,
        gemini_api_key=None,
    )
    titles = [t["title"] for t in res3["tasks"]]
    assert len(titles) == 2
    assert any("Gym" in t for t in titles)
    assert any("Fun" in t or "Relax" in t for t in titles)



def test_ics_export_endpoint_valid_rfc5545():
    from fastapi.testclient import TestClient
    from app import app

    client = TestClient(app, base_url="http://localhost")
    r_day = client.get("/api/events/export.ics?scope=day&date=2026-12-05")
    assert r_day.status_code == 200
    assert "text/calendar" in r_day.headers.get("content-type", "")
    assert 'attachment; filename="voice2work_2026-12-05.ics"' in r_day.headers.get("content-disposition", "")
    body = r_day.text
    assert "BEGIN:VCALENDAR" in body
    assert "END:VCALENDAR" in body

    r_all = client.get("/api/events/export.ics?scope=all")
    assert r_all.status_code == 200
    assert "BEGIN:VCALENDAR" in r_all.text
    assert "BEGIN:VEVENT" in r_all.text


def test_save_transcript_blocks_path_traversal():
    from fastapi.testclient import TestClient
    from app import app, OUTPUT_DIR

    client = TestClient(app, base_url="http://localhost")
    r = client.post("/api/save-transcript", json={"text": "hello world", "filename": "../../evil_escape.txt"})
    assert r.status_code == 200
    saved_name = r.json()["filename"]
    assert "/" not in saved_name and "\\" not in saved_name and ".." not in saved_name
    saved_path = OUTPUT_DIR / saved_name
    assert saved_path.exists()
    saved_path.unlink(missing_ok=True)
