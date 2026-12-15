from __future__ import annotations

import io
import json
import sqlite3
import time
from datetime import date, timedelta
from pathlib import Path

import database
import google_calendar
from app import create_app, validate_task
from calendar_ics import generate_ics


def sample_task(**updates: object) -> dict[str, object]:
    today = date.today().isoformat()
    task: dict[str, object] = {
        "title": "Design review",
        "start_date": today,
        "due_date": today,
        "start_time": "10:00",
        "duration": 60,
        "priority": "high",
        "category": "Work",
        "status": "pending",
        "reminder_minutes": 15,
        "description": "Review system architecture",
    }
    task.update(updates)
    return task


def make_client(tmp_path: Path):
    database_path = tmp_path / "test.db"
    instance_path = tmp_path / "instance"
    app = create_app(
        {
            "TESTING": True,
            "DATABASE": str(database_path),
        }
    )
    app.instance_path = str(instance_path)
    Path(instance_path).mkdir(parents=True, exist_ok=True)
    return app.test_client(), app, database_path


def test_tasks_sort_by_priority_then_start() -> None:
    tasks = [
        {"priority": "low", "task_date": "2026-04-01", "start_time": "08:00"},
        {"priority": "high", "task_date": "2026-04-02", "start_time": "12:00"},
        {"priority": "high", "task_date": "2026-04-01", "start_time": "08:00"},
        {"priority": "medium", "task_date": "2026-04-01", "start_time": "07:00"},
    ]

    ordered = database.sort_tasks(tasks)

    assert [task["priority"] for task in ordered] == ["high", "high", "medium", "low"]
    assert ordered[0]["task_date"] < ordered[1]["task_date"]


def test_clash_detection_finds_overlapping_neighbor_tasks() -> None:
    tasks = [
        {
            "title": "First",
            "task_date": "2026-04-01",
            "start_time": "10:00",
            "duration": 90,
            "completed": False,
        },
        {
            "title": "Second",
            "task_date": "2026-04-01",
            "start_time": "10:30",
            "duration": 30,
            "completed": False,
        },
        {
            "title": "Done task",
            "task_date": "2026-04-01",
            "start_time": "10:45",
            "duration": 90,
            "completed": True,
        },
        {
            "title": "Later",
            "task_date": "2026-04-01",
            "start_time": "12:00",
            "duration": 30,
            "completed": False,
        },
    ]

    assert database.find_clashes(tasks) == [{"first": "First", "second": "Second"}]


def test_ics_has_required_fields_alarm_escaping_and_folded_lines() -> None:
    task = {
        "id": 7,
        "title": "Plan, review; and follow up " + ("é" * 50),
        "task_date": "2026-04-01",
        "start_time": "10:00",
        "duration": 45,
        "notes": "Bring notes, agenda;\nthen follow up",
        "reminder_minutes": 30,
    }

    content = generate_ics([task])
    physical_lines = content.split("\r\n")

    assert content.startswith("BEGIN:VCALENDAR\r\n")
    assert "UID:task-7@smart-planner.local" in content
    assert "DTSTAMP:" in content
    assert "DTSTART:20260401T100000" in content
    assert "DTEND:20260401T104500" in content
    assert "TRIGGER:-PT30M" in content
    assert "SUMMARY:Plan\\, review\\; and follow up" in content
    assert "DESCRIPTION:Bring notes\\, agenda\\;\\nthen follow up" in content
    assert all(len(line.encode("utf-8")) <= 75 for line in physical_lines)
    assert content.endswith("END:VCALENDAR\r\n")


def test_input_validation_rejects_bad_fields() -> None:
    task, errors = validate_task(
        {
            "title": "",
            "task_date": "yesterday",
            "start_time": "25:90",
            "duration": 0,
            "priority": "urgent",
            "notes": "x" * 2001,
        }
    )

    assert task is None
    assert set(errors) == {
        "title",
        "task_date",
        "start_time",
        "duration",
        "priority",
        "notes",
    }


def test_invalid_create_returns_inline_field_errors(tmp_path: Path) -> None:
    client, _, _ = make_client(tmp_path)

    response = client.post(
        "/tasks",
        json={"confirmed": True, **sample_task(title="")},
    )

    assert response.status_code == 400
    assert response.get_json()["errors"]["title"] == "Enter a task title."


