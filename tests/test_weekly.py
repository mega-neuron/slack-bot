from datetime import UTC, date, datetime, timedelta

from app.db.models import Call, CallAnalysis, Rep
from app.deals.status import DealStatus
from app.reports.weekly import Period, RepStats, WeeklyReport, compute_rep_stats, report_period
from app.slack.blocks import call_list_chunks, weekly_report_blocks

TZ = "America/New_York"


def _call(rep: Rep, outcome: str, day: int = 1) -> Call:
    call = Call(conference_record=f"conferenceRecords/{id(object())}", started_at=datetime(2026, 12, day, 15, tzinfo=UTC))
    call.rep = rep
    call.analysis = CallAnalysis(
        summary="s", ai_outcome=outcome, primary_objection_category="none", prospect_name="Jane", prospect_company="Co"
    )
    return call


def test_saturday_report_covers_previous_saturday_to_friday():
    period = report_period(date(2026, 12, 12), TZ)  # a Saturday
    assert period.start.date() == date(2026, 12, 5)
    assert period.end.date() == date(2026, 12, 12)
    assert period.start.weekday() == 5  # Saturday
    assert (period.end - timedelta(days=1)).weekday() == 4  # Friday
    assert period.label == "Dec 05 – Dec 11, 2026"


def test_rep_stats_count_calls_closed_and_rate():
    john, sarah = Rep(name="John"), Rep(name="Sarah")
    calls = [_call(john, "closed_on_call"), _call(john, "follow_up"), _call(john, "verbal_commit"), _call(sarah, "lost")]
    stats = {s.rep_name: s for s in compute_rep_stats(["John", "Sarah", "Idle Rep"], calls)}

    assert (stats["John"].calls, stats["John"].closed) == (3, 1)
    assert round(stats["John"].close_rate, 3) == 0.333
    assert (stats["Sarah"].calls, stats["Sarah"].closed) == (1, 0)
    assert stats["Idle Rep"].calls == 0 and stats["Idle Rep"].close_rate is None


def test_report_blocks_show_team_totals_and_each_rep():
    report = WeeklyReport(
        period=report_period(date(2026, 12, 12), TZ),
        reps=[RepStats("John", 4, 2), RepStats("Sarah", 2, 0)],
        previous={"John": RepStats("John", 3, 2)},
        pending_calls=1,
    )
    blocks = weekly_report_blocks(report)
    text = str(blocks)
    assert "*Calls*\\n6" in text
    assert "*Close rate*\\n33%" in text
    assert "*John* — 4 calls (+1), 2 closed (=), close rate 50%" in text
    assert "*Sarah* — 2 calls, 0 closed, close rate 0%" in text
    assert "1 call(s) from this period are still being processed" in text


def test_call_list_splits_into_slack_sized_chunks():
    rep = Rep(name="John")
    calls = [_call(rep, "closed_on_call") for _ in range(120)]
    for i, c in enumerate(calls):
        c.id = i + 1
        c.recording_url = "https://drive.google.com/file/d/" + "x" * 40 + "/view"
    report = WeeklyReport(period=Period(datetime(2026, 12, 1, tzinfo=UTC), datetime(2026, 12, 8, tzinfo=UTC)),
                          reps=[], previous={}, calls=calls,
                          statuses={c.id: DealStatus.CLOSED for c in calls})
    chunks = call_list_chunks(report, TZ)
    assert len(chunks) > 1
    assert all(len(c) <= 3000 for c in chunks)
    assert sum(c.count(":white_check_mark:") for c in chunks) == 120
