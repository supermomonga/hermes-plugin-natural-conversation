"""What every platform shares: decision labels, limits and the result of inspecting a message.

A platform module (``discord_platform``, ``kokoroio``) turns an admitted message into an
:class:`Inspection`, or raises :class:`Silent` when the message must get no reply. Everything
after that (modes, the classifier, rate limits, logging) is platform-neutral.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler

# How a message relates to the bot.
EXPLICIT = 'explicit'  # it mentions the bot
REPLY = 'reply'        # a platform reply to one of the bot's messages
AMBIENT = 'ambient'    # anything else with text: the classifier decides
UNKNOWN = 'unknown'    # the metadata does not let us decide, so stay silent

# At most this many earlier messages go to the classifier, each at most this long.
MAX_HISTORY = 10
MAX_TEXT_LENGTH = 500
# A message older than this when it reaches the plugin (a replay after a restart, a long
# queue) is no longer worth a reply.
CURRENT_MAX_AGE_MS = 120_000
# Allowed clock skew for "future" messages, and the time budget for the classification.
DECISION_DEADLINE_MS = 12_000

# (limit, since_ms) -> earlier messages as [{'speaker', 'text'}], oldest first.
History = Callable[[int, int], Awaitable[list[dict]]]


class Silent(Exception):
    """Consume the message without a reply; ``reason`` goes to the log."""

    def __init__(self, reason: str, decision: str = UNKNOWN):
        super().__init__(reason)
        self.reason = reason
        self.decision = decision


@dataclass(frozen=True)
class Inspection:
    """What a platform found out about one message.

    ``body`` is the text the classifier may see, or ``None`` when the message must not be
    classified. ``history`` fetches the earlier messages; ``None`` means the platform has no
    history to offer, and the message is classified on its own.
    """

    status: str
    body: str | None = None
    bot_name: str = ''
    history: History | None = None


class NoRedirect(HTTPRedirectHandler):
    """Refuse redirects so credentials are only ever sent to the host they are meant for."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def failure_reason(exc: BaseException) -> str:
    if isinstance(exc, Silent):
        return exc.reason
    if isinstance(exc, HTTPError):
        return f'http-{exc.code:d}'
    if isinstance(exc, TimeoutError):
        return 'timeout'
    return type(exc).__name__


async def bounded(func, *args, timeout: float):
    """Run a blocking call in a thread, giving up after ``timeout`` seconds."""
    return await asyncio.wait_for(asyncio.to_thread(func, *args), timeout=timeout)


def field(obj, key: str, default=None):
    """``obj[key]`` for mappings, ``obj.key`` otherwise.

    Hook payloads are live objects in-process but plain records when plugins run in the plugin
    host, and the gateway source is a dict in one hook and an object in the other.
    """
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def enum_value(value) -> str:
    """An enum's value (``Platform.DISCORD`` -> ``'discord'``); the plugin host already sends the value."""
    value = value if isinstance(value, str) else field(value, 'value', '')
    return value if isinstance(value, str) else ''
