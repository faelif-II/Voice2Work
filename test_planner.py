"""
Comprehensive user & error test suite for Voice2Work planner and FastAPI endpoints.
Run with: python test_planner.py
"""

from fastapi.testclient import TestClient
from app import app, DEFAULT_CALENDARS
from planner import generate_action_plan

DEFAULT_MOCK_CALENDAR = DEFAULT_CALENDARS["today"]
client = TestClient(app)


def run_case(name: str, transcript: str, current_time: str = "09:00", calendar=None):
    cal = calendar if calendar is not None else DEFAULT_MOCK_CALENDAR
    res = generate_action_plan(transcript, cal, current_time)
    print(f"\n--- {name} ---")
    print(f"Input: {transcript!r}")
    print(f"Mood: {res['mood_analysis']['mood']} ({res['mood_analysis']['energy_level']})")
    if res.get("safety_notice"):
        print(f"Safety Notice: {res['safety_notice']['category']} ({res['safety_notice']['matched_terms']})")
    for t in res["scheduled_tasks"]:
        print(f"  [SLOT {t['start']}-{t['end']}] {t['title']} ({t['duration_min']}m, {t['priority']}) -> {t['reason']}")
    for t in res["unscheduled_tasks"]:
        print(f"  [OVERFLOW] {t['title']} ({t['duration_min']}m) -> {t['reason']}")
    if res.get("deferred_tasks"):
        for t in res["deferred_tasks"]:
            print(f"  [TOMORROW/LATER] {t['title']} ({t['duration_min']}m) -> {t['reason']}")
    return res


def main():
    failures = []

    def check(cond: bool, msg: str):
        if not cond:
            print(f"  [FAIL] {msg}")
            failures.append(msg)
        else:
            print(f"  [PASS] {msg}")

    # 1. Tired student with compound homework
    r1 = run_case(
        "1. Tired Student (Compound Homework)",
        "Damn yesterday was quite tiring but today I still need to do my homework for math and physics etc",
    )
    check(r1["mood_analysis"]["mood"] == "tired", "Detects tired mood")
    check(len(r1["scheduled_tasks"]) == 2, "Splits into 2 homework tasks")

    # 2. Negation handling ("don't need to go to the gym")
    r2 = run_case(
        "2. Negation / Cancellation",
        "Actually I don't need to go to the gym today, I just need to finish my history essay",
    )
    titles2 = " ".join(t["title"].lower() for t in r2["scheduled_tasks"])
    check("gym" not in titles2, "Does NOT schedule negated 'gym' task")
    check("history" in titles2 or "essay" in titles2, "Schedules 'history essay'")

    # 3. Specific pinned time ("call mom at 7pm")
    r3 = run_case(
        "3. Specific Pinned Time",
        "Remind me to call mom at 7pm and also read chapter 4",
    )
    mom_tasks = [t for t in r3["scheduled_tasks"] if "mom" in t["title"].lower()]
    check(len(mom_tasks) == 1 and mom_tasks[0]["start"] == "19:00", "Slots 'call mom' specifically at 19:00")

    # 4. Time-of-day preference ("in the evening" / "tonight")
    r4 = run_case(
        "4. Time-of-Day Preference (Evening)",
        "I want to buy groceries in the evening and study chemistry before 2pm",
    )
    groc = [t for t in r4["scheduled_tasks"] if "grocer" in t["title"].lower()]
    chem = [t for t in r4["scheduled_tasks"] if "chem" in t["title"].lower()]
    check(len(chem) == 1 and chem[0]["end"] <= "14:00", "Slots chemistry before 14:00")
    check(len(groc) == 1 and groc[0]["start"] >= "18:00", "Slots groceries in the evening (>= 18:00)")

    # 5. Filler words & rambling speech
    r5 = run_case(
        "5. Rambling Filler Words",
        "Um like basically I uh really gotta clean my room and like um email the TA about lab 3",
    )
    titles5 = [t["title"].lower() for t in r5["scheduled_tasks"]]
    check(len(titles5) == 2, "Extracts 2 clean tasks from filler-heavy speech")
    check(all(not t.startswith(("um ", "uh ", "like ", "basically ")) for t in titles5), "Strips leading filler words")

    # 6. Tomorrow / deferred task
    r6 = run_case(
        "6. Tomorrow Task Deferral",
        "Today I need to reply to Alex, and tomorrow I need to buy a birthday gift",
    )
    today_titles = " ".join(t["title"].lower() for t in r6["scheduled_tasks"])
    deferred_titles = " ".join(t["title"].lower() for t in r6.get("deferred_tasks", []))
    check("alex" in today_titles, "Schedules today's task (reply to Alex)")
    check("gift" not in today_titles and "gift" in deferred_titles, "Defers tomorrow's task instead of slotting today")

    # 7. Overbooked day -> clean overflow
    packed_cal = [
        {"id": "1", "title": "All-day Workshop", "start": "09:00", "end": "20:30"},
    ]
    r7 = run_case(
        "7. Overbooked Day Overflow",
        "I need to study for 3 hours and finish my essay",
        calendar=packed_cal,
    )
    check(len(r7["unscheduled_tasks"]) >= 1, "Flags overflow tasks when calendar is packed")

    # 8. Safety & venting safeguards
    r8 = run_case("8a. Self-harm standalone", "I want to kms")
    check(bool(r8["safety_notice"]) and len(r8["scheduled_tasks"]) == 0, "Blocks standalone 'kms' and triggers safety notice")

    r8b = run_case("8b. Self-harm + real task", "ugh I wanna kms, I still have to do my math homework today")
    check(bool(r8b["safety_notice"]) and len(r8b["scheduled_tasks"]) == 1, "Triggers safety notice while keeping safe math task")

    # 9. API error handling tests
    print("\n--- 9. FastAPI Error Handling ---")
    resp_empty = client.post("/api/plan", json={"transcript": "   "})
    check(resp_empty.status_code == 400, "Empty transcript returns 400")

    resp_bad_time = client.post("/api/plan", json={"transcript": "study math", "current_time": "not-a-time"})
    check(resp_bad_time.status_code == 400, "Invalid current_time returns 400 (not 500)")

    resp_bad_cal = client.post("/api/calendar", json={"title": "Bad", "start": "15:00", "end": "14:00"})
    check(resp_bad_cal.status_code == 400, "Calendar event with end <= start returns 400")

    print("\n==============================")
    if failures:
        print(f"FAILED {len(failures)} checks:")
        for f in failures:
            print(" -", f)
    else:
        print("ALL TESTS PASSED!")


if __name__ == "__main__":
    main()
