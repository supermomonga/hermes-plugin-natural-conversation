"""Minimal kokoro.io Bot REST access: the messages before a given one.

Only ``GET /api/v1/bot/channels/{channel_id}/messages`` is used, with the bot's access token.
The request is bounded in time and size and never follows a redirect, so the token cannot leak
to another host.
"""
from __future__ import annotations

import json
import re
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

from .core import MAX_HISTORY, NoRedirect

DEFAULT_BASE_URL = 'https://kokoro.io'
USER_AGENT = 'hermes-plugin-natural-conversation'
MAX_RESPONSE_BYTES = 1024 * 1024
REQUEST_TIMEOUT = 2.0
CALL_TIMEOUT = 2.5

_MESSAGE_ID = re.compile(r'[1-9][0-9]{0,18}')
_CHANNEL_ID = re.compile(r'[A-Z0-9]{9,32}')


def valid_message_id(value) -> bool:
    return isinstance(value, str) and _MESSAGE_ID.fullmatch(value) is not None


def valid_channel_id(value) -> bool:
    return isinstance(value, str) and _CHANNEL_ID.fullmatch(value) is not None


def base_url(value) -> str | None:
    """``value`` as a server URL without the trailing slash, or ``None`` when it is not http(s)."""
    url = value.strip().rstrip('/') if isinstance(value, str) else ''
    parts = urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.netloc or parts.query or parts.fragment:
        return None
    return url


def get_messages_before(token: str, base: str, channel_id: str, message_id: str, limit: int, transport=None):
    """The ``limit`` messages just before ``message_id`` in the channel, newest first."""
    if not valid_channel_id(channel_id) or not valid_message_id(message_id):
        raise ValueError('invalid kokoro.io ID')
    if type(limit) is not int or not 1 <= limit <= MAX_HISTORY:
        raise ValueError('invalid history limit')
    if base_url(base) != base:
        raise ValueError('invalid kokoro.io URL')
    request = Request(f'{base}/api/v1/bot/channels/{channel_id}/messages?before_id={message_id}&limit={limit}',
                      headers={'X-Access-Token': token, 'Accept': 'application/json', 'User-Agent': USER_AGENT},
                      method='GET')
    opener = transport if transport is not None else build_opener(NoRedirect())
    with opener.open(request, timeout=REQUEST_TIMEOUT) as response:
        payload = response.read(MAX_RESPONSE_BYTES + 1)
    if len(payload) > MAX_RESPONSE_BYTES:
        raise ValueError('response too large')
    return json.loads(payload)
