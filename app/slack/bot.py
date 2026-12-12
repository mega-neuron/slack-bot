"""Slack question bot (Socket Mode): answers @mentions and direct messages in threads."""

import logging
import re
import threading
from collections import OrderedDict

from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler
from slack_sdk import WebClient

from app.config import get_settings
from app.db.session import session_scope
from app.qa.context import strip_mentions
from app.qa.service import AccessDenied, handle_question
from app.deals.review import ReviewError, apply_review_action, can_review, link_payment
from app.jobs.deals import load_review_item, update_review_message
from app.slack.blocks import HELP_TEXT, answer_blocks, link_payment_modal

log = logging.getLogger(__name__)

# Slack can deliver the same message more than once (retries after a slow or dropped connection).
_SEEN_MAX = 1000
_seen: OrderedDict[tuple[str, str], None] = OrderedDict()
_seen_lock = threading.Lock()


def first_delivery(event: dict) -> bool:
    """True the first time a message is seen; False for redeliveries of the same channel + ts."""
    key = (event.get("channel", ""), event.get("ts", ""))
    with _seen_lock:
        if key in _seen:
            return False
        _seen[key] = None
        if len(_seen) > _SEEN_MAX:
            _seen.popitem(last=False)
    return True


def respond(client: WebClient, event: dict) -> None:
    """Answer one Slack message in its thread, replacing a placeholder while Claude works."""
    if not first_delivery(event):
        log.info("Ignoring repeated delivery of message %s", event.get("ts"))
        return
    channel = event["channel"]
    thread_ts = event.get("thread_ts") or event["ts"]
    question = strip_mentions(event.get("text", ""))

    if not question or question.lower() in {"help", "hi", "hello"}:
        client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=HELP_TEXT)
        return

    placeholder = client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=":hourglass_flowing_sand: Looking into it…")
    try:
        with session_scope() as session:
            answer, sources, statuses = handle_question(session, channel, thread_ts, event.get("user"), question)
            blocks = answer_blocks(answer.text, sources, get_settings().timezone, statuses)
        client.chat_update(channel=channel, ts=placeholder["ts"], text=answer.text[:3000], blocks=blocks)
    except AccessDenied as exc:
        client.chat_update(channel=channel, ts=placeholder["ts"], text=str(exc))
    except Exception:
        log.exception("Failed to answer %r", question)
        client.chat_update(
            channel=channel, ts=placeholder["ts"], text=":warning: Sorry, something went wrong answering that. Please try again."
        )


def create_app() -> App:
    settings = get_settings()
    if settings.slack_bot_token is None:
        raise RuntimeError("SLACK_BOT_TOKEN is not set")
    app = App(token=settings.slack_bot_token.get_secret_value())

    @app.event("app_mention")
    def on_mention(event, client):
        respond(client, event)

    @app.event("message")
    def on_message(event, client):
        # Direct messages only; channel messages are handled through @mentions.
        if event.get("channel_type") != "im" or event.get("subtype") or event.get("bot_id"):
            return
        respond(client, event)

    @app.action(re.compile(r"^review_(confirm|reject|dismiss)$"))
    def on_review_button(ack, body, client, action):
        ack()
        user, channel = body["user"]["id"], body["channel"]["id"]
        verb = action["action_id"].removeprefix("review_")
        try:
            with session_scope() as session:
                if not can_review(session, user):
                    raise ReviewError("Only managers can review payment matches.")
                apply_review_action(session, int(action["value"]), verb, user)
                session.flush()
                update_review_message(load_review_item(session, int(action["value"])))
        except ReviewError as exc:
            client.chat_postEphemeral(channel=channel, user=user, text=str(exc))

    @app.action("review_link")
    def on_link_button(ack, body, client, action):
        ack()
        with session_scope() as session:
            allowed = can_review(session, body["user"]["id"])
        if not allowed:
            client.chat_postEphemeral(
                channel=body["channel"]["id"], user=body["user"]["id"], text="Only managers can link payments."
            )
            return
        client.views_open(trigger_id=body["trigger_id"], view=link_payment_modal(int(action["value"])))

    @app.view("review_link_modal")
    def on_link_submit(ack, body, view):
        item_id = int(view["private_metadata"])
        ref = view["state"]["values"]["payment"]["ref"]["value"] or ""
        user = body["user"]["id"]
        try:
            with session_scope() as session:
                item = load_review_item(session, item_id)
                if item is None:
                    raise ReviewError("This review item no longer exists.")
                link_payment(session, item.call_id, ref, user, item_id=item_id)
                session.flush()
                session.expire_all()
                item = load_review_item(session, item_id)
                ack()
                update_review_message(item)
        except ReviewError as exc:
            ack(response_action="errors", errors={"payment": str(exc)})

    return app


def run_bot() -> None:
    settings = get_settings()
    if settings.slack_app_token is None:
        raise RuntimeError("SLACK_APP_TOKEN (xapp-...) is not set; it is required for Socket Mode")
    handler = SocketModeHandler(create_app(), settings.slack_app_token.get_secret_value())
    log.info("Slack question bot connected (Socket Mode)")
    handler.start()
