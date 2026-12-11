"""Block Kit rendering for Slack messages."""

from zoneinfo import ZoneInfo

from app.config import get_settings
from app.db.models import Call, ReviewItem, ReviewKind
from app.deals.status import DEAL_STATUS_LABELS, DealStatus
from app.reports.weekly import RepStats, WeeklyReport

OUTCOME_LABELS = {
    "closed_on_call": "Closed",
    "verbal_commit": "Verbal commit",
    "follow_up": "Follow-up",
    "lost": "Lost",
    "no_decision": "No decision",
}

MAX_SECTION_CHARS = 2900  # Slack section text limit is 3000
MAX_SOURCES = 10


def _rate(stats: RepStats) -> str:
    return "–" if stats.close_rate is None else f"{stats.close_rate:.0%}"


def _delta(current: int, previous: int | None) -> str:
    if previous is None:
        return ""
    diff = current - previous
    return f" ({'+' if diff > 0 else ''}{diff})" if diff else " (=)"


def _stats_line(stats: RepStats, previous: RepStats | None) -> str:
    return (
        f"*{stats.rep_name}* — {stats.calls} calls{_delta(stats.calls, previous and previous.calls)}, "
        f"{stats.closed} closed{_delta(stats.closed, previous and previous.closed)}, "
        f"close rate {_rate(stats)}"
    )


def _split_text(text: str, limit: int = MAX_SECTION_CHARS) -> list[str]:
    """Split text into Slack-sized chunks, preferring line breaks."""
    chunks = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        cut = cut if cut > limit // 2 else limit
        chunks.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return chunks + [text] if text else chunks


def _local(call: Call, tz: str):
    started = call.started_at if call.started_at.tzinfo else call.started_at.replace(tzinfo=ZoneInfo("UTC"))
    return started.astimezone(ZoneInfo(tz))


def _prospect_label(call: Call) -> str:
    analysis = call.analysis
    prospect = analysis.prospect_name or analysis.prospect_email or "Unknown prospect"
    if analysis.prospect_company:
        prospect += f" ({analysis.prospect_company})"
    return prospect


def weekly_report_blocks(report: WeeklyReport) -> list[dict]:
    total, prev_total = report.total, report.previous_total
    blocks: list[dict] = [
        {"type": "header", "text": {"type": "plain_text", "text": f"Weekly sales report · {report.period.label}"}},
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Calls*\n{total.calls}{_delta(total.calls, prev_total.calls)}"},
                {"type": "mrkdwn", "text": f"*Closed deals*\n{total.closed}{_delta(total.closed, prev_total.closed)}"},
                {"type": "mrkdwn", "text": f"*Close rate*\n{_rate(total)} (last week {_rate(prev_total)})"},
            ],
        },
        {"type": "divider"},
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": "\n".join(_stats_line(r, report.previous.get(r.rep_name)) for r in report.reps)
                or "_No reps configured._",
            },
        },
    ]

    if report.payments_checked:
        notes = [
            f"Closed = payment found in Airtable within {get_settings().attribution_window_days} days of the call.",
            "Changes in brackets are vs. the previous week.",
        ]
        if total.awaiting_payment:
            notes.append(f"{total.awaiting_payment} call(s) have no payment yet but are still within the window.")
        if total.in_review:
            notes.append(f"{total.in_review} payment match(es) are waiting for review.")
        if total.unidentified:
            notes.append(
                f"{total.unidentified} call(s) couldn't be checked (no prospect email or phone) "
                "and are left out of the close rate."
            )
    else:
        notes = ["Closed = AI-detected from the call (Airtable isn't connected).",
                 "Changes in brackets are vs. the previous week."]
    if report.pending_calls:
        notes.append(f"{report.pending_calls} call(s) from this period are still being processed and are not counted.")
    blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": " ".join(notes)}]})
    return blocks


def call_list_chunks(report: WeeklyReport, tz: str) -> list[str]:
    """Call-by-call detail for the report thread, split to fit Slack's message limits."""
    lines = []
    for call in report.calls:
        status = report.statuses.get(call.id)
        marker = ":white_check_mark:" if status == DealStatus.CLOSED else "•"
        lines.append(f"{marker} {source_line(call, tz, status, date_format='%a %b %d %H:%M')}")
    if not lines:
        return ["No analyzed calls in this period."]
    lines.append('_Ask me about any call by its number, e.g. "@Sales Insights why didn\'t #123 close?"_')

    chunks, current = [], "*Calls this week*"
    for line in lines:
        if len(current) + len(line) + 1 > MAX_SECTION_CHARS:
            chunks.append(current)
            current = ""
        current = f"{current}\n{line}" if current else line
    chunks.append(current)
    return chunks


def source_line(call: Call, tz: str, status: DealStatus | None = None, date_format: str = "%b %d, %Y") -> str:
    """One-line call reference: number, date, rep, prospect, AI outcome, payment status, recording link."""
    outcome = OUTCOME_LABELS.get(call.analysis.ai_outcome, call.analysis.ai_outcome)
    if status is not None and get_settings().airtable_enabled:
        outcome += f" · {DEAL_STATUS_LABELS[status]}"
    link = f" · <{call.recording_url}|recording>" if call.recording_url else ""
    return (
        f"#{call.id} · {_local(call, tz):{date_format}} · {call.rep.name if call.rep else 'Unassigned'}"
        f" → {_prospect_label(call)} · {outcome}{link}"
    )


