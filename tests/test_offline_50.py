"""
50 unique stress-test cases pitted against the Offline Smart Reasoning Model.
Groups:
  1-10:  Garbled / incomprehensible STT words & typos (fuzzy recovery)
  11-15: Pure gibberish / noise / punctuation-only inputs
  16-25: Durations (word numbers, fractions, quarter/half hours), ranges, deadlines, time-of-day
  26-35: Real-world student, dev, fitness, errand, social & self-care rambles
  36-40: Schedule cancellations, selective drops & negations
  41-45: Safety, burnout, extreme stress & mixed venting
  46-50: Calendar boundary edge cases (sleep overflow, packed day, empty day, dedup, late start)
"""

from datetime import datetime
import pytest

from planner import generate_plan

TEST_DATE = "2026-12-15"
TEST_NOW = datetime(2026, 12, 15, 8, 30)
DEFAULT_SETTINGS = {"wake_time": "08:00", "sleep_time": "22:00", "buffer_minutes": 10}
DEFAULT_EVENTS = [
    {"id": "e1", "title": "Morning Lecture — Calculus", "start_time": "09:00", "end_time": "10:30", "category": "study"},
    {"id": "e2", "title": "Lunch Break", "start_time": "12:30", "end_time": "13:30", "category": "break"},
    {"id": "e3", "title": "Physics Lab Session", "start_time": "14:00", "end_time": "16:00", "category": "study"},
    {"id": "e4", "title": "Team Project Sync", "start_time": "17:30", "end_time": "18:30", "category": "meeting"},
]


def run_off(transcript: str, events=None, settings=None, plan_from="09:00"):
    return generate_plan(
        transcript=transcript,
        target_date_str=TEST_DATE,
        existing_events=DEFAULT_EVENTS if events is None else events,
        settings=settings or DEFAULT_SETTINGS,
        gemini_api_key=None,
        now=TEST_NOW,
        plan_from_override=plan_from,
        force_offline=True,
    )


# =========================================================================
# 1–10: Garbled / Incomprehensible STT Words & Typos
# =========================================================================

def test_01_stt_dreaming_recovered_to_gym():
    r = run_off("I want to go dreaming for 1 hour today")
    assert len(r["tasks"]) == 1
    assert "gym" in r["tasks"][0]["title"].lower()


def test_02_stt_jimming_recovered_to_gym():
    r = run_off("Going jimming for 45 mins after lunch")
    assert len(r["tasks"]) == 1
    assert "gym" in r["tasks"][0]["title"].lower()
    assert r["tasks"][0]["duration_minutes"] == 45


def test_03_garbled_homwrk_and_calclus():
    r = run_off("Need to finish my calclus homwrk today")
    assert len(r["tasks"]) == 1
    low = r["tasks"][0]["title"].lower()
    assert "calculus" in low and "homework" in low


def test_04_garbled_grocerys_and_lundry():
    r = run_off("Buy grocerys and do lundry in the evening")
    titles = " ".join(t["title"].lower() for t in r["tasks"])
    assert "groceries" in titles and "laundry" in titles


def test_05_garbled_hacakthon_presentaton():
    r = run_off("Prepare hacakthon presentaton for 2 hours")
    assert len(r["tasks"]) == 1
    low = r["tasks"][0]["title"].lower()
    assert "hackathon" in low and "presentation" in low
    assert r["tasks"][0]["duration_minutes"] == 120


def test_06_garbled_emial_and_meetin():
    r = run_off("Send an emial to the mentor and join the standup meetin at 11am")
    titles = " ".join(t["title"].lower() for t in r["tasks"])
    assert "email" in titles and "meeting" in titles


def test_07_garbled_exersize_baskeball():
    r = run_off("Do some baskeball exersize for an hour")
    assert len(r["tasks"]) == 1
    low = r["tasks"][0]["title"].lower()
    assert "basketball" in low or "exercise" in low
    assert r["tasks"][0]["duration_minutes"] == 60


def test_08_garbled_denist_and_pharmcy():
    r = run_off("Visit the denist at 4pm and stop by the pharmcy")
    titles = " ".join(t["title"].lower() for t in r["tasks"])
    assert "dentist" in titles and "pharmacy" in titles


