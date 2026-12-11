"""Scheduled Phase 3 work: sync Airtable, match payments to calls, keep the review queue current."""

import logging

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.db.models import Call, DealMatch, ReviewItem
from app.db.session import session_scope
from app.deals.airtable_sync import fetch_records, sync_payments
from app.deals.matcher import match_payments
from app.deals.review import refresh_review_items
from app.slack.blocks import review_item_blocks
from app.slack.client import notify_ops, post_message, slack_client

log = logging.getLogger(__name__)


def run_airtable_sync() -> dict[str, int]:
    """Fetch payments, attribute them to calls, update the review queue and its Slack messages."""
    try:
        records = fetch_records()
    except Exception as exc:
        log.exception("Airtable fetch failed")
        notify_ops(f":warning: Airtable sync failed: {exc}")
        raise

    with session_scope() as session:
        synced = sync_payments(session, records)
        matched = match_payments(session)
        new_items, resolved_items = refresh_review_items(session)
        resolved_in_slack = [i.id for i in resolved_items if i.slack_ts]
    result = {
        "payments_created": synced.created,
        "payments_updated": synced.updated,
        "payments_deleted": synced.deleted,
        "records_skipped": synced.skipped,
        "matched_confirmed": matched.confirmed,
        "matched_needs_review": matched.needs_review,
        "payments_without_call": matched.unmatched_payments,
        "review_items_new": len(new_items),
        "review_items_auto_resolved": len(resolved_items),
    }
    log.info("Airtable sync: %s", result)
    post_review_items(refresh_ids=resolved_in_slack)
    return result


def load_review_item(session, item_id: int) -> ReviewItem:
    return session.scalar(
        select(ReviewItem)
        .where(ReviewItem.id == item_id)
        .options(
            selectinload(ReviewItem.call).selectinload(Call.participants),
            selectinload(ReviewItem.call).selectinload(Call.analysis),
            selectinload(ReviewItem.call).selectinload(Call.rep),
            selectinload(ReviewItem.match).selectinload(DealMatch.payment),
        )
    )


def post_review_items(refresh_ids: list[int] = ()) -> int:
    """Post open review items that aren't in Slack yet, and refresh the messages of `refresh_ids`."""
    settings = get_settings()
    if not settings.slack_review_channel or settings.slack_bot_token is None:
        return 0
    posted = 0
    with session_scope() as session:
        unposted = session.scalars(
            select(ReviewItem.id).where(ReviewItem.resolved.is_(False), ReviewItem.slack_ts.is_(None)).order_by(ReviewItem.id)
        ).all()
        for item_id in unposted:
            item = load_review_item(session, item_id)
            try:
                item.slack_ts = post_message(
                    settings.slack_review_channel, "Sales review item", review_item_blocks(item, settings.timezone)
                )
                item.slack_channel = settings.slack_review_channel
                session.commit()
                posted += 1
            except Exception:
                log.exception("Could not post review item %s", item_id)

        # Items resolved automatically (e.g. the payment arrived) still show buttons in Slack.
        for item_id in refresh_ids:
            try:
                update_review_message(load_review_item(session, item_id))
            except Exception:
                log.exception("Could not update review item %s", item_id)
    return posted


def update_review_message(item: ReviewItem) -> None:
    if item.slack_ts and item.slack_channel:
        slack_client().chat_update(
            channel=item.slack_channel, ts=item.slack_ts, text="Sales review item",
            blocks=review_item_blocks(item, get_settings().timezone),
        )
