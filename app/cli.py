import logging
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import typer
from sqlalchemy import func, select

from app.config import get_settings

app = typer.Typer(help="Sales call bot: ingestion, analysis and weekly Slack report.", no_args_is_help=True)


@app.callback()
def _setup(verbose: bool = typer.Option(False, "--verbose", "-v")) -> None:
    # Windows consoles default to a legacy code page that can't print "→" or "–" used in reports.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("googleapiclient").setLevel(logging.WARNING)


@app.command("sync-reps")
def sync_reps_cmd(path: Path = typer.Argument(None, help="Defaults to REPS_FILE (reps.yaml)")) -> None:
    """Load the sales team from reps.yaml into the database."""
    from app.jobs.tasks import sync_reps

    for line in sync_reps(path or Path(get_settings().reps_file)):
        typer.echo(line)


@app.command("check-google")
def check_google(email: str) -> None:
    """Verify domain-wide delegation works for one rep (Meet + Calendar access)."""
    from app.google.auth import google_service
    from app.google.meet import MeetClient

    since = datetime.now(UTC) - timedelta(days=7)
    records = MeetClient(email).list_conference_records(since)
    typer.echo(f"Meet: {len(records)} conference(s) in the last 7 days")
    for record in records[:10]:
        typer.echo(f"  {record.start_time:%Y-%m-%d %H:%M} {record.name} ended={record.end_time is not None}")
    events = google_service("calendar", "v3", email).events().list(calendarId="primary", maxResults=1).execute()
    typer.echo(f"Calendar: OK ({events.get('summary', email)})")


@app.command()
def poll(since_hours: int = typer.Option(None, help="Look back this many hours (default POLL_LOOKBACK_HOURS)")) -> None:
    """Ingest and analyze recently ended calls once."""
    from app.jobs.tasks import run_poll

    typer.echo(run_poll(since_hours))


@app.command("import-call")
def import_call(
    paths: list[Path] = typer.Argument(..., help="Call files (.txt) or folders of them; format in app/pipeline/import_call.py"),
    cards: bool = typer.Option(True, help="Post a Slack card for each newly analyzed call"),
) -> None:
    """Import calls from transcript files instead of Google Meet, analyze them and store them."""
    from app.db.session import session_scope
    from app.jobs.tasks import post_call_cards
    from app.pipeline.import_call import CallFileError, import_call_file

    files = [f for p in paths for f in (sorted(p.glob("*.txt")) if p.is_dir() else [p])]
    if not files:
        raise typer.BadParameter("no .txt call files found")
    failed = 0
    for path in files:
        try:
            with session_scope() as session:
                call, created = import_call_file(session, path)
                session.flush()
                note = "" if created else " (already imported)"
                reason = f": {call.status_reason}" if call.status_reason else ""
                typer.echo(f"#{call.id} {path.name}: {call.status}{reason}{note}")
                failed += call.status == "failed"
        except CallFileError as exc:
            failed += 1
            typer.echo(f"{path.name}: not imported: {exc}", err=True)
    if cards:
        typer.echo(f"Posted {post_call_cards()} call card(s) to Slack")
    if failed:
        raise typer.Exit(1)


@app.command()
def backfill(days: int = typer.Option(30, help="How many days back to ingest")) -> None:
    """Ingest historical calls. The Meet API only keeps conference records for about 30 days."""
    from app.jobs.tasks import run_poll

    typer.echo(run_poll(days * 24))


@app.command()
def retry(call_id: int) -> None:
    """Reset a failed call so the next poll retries it."""
    from app.db.models import Call, CallStatus
    from app.db.session import session_scope

    with session_scope() as session:
        call = session.get(Call, call_id)
        if call is None:
            raise typer.BadParameter(f"No call with id {call_id}")
        call.attempts, call.status = 0, CallStatus.AWAITING_ARTIFACTS
    typer.echo(f"Call {call_id} queued for retry; it will be picked up if it is within the poll lookback window.")


@app.command()
def status() -> None:
    """Show pipeline status counts and recent failures."""
    from app.db.models import Call, CallStatus
    from app.db.session import session_scope

    with session_scope() as session:
        for status_value, count in session.execute(select(Call.status, func.count()).group_by(Call.status)):
            typer.echo(f"{status_value:20} {count}")
        failures = session.scalars(
            select(Call).where(Call.status == CallStatus.FAILED).order_by(Call.started_at.desc()).limit(10)
        )
        for call in failures:
            typer.echo(f"  #{call.id} {call.started_at:%Y-%m-%d} attempts={call.attempts}: {call.status_reason}")


