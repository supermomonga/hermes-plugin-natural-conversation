"""kokoro.io (with the hermes-plugin-kokoroio-adapter platform plugin).

kokoro.io bots cannot read a single message through the API, so the decision uses the message
the adapter received over the bot WebSocket. ``pre_gateway_dispatch`` sees that payload
(``event.raw_message``, a kokoro.io Message) and keeps the few fields the decision needs;
``post_gateway_admission``, which only gets the text with the bot's mention already removed,
picks them up by message ID. The earlier messages for the classifier come from the bot message
history API (``GET /api/v1/bot/channels/{channel_id}/messages``) with the bot's access token.

kokoro.io stores a mention of ``@name`` as ``<@PROFILE_ID|name>`` and a public channel
reference ``#name`` as ``<#CHANNEL_ID|name>`` in ``raw_content``. It has no threads and no
replies. The classifier only receives plain text: no images, mentions or messages still being
generated, and speakers are replaced with aliases (``assistant``, ``current_author``,
``participant_N``) so no profile IDs or names leave the gateway.
"""
from __future__ import annotations

import logging
import re
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from . import kokoroio_api
from .core import (
    AMBIENT,
    CURRENT_MAX_AGE_MS,
    DECISION_DEADLINE_MS,
    EXPLICIT,
    MAX_HISTORY,
    MAX_TEXT_LENGTH,
    UNKNOWN,
    Inspection,
    Silent,
    bounded,
    field,
)
from .kokoroio_api import valid_channel_id, valid_message_id

__all__ = ['KokoroPlatform', 'valid_channel_id', 'valid_message_id']

LOG = logging.getLogger('natural_conversation')
NAME = 'kokoroio'
# The adapter's settings: env var, and the key in the ``kokoroio:`` block and its Desktop page.
TOKEN_ENV = 'KOKOROIO_ACCESS_TOKEN'
URL_ENV, URL_KEY = 'KOKOROIO_URL', 'url'
SCREEN_NAME_ENV, SCREEN_NAME_KEY = 'KOKOROIO_BOT_SCREEN_NAME', 'bot_screen_name'
# Messages seen by pre_gateway_dispatch and not yet decided (unauthorized senders never are).
OBSERVED_LIMIT = 1024

_SCREEN_NAME = re.compile(r'[a-z0-9_-]{1,64}')
_MENTION_MARKUP = re.compile(r'<@([A-Za-z0-9]+)\|([a-z0-9_-]+)>')
_CHANNEL_MARKUP = re.compile(r'<#([A-Za-z0-9]+)\|([^\s<>\[\]]+)>')
# A typed "@name" the server did not turn into markup (an unknown name, or punctuation after it).
_PLAIN_MENTION = re.compile(r'(?<![\w@<|-])@[a-z0-9_-]+', re.IGNORECASE)


def normalize_screen_name(value) -> str:
    """``"@Hermes "`` -> ``"hermes"``; ``""`` when it cannot be a kokoro.io screen name."""
    name = value.strip().lstrip('@').lower() if isinstance(value, str) else ''
    return name if _SCREEN_NAME.fullmatch(name) else ''


def mentions_bot(content: str, screen_name: str) -> bool:
    """The same rule the adapter uses to recognize a mention of the bot."""
    if any(name.lower() == screen_name for _, name in _MENTION_MARKUP.findall(content)):
        return True
    plain = re.compile(rf'(?<![\w@<|-])@{re.escape(screen_name)}(?![\w-])', re.IGNORECASE)
    return plain.search(content) is not None


def mentions_anyone(content: str) -> bool:
    return _MENTION_MARKUP.search(content) is not None or _PLAIN_MENTION.search(content) is not None


def readable_text(content: str) -> str:
    """Turn mention and channel markup back into what the sender typed."""
    content = _MENTION_MARKUP.sub(lambda m: '@' + m.group(2), content)
    return _CHANNEL_MARKUP.sub(lambda m: '#' + m.group(2), content)


def _published_ms(value) -> int | None:
    if not isinstance(value, str):
        return None
    try:
        published = datetime.fromisoformat(value)
    except ValueError:
        return None
    return int(published.timestamp() * 1000) if published.tzinfo is not None else None


def _has_images(data: Mapping) -> bool:
    """Uploaded images; link previews only repeat a URL that is in the text."""
    embeds = data.get('embed_contents')
    return isinstance(embeds, list) and any(isinstance(e, Mapping) and e.get('image') for e in embeds)