def answer_blocks(
    answer: str, sources: list[Call], tz: str, statuses: dict[int, DealStatus] | None = None
) -> list[dict]:
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": chunk}} for chunk in _split_text(answer)]
    if sources:
        statuses = statuses or {}
        lines = [source_line(c, tz, statuses.get(c.id)) for c in sources[:MAX_SOURCES]]
        if len(sources) > MAX_SOURCES:
            lines.append(f"…and {len(sources) - MAX_SOURCES} more")
        blocks.append({"type": "divider"})
        for chunk in _split_text("*Sources*\n" + "\n".join(lines)):
            blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": chunk}]})
    return blocks


def call_card_blocks(call: Call, tz: str) -> list[dict]:
    a = call.analysis
    objections = "\n".join(f"• *{o['category']}*: {o['description']}" for o in a.objections[:5]) or "None raised"
    main_objection = "None" if a.primary_objection_category == "none" else a.primary_objection_category.title()
    blocks = [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*{source_line(call, tz)}*"}},
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Outcome*\n{OUTCOME_LABELS.get(a.ai_outcome, a.ai_outcome)}"},
                {"type": "mrkdwn", "text": f"*Main objection*\n{main_objection}"},
            ],
        },
        {"type": "section", "text": {"type": "mrkdwn", "text": a.summary[:MAX_SECTION_CHARS]}},
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*Objections*\n{objections}"[:MAX_SECTION_CHARS]}},
    ]
    if a.next_steps:
        steps = "\n".join(f"• {s}" for s in a.next_steps[:5])
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f"*Next steps*\n{steps}"[:MAX_SECTION_CHARS]}})
    blocks.append(
        {"type": "context", "elements": [{"type": "mrkdwn", "text": "Mention me in this thread to ask about this call."}]}
    )
    return blocks


HELP_TEXT = """Ask me about sales calls in plain English. For example:
• How many calls did John make this week?
• How many deals did Sarah close last month?
• Show me all calls where pricing was the main objection.
• Summarize call #123  (or paste the recording link)
• Why wasn't this deal closed?  (in a call's thread)
I answer from the analyzed call data and list the calls behind each answer."""


REVIEW_TITLES = {
    ReviewKind.MATCH: ":mag: *Possible payment match — please confirm*",
    ReviewKind.UNIDENTIFIED: ":grey_question: *Can't check this call for a payment* — no prospect email or phone",
    ReviewKind.AI_CLOSED_NO_PAYMENT: ":warning: *AI says this call closed, but no payment was found*",
    ReviewKind.PAID_BUT_AI_LOST: ":warning: *Payment matched, but the AI judged this call lost* — is the match right?",
}


def _button(text: str, action_id: str, item: ReviewItem, style: str | None = None) -> dict:
    button = {"type": "button", "text": {"type": "plain_text", "text": text}, "action_id": action_id, "value": str(item.id)}
    if style:
        button["style"] = style
    return button


def review_item_blocks(item: ReviewItem, tz: str) -> list[dict]:
    lines = [REVIEW_TITLES[ReviewKind(item.kind)], source_line(item.call, tz)]
    if item.match is not None:
        payment = item.match.payment
        amount = f" · {payment.amount:,.2f}" if payment.amount is not None else ""
        lines.append(
            f"Payment `{payment.airtable_record_id}`: {payment.name or '–'} <{payment.email or 'no email'}>"
            f"{amount} · paid {payment.paid_at:%b %d, %Y} · matched by *{item.match.method.replace('_', ' + ')}*"
        )
    if item.kind in (ReviewKind.UNIDENTIFIED, ReviewKind.AI_CLOSED_NO_PAYMENT):
        attendees = ", ".join(f"{p.name or ''} <{p.email}>".strip() for p in item.call.external_participants) or "none"
        lines.append(f"External attendees: {attendees}")
    blocks: list[dict] = [{"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(lines)[:MAX_SECTION_CHARS]}}]

    if item.resolved:
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": f":white_check_mark: {item.resolution}"}]})
        return blocks
    if item.kind == ReviewKind.MATCH:
        buttons = [_button("Confirm", "review_confirm", item, "primary"), _button("Not this call", "review_reject", item)]
    elif item.kind == ReviewKind.PAID_BUT_AI_LOST:
        buttons = [_button("Match is right", "review_dismiss", item, "primary"), _button("Wrong match", "review_reject", item, "danger")]
    else:
        buttons = [_button("Link a payment", "review_link", item, "primary"), _button("No purchase / dismiss", "review_dismiss", item)]
    blocks.append({"type": "actions", "elements": buttons})
    return blocks


def link_payment_modal(item_id: int) -> dict:
    return {
        "type": "modal",
        "callback_id": "review_link_modal",
        "private_metadata": str(item_id),
        "title": {"type": "plain_text", "text": "Link a payment"},
        "submit": {"type": "plain_text", "text": "Link"},
        "blocks": [
            {
                "type": "input",
                "block_id": "payment",
                "label": {"type": "plain_text", "text": "Airtable record ID or payer email"},
                "element": {
                    "type": "plain_text_input",
                    "action_id": "ref",
                    "placeholder": {"type": "plain_text", "text": "recXXXXXXXXXXXXXX or jane@example.com"},
                },
            }
        ],
    }
