"""Google Calendar API v3 & OAuth 2.0 integration for Smart Task Planner."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any


GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_CALENDAR_BASE = "https://www.googleapis.com/calendar/v3"
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar"


class GoogleCalendarError(RuntimeError):
    """Raised when a Google Calendar API call fails."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


class GoogleAuthRequiredError(GoogleCalendarError):
    """Raised when Google Calendar is not configured or authorized."""

    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=412)


def _credentials_file(instance_path: str | Path) -> Path:
    return Path(instance_path) / "google_credentials.json"


def _token_file(instance_path: str | Path) -> Path:
    return Path(instance_path) / "google_token.json"


def load_client_credentials(instance_path: str | Path) -> dict[str, str] | None:
    """Load Google OAuth client ID and secret from environment or instance JSON."""
    env_id = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    env_secret = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    if env_id and env_secret:
        return {
            "client_id": env_id,
            "client_secret": env_secret,
            "redirect_uri": os.environ.get("GOOGLE_REDIRECT_URI", "").strip(),
        }

    cred_path = _credentials_file(instance_path)
    if not cred_path.exists():
        return None
    try:
        raw = json.loads(cred_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None

    block = raw.get("web") or raw.get("installed") or raw
    client_id = str(block.get("client_id", "")).strip()
    client_secret = str(block.get("client_secret", "")).strip()
    if not client_id or not client_secret:
        return None
    redirects = block.get("redirect_uris") or []
    redirect_uri = str(block.get("redirect_uri") or (redirects[0] if redirects else "")).strip()
    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
    }


