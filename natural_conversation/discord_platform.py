"""Discord: decide from the Discord API's copy of the message.

The gateway's text can be merged or enriched, and text that looks like a mention may not be
one, so the message and the history before it are fetched from the Discord API with the bot
token (``DISCORD_BOT_TOKEN``).
"""
from __future__ import annotations

import hashlib
import logging
import time

from . import discord_api, discord_context
from .core import AMBIENT, Inspection, Silent, bounded, failure_reason, field
from .discord_api import BotIdentity, valid_id

LOG = logging.getLogger('natural_conversation')
TOKEN_ENV = 'DISCORD_BOT_TOKEN'
IDENTITY_RETRY_SECONDS = 60.0


def known_plain_ambient(event, channel: str, bot_id: str) -> bool:
    """Decide from local adapter metadata only; never guess for merged or enriched messages."""
    raw = getattr(event, 'raw_message', None)
    mentions = getattr(raw, 'mentions', None)
    content = getattr(raw, 'content', None)
    text = getattr(event, 'text', None)
    mid = getattr(event, 'message_id', None)
    if (not valid_id(mid) or str(getattr(raw, 'id', '')) != mid
            or str(getattr(getattr(raw, 'channel', None), 'id', '')) != channel
            or getattr(raw, 'reference', None) is not None or getattr(event, 'media_urls', None)
            or not isinstance(content, str) or not isinstance(text, str)
            or not text.strip() or content.strip() != text.strip() or not isinstance(mentions, (list, tuple))):
        return False
    ids = [str(getattr(user, 'id', '')) for user in mentions]
    return (all(valid_id(uid) for uid in ids) and bot_id not in ids
            and f'<@{bot_id}>' not in text and f'<@!{bot_id}>' not in text)


def _raw_bot_id(event) -> str | None:
    """The bot's own user ID from the discord.py message (``message.guild.me``)."""
    me = getattr(getattr(getattr(event, 'raw_message', None), 'guild', None), 'me', None)
    bot_id = str(getattr(me, 'id', '') or '')
    return bot_id if valid_id(bot_id) else None


class DiscordPlatform:
    name = 'discord'
    # Top-level messages in a server channel, and messages inside a thread (or forum post).
    chat_types = ('group', 'thread')

    def __init__(self, *, secret, now_ms, monotonic=time.monotonic):
        self._secret = secret
        self._now_ms = now_ms
        self._monotonic = monotonic
        self._identities: dict[str, BotIdentity] = {}
        self._identity_failures: dict[str, float] = {}

    valid_message_id = staticmethod(valid_id)

    @staticmethod
    def scope_key(source) -> tuple:
        """``(chat_id, server_id, parent_id)`` for :meth:`Settings.channel_scope`."""
        parent = field(source, 'parent_chat_id') if field(source, 'chat_type') == 'thread' else None
        return field(source, 'chat_id'), field(source, 'scope_id') or field(source, 'guild_id'), parent

    def observe(self, event) -> None:
        """Nothing to remember: the decision reads the message from the Discord API."""

    def plain_ambient(self, event, settings) -> bool:
        """Whether the busy guard may drop this message (local metadata only, no requests)."""
        bot_id = settings.bot_user_id or _raw_bot_id(event)
        channel = field(field(event, 'source'), 'chat_id')
        return valid_id(bot_id) and known_plain_ambient(event, channel, bot_id)

    async def inspect(self, settings, source: dict, message_id, text) -> Inspection:
        if not valid_id(message_id):
            raise Silent('invalid-message-id')
        token = self._secret(TOKEN_ENV)
        if not token:
            raise Silent('missing-discord-token')
        identity = await self._bot_identity(token, settings)
        if identity is None:
            raise Silent('bot-identity-unavailable')
        chat_id, _, parent = self.scope_key(source)
        # A thread the gateway just opened for this message: the message itself is in the parent.
        channel = parent if source.get('auto_thread_created') else chat_id
        try:
            raw = await bounded(discord_api.get_message, token, channel, message_id,
                                timeout=discord_api.CALL_TIMEOUT)
        except Exception as exc:
            raise Silent(f'fetch-{failure_reason(exc)}') from exc
        status = discord_api.classify_mention(raw, channel, message_id, identity.user_id)
        if status != AMBIENT:
            return Inspection(status, bot_name=identity.name)
        body = discord_context.ambient_text(raw, message_id, text, self._now_ms())

        async def history(limit: int, since_ms: int) -> list[dict]:
            rows = await bounded(discord_api.get_messages_before, token, channel, message_id, limit,
                                 timeout=discord_api.CALL_TIMEOUT)
            return discord_context.select_context(rows, channel, message_id, since_ms=since_ms,
                                                  current_author_id=raw['author']['id'],
                                                  bot_id=identity.user_id, limit=limit)

        return Inspection(AMBIENT, body, identity.name, history if body is not None else None)

    async def _bot_identity(self, token: str, settings) -> BotIdentity | None:
        if settings.bot_user_id and settings.assistant_name:
            return BotIdentity(settings.bot_user_id)  # nothing left to look up
        key = hashlib.sha256(token.encode()).hexdigest()
        identity = self._identities.get(key)
        failed_at = self._identity_failures.get(key)
        if identity is None and (failed_at is None or self._monotonic() - failed_at >= IDENTITY_RETRY_SECONDS):
            try:
                data = await bounded(discord_api.get_current_user, token, timeout=discord_api.CALL_TIMEOUT)
                identity = discord_api.parse_bot_identity(data)
                if identity is None:
                    LOG.warning('natural-conversation DISCORD_BOT_TOKEN does not belong to a bot user')
            except Exception as exc:
                LOG.warning('natural-conversation bot identity lookup failed (%s)', failure_reason(exc))
            if identity is None:
                self._identity_failures[key] = self._monotonic()
            else:
                self._identities[key] = identity
                self._identity_failures.pop(key, None)
        if settings.bot_user_id:
            same_bot = identity is not None and identity.user_id == settings.bot_user_id
            return BotIdentity(settings.bot_user_id, identity.name if same_bot else '')
        return identity
