"""Reset the database for a fresh demo recording.

Deletes the bot's call cards and review messages from Slack, then removes every call, payment
mirror, match, review item and Q&A history from the database. Reps are kept.

    python examples/reset_demo.py --yes

Empty the Airtable payments table by hand as well, or the next sync brings the payments back.
"""

import sys

from slack_sdk.errors import SlackApiError
from sqlalchemy import text

from app.config import get_settings
from app.db.session import session_scope
from app.slack.client import slack_client

TABLES = "calls, call_participants, transcripts, call_analyses, payments, deal_matches, review_items, qa_turns"


def main() -> None:
    if "--yes" not in sys.argv:
        sys.exit("This deletes all calls and payments from the database. Run again with --yes to confirm.")
    deleted = 0
    with session_scope() as session:
        messages = list(session.execute(text("select slack_channel, slack_ts from calls where slack_ts is not null")))
        messages += list(session.execute(text("select slack_channel, slack_ts from review_items where slack_ts is not null")))
        if messages and get_settings().slack_bot_token:
            client = slack_client()
            for channel, ts in messages:
                try:
                    client.chat_delete(channel=channel, ts=ts)
                    deleted += 1
                except SlackApiError as exc:
                    print(f"Could not delete Slack message {ts}: {exc.response['error']}")
        session.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
    print(f"Deleted {deleted} Slack message(s) and reset the database. Now empty the Airtable payments table.")


if __name__ == "__main__":
    main()
