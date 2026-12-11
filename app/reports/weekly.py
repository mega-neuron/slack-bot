"""Weekly per-rep performance: total calls, closed deals, close rate."""

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.db.models import Call, CallStatus, Rep
from app.deals.status import DealStatus, deal_statuses, is_closed


@dataclass
class Period:
    start: datetime  # inclusive
    end: datetime  # exclusive

    @property
    def label(self) -> str:
        last_day = (self.end - timedelta(days=1)).date()
        return f"{self.start:%b %d} – {last_day:%b %d, %Y}"


@dataclass
class RepStats:
    rep_name: str
    calls: int = 0
    closed: int = 0
    unidentified: int = 0  # can't be checked against payments; excluded from the close rate
    awaiting_payment: int = 0
    in_review: int = 0

    @property
    def checked(self) -> int:
        return self.calls - self.unidentified

    @property
    def close_rate(self) -> float | None:
        return self.closed / self.checked if self.checked else None


@dataclass
class WeeklyReport:
    period: Period
    reps: list[RepStats]
    previous: dict[str, RepStats]
    calls: list[Call] = field(default_factory=list)
    statuses: dict[int, DealStatus] = field(default_factory=dict)
    pending_calls: int = 0  # ended in the period but not analyzed yet
    payments_checked: bool = False  # True when closed deals come from Airtable

    @property
    def total(self) -> RepStats:
        return sum_stats("Team", self.reps)

    @property
    def previous_total(self) -> RepStats:
        return sum_stats("Team", list(self.previous.values()))


def sum_stats(name: str, stats: list[RepStats]) -> RepStats:
    return RepStats(
        name,
        calls=sum(s.calls for s in stats),
        closed=sum(s.closed for s in stats),
        unidentified=sum(s.unidentified for s in stats),
        awaiting_payment=sum(s.awaiting_payment for s in stats),
        in_review=sum(s.in_review for s in stats),
    )


def report_period(report_date: date, tz: str) -> Period:
    """The 7 full days before `report_date` (a Saturday report covers Saturday–Friday)."""
    zone = ZoneInfo(tz)
    end = datetime.combine(report_date, time.min, tzinfo=zone)
    return Period(start=end - timedelta(days=7), end=end)


def compute_rep_stats(
    rep_names: list[str], calls: list[Call], statuses: dict[int, DealStatus] | None = None
) -> list[RepStats]:
    stats = {name: RepStats(name) for name in rep_names}
    for call in calls:
        name = call.rep.name if call.rep else "Unassigned"
        entry = stats.setdefault(name, RepStats(name))
        entry.calls += 1
        if statuses is None:
            entry.closed += is_closed(call)
            continue
        status = statuses[call.id]
        entry.closed += status == DealStatus.CLOSED
        entry.unidentified += status == DealStatus.UNIDENTIFIED
        entry.awaiting_payment += status == DealStatus.AWAITING_PAYMENT
        entry.in_review += status == DealStatus.NEEDS_REVIEW
    return sorted(stats.values(), key=lambda s: (-s.calls, s.rep_name))


def _analyzed_calls(session: Session, period: Period) -> list[Call]:
    return list(
        session.scalars(
            select(Call)
            .where(Call.status == CallStatus.ANALYZED, Call.started_at >= period.start, Call.started_at < period.end)
            .options(
                selectinload(Call.rep),
                selectinload(Call.analysis),
                selectinload(Call.participants),
                selectinload(Call.matches),
            )
            .order_by(Call.started_at)
        )
    )


def build_weekly_report(session: Session, report_date: date, tz: str) -> WeeklyReport:
    period = report_period(report_date, tz)
    previous_period = Period(period.start - timedelta(days=7), period.start)
    rep_names = list(session.scalars(select(Rep.name).where(Rep.active, Rep.takes_calls)))

    calls = _analyzed_calls(session, period)
    previous_calls = _analyzed_calls(session, previous_period)
    statuses = deal_statuses(session, calls + previous_calls)
    previous = compute_rep_stats(rep_names, previous_calls, statuses)
    pending = session.scalars(
        select(Call.id).where(
            Call.status.in_([CallStatus.AWAITING_ARTIFACTS, CallStatus.TRANSCRIBED, CallStatus.FAILED]),
            Call.started_at >= period.start,
            Call.started_at < period.end,
        )
    ).all()

    return WeeklyReport(
        period=period,
        reps=compute_rep_stats(rep_names, calls, statuses),
        previous={s.rep_name: s for s in previous},
        calls=calls,
        statuses=statuses,
        pending_calls=len(pending),
        payments_checked=get_settings().airtable_enabled,
    )