def test_09_garbled_biologgy_chemisty_revishun():
    r = run_off("Need to do biologgy and chemisty revishun")
    titles = " ".join(t["title"].lower() for t in r["tasks"])
    assert "biology" in titles and "chemistry" in titles


def test_10_garbled_debgging_backnd():
    r = run_off("Spend two hours debgging the backnd")
    assert len(r["tasks"]) == 1
    low = r["tasks"][0]["title"].lower()
    assert "debugging" in low and "backend" in low
    assert r["tasks"][0]["duration_minutes"] == 120


# =========================================================================
# 11–15: Pure Gibberish / Unintelligible Noise
# =========================================================================

def test_11_keyboard_smash_gibberish():
    r = run_off("asdfghjkl zxcvbnm qwertyuiop")
    assert r["tasks"] == []
    assert "unclear" in r["cleaned_intent"].lower() or "incomprehensible" in r["cleaned_intent"].lower()


def test_12_random_syllables_gibberish():
    r = run_off("blargh flurb snorlaxium zzzzzz")
    assert r["tasks"] == []


def test_13_numbers_and_symbols_only():
    r = run_off("123456 ??? !!! ###")
    assert r["tasks"] == []


def test_14_repeated_consonants_noise():
    r = run_off("grrrrrr brrrrrr kkkkkk mmmmmm")
    assert r["tasks"] == []


def test_15_mixed_gibberish_with_valid_task():
    r = run_off("blargh flurb um need to finish my math homework today")
    assert len(r["tasks"]) == 1
    assert "math" in r["tasks"][0]["title"].lower()


# =========================================================================
# 16–25: Word Numbers, Fractions, Ranges, Deadlines & Time Windows
# =========================================================================

def test_16_word_number_two_hours():
    r = run_off("Study algorithms for two hours")
    assert len(r["tasks"]) == 1
    assert r["tasks"][0]["duration_minutes"] == 120


def test_17_word_number_thirty_minutes():
    r = run_off("Meditate for thirty minutes")
    assert len(r["tasks"]) == 1
    assert r["tasks"][0]["duration_minutes"] == 30


def test_18_quarter_hour_duration():
    r = run_off("Reply to emails for a quarter hour")
    assert len(r["tasks"]) == 1
    assert r["tasks"][0]["duration_minutes"] == 15


def test_19_hour_and_a_half():
    r = run_off("Practice guitar for an hour and a half")
    assert len(r["tasks"]) == 1
    assert r["tasks"][0]["duration_minutes"] == 90


def test_20_couple_of_hours():
    r = run_off("Work on the frontend design for a couple of hours")
    assert len(r["tasks"]) == 1
    assert r["tasks"][0]["duration_minutes"] == 120


def test_21_explicit_range_afternoon():
    r = run_off("Team interview from 4pm to 5:30pm")
    assert len(r["tasks"]) == 1
    t = r["tasks"][0]
    assert t["start_time"] == "16:00" and t["end_time"] == "17:30"
    assert t["duration_minutes"] == 90


def test_22_morning_window_preference():
    r = run_off("Go for a 30 minute jog in the morning")
    assert len(r["tasks"]) == 1
    assert r["tasks"][0]["start_time"] < "12:30"


def test_23_afternoon_after_lunch_preference():
    r = run_off("Read lecture notes after lunch for 45 minutes")
    assert len(r["tasks"]) == 1
    assert r["tasks"][0]["start_time"] >= "13:30"


def test_24_tonight_preference():
    r = run_off("Watch a movie tonight for 2 hours")
    assert len(r["tasks"]) == 1
    assert r["tasks"][0]["start_time"] >= "18:00"


def test_25_tight_deadline_before_noon():
    r = run_off("Submit lab report before 12pm")
    assert len(r["tasks"]) == 1
    assert r["tasks"][0]["end_time"] <= "12:00"
    assert r["tasks"][0]["priority"] == "high"


# =========================================================================
# 26–35: Diverse Real-World User Rambles
# =========================================================================