@dataclass(frozen=True)
class Observed:
    """The parts of a kokoro.io Message the decision needs."""

    author_id: str
    raw_content: str | None
    published_ms: int | None
    from_bot: bool
    active: bool
    has_images: bool


def observe_payload(data, message_id: str, channel_id: str) -> Observed | None:
    """Read a ``message_created`` payload; ``None`` unless it is the message the event says it is."""
    if not isinstance(data, Mapping) or str(data.get('id', '')) != message_id:
        return None
    channel, profile = data.get('channel'), data.get('profile')
    if not isinstance(channel, Mapping) or channel.get('id') != channel_id or not isinstance(profile, Mapping):
        return None
    author, content = profile.get('id'), data.get('raw_content')
    if not isinstance(author, str) or not author:
        return None
    return Observed(
        author_id=author,
        raw_content=content if isinstance(content, str) else None,
        published_ms=_published_ms(data.get('published_at')),
        from_bot=profile.get('type') != 'user',
        active=data.get('status', 'active') == 'active',
        has_images=_has_images(data),
    )


def classify_mention(observed: Observed, screen_name: str) -> str:
    content = observed.raw_content
    if not observed.active or not isinstance(content, str) or not content.strip():
        return UNKNOWN
    return EXPLICIT if mentions_bot(content, screen_name) else AMBIENT


def ambient_text(observed: Observed, event_text, now_ms: int) -> str | None:
    """Return the text to classify, or ``None`` when the message must not be classified."""
    content, published = observed.raw_content, observed.published_ms
    if (observed.from_bot or not observed.active or observed.has_images or not isinstance(content, str)
            or published is None or not now_ms - CURRENT_MAX_AGE_MS <= published < now_ms + DECISION_DEADLINE_MS
            or mentions_anyone(content)):
        return None
    body = readable_text(content).strip()
    # The gateway may merge or enrich messages; only classify what kokoro.io actually holds.
    if not isinstance(event_text, str) or body != event_text.strip():
        return None
    return body if 0 < len(body) <= MAX_TEXT_LENGTH else None


def select_context(rows, channel_id: str, message_id: str, *, since_ms: int, current_author_id: str,
                   bot_screen_name: str, limit: int = MAX_HISTORY) -> list[dict]:
    """Build the ``previous_messages`` list from the bot message history, oldest first."""
    if (not isinstance(rows, list) or not valid_channel_id(channel_id) or not valid_message_id(message_id)
            or type(since_ms) is not int or not isinstance(current_author_id, str) or not current_author_id
            or not normalize_screen_name(bot_screen_name) or type(limit) is not int
            or not 1 <= limit <= MAX_HISTORY):
        raise ValueError('invalid context input')
    before = int(message_id)
    by_id = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        rid, channel = str(row.get('id', '')), row.get('channel')
        if (valid_message_id(rid) and int(rid) < before and isinstance(channel, Mapping)
                and channel.get('id') == channel_id):
            by_id[int(rid)] = row
    aliases = {current_author_id: 'current_author'}
    result = []
    for mid in sorted(by_id)[-limit:]:
        row = by_id[mid]
        profile, content = row.get('profile'), row.get('raw_content')
        published = _published_ms(row.get('published_at'))
        if (published is None or published < since_ms or not isinstance(profile, Mapping)
                or row.get('status', 'active') != 'active' or row.get('streaming') or not isinstance(content, str)
                or _has_images(row) or mentions_anyone(content)):
            continue
        uid = profile.get('id')
        if profile.get('type') == 'user' and isinstance(uid, str) and uid:
            speaker = aliases.setdefault(uid, f'participant_{len(aliases)}')
        elif profile.get('type') == 'bot' and normalize_screen_name(profile.get('screen_name')) == bot_screen_name:
            speaker = 'assistant'
        else:
            continue  # another bot
        body = readable_text(content).strip()
        if 0 < len(body) <= MAX_TEXT_LENGTH:
            result.append({'speaker': speaker, 'text': body})
    return result


