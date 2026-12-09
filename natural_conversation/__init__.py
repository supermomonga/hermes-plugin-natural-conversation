"""natural-conversation: let a Hermes bot take part in group conversations naturally.

In the configured channels the bot always answers explicit mentions (and, on Discord, replies to
its own messages by default). Every other message goes to a classifier that judges, with the
recent conversation as context, whether the assistant is being addressed. Only then does the
normal Hermes agent turn run; otherwise the message is consumed silently.

The flow below is the same for every chat platform. What differs (how a mention looks, where
the message and its history come from) lives in one module per platform: ``discord_platform``
and ``kokoroio``. How the agent declines a message it was handed lives in ``silence``.
"""
from __future__ import annotations

import logging
import time
from collections import OrderedDict, deque

from . import agent_profile, classifier, silence
from .core import (
    AMBIENT,
    DECISION_DEADLINE_MS,
    EXPLICIT,
    REPLY,
    UNKNOWN,
    Inspection,
    Silent,
    bounded,
    enum_value,
    failure_reason,
    field,
)
from .discord_platform import DiscordPlatform
from .kokoroio import KokoroPlatform
from .settings import ALLOWED, DENIED, IGNORED, LIVE, MENTION_ONLY, Settings, load_settings

__all__ = ['NaturalConversation', 'register']

LOG = logging.getLogger('natural_conversation')
NAME = 'natural-conversation'
DEDUPE_SIZE = 2048
PROFILE_TIMEOUT = 2.0

AGENT = 'agent'
SILENT = 'silent'