def test_cancelled_actions_do_not_change_database(tmp_path: Path) -> None:
    client, app, database_path = make_client(tmp_path)
    tasks_before = database.get_tasks(database_path)
    existing_id = tasks_before[0]["id"]

    responses = [
        client.post("/tasks", json=sample_task()),
        client.post("/tasks/batch", json={"tasks": [sample_task()]}),
        client.put(f"/tasks/{existing_id}", json=sample_task(title="Changed")),
        client.post(f"/tasks/{existing_id}/reschedule", json={"start_time": "15:00"}),
        client.delete(f"/tasks/{existing_id}", json={}),
        client.post(f"/tasks/{existing_id}/complete", json={}),
        client.post(f"/tasks/{existing_id}/sync-calendar", json={}),
        client.post("/calendar/events", json={"title": "Meeting", "date": "2026-12-20", "start_time": "10:00", "end_time": "11:00"}),
        client.put("/calendar/events/evt-1", json={"title": "Meeting", "date": "2026-12-20", "start_time": "10:00", "end_time": "11:00"}),
        client.delete("/calendar/events/evt-1", json={}),
        client.get(f"/export/{existing_id}"),
        client.get("/export/all"),
    ]

    assert [response.status_code for response in responses] == [400] * 12
    assert database.get_tasks(app.config["DATABASE"]) == tasks_before


def test_confirmed_create_and_calendar_export(tmp_path: Path) -> None:
    client, _, _ = make_client(tmp_path)
    response = client.post("/tasks", json={"confirmed": True, **sample_task()})

    assert response.status_code == 201
    created = response.get_json()["task"]
    assert created["category"] == "Work"
    assert created["end_time"] == "11:00"
    assert created["reminder_minutes"] == 15

    exported = client.get(f"/export/{created['id']}?confirmed=1")
    assert exported.status_code == 200
    assert exported.mimetype == "text/calendar"
    assert "attachment;" in exported.headers["Content-Disposition"]


def test_completed_tasks_are_excluded_from_all_export(tmp_path: Path) -> None:
    client, _, _ = make_client(tmp_path)
    task = client.post("/tasks", json={"confirmed": True, **sample_task()}).get_json()["task"]
    completed = client.post(f"/tasks/{task['id']}/complete", json={"confirmed": True})

    assert completed.status_code == 200
    exported = client.get("/export/all?confirmed=1").get_data(as_text=True)
    assert f"UID:task-{task['id']}@smart-planner.local" not in exported


def test_database_migration_preserves_legacy_rows(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                task_date TEXT NOT NULL,
                start_time TEXT NOT NULL,
                duration INTEGER NOT NULL,
                priority TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT '',
                completed INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO tasks (title, task_date, start_time, duration, priority, notes, completed, created_at) "
            "VALUES ('Legacy Task', '2026-12-20', '11:00', 45, 'high', 'Old notes', 0, '2026-12-01T00:00:00Z')"
        )

    database.init_db(db_path)
    tasks = database.get_tasks(db_path)
    assert len(tasks) == 1
    assert tasks[0]["title"] == "Legacy Task"
    assert tasks[0]["description"] == "Old notes"
    assert tasks[0]["start_date"] == "2026-12-20"
    assert tasks[0]["due_date"] == "2026-12-20"
    assert tasks[0]["category"] == "General"
    assert tasks[0]["status"] == "pending"


def test_ai_proposal_is_read_only_until_confirmed(tmp_path: Path) -> None:
    client, _, db_path = make_client(tmp_path)
    before = database.get_tasks(db_path)

    resp = client.post(
        "/ai/propose",
        json={
            "prompt": "Break down launching a portfolio website into steps",
            "mode": "project_plan",
            "category": "Launch",
        },
    )
    assert resp.status_code == 200
    proposal = resp.get_json()["proposal"]
    assert proposal["action_type"] == "create_tasks_batch"
    assert proposal["confirmation_prompt"] == "Would you like me to proceed with these changes?"
    assert len(proposal["items"]) >= 3
    assert all(item["category"] == "Launch" for item in proposal["items"])
    # Proposal generation must NOT modify the database.
    assert database.get_tasks(db_path) == before

    # Now explicitly confirm batch creation.
    batch_resp = client.post("/tasks/batch", json={"confirmed": True, "tasks": proposal["items"]})
    assert batch_resp.status_code == 201
    assert len(database.get_tasks(db_path)) == len(before) + len(proposal["items"])


