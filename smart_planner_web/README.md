# AI Task Organizer & Smart Calendar Manager

A Flask-based AI Task Organizer and Smart Calendar Management System with Google Calendar API integration, AI project planning, schedule clash detection, and a mandatory confirmation gate (**Confirm** / **Edit** / **Cancel**) before any task or calendar modification.

## Setup

Open `smart_planner_web` as the workspace, then activate the virtual environment and install dependencies:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

To run the test suite:

```powershell
python -m pip install pytest
python -m pytest -v tests
```

## Run

- **VS Code:** press F5 and choose **Run Flask App**. Open `http://127.0.0.1:5000`.
- **Terminal:** run `.\.venv\Scripts\python.exe -m flask --app app run` from `smart_planner_web`, then open `http://127.0.0.1:5000`.

The SQLite database is created or migrated automatically in `instance/smart_planner.db`.

## Features

- **Task Management Module:** Create, edit, reschedule, complete, and delete tasks with Title, Description, Priority (`High`/`Medium`/`Low`), Start Date, Due Date, Start/End Time, Estimated Duration, Status (`Pending`/`In Progress`/`Completed`), Project Category, and Reminder minutes. Automatically sorted by status, priority, deadline, and time.
- **Smart Calendar Management (Google Calendar API v3 + OAuth 2.0):**
  - Daily, Weekly, and Monthly calendar views with Upcoming Events sidebar.
  - Create, view, update, reschedule, and delete Google Calendar events with reminder overrides.
  - Synchronize tasks directly with Google Calendar events, or export `.ics` files with `VALARM` reminders.
  - Configure Google OAuth Client ID & Secret in the **Integrations** modal (or via `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` environment variables) with callback URL `http://127.0.0.1:5000/auth/google/callback`.
- **AI Task Planning Assistant:**
  - Break large projects into step-by-step tasks, parse natural language scheduling requests, or propose reschedules for overdue tasks.
  - Supports **Gemini API** (`GEMINI_API_KEY` env var or **Integrations** modal) and includes a built-in **Smart Local Planner** offline fallback.
- **Mandatory User Confirmation System:**
  - Every task, batch plan, reschedule, deletion, or Google Calendar operation opens a preview showing Title, Date, Start time, End time, Description, Priority, Reminder settings, and schedule clash warnings.
  - Explicitly asks *"Would you like me to proceed with these changes?"* with **Confirm**, **Edit**, and **Cancel** options.
  - Mutating endpoints reject any request missing explicit confirmation (`confirmed: true`) and never report Google Calendar success unless Google's API confirms it.
