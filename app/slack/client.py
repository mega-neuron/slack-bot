from functools import lru_cache

from slack_sdk import WebClient

from app.config import get_settings


@lru_cache
def slack_client() -> WebClient:
    token = get_settings().slack_bot_token
    if token is None:
        raise RuntimeError("SLACK_BOT_TOKEN is not set")
    return WebClient(token=token.get_secret_value())


def post_message(channel: str, text: str, blocks: list[dict] | None = None, thread_ts: str | None = None) -> str:
    """Post a message and return its timestamp (usable as a thread parent)."""
    response = slack_client().chat_postMessage(channel=channel, text=text, blocks=blocks, thread_ts=thread_ts)
    return response["ts"]


def notify_ops(text: str) -> None:
    channel = get_settings().slack_ops_channel
    if channel and get_settings().slack_bot_token:
        post_message(channel, text)