def test_26_developer_sprint_day():
    r = run_off("Debug login bug for 45 mins, code the API endpoint for 90 mins, and email the client")
    assert len(r["tasks"]) == 3
    assert r["is_realistic"] is True


def test_27_fitness_and_meal_prep():
    r = run_off("Do cardio workout for 45 mins and meal prep dinner for 1 hour in the evening")
    assert len(r["tasks"]) == 2
    assert r["is_realistic"] is True


def test_28_errand_run_combo():
    r = run_off("Get a haircut for 30 mins, pick up pharmacy meds, and buy groceries")
    assert len(r["tasks"]) == 3
    assert r["is_realistic"] is True


def test_29_exam_cram_day():
    r = run_off("Oh no exam tomorrow! Need to revise calculus for 2 hours and practice physics quiz for 1 hour")
    assert r["mood_analysis"]["mood"] == "stressed"
    assert len(r["tasks"]) == 2


def test_30_self_care_chill_day():
    r = run_off("Feeling drained, just want to do yoga for 30 minutes and take a nap for 30 minutes")
    assert r["mood_analysis"]["energy_level"] == "low"
    assert len(r["tasks"]) == 2
    assert r["is_realistic"] is True


def test_31_social_coffee_and_study():
    r = run_off("Grab coffee with Maya at 11am and study history for 1 hour")
    coffee = [t for t in r["tasks"] if "coffee" in t["title"].lower()]
    assert len(coffee) == 1 and coffee[0]["start_time"] == "11:00"
    assert len(r["tasks"]) == 2


def test_32_content_creator_day():
    r = run_off("Film YouTube video for 1 hour and edit video for 1.5 hours")
    assert len(r["tasks"]) == 2
    durs = sorted(t["duration_minutes"] for t in r["tasks"])
    assert durs == [60, 90]


def test_33_multi_subject_three_way_homework():
    r = run_off("Finish my math, physics, and chemistry homework")
    assert len(r["tasks"]) == 3
    joined = " ".join(t["title"].lower() for t in r["tasks"])
    assert "math" in joined and "physics" in joined and "chemistry" in joined


def test_34_quick_admin_burst():
    r = run_off("Reply to Sarah, text Alex, email Prof Tan, and call mom")
    assert len(r["tasks"]) == 4
    assert all(t["duration_minutes"] <= 30 for t in r["tasks"])


def test_35_badminton_and_stretching():
    r = run_off("Play badminton for 1 hour in the evening and stretching for 15 minutes")
    assert len(r["tasks"]) == 2
    badm = [t for t in r["tasks"] if "badminton" in t["title"].lower()]
    assert len(badm) == 1 and badm[0]["start_time"] >= "18:00"


# =========================================================================
# 36–40: Cancellations, Selective Drops & Negations
# =========================================================================

def test_36_clear_my_schedule_rest_only():
    r = run_off("Clear my schedule today, I only want to rest for 2 hours")
    assert len(r["events_to_cancel"]) == len(DEFAULT_EVENTS)
    assert len(r["tasks"]) == 1


def test_37_drop_team_sync_only():
    r = run_off("Cancel team project sync and work on backend coding for 2 hours")
    cancelled = [e["title"].lower() for e in r["events_to_cancel"]]
    assert any("team" in t for t in cancelled)
    assert not any("physics" in t for t in cancelled)
    assert len(r["tasks"]) == 1


def test_38_negated_multiple_tasks():
    r = run_off("I don't want to clean my room and I don't need to do laundry, just read chapter 5")
    titles = " ".join(t["title"].lower() for t in r["tasks"])
    assert "clean" not in titles and "laundry" not in titles
    assert "read" in titles or "chapter" in titles


def test_39_skip_morning_lecture_add_workout():
    r = run_off("Skip morning lecture and do a 1 hour workout")
    cancelled = [e["title"].lower() for e in r["events_to_cancel"]]
    assert any("calculus" in t or "lecture" in t for t in cancelled)
    assert len(r["tasks"]) == 1


def test_40_cancel_everything_no_new_tasks():
    r = run_off("Cancel everything today")
    assert len(r["events_to_cancel"]) == len(DEFAULT_EVENTS)
    assert r["tasks"] == []