@app.command()
def report(
    report_date: str = typer.Option(None, "--date", help="Report date YYYY-MM-DD (covers the 7 days before it)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print instead of posting to Slack"),
) -> None:
    """Build the weekly report and post it to Slack."""
    from app.jobs.tasks import run_weekly_report

    run_weekly_report(date.fromisoformat(report_date) if report_date else None, dry_run=dry_run)


@app.command("check-airtable")
def check_airtable() -> None:
    """Show how the first Airtable records map to payment fields, to verify the AIRTABLE_*_FIELD settings."""
    from app.deals.airtable_sync import fetch_records, parse_amount, parse_paid_at

    settings = get_settings()
    records = fetch_records()
    typer.echo(f"{len(records)} record(s) in {settings.airtable_table}")
    if not records:
        return
    typer.echo(f"Fields on first record: {', '.join(sorted(records[0]['fields']))}")
    for record in records[:5]:
        f = record["fields"]
        typer.echo(
            f"  {record['id']}: email={f.get(settings.airtable_email_field)!r} "
            f"phone={f.get(settings.airtable_phone_field)!r} name={f.get(settings.airtable_name_field)!r} "
            f"amount={parse_amount(f.get(settings.airtable_amount_field))} "
            f"paid_at={parse_paid_at(f.get(settings.airtable_date_field), record['createdTime'], settings.timezone):%Y-%m-%d}"
        )


@app.command("airtable-sync")
def airtable_sync() -> None:
    """Sync Airtable payments, match them to calls, and update the review queue."""
    from app.jobs.deals import run_airtable_sync

    for key, value in run_airtable_sync().items():
        typer.echo(f"{key:28} {value}")


@app.command()
def review() -> None:
    """List open review items (uncertain matches, unidentified prospects, AI/payment disagreements)."""
    from app.db.models import ReviewItem
    from app.db.session import session_scope
    from app.jobs.deals import load_review_item
    from app.slack.blocks import REVIEW_TITLES, source_line

    with session_scope() as session:
        ids = session.scalars(select(ReviewItem.id).where(ReviewItem.resolved.is_(False)).order_by(ReviewItem.id)).all()
        if not ids:
            typer.echo("No open review items.")
        for item_id in ids:
            item = load_review_item(session, item_id)
            title = REVIEW_TITLES[item.kind].replace("*", "").split(":", 2)[-1].strip()
            typer.echo(f"[{item.id}] {title}\n      {source_line(item.call, get_settings().timezone)}")
            if item.match:
                p = item.match.payment
                typer.echo(f"      payment {p.airtable_record_id}: {p.name} <{p.email}> {p.amount} on {p.paid_at:%Y-%m-%d}")


@app.command()
def resolve(
    item_id: int,
    action: str = typer.Argument(..., help="confirm | reject | dismiss"),
) -> None:
    """Resolve a review item from the terminal."""
    from app.db.session import session_scope
    from app.deals.review import apply_review_action

    with session_scope() as session:
        item = apply_review_action(session, item_id, action, None)
        typer.echo(item.resolution)


@app.command()
def link(call_id: int, payment: str = typer.Argument(..., help="Airtable record ID (rec...) or payer email")) -> None:
    """Manually attribute a payment to a call (counts it as closed)."""
    from app.db.session import session_scope
    from app.deals.review import link_payment

    with session_scope() as session:
        match = link_payment(session, call_id, payment, None)
        typer.echo(f"Linked payment {match.payment.airtable_record_id} to call #{call_id}.")


@app.command()
def ask(question: str, user: str = typer.Option(None, help="Slack user ID to apply their access rules")) -> None:
    """Ask the question bot from the terminal (no Slack needed)."""
    from app.db.session import session_scope
    from app.qa.service import handle_question
    from app.slack.blocks import source_line

    with session_scope() as session:
        answer, sources, statuses = handle_question(session, "cli", None, user, question)
        typer.echo(answer.text)
        if sources:
            typer.echo("\nSources:")
            for call in sources:
                typer.echo(f"  {source_line(call, get_settings().timezone, statuses.get(call.id))}")


@app.command()
def bot() -> None:
    """Run the Slack question bot only (Socket Mode)."""
    from app.slack.bot import run_bot

    run_bot()


@app.command()
def serve() -> None:
    """Run everything: Slack question bot plus scheduled polling and weekly report."""
    from app.jobs.scheduler import start_background_scheduler
    from app.slack.bot import run_bot

    start_background_scheduler()
    run_bot()


@app.command()
def scheduler() -> None:
    """Run continuously: poll for calls and post the weekly report on schedule."""
    from app.jobs.scheduler import run_scheduler

    run_scheduler()


if __name__ == "__main__":
    app()
