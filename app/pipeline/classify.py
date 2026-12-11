"""Pure rules for deciding which meetings are sales calls and who is internal."""

from app.google.calendar import CalendarEvent


def email_domain(email: str) -> str:
    return email.rsplit("@", 1)[-1].lower()


def is_internal(email: str, company_domains: list[str]) -> bool:
    domain = email_domain(email)
    return any(domain == d or domain.endswith("." + d) for d in company_domains)


def sales_call_skip_reason(
    event: CalendarEvent | None, company_domains: list[str], title_keywords: list[str]
) -> str | None:
    """Return why a meeting is NOT a sales call, or None if it is one."""
    if event is None:
        return "no matching calendar event"
    if not any(not is_internal(a.email, company_domains) for a in event.attendees):
        return "no external attendees"
    if title_keywords and not any(k in event.title.lower() for k in title_keywords):
        return f"title '{event.title}' matches none of the sales keywords"
    return None