def test_confirmed_reschedule_updates_task(tmp_path: Path) -> None:
    client, _, db_path = make_client(tmp_path)
    existing = database.get_tasks(db_path)[0]
    new_date = (date.today() + timedelta(days=5)).isoformat()

    resp = client.post(
        f"/tasks/{existing['id']}/reschedule",
        json={"confirmed": True, "start_date": new_date, "start_time": "16:30", "duration": 90},
    )
    assert resp.status_code == 200
    updated = resp.get_json()["task"]
    assert updated["start_date"] == new_date
    assert updated["start_time"] == "16:30"
    assert updated["end_time"] == "18:00"


def test_google_calendar_fails_explicitly_when_not_connected(tmp_path: Path) -> None:
    client, _, db_path = make_client(tmp_path)
    existing = database.get_tasks(db_path)[0]

    create_resp = client.post(
        "/calendar/events",
        json={
            "confirmed": True,
            "title": "Team Sync",
            "date": date.today().isoformat(),
            "start_time": "14:00",
            "end_time": "15:00",
            "reminder_minutes": 15,
        },
    )
    sync_resp = client.post(f"/tasks/{existing['id']}/sync-calendar", json={"confirmed": True})

    assert create_resp.status_code == 412
    assert "not connected" in create_resp.get_json()["error"].lower()
    assert sync_resp.status_code == 412
    assert database.get_task(db_path, existing["id"])["google_event_id"] is None


def test_google_calendar_crud_and_task_sync_with_mocked_api(tmp_path: Path, monkeypatch) -> None:
    client, app, db_path = make_client(tmp_path)
    google_calendar.save_client_credentials(app.instance_path, "client-id", "client-secret")
    token_path = Path(app.instance_path) / "google_token.json"
    token_path.write_text(
        json.dumps(
            {
                "access_token": "mock-access-token",
                "refresh_token": "mock-refresh-token",
                "expires_at": int(time.time()) + 3600,
                "account_email": "user@example.com",
            }
        ),
        encoding="utf-8",
    )

    calls: list[tuple[str, str]] = []

    class FakeResponse:
        def __init__(self, payload: dict) -> None:
            self._data = json.dumps(payload).encode("utf-8")

        def read(self) -> bytes:
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def fake_urlopen(req, timeout=15):
        calls.append((req.get_method(), req.full_url))
        method = req.get_method()
        if method == "GET":
            return FakeResponse(
                {
                    "items": [
                        {
                            "id": "gcal-101",
                            "summary": "Standup",
                            "start": {"dateTime": f"{date.today().isoformat()}T09:00:00+00:00"},
                            "end": {"dateTime": f"{date.today().isoformat()}T09:30:00+00:00"},
                            "reminders": {"overrides": [{"method": "popup", "minutes": 10}]},
                        }
                    ]
                }
            )
        if method == "POST":
            return FakeResponse(
                {
                    "id": "gcal-created-1",
                    "summary": "Synced Task Event",
                    "start": {"dateTime": f"{date.today().isoformat()}T14:00:00+00:00"},
                    "end": {"dateTime": f"{date.today().isoformat()}T15:00:00+00:00"},
                    "reminders": {"overrides": [{"method": "popup", "minutes": 15}]},
                    "htmlLink": "https://calendar.google.com/event?eid=1",
                }
            )
        if method == "PATCH":
            return FakeResponse(
                {
                    "id": "gcal-created-1",
                    "summary": "Updated Event",
                    "start": {"dateTime": f"{date.today().isoformat()}T15:00:00+00:00"},
                    "end": {"dateTime": f"{date.today().isoformat()}T16:00:00+00:00"},
                }
            )
        return FakeResponse({})

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    # 1. List Google Calendar events
    listed = client.get("/calendar/events")
    assert listed.status_code == 200
    assert listed.get_json()["status"]["connected"] is True
    assert listed.get_json()["events"][0]["id"] == "gcal-101"

    # 2. Sync a task to Google Calendar (with confirmation)
    task = database.get_tasks(db_path)[0]
    synced = client.post(f"/tasks/{task['id']}/sync-calendar", json={"confirmed": True})
    assert synced.status_code == 200
    assert synced.get_json()["event"]["id"] == "gcal-created-1"
    assert database.get_task(db_path, task["id"])["google_event_id"] == "gcal-created-1"

    # 3. Update & delete Google Calendar event (with confirmation)
    updated = client.put(
        "/calendar/events/gcal-created-1",
        json={
            "confirmed": True,
            "title": "Updated Event",
            "date": date.today().isoformat(),
            "start_time": "15:00",
            "end_time": "16:00",
        },
    )
    assert updated.status_code == 200

    deleted = client.delete("/calendar/events/gcal-created-1", json={"confirmed": True})
    assert deleted.status_code == 200
    assert [m for m, _ in calls] == ["GET", "POST", "PATCH", "DELETE"]


