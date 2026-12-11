"""Find the Google Calendar event behind a Meet conference to get reliable attendee emails."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.google.auth import google_service


@dataclass
class Attendee:
    email: str
    name: str | None
    organizer: bool = False


@dataclass
class CalendarEvent:
    id: str
    title: str
    organizer_email: str | None
    attendees: list[Attendee] = field(default_factory=list)
    description: str = ""


def _to_event(item: dict) -> CalendarEvent:
    return CalendarEvent(
        id=item["id"],
        title=item.get("summary", ""),
        organizer_email=(item.get("organizer") or {}).get("email"),
        description=item.get("description", ""),
        attendees=[
            Attendee(email=a["email"].lower(), name=a.get("displayName"), organizer=a.get("organizer", False))
            for a in item.get("attendees", [])
            if a.get("email") and not a.get("resource")
        ],
    )


def find_event_for_meeting(subject: str, meeting_code: str, started_at: datetime) -> CalendarEvent | None:
    """Look in `subject`'s calendar near the meeting start for the event whose Meet code matches."""
    svc = google_service("calendar", "v3", subject)
    response = (
        svc.events()
        .list(
            calendarId="primary",
            timeMin=(started_at - timedelta(hours=3)).isoformat(),
            timeMax=(started_at + timedelta(hours=3)).isoformat(),
            singleEvents=True,
            maxResults=250,
        )
        .execute()
    )
    for item in response.get("items", []):
        if (item.get("conferenceData") or {}).get("conferenceId") == meeting_code:
            return _to_event(item)
    return None
