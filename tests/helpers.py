from __future__ import annotations

import json
import time

from natural_conversation.discord_api import DISCORD_EPOCH_MS

BOT = '200000000000000001'
USER = '300000000000000001'
OTHER = '300000000000000002'
GUILD = '100000000000000001'
CHANNEL = '110000000000000001'
THREAD = '120000000000000001'


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def snowflake(ms: int, seq: int = 0) -> str:
    return str(((ms - DISCORD_EPOCH_MS) << 22) | seq)


def message(mid: str, *, content='hello', author=USER, bot=False, channel=CHANNEL, **extra) -> dict:
    data = {
        'id': mid, 'channel_id': channel, 'type': 0, 'content': content,
        'author': {'id': author, 'bot': bot}, 'mentions': [], 'mention_roles': [],
        'mention_everyone': False, 'attachments': [], 'embeds': [],
    }
    data.update(extra)
    return data


class FakeResponse:
    def __init__(self, payload: bytes):
        self.payload = payload

    def read(self, n: int) -> bytes:
        return self.payload[:n]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeTransport:
    def __init__(self, body):
        self.payload = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        return FakeResponse(self.payload)