def _configured(key: str) -> tuple:
    """An adapter setting from config.yaml: the ``kokoroio:`` block, then its Desktop settings page."""
    try:
        from hermes_cli.config import load_config_readonly
        config = load_config_readonly() or {}
    except Exception:
        return ()
    block = config.get('kokoroio')
    entry = ((config.get('plugins') or {}).get('entries') or {}).get('kokoroio')
    settings = entry.get('settings') if isinstance(entry, Mapping) else None
    return tuple(part.get(key) for part in (block, settings) if isinstance(part, Mapping))


class KokoroPlatform:
    name = NAME
    chat_types = ('group',)  # public and private channels; DMs are 'dm'

    def __init__(self, *, secret, now_ms, configured=_configured):
        self._secret = secret
        self._now_ms = now_ms
        self._configured = configured
        self._observed: OrderedDict[tuple[str, str], Observed] = OrderedDict()
        self._warned_screen_name = False

    valid_message_id = staticmethod(valid_message_id)

    @staticmethod
    def scope_key(source) -> tuple:
        return field(source, 'chat_id'), None, None

    def observe(self, event) -> None:
        """Keep what the decision needs from the adapter's payload (no requests)."""
        message_id = field(event, 'message_id')
        channel_id = field(field(event, 'source'), 'chat_id')
        if not valid_message_id(message_id) or not valid_channel_id(channel_id):
            return
        observed = observe_payload(field(event, 'raw_message'), message_id, channel_id)
        if observed is None:
            return
        key = (channel_id, message_id)
        self._observed[key] = observed
        self._observed.move_to_end(key)
        while len(self._observed) > OBSERVED_LIMIT:
            self._observed.popitem(last=False)

    def plain_ambient(self, event, settings) -> bool:
        """Whether the busy guard may drop this message (local metadata only, no requests)."""
        message_id = field(event, 'message_id')
        channel_id = field(field(event, 'source'), 'chat_id')
        screen_name = self.screen_name()
        text = field(event, 'text')
        if not screen_name or not valid_message_id(message_id) or field(event, 'media_urls'):
            return False
        observed = observe_payload(field(event, 'raw_message'), message_id, channel_id)
        if (observed is None or classify_mention(observed, screen_name) != AMBIENT or observed.has_images
                or not isinstance(text, str) or not text.strip()):
            return False
        return readable_text(observed.raw_content).strip() == text.strip()

    def _setting(self, env: str, key: str) -> tuple:
        """The adapter's own order: the env var, then the ``kokoroio:`` block, then its Desktop page."""
        return self._secret(env), *self._configured(key)

    def screen_name(self) -> str:
        """The bot's screen name, from the same settings the adapter reads."""
        for value in self._setting(SCREEN_NAME_ENV, SCREEN_NAME_KEY):
            name = normalize_screen_name(value)
            if name:
                return name
        return ''

    def base_url(self) -> str | None:
        for value in self._setting(URL_ENV, URL_KEY):
            if isinstance(value, str) and value.strip():
                return kokoroio_api.base_url(value)
        return kokoroio_api.DEFAULT_BASE_URL

    async def inspect(self, settings, source: dict, message_id, text) -> Inspection:
        if not valid_message_id(message_id):
            raise Silent('invalid-message-id')
        channel = source.get('chat_id')
        observed = self._observed.pop((channel, message_id), None)
        if observed is None:
            raise Silent('message-not-observed')
        screen_name = self.screen_name()
        if not screen_name:
            if not self._warned_screen_name:
                self._warned_screen_name = True
                LOG.warning('natural-conversation the kokoro.io bot screen name is not set (%s); messages in '
                            'managed kokoro.io channels get no reply', SCREEN_NAME_ENV)
            raise Silent('bot-identity-unavailable')
        status = classify_mention(observed, screen_name)
        if status != AMBIENT:
            return Inspection(status, bot_name=screen_name)
        body = ambient_text(observed, text, self._now_ms())

        async def history(limit: int, since_ms: int) -> list[dict]:
            token, base = self._secret(TOKEN_ENV), self.base_url()
            if not token:
                raise Silent('missing-kokoroio-token')
            if base is None:
                raise Silent('invalid-kokoroio-url')
            rows = await bounded(kokoroio_api.get_messages_before, token, base, channel, message_id, limit,
                                 timeout=kokoroio_api.CALL_TIMEOUT)
            return select_context(rows, channel, message_id, since_ms=since_ms,
                                  current_author_id=observed.author_id, bot_screen_name=screen_name, limit=limit)

        return Inspection(AMBIENT, body, screen_name, history if body is not None else None)