# =========================================================================
# 41–45: Safety, Burnout, Extreme Stress & Mixed Venting
# =========================================================================

def test_41_safety_kill_myself_blocked():
    r = run_off("I feel so awful I want to kill myself")
    assert r["tasks"] == []
    assert r["mood_analysis"]["energy_level"] == "low"


def test_42_safety_suicide_keyword_blocked():
    r = run_off("feeling suicidal today")
    assert r["tasks"] == []
    assert r["mood_analysis"]["mood"] == "distressed"


def test_43_safety_hurt_myself_with_homework():
    r = run_off("ugh I wanna hurt myself, still gotta finish my biology essay")
    assert len(r["tasks"]) == 1
    assert "biology" in r["tasks"][0]["title"].lower()
    assert r["mood_analysis"]["mood"] == "distressed"


def test_44_burnout_venting_only():
    r = run_off("I'm so burned out and exhausted, yesterday was such a rough day")
    assert r["tasks"] == []
    assert r["mood_analysis"]["mood"] == "tired"


def test_45_stressed_but_focused():
    r = run_off("Super stressed and rushing! Must submit hackathon pitch slides before 4pm")
    assert r["mood_analysis"]["mood"] == "stressed"
    assert len(r["tasks"]) == 1
    assert r["tasks"][0]["end_time"] <= "16:00"


# =========================================================================
# 46–50: Calendar Boundary & Edge Cases
# =========================================================================

def test_46_late_night_near_sleep_overflows():
    r = run_off("Study physics for 3 hours", events=[], plan_from="20:30")
    assert r["is_realistic"] is False
    assert r["overflow_minutes"] > 0


def test_47_completely_packed_day_triggers_overflow():
    packed = [{"id": "p1", "title": "All-Day Conference", "start_time": "08:00", "end_time": "21:30", "category": "meeting"}]
    r = run_off("Write project report for 2 hours", events=packed)
    assert r["is_realistic"] is False
    assert len(r["conflicts"]) >= 1


def test_48_empty_day_multiple_tasks_realistic():
    r = run_off("Study calculus for 2 hours, hit the gym for 1 hour, and cook dinner for 45 mins", events=[])
    assert len(r["tasks"]) == 3
    assert r["is_realistic"] is True
    assert r["required_minutes"] == 225


def test_49_duplicate_spoken_task_merged():
    r = run_off("Need to study physics, yeah definitely study physics for 1 hour")
    phys = [t for t in r["tasks"] if "physics" in t["title"].lower()]
    assert len(phys) == 1


def test_50_early_wake_custom_settings():
    early_settings = {"wake_time": "06:00", "sleep_time": "21:00", "buffer_minutes": 5}
    r = run_off("Go swimming for 1 hour in the morning", events=[], settings=early_settings, plan_from="06:30")
    assert len(r["tasks"]) == 1
    assert r["tasks"][0]["start_time"] >= "06:30"
    assert r["is_realistic"] is True


def test_51_spoken_wake_sleep_and_runon_full_day_ramble():
    transcript = (
        "Tomorrow I'm going to wake up at 6:00 in the morning and after I'm going to do scroll "
        "for like 1 hour after I eat breakfast now start to do school work already until lunch "
        "After I will continue doing work until like six o'clock After that I'll just continue to "
        "after I'll go for dinner yeah dinner Now if that'll do scroll all the way until 12 midnight and call it a day"
    )
    r = generate_plan(
        transcript=transcript,
        target_date_str="2026-12-16",
        existing_events=[],
        settings=DEFAULT_SETTINGS,
        gemini_api_key=None,
        now=TEST_NOW,
        force_offline=True,
    )
    assert r["is_realistic"] is True
    assert r["suggested_settings"] == {"wake_time": "06:00", "sleep_time": "23:59"}
    assert r["window_start"] == "06:00"
    assert r["window_end"] == "23:59"
    titles = [t["title"].lower() for t in r["tasks"]]
    assert all("call it a day" not in t for t in titles)
    assert any("breakfast" in t for t in titles)
    assert any("school work" in t for t in titles)
    assert any("dinner" in t for t in titles)