def save_client_credentials(
    instance_path: str | Path, client_id: str, client_secret: str, redirect_uri: str = ""
) -> None:
    """Persist Google OAuth client credentials in the Flask instance directory."""
    path = _credentials_file(instance_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "client_id": client_id.strip(),
        "client_secret": client_secret.strip(),
        "redirect_uri": redirect_uri.strip(),
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _load_token(instance_path: str | Path) -> dict[str, Any] | None:
    token_path = _token_file(instance_path)
    if not token_path.exists():
        return None
    try:
        return json.loads(token_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _save_token(instance_path: str | Path, token: dict[str, Any]) -> None:
    token_path = _token_file(instance_path)
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(json.dumps(token, indent=2), encoding="utf-8")


def disconnect(instance_path: str | Path) -> bool:
    """Remove stored Google OAuth tokens."""
    token_path = _token_file(instance_path)
    if token_path.exists():
        token_path.unlink()
        return True
    return False


def get_connection_status(instance_path: str | Path) -> dict[str, Any]:
    """Return current Google Calendar configuration and OAuth connection state."""
    creds = load_client_credentials(instance_path)
    token = _load_token(instance_path)
    configured = creds is not None
    connected = bool(configured and token and (token.get("access_token") or token.get("refresh_token")))
    account_email = str(token.get("account_email", "")) if token else ""
    if not configured:
        message = "Add Google OAuth Client ID & Secret in Integrations to connect Google Calendar."
    elif not connected:
        message = "OAuth client configured. Click Connect Google Calendar to authorize access."
    else:
        message = f"Connected to Google Calendar ({account_email or 'primary'})."
    return {
        "configured": configured,
        "connected": connected,
        "account_email": account_email or None,
        "message": message,
    }


def build_auth_url(instance_path: str | Path, redirect_uri: str, state: str) -> str:
    """Build the Google OAuth 2.0 consent URL."""
    creds = load_client_credentials(instance_path)
    if creds is None:
        raise GoogleAuthRequiredError(
            "Google OAuth credentials are not configured. Save Client ID and Secret first."
        )
    effective_redirect = creds.get("redirect_uri") or redirect_uri
    params = urllib.parse.urlencode(
        {
            "client_id": creds["client_id"],
            "redirect_uri": effective_redirect,
            "response_type": "code",
            "scope": CALENDAR_SCOPE,
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
    )
    return f"{GOOGLE_AUTH_URL}?{params}"


def _post_form(url: str, form_data: dict[str, str]) -> dict[str, Any]:
    encoded = urllib.parse.urlencode(form_data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=encoded,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise GoogleCalendarError(f"Google OAuth error ({exc.code}): {body}", status_code=502) from exc
    except urllib.error.URLError as exc:
        raise GoogleCalendarError(f"Could not reach Google OAuth service: {exc.reason}", status_code=502) from exc


def exchange_code_for_token(
    instance_path: str | Path, code: str, redirect_uri: str
) -> dict[str, Any]:
    """Exchange an authorization code for OAuth tokens and save them."""
    creds = load_client_credentials(instance_path)
    if creds is None:
        raise GoogleAuthRequiredError("Google OAuth credentials are not configured.")
    effective_redirect = creds.get("redirect_uri") or redirect_uri
    token_data = _post_form(
        GOOGLE_TOKEN_URL,
        {
            "code": code,
            "client_id": creds["client_id"],
            "client_secret": creds["client_secret"],
            "redirect_uri": effective_redirect,
            "grant_type": "authorization_code",
        },
    )
    if "access_token" not in token_data:
        raise GoogleCalendarError("Google OAuth response did not include an access token.")
    token_data["expires_at"] = int(time.time()) + int(token_data.get("expires_in", 3600))
    _save_token(instance_path, token_data)

    # Fetch primary calendar metadata to record the connected account email/id.
    try:
        cal_meta = _api_request(instance_path, "GET", "/calendars/primary")
        token_data["account_email"] = cal_meta.get("id") or cal_meta.get("summary") or "primary"
        _save_token(instance_path, token_data)
    except GoogleCalendarError:
        pass
    return token_data


def _get_valid_access_token(instance_path: str | Path) -> str:
    creds = load_client_credentials(instance_path)
    token = _load_token(instance_path)
    if creds is None or token is None:
        raise GoogleAuthRequiredError(
            "Google Calendar is not connected. Connect your Google account in Integrations first."
        )

    expires_at = int(token.get("expires_at", 0))
    if token.get("access_token") and expires_at > int(time.time()) + 60:
        return str(token["access_token"])

    refresh_token = token.get("refresh_token")
    if not refresh_token:
        if token.get("access_token"):
            return str(token["access_token"])
        raise GoogleAuthRequiredError("Google Calendar session expired. Please reconnect your account.")

    refreshed = _post_form(
        GOOGLE_TOKEN_URL,
        {
            "client_id": creds["client_id"],
            "client_secret": creds["client_secret"],
            "refresh_token": str(refresh_token),
            "grant_type": "refresh_token",
        },
    )
    if "access_token" not in refreshed:
        raise GoogleAuthRequiredError("Could not refresh Google Calendar token. Please reconnect.")
    token["access_token"] = refreshed["access_token"]
    token["expires_at"] = int(time.time()) + int(refreshed.get("expires_in", 3600))
    _save_token(instance_path, token)
    return str(token["access_token"])


def _api_request(
    instance_path: str | Path,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    query: dict[str, str] | None = None,
) -> dict[str, Any]:
    access_token = _get_valid_access_token(instance_path)
    url = f"{GOOGLE_CALENDAR_BASE}{path}"
    if query:
        url = f"{url}?{urllib.parse.urlencode(query)}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        detail = body
        try:
            err_json = json.loads(body)
            detail = err_json.get("error", {}).get("message") or body
        except json.JSONDecodeError:
            pass
        if exc.code == 401:
            raise GoogleAuthRequiredError(
                "Google Calendar authorization expired or was revoked. Please reconnect."
            ) from exc
        raise GoogleCalendarError(
            f"Google Calendar API error ({exc.code}): {detail}",
            status_code=502 if exc.code >= 500 else 400,
        ) from exc
    except urllib.error.URLError as exc:
        raise GoogleCalendarError(
            f"Could not reach Google Calendar API: {exc.reason}", status_code=502
        ) from exc


def _local_tzinfo():
    return datetime.now().astimezone().tzinfo


def _to_rfc3339(date_str: str, time_str: str) -> str:
    dt = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
    return dt.replace(tzinfo=_local_tzinfo()).isoformat()


def _parse_google_dt(dt_obj: dict[str, Any]) -> tuple[str, str, bool]:
    if "dateTime" in dt_obj:
        parsed = datetime.fromisoformat(str(dt_obj["dateTime"]).replace("Z", "+00:00"))
        local_dt = parsed.astimezone(_local_tzinfo())
        return local_dt.date().isoformat(), local_dt.strftime("%H:%M"), False
    all_day_date = str(dt_obj.get("date", date.today().isoformat()))
    return all_day_date, "00:00", True


def normalize_google_event(raw: dict[str, Any]) -> dict[str, Any]:
    """Convert a Google Calendar event resource into the planner's event structure."""
    start_date, start_time, all_day = _parse_google_dt(raw.get("start") or {})
    end_date, end_time, _ = _parse_google_dt(raw.get("end") or {})
    if all_day:
        end_time = "23:59"

    reminders_obj = raw.get("reminders") or {}
    overrides = reminders_obj.get("overrides") or []
    reminder_minutes = int(overrides[0].get("minutes", 15)) if overrides else 15

    extended = (raw.get("extendedProperties") or {}).get("private") or {}
    priority = str(extended.get("priority", "medium")).lower()
    if priority not in {"high", "medium", "low"}:
        priority = "medium"

    return {
        "id": str(raw.get("id", "")),
        "title": str(raw.get("summary") or "(Untitled event)"),
        "date": start_date,
        "end_date": end_date,
        "start_time": start_time,
        "end_time": end_time,
        "description": str(raw.get("description") or ""),
        "priority": priority,
        "reminder_minutes": reminder_minutes,
        "html_link": str(raw.get("htmlLink") or ""),
        "all_day": all_day,
        "source": "google",
    }


def _build_google_payload(event_data: dict[str, Any]) -> dict[str, Any]:
    event_date = str(event_data["date"])
    start_time = str(event_data["start_time"])
    end_time = str(event_data["end_time"])
    start_dt = datetime.strptime(f"{event_date} {start_time}", "%Y-%m-%d %H:%M")
    end_dt = datetime.strptime(f"{event_date} {end_time}", "%Y-%m-%d %H:%M")
    if end_dt <= start_dt:
        end_dt += timedelta(days=1)

    tz_name = str(_local_tzinfo())
    reminder_minutes = int(event_data.get("reminder_minutes", 15))
    priority = str(event_data.get("priority", "medium")).lower()

    payload: dict[str, Any] = {
        "summary": str(event_data["title"]),
        "description": str(event_data.get("description", "")),
        "start": {"dateTime": start_dt.replace(tzinfo=_local_tzinfo()).isoformat()},
        "end": {"dateTime": end_dt.replace(tzinfo=_local_tzinfo()).isoformat()},
        "reminders": {
            "useDefault": False,
            "overrides": [{"method": "popup", "minutes": max(0, min(40320, reminder_minutes))}],
        },
        "extendedProperties": {"private": {"priority": priority, "source": "smart_planner"}},
    }
    if tz_name and "/" in tz_name:
        payload["start"]["timeZone"] = tz_name
        payload["end"]["timeZone"] = tz_name
    return payload


def list_events(
    instance_path: str | Path, start_date: str, end_date: str
) -> list[dict[str, Any]]:
    """Fetch Google Calendar events between start_date and end_date (inclusive)."""
    time_min = _to_rfc3339(start_date, "00:00")
    end_dt = datetime.strptime(f"{end_date} 23:59", "%Y-%m-%d %H:%M") + timedelta(minutes=1)
    time_max = end_dt.replace(tzinfo=_local_tzinfo()).isoformat()
    result = _api_request(
        instance_path,
        "GET",
        "/calendars/primary/events",
        query={
            "timeMin": time_min,
            "timeMax": time_max,
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": "250",
        },
    )
    items = result.get("items") or []
    return [normalize_google_event(item) for item in items if item.get("status") != "cancelled"]


def create_event(instance_path: str | Path, event_data: dict[str, Any]) -> dict[str, Any]:
    """Create an event on the user's primary Google Calendar and return the confirmed event."""
    payload = _build_google_payload(event_data)
    created = _api_request(instance_path, "POST", "/calendars/primary/events", payload=payload)
    if not created.get("id"):
        raise GoogleCalendarError("Google Calendar did not confirm event creation (missing event ID).")
    return normalize_google_event(created)


def update_event(
    instance_path: str | Path, event_id: str, event_data: dict[str, Any]
) -> dict[str, Any]:
    """Update or reschedule an existing Google Calendar event."""
    payload = _build_google_payload(event_data)
    updated = _api_request(
        instance_path,
        "PATCH",
        f"/calendars/primary/events/{urllib.parse.quote(event_id, safe='')}",
        payload=payload,
    )
    if not updated.get("id"):
        raise GoogleCalendarError("Google Calendar did not confirm the event update.")
    return normalize_google_event(updated)


def delete_event(instance_path: str | Path, event_id: str) -> None:
    """Delete an existing Google Calendar event."""
    _api_request(
        instance_path,
        "DELETE",
        f"/calendars/primary/events/{urllib.parse.quote(event_id, safe='')}",
    )
