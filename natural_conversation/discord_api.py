"""Minimal Discord REST access and mention classification.

Only three read-only endpoints are used: the current bot user, a single message and the
messages just before it. Every request is bounded in time and size and never follows a
redirect, so the bot token cannot leak to another host.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from urllib.request import HTTPRedirectHandler, Request, build_opener

API_BASE = 'https://discord.com/api/v10'
USER_AGENT = 'DiscordBot (https://github.com/NousResearch/hermes-agent, 1.0)'
DISCORD_EPOCH_MS = 1420070400000
MAX_RESPONSE_BYTES = 1024 * 1024
REQUEST_TIMEOUT = 2.0
CALL_TIMEOUT = 2.5
MAX_HISTORY = 10

# Message types: https://discord.com/developers/docs/resources/message#message-object-message-types
DEFAULT_MESSAGE = 0
REPLY_MESSAGE = 19

EXPLICIT = 'explicit'
REPLY = 'reply'
AMBIENT = 'ambient'
UNKNOWN = 'unknown'

_SNOWFLAKE = re.compile(r'[1-9][0-9]{16,19}')


def valid_id(value) -> bool:
    return isinstance(value, str) and _SNOWFLAKE.fullmatch(value) is not None


def snowflake_ms(value: str) -> int:
    """Creation time of a Discord snowflake in Unix milliseconds."""
    return (int(value) >> 22) + DISCORD_EPOCH_MS


class NoRedirect(HTTPRedirectHandler):
    """Refuse redirects so the Authorization header is only ever sent to Discord."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _get_json(token: str, path: str, transport=None):
    request = Request(f'{API_BASE}{path}', headers={
        'Authorization': f'Bot {token}',
        'Accept': 'application/json',
        'User-Agent': USER_AGENT,
    }, method='GET')
    opener = transport if transport is not None else build_opener(NoRedirect())
    with opener.open(request, timeout=REQUEST_TIMEOUT) as response:
        payload = response.read(MAX_RESPONSE_BYTES + 1)
    if len(payload) > MAX_RESPONSE_BYTES:
        raise ValueError('response too large')
    return json.loads(payload)


def get_current_user(token: str, transport=None):
    return _get_json(token, '/users/@me', transport)


def get_message(token: str, channel_id: str, message_id: str, transport=None):
    if not valid_id(channel_id) or not valid_id(message_id):
        raise ValueError('invalid Discord snowflake')
    return _get_json(token, f'/channels/{channel_id}/messages/{message_id}', transport)


def get_messages_before(token: str, channel_id: str, message_id: str, limit: int, transport=None):
    if not valid_id(channel_id) or not valid_id(message_id):
        raise ValueError('invalid Discord snowflake')
    if type(limit) is not int or not 1 <= limit <= MAX_HISTORY:
        raise ValueError('invalid history limit')
    return _get_json(token, f'/channels/{channel_id}/messages?before={message_id}&limit={limit}', transport)


@dataclass(frozen=True)
class BotIdentity:
    user_id: str
    name: str = ''


def parse_bot_identity(data) -> BotIdentity | None:
    """Read the bot's user ID and display name from a ``/users/@me`` response."""
    if not isinstance(data, dict) or not valid_id(data.get('id')) or data.get('bot') is not True:
        return None
    name = data.get('global_name') or data.get('username') or ''
    return BotIdentity(data['id'], name if isinstance(name, str) else '')


def _is_reply_to(data: dict, channel_id: str, user_id: str) -> bool:
    reference = data.get('message_reference')
    referenced = data.get('referenced_message')
    if data.get('type') != REPLY_MESSAGE or not isinstance(reference, dict) or not isinstance(referenced, dict):
        return False
    author = referenced.get('author')
    return (reference.get('channel_id') == channel_id and referenced.get('channel_id') == channel_id
            and isinstance(author, dict) and author.get('id') == user_id)


def classify_mention(data, channel_id: str, message_id: str, bot_id: str) -> str:
    """Classify the Discord copy of a message relative to the bot.

    ``explicit``: the text mentions the bot and Discord agrees. ``reply``: a reply to one of the
    bot's own messages. ``ambient``: anything else with text. ``unknown``: the metadata does not
    let us decide, so the caller should stay silent.
    """
    if not isinstance(data, dict) or data.get('channel_id') != channel_id or data.get('id') != message_id:
        return UNKNOWN
    content, mentions = data.get('content'), data.get('mentions')
    if not isinstance(content, str) or not content.strip() or not isinstance(mentions, list):
        return UNKNOWN
    inline = f'<@{bot_id}>' in content or f'<@!{bot_id}>' in content
    discord_mentions_bot = any(isinstance(user, dict) and user.get('id') == bot_id for user in mentions)
    if inline:
        return EXPLICIT if discord_mentions_bot else UNKNOWN
    if _is_reply_to(data, channel_id, bot_id):
        return REPLY
    return AMBIENT
