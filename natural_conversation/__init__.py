"""natural-conversation: let a Hermes Discord bot take part in group conversations naturally.

In the configured channels the bot always answers explicit mentions (and, by default, replies to
its own messages). Every other message goes to a classifier that judges, with the recent
conversation as context, whether the assistant is being addressed. Only then does the normal
Hermes agent turn run; otherwise the message is consumed silently.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections import OrderedDict, deque
from urllib.error import HTTPError

from . import classifier, context, discord_api
from .discord_api import AMBIENT, EXPLICIT, REPLY, UNKNOWN, BotIdentity, valid_id
from .settings import ALLOWED, DENIED, IGNORED, LIVE, MENTION_ONLY, Settings, load_settings

__all__ = ['NaturalConversation', 'register']

LOG = logging.getLogger('natural_conversation')
NAME = 'natural-conversation'
DISCORD_TOKEN_ENV = 'DISCORD_BOT_TOKEN'
IDENTITY_RETRY_SECONDS = 60.0
DEDUPE_SIZE = 2048

AGENT = 'agent'
SILENT = 'silent'
# Top-level messages in a server channel, and messages inside a thread (or forum post).
MANAGED_CHAT_TYPES = ('group', 'thread')


def _secret(name: str) -> str:
    from agent.secret_scope import get_secret
    return (get_secret(name, '') or '').strip()


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


async def _bounded(func, *args, timeout: float):
    return await asyncio.wait_for(asyncio.to_thread(func, *args), timeout=timeout)


def _failure_reason(exc: BaseException) -> str:
    if isinstance(exc, HTTPError):
        return f'http-{exc.code:d}'
    if isinstance(exc, TimeoutError):
        return 'timeout'
    return type(exc).__name__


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


def control_waiting(gateway, session_key: str) -> bool:
    """Whether the session waits for a human answer (approval, clarify, confirmation, update)."""
    from approval import clarify_gateway, slash_confirm
    from approval.gate import has_blocking_approval
    state = gateway._peek_session_state(session_key)
    return bool((state and state.persistent.update_prompt_pending)
                or clarify_gateway.get_pending_for_session(session_key, include_choice_prompts=True)
                or slash_confirm.get_pending(session_key)
                or has_blocking_approval(session_key))


class NaturalConversation:
    """Hook callbacks plus the small amount of process-local state they share."""

    def __init__(self, get_config, *, secret=_secret, now_ms=_now_ms, monotonic=time.monotonic):
        self._get_config = get_config
        self._secret = secret
        self._now_ms = now_ms
        self._monotonic = monotonic
        self._recent: OrderedDict[str, None] = OrderedDict()
        self._window: deque[float] = deque()
        self._identities: dict[str, BotIdentity] = {}
        self._identity_failures: dict[str, float] = {}
        self._guard_failures: set[str] = set()

    def settings(self) -> Settings:
        return load_settings(self._get_config)

    # -- pre_gateway_dispatch --------------------------------------------------------------

    def on_pre_dispatch(self, *, event=None, gateway=None, **_):
        """Drop plain un-mentioned messages while the agent is already busy in that chat.

        Otherwise the gateway would hand them to the running turn as follow-up input before
        the classifier ever sees them. This runs before gateway auth: it makes no requests,
        stores nothing and never grants anything.
        """
        source = getattr(event, 'source', None)
        chat_type = getattr(source, 'chat_type', None)
        if (gateway is None or getattr(getattr(source, 'platform', None), 'value', '') != 'discord'
                or chat_type not in MANAGED_CHAT_TYPES or getattr(event, 'internal', False)):
            return None
        settings = self.settings()
        channel = getattr(source, 'chat_id', None)
        guild = getattr(source, 'scope_id', None) or getattr(source, 'guild_id', None)
        parent = getattr(source, 'parent_chat_id', None) if chat_type == 'thread' else None
        if not settings.busy_guard or settings.channel_scope(channel, guild, parent) != ALLOWED:
            return None
        bot_id = settings.bot_user_id or _raw_bot_id(event)
        if (not valid_id(bot_id) or event.get_command()
                or getattr(getattr(event, 'message_type', None), 'value', '') != 'text'
                or not known_plain_ambient(event, channel, bot_id)):
            return None
        try:
            # Private, read-only gateway queries. If they are missing or changed, do not intercept.
            session_key = gateway._session_key_for_source(source)
            if (not isinstance(session_key, str) or not gateway._is_session_running(session_key)
                    or control_waiting(gateway, session_key)):
                return None
        except Exception as exc:
            if type(exc).__name__ not in self._guard_failures:
                self._guard_failures.add(type(exc).__name__)
                LOG.warning('%s busy guard unavailable (%s)', NAME, type(exc).__name__)
            return None
        LOG.info('%s message_id=%s decision=ambient reason=session-busy route=skip', NAME, event.message_id)
        return {'action': 'skip', 'reason': 'natural-conversation-busy-ambient'}

    # -- post_gateway_admission ------------------------------------------------------------

    async def on_admission(self, *, platform=None, source=None, message_id=None, text='', **_):
        if (platform != 'discord' or not isinstance(source, dict)
                or source.get('chat_type') not in MANAGED_CHAT_TYPES):
            return None
        settings = self.settings()
        chat_id = source.get('chat_id')
        parent = source.get('parent_chat_id') if source.get('chat_type') == 'thread' else None
        scope = settings.channel_scope(chat_id, source.get('scope_id') or source.get('guild_id'), parent)
        if scope == IGNORED:
            return None
        if scope == DENIED:
            route, decision, reason = SILENT, UNKNOWN, 'server-mismatch'
        else:
            # A thread the gateway just opened for this message: the message itself is in the parent.
            channel = parent if source.get('auto_thread_created') else chat_id
            route, decision, reason = await self._decide(settings, channel, message_id, text)
        LOG.info('%s message_id=%s decision=%s reason=%s mode=%s route=%s', NAME,
                 message_id if valid_id(message_id) else '-', decision, reason, settings.mode, route)
        # The normal agent turn owns reply generation and delivery for an admitted message.
        return None if route == AGENT else {'action': 'handled'}

    async def _decide(self, settings: Settings, channel: str, message_id, text) -> tuple[str, str, str]:
        if not valid_id(message_id):
            return SILENT, UNKNOWN, 'invalid-message-id'
        token = self._secret(DISCORD_TOKEN_ENV)
        if not token:
            return SILENT, UNKNOWN, 'missing-discord-token'
        identity = await self._bot_identity(token, settings)
        if identity is None:
            return SILENT, UNKNOWN, 'bot-identity-unavailable'
        try:
            raw = await _bounded(discord_api.get_message, token, channel, message_id,
                                 timeout=discord_api.CALL_TIMEOUT)
        except Exception as exc:
            return SILENT, UNKNOWN, f'fetch-{_failure_reason(exc)}'
        status = discord_api.classify_mention(raw, channel, message_id, identity.user_id)
        if status == EXPLICIT:
            return AGENT, EXPLICIT, 'mention'
        if status == REPLY and settings.reply_counts_as_mention:
            return AGENT, EXPLICIT, 'reply-to-bot'
        if status == UNKNOWN:
            return SILENT, UNKNOWN, 'insufficient-metadata'
        if settings.mode == MENTION_ONLY:
            return SILENT, AMBIENT, 'mention-only'
        return await self._classify_ambient(settings, token, identity, channel, message_id, raw, text)

    async def _classify_ambient(self, settings: Settings, token: str, identity: BotIdentity, channel: str,
                                message_id: str, raw: dict, text) -> tuple[str, str, str]:
        started = self._now_ms()
        deadline = started + context.DECISION_DEADLINE_MS
        body = context.ambient_text(raw, message_id, text, started)
        if body is None:
            return SILENT, AMBIENT, 'not-classifiable'
        api_key = self._secret(classifier.API_KEY_ENV)
        if not api_key:
            return SILENT, AMBIENT, 'missing-classifier-key'
        refused = self._take_slot(message_id, settings.max_classifications_per_minute)
        if refused:
            return SILENT, AMBIENT, refused
        previous: list[dict] = []
        stage = 'context'
        try:
            if settings.context_messages:
                rows = await _bounded(discord_api.get_messages_before, token, channel, message_id,
                                      settings.context_messages, timeout=discord_api.CALL_TIMEOUT)
                previous = context.select_context(
                    rows, channel, message_id, since_ms=started - settings.context_max_age_seconds * 1000,
                    current_author_id=raw['author']['id'], bot_id=identity.user_id,
                    limit=settings.context_messages)
                state = {'current_message': body, 'previous_messages': previous}
            else:
                state = body
            stage = 'classifier'
            if self._now_ms() >= deadline:
                raise TimeoutError('decision deadline passed')
            score = await _bounded(classifier.request_score, api_key, state, settings.persona(identity.name),
                                   settings.classifier_model, timeout=classifier.CALL_TIMEOUT)
            if self._now_ms() >= deadline:
                raise TimeoutError('decision deadline passed')
        except Exception as exc:
            LOG.warning('%s message_id=%s classifier=unknown reason=%s-%s', NAME, message_id, stage,
                        _failure_reason(exc))
            return SILENT, AMBIENT, f'{stage}-{_failure_reason(exc)}'
        would_reply = score >= settings.threshold
        LOG.info('%s message_id=%s score=%.4f threshold=%.2f context_count=%d would_reply=%s', NAME,
                 message_id, score, settings.threshold, len(previous), would_reply)
        if not would_reply:
            return SILENT, AMBIENT, 'classifier-silent'
        if settings.mode == LIVE:
            return AGENT, AMBIENT, 'classifier-reply'
        return SILENT, AMBIENT, 'shadow-would-reply'

    async def _bot_identity(self, token: str, settings: Settings) -> BotIdentity | None:
        if settings.bot_user_id and settings.assistant_name:
            return BotIdentity(settings.bot_user_id)  # nothing left to look up
        key = hashlib.sha256(token.encode()).hexdigest()
        identity = self._identities.get(key)
        failed_at = self._identity_failures.get(key)
        if identity is None and (failed_at is None or self._monotonic() - failed_at >= IDENTITY_RETRY_SECONDS):
            try:
                data = await _bounded(discord_api.get_current_user, token, timeout=discord_api.CALL_TIMEOUT)
                identity = discord_api.parse_bot_identity(data)
                if identity is None:
                    LOG.warning('%s DISCORD_BOT_TOKEN does not belong to a bot user', NAME)
            except Exception as exc:
                LOG.warning('%s bot identity lookup failed (%s)', NAME, _failure_reason(exc))
            if identity is None:
                self._identity_failures[key] = self._monotonic()
            else:
                self._identities[key] = identity
                self._identity_failures.pop(key, None)
        if settings.bot_user_id:
            same_bot = identity is not None and identity.user_id == settings.bot_user_id
            return BotIdentity(settings.bot_user_id, identity.name if same_bot else '')
        return identity

    def _take_slot(self, message_id: str, per_minute: int) -> str | None:
        """Deduplicate and rate-limit classifier calls. Returns the refusal reason, if any."""
        if message_id in self._recent:
            return 'duplicate'
        now = self._monotonic()
        while self._window and self._window[0] <= now - 60:
            self._window.popleft()
        if len(self._window) >= per_minute:
            return 'rate-limited'
        self._window.append(now)
        self._recent[message_id] = None
        if len(self._recent) > DEDUPE_SIZE:
            self._recent.popitem(last=False)
        return None


def register(ctx):
    plugin = NaturalConversation(ctx.get_config)
    ctx.register_hook('pre_gateway_dispatch', plugin.on_pre_dispatch)
    ctx.register_hook('post_gateway_admission', plugin.on_admission)