def test_index_renders_mandatory_confirmation_options(tmp_path: Path) -> None:
    client, _, _ = make_client(tmp_path)
    html = client.get("/").get_data(as_text=True)
    assert "Would you like me to proceed with these changes?" in html
    assert "id=\"confirm-action\"" in html
    assert "id=\"edit-confirm-action\"" in html
    assert "data-cancel-confirm" in html
    assert "Smart Calendar" in html
    assert "AI Assistant" in html


def test_mongo_backend_crud_and_confirmation_flow(monkeypatch) -> None:
    class FakeCursor(list):
        pass

    class FakeTasksCollection:
        def __init__(self) -> None:
            self.docs: list[dict] = []

        def create_index(self, *args, **kwargs) -> None:
            return None

        def count_documents(self, filt: dict) -> int:
            return len(self.docs)

        def insert_one(self, doc: dict) -> None:
            self.docs.append(dict(doc))

        def insert_many(self, docs: list[dict]) -> None:
            for d in docs:
                self.docs.append(dict(d))

        def find(self, filt: dict, proj: dict | None = None):
            return FakeCursor(dict(d) for d in self.docs)

        def find_one(self, filt: dict, proj: dict | None = None):
            for d in self.docs:
                if d["id"] == filt["id"]:
                    return dict(d)
            return None

        def distinct(self, field: str) -> list:
            return list({d.get(field) for d in self.docs if d.get(field)})

        def update_one(self, filt: dict, update: dict):
            class Result:
                matched_count = 0
                modified_count = 0

            res = Result()
            for d in self.docs:
                if all(d.get(k) == v for k, v in filt.items()):
                    res.matched_count = 1
                    for k, v in update.get("$set", {}).items():
                        d[k] = v
                    res.modified_count = 1
                    break
            return res

        def delete_one(self, filt: dict):
            class Result:
                deleted_count = 0

            res = Result()
            for idx, d in enumerate(self.docs):
                if d["id"] == filt["id"]:
                    del self.docs[idx]
                    res.deleted_count = 1
                    break
            return res

    class FakeCountersCollection:
        def __init__(self) -> None:
            self.seq = 0

        def find_one_and_update(self, *args, **kwargs):
            self.seq += 1
            return {"_id": "tasks", "seq": self.seq}

    class FakeDb:
        def __init__(self) -> None:
            self.tasks = FakeTasksCollection()
            self.counters = FakeCountersCollection()

    fake_db = FakeDb()
    monkeypatch.setattr(database, "_get_mongo_db", lambda uri: fake_db)

    mongo_uri = "mongodb+srv://user:pass@cluster0.example.mongodb.net/"
    app = create_app({"TESTING": True, "DATABASE": mongo_uri})
    client = app.test_client()

    status = client.get("/integrations/status").get_json()
    assert status["database"] == "MongoDB Atlas"

    tasks = client.get("/api/tasks").get_json()["tasks"]
    assert len(tasks) == 3

    created = client.post("/tasks", json={"confirmed": True, **sample_task(title="Mongo Task")})
    assert created.status_code == 201
    new_id = created.get_json()["task"]["id"]

    completed = client.post(f"/tasks/{new_id}/complete", json={"confirmed": True})
    assert completed.status_code == 200
    assert completed.get_json()["task"]["completed"] is True

    deleted = client.delete(f"/tasks/{new_id}", json={"confirmed": True})
    assert deleted.status_code == 200