def _secret(name: str) -> str:
    from agent.secret_scope import get_secret
    return (get_secret(name, '') or '').strip()


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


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

    def __init__(self, get_config, *, secret=_secret, now_ms=_now_ms, monotonic=time.monotonic, platforms=None,
                 turn_message=silence.turn_message, read_agent_profile=agent_profile.read):
        self._get_config = get_config
        self._secret = secret
        self._now_ms = now_ms
        self._monotonic = monotonic
        self._turn_message = turn_message
        self._read_agent_profile = read_agent_profile
        self._logged_persona = None
        if platforms is None:
            platforms = (DiscordPlatform(secret=secret, now_ms=now_ms, monotonic=monotonic),
                         KokoroPlatform(secret=secret, now_ms=now_ms))
        self._platforms = {platform.name: platform for platform in platforms}
        self._recent: OrderedDict[str, None] = OrderedDict()
        self._window: deque[float] = deque()
        self._guard_failures: set[str] = set()
        self._ambient_turns = silence.AmbientTurns()

    def settings(self) -> Settings:
        return load_settings(self._get_config)

    def _platform_for(self, name, source):
        """The platform module for a message in a chat it may manage, else ``None``."""
        platform = self._platforms.get(name)
        if platform is None or field(source, 'chat_type') not in platform.chat_types:
            return None
        return platform

    # -- pre_gateway_dispatch --------------------------------------------------------------

    def on_pre_dispatch(self, *, event=None, gateway=None, **_):
        """Remember what the decision needs, mark plain messages as unaddressed, run the busy guard.

        Some platforms (kokoro.io) cannot fetch the message later, so the adapter's payload is
        read here. A plain message (no mention of the bot, no reply, text only) is marked as not
        addressed to the bot, so that a bare ``NO_REPLY`` from the agent stays silent. The busy
        guard drops plain messages while the agent is already busy in that chat; otherwise the
        gateway would hand them to the running turn as follow-up input before the classifier
        ever sees them. This runs before gateway auth: it makes no requests and never grants
        anything.
        """
        source = field(event, 'source')
        platform = self._platform_for(enum_value(field(source, 'platform')), source)
        if platform is None or field(event, 'internal', False):
            return None
        settings = self.settings()
        if settings.channel_scope(platform.name, *platform.scope_key(source)) != ALLOWED:
            return None
        try:
            platform.observe(event)
        except Exception as exc:
            LOG.warning('%s could not read the %s message (%s)', NAME, platform.name, type(exc).__name__)
        if enum_value(field(event, 'message_type')) != 'text' or not platform.plain_ambient(event, settings):
            return None
        silence.mark_unaddressed(event)
        if gateway is None or not settings.busy_guard:
            return None
        try:
            # Private, read-only gateway queries. If they are missing or changed, do not intercept.
            if event.get_command():
                return None
            session_key = gateway._session_key_for_source(source)
            if (not isinstance(session_key, str) or not gateway._is_session_running(session_key)
                    or control_waiting(gateway, session_key)):
                return None
        except Exception as exc:
            if type(exc).__name__ not in self._guard_failures:
                self._guard_failures.add(type(exc).__name__)
                LOG.warning('%s busy guard unavailable (%s)', NAME, type(exc).__name__)
            return None
        LOG.info('%s platform=%s message_id=%s decision=ambient reason=session-busy route=skip', NAME,
                 platform.name, event.message_id)
        return {'action': 'skip', 'reason': 'natural-conversation-busy-ambient'}

    # -- post_gateway_admission ------------------------------------------------------------

    async def on_admission(self, *, platform=None, source=None, message_id=None, text='', **_):
        handler = self._platform_for(platform, source) if isinstance(source, dict) else None
        if handler is None:
            return None
        settings = self.settings()
        scope = settings.channel_scope(handler.name, *handler.scope_key(source))
        if scope == IGNORED:
            return None
        if scope == DENIED:
            route, decision, reason = SILENT, UNKNOWN, 'server-mismatch'
        else:
            route, decision, reason = await self._decide(settings, handler, source, message_id, text)
        LOG.info('%s platform=%s message_id=%s decision=%s reason=%s mode=%s route=%s', NAME, handler.name,
                 message_id if handler.valid_message_id(message_id) else '-', decision, reason, settings.mode,
                 route)
        if route == AGENT and decision == AMBIENT:
            self._ambient_turns.add(handler.name, message_id)
        # The normal agent turn owns reply generation and delivery for an admitted message.
        return None if route == AGENT else {'action': 'handled'}

    async def _decide(self, settings: Settings, handler, source: dict, message_id, text) -> tuple[str, str, str]:
        try:
            found = await handler.inspect(settings, source, message_id, text)
        except Silent as exc:
            return SILENT, exc.decision, exc.reason
        if found.status == EXPLICIT:
            return AGENT, EXPLICIT, 'mention'
        if found.status == REPLY and settings.reply_counts_as_mention:
            return AGENT, EXPLICIT, 'reply-to-bot'
        if found.status == UNKNOWN:
            return SILENT, UNKNOWN, 'insufficient-metadata'
        if settings.mode == MENTION_ONLY:
            return SILENT, AMBIENT, 'mention-only'
        return await self._classify_ambient(settings, f'{handler.name}:{message_id}', message_id, found)

    async def _classify_ambient(self, settings: Settings, key: str, message_id: str,
                                found: Inspection) -> tuple[str, str, str]:
        started = self._now_ms()
        deadline = started + DECISION_DEADLINE_MS
        if found.body is None:
            return SILENT, AMBIENT, 'not-classifiable'
        api_key = self._secret(classifier.API_KEY_ENV)
        if not api_key:
            return SILENT, AMBIENT, 'missing-classifier-key'
        refused = self._take_slot(key, settings.max_classifications_per_minute)
        if refused:
            return SILENT, AMBIENT, refused
        persona = await self._persona(settings, found.bot_name)
        previous: list[dict] = []
        stage = 'context'
        try:
            if settings.context_messages and found.history is not None:
                previous = await found.history(settings.context_messages,
                                               started - settings.context_max_age_seconds * 1000)
                state = {'current_message': found.body, 'previous_messages': previous}
            else:
                state = found.body
            stage = 'classifier'
            if self._now_ms() >= deadline:
                raise TimeoutError('decision deadline passed')
            score = await bounded(classifier.request_score, api_key, state, persona,
                                  settings.classifier_model, timeout=classifier.CALL_TIMEOUT)
            if self._now_ms() >= deadline:
                raise TimeoutError('decision deadline passed')
        except Exception as exc:
            LOG.warning('%s message_id=%s classifier=unknown reason=%s-%s', NAME, message_id, stage,
                        failure_reason(exc))
            return SILENT, AMBIENT, f'{stage}-{failure_reason(exc)}'
        would_reply = score >= settings.threshold
        LOG.info('%s message_id=%s score=%.4f threshold=%.2f context_count=%d would_reply=%s', NAME,
                 message_id, score, settings.threshold, len(previous), would_reply)
        if not would_reply:
            return SILENT, AMBIENT, 'classifier-silent'
        if settings.mode == LIVE:
            return AGENT, AMBIENT, 'classifier-reply'
        return SILENT, AMBIENT, 'shadow-would-reply'

    # -- pre_llm_call / transform_llm_output -------------------------------------------------

    def _ambient_turn(self) -> tuple[str, str] | None:
        """``(platform, message_id)`` when the running agent turn answers a classified message."""
        turn = self._turn_message()
        return turn if turn is not None and turn in self._ambient_turns else None

    def on_pre_llm_call(self, **_):
        """Tell the agent how to decline a message the classifier let through."""
        if self._ambient_turn() is None:
            return None
        return {'context': silence.INSTRUCTION}

    def on_transform_output(self, *, response_text=None, model='', **_):
        """Turn an empty reply to a classified message into ``NO_REPLY.`` instead of a notice."""
        if not isinstance(response_text, str):
            return None
        turn = self._ambient_turn()
        if turn is None or response_text.strip() not in silence.empty_replies(model):
            return None
        LOG.info('%s platform=%s message_id=%s empty_reply=replaced route=silent', NAME, *turn)
        return silence.EMPTY_REPLACEMENT

    async def _persona(self, settings: Settings, platform_name: str) -> classifier.Persona:
        """How the classifier knows the bot: names from the settings, Hermes and the platform, and SOUL.md."""
        try:
            agent_names, soul = await bounded(self._read_agent_profile, timeout=PROFILE_TIMEOUT)
        except Exception as exc:
            LOG.warning('%s could not read the Hermes agent profile (%s)', NAME, failure_reason(exc))
            agent_names, soul = (), ''
        persona = settings.persona(platform_name, agent_names, soul)
        described = (persona.name, persona.aliases, len(persona.profile))
        if described != self._logged_persona:
            self._logged_persona = described
            LOG.info('%s classifier persona name=%r aliases=%r soul_chars=%d', NAME, *described)
        return persona

    def _take_slot(self, key: str, per_minute: int) -> str | None:
        """Deduplicate and rate-limit classifier calls. Returns the refusal reason, if any."""
        if key in self._recent:
            return 'duplicate'
        now = self._monotonic()
        while self._window and self._window[0] <= now - 60:
            self._window.popleft()
        if len(self._window) >= per_minute:
            return 'rate-limited'
        self._window.append(now)
        self._recent[key] = None
        if len(self._recent) > DEDUPE_SIZE:
            self._recent.popitem(last=False)
        return None


def register(ctx):
    plugin = NaturalConversation(ctx.get_config)
    ctx.register_hook('pre_gateway_dispatch', plugin.on_pre_dispatch)
    ctx.register_hook('post_gateway_admission', plugin.on_admission)
    ctx.register_hook('pre_llm_call', plugin.on_pre_llm_call)
    ctx.register_hook('transform_llm_output', plugin.on_transform_output)
