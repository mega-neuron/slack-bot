from app.google.calendar import Attendee, CalendarEvent
from app.pipeline.classify import is_internal, sales_call_skip_reason

DOMAINS = ["acme.com"]


def _event(title: str, *emails: str) -> CalendarEvent:
    return CalendarEvent(id="e1", title=title, organizer_email=emails[0], attendees=[Attendee(e, None) for e in emails])


def test_is_internal_matches_domain_and_subdomains():
    assert is_internal("john@acme.com", DOMAINS)
    assert is_internal("John@Sales.Acme.com", DOMAINS)
    assert not is_internal("buyer@notacme.com", DOMAINS)
    assert not is_internal("buyer@gmail.com", DOMAINS)


def test_meeting_with_external_attendee_is_sales_call():
    assert sales_call_skip_reason(_event("Intro", "john@acme.com", "buyer@gmail.com"), DOMAINS, []) is None


def test_internal_only_meeting_is_skipped():
    reason = sales_call_skip_reason(_event("Standup", "john@acme.com", "sarah@acme.com"), DOMAINS, [])
    assert reason == "no external attendees"


def test_missing_calendar_event_is_skipped():
    assert sales_call_skip_reason(None, DOMAINS, []) == "no matching calendar event"


def test_title_keywords_filter():
    event = _event("Partnership chat", "john@acme.com", "buyer@gmail.com")
    assert sales_call_skip_reason(event, DOMAINS, ["discovery", "demo"]) is not None
    event.title = "Product Demo with Buyer"
    assert sales_call_skip_reason(event, DOMAINS, ["discovery", "demo"]) is None
