import logging
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.db.models import Call, CallStatus, Rep
from app.db.session import session_scope
from app.pipeline.ingest import poll_calls
from app.reports.weekly import build_weekly_report
from app.slack.blocks import call_card_blocks, call_list_chunks, source_line, weekly_report_blocks
from app.slack.client import notify_ops, post_message, slack_client

log = logging.getLogger(__name__)


def run_poll(since_hours: int | None = None) -> dict[str, int]:
    since = datetime.now(UTC) - timedelta(hours=since_hours) if since_hours else None
    with session_scope() as session:
        counts = poll_calls(session, since)
    log.info("Poll finished: %s", counts)
    if counts.get("failed") or counts.get("rep_errors"):
        notify_ops(f":warning: Call ingestion issues: {counts}. Run `salesbot status` for details.")
    if counts.get(CallStatus.ANALYZED):
        post_call_cards()
    return counts


CARD_MAX_AGE = timedelta(days=3)  # don't flood the channel with cards for backfilled calls


def post_call_cards() -> int:
    """Post a card for each newly analyzed call; questions in a card's thread are about that call."""
    settings = get_settings()
    if not settings.slack_calls_channel or settings.slack_bot_token is None:
        return 0
    posted = 0
    with session_scope() as session:
        calls = session.scalars(
            select(Call)
            .where(
                Call.status == CallStatus.ANALYZED,
                Call.slack_ts.is_(None),
                Call.started_at >= datetime.now(UTC) - CARD_MAX_AGE,
            )
            .options(selectinload(Call.rep), selectinload(Call.analysis))
            .order_by(Call.started_at)
        ).all()
        for call in calls:
            try:
                call.slack_ts = post_message(
                    settings.slack_calls_channel,
                    source_line(call, settings.timezone),
                    call_card_blocks(call, settings.timezone),
                )
                call.slack_channel = settings.slack_calls_channel
                session.commit()
                posted += 1
            except Exception:
                log.exception("Could not post card for call %s", call.id)
    return posted


def run_weekly_report(report_date: date | None = None, dry_run: bool = False) -> None:
    settings = get_settings()
    report_date = report_date or datetime.now(ZoneInfo(settings.timezone)).date()
    if settings.airtable_enabled and not dry_run:
        from app.jobs.deals import run_airtable_sync

        try:
            run_airtable_sync()
        except Exception:
            log.exception("Airtable sync before the weekly report failed; reporting with the last synced payments")
    with session_scope() as session:
        report = build_weekly_report(session, report_date, settings.timezone)
        blocks = weekly_report_blocks(report)
        thread_chunks = call_list_chunks(report, settings.timezone)
        summary = (
            f"Weekly sales report {report.period.label}: {report.total.calls} calls, "
            f"{report.total.closed} closed"
        )

    if dry_run:
        print(summary)
        for block in blocks:
            if block["type"] == "section":
                print(block.get("text", {}).get("text") or " | ".join(f["text"] for f in block["fields"]))
            elif block["type"] == "context":
                print("_" + " ".join(e["text"] for e in block["elements"]) + "_")
        print("\n".join(thread_chunks))
        return

    if not settings.slack_report_channel:
        raise RuntimeError("SLACK_REPORT_CHANNEL is not set")
    ts = post_message(settings.slack_report_channel, summary, blocks)
    for chunk in thread_chunks:
        post_message(
            settings.slack_report_channel,
            chunk,
            [{"type": "section", "text": {"type": "mrkdwn", "text": chunk}}],
            thread_ts=ts,
        )


def sync_reps(path: Path) -> list[str]:
    """Upsert reps from a YAML file. Reps missing from the file are deactivated."""
    entries = yaml.safe_load(path.read_text(encoding="utf-8"))["reps"]
    has_slack = get_settings().slack_bot_token is not None
    seen, messages = set(), []

    with session_scope() as session:
        for entry in entries:
            email = entry["google_email"].strip().lower()
            seen.add(email)
            rep = session.scalar(select(Rep).where(Rep.google_email == email)) or Rep(google_email=email)
            rep.name = entry["name"]
            rep.role = entry.get("role", "rep")
            rep.takes_calls = entry.get("takes_calls", rep.role == "rep")
            rep.active = True
            rep.slack_user_id = entry.get("slack_user_id") or rep.slack_user_id
            if not rep.slack_user_id and has_slack:
                try:
                    lookup = slack_client().users_lookupByEmail(email=entry.get("slack_email", email))
                    rep.slack_user_id = lookup["user"]["id"]
                except Exception as exc:
                    messages.append(f"Could not find Slack user for {rep.name}: {exc}")
            session.add(rep)
            messages.append(f"Synced {rep.name} <{email}> ({rep.role})")

        for rep in session.scalars(select(Rep).where(Rep.google_email.not_in(seen), Rep.active)):
            rep.active = False
            messages.append(f"Deactivated {rep.name} <{rep.google_email}>")
    return messages
