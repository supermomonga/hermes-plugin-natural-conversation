"""Plugin settings (``plugins.entries.natural-conversation.settings`` in config.yaml).

Settings are re-read for every message, so edits apply without a restart. Invalid values fall
back to safe defaults with a warning instead of failing the gateway.
"""
from __future__ import annotations

import logging
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from .classifier import DEFAULT_MODEL, Persona
from .discord_api import MAX_HISTORY, valid_id

LOG = logging.getLogger('natural_conversation')

LIVE = 'live'
SHADOW = 'shadow'
MENTION_ONLY = 'mention_only'
MODES = (LIVE, SHADOW, MENTION_ONLY)

IGNORED = 'ignored'   # not a configured channel: the plugin stays out of the way
DENIED = 'denied'     # configured, but the server does not match: stay silent
ALLOWED = 'allowed'

WILDCARD = '*'

DEFAULTS = {
    'mode': LIVE,
    'channels': (),
    'threshold': 0.8,
    'assistant_name': '',
    'assistant_role': 'assistant',
    'extra_instructions': '',
    'classifier_model': DEFAULT_MODEL,
    'context_messages': MAX_HISTORY,
    'context_max_age_seconds': 3600,
    'max_classifications_per_minute': 60,
    'reply_counts_as_mention': True,
    'busy_guard': True,
    'bot_user_id': '',
}

_CHANNEL_URL = re.compile(r'https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/channels/([0-9]+)/([0-9]+)/?')
_warned: set[str] = set()


def _warn_once(message: str, *args) -> None:
    key = message % args
    if key not in _warned:
        _warned.add(key)
        LOG.warning('natural-conversation ' + message, *args)


def parse_channel(entry) -> tuple[str, str | None] | None:
    """Parse one ``channels`` entry into ``(channel, server)``.

    Accepted forms: ``channel_id``, ``server_id/channel_id``, a channel link
    (``https://discord.com/channels/<server>/<channel>``), ``server_id/*`` (every channel in that
    server, returned as ``('*', server_id)``) and ``*`` (every channel, returned as ``('*', None)``).
    """
    if isinstance(entry, int) and not isinstance(entry, bool):
        entry = str(entry)
    if not isinstance(entry, str):
        return None
    entry = entry.strip()
    if entry == WILDCARD:
        return WILDCARD, None
    match = _CHANNEL_URL.fullmatch(entry)
    if match:
        guild, channel = match.groups()
    else:
        guild, _, channel = entry.rpartition('/')
    if channel == WILDCARD:
        return (WILDCARD, guild) if valid_id(guild) else None
    if not valid_id(channel) or (guild and not valid_id(guild)):
        return None
    return channel, guild or None


@dataclass(frozen=True)
class ChannelRules:
    """Which Discord channels the plugin manages.

    A thread follows its parent channel unless the thread itself is listed. A channel listed on
    its own wins over the wildcards, so ``server_id/channel_id`` still rejects that channel in
    another server even when ``*`` is also listed.
    """

    channels: Mapping[str, str | None] = field(default_factory=lambda: MappingProxyType({}))
    servers: frozenset[str] = field(default_factory=frozenset)
    every_channel: bool = False

    def scope(self, chat_id, guild_id, parent_id=None) -> str:
        if not valid_id(chat_id):
            return IGNORED
        for channel in (chat_id, parent_id):
            if valid_id(channel) and channel in self.channels:
                expected = self.channels[channel]
                if expected is None:
                    return ALLOWED
                return ALLOWED if valid_id(guild_id) and guild_id == expected else DENIED
        if self.every_channel or (valid_id(guild_id) and guild_id in self.servers):
            return ALLOWED
        return IGNORED


def parse_channels(value) -> ChannelRules:
    if value is None:
        return ChannelRules()
    if not isinstance(value, (list, tuple)):
        _warn_once('setting channels must be a list; no channel is enabled')
        return ChannelRules()
    channels: dict[str, str | None] = {}
    servers: set[str] = set()
    every_channel = False
    for entry in value:
        parsed = parse_channel(entry)
        if parsed is None:
            _warn_once('ignoring invalid channels entry %r', entry)
            continue
        channel, guild = parsed
        if channel == WILDCARD:
            if guild is None:
                every_channel = True
            else:
                servers.add(guild)
            continue
        if channel in channels and channels[channel] != guild:
            _warn_once('channel %s is listed with different servers; it is disabled', channel)
            channels[channel] = ''  # matches no server
            continue
        channels[channel] = guild
    return ChannelRules(MappingProxyType(channels), frozenset(servers), every_channel)


@dataclass(frozen=True)
class Settings:
    mode: str = LIVE
    channels: ChannelRules = field(default_factory=ChannelRules)
    threshold: float = 0.8
    assistant_name: str = ''
    assistant_role: str = 'assistant'
    extra_instructions: str = ''
    classifier_model: str = DEFAULT_MODEL
    context_messages: int = MAX_HISTORY
    context_max_age_seconds: int = 3600
    max_classifications_per_minute: int = 60
    reply_counts_as_mention: bool = True
    busy_guard: bool = True
    bot_user_id: str | None = None

    def channel_scope(self, chat_id, guild_id, parent_id=None) -> str:
        """``parent_id`` is the parent channel when ``chat_id`` is a thread."""
        return self.channels.scope(chat_id, guild_id, parent_id)

    def persona(self, discord_name: str = '') -> Persona:
        return Persona(name=self.assistant_name or discord_name, role=self.assistant_role,
                       extra_instructions=self.extra_instructions)


def _typed(get: Callable, key: str, kind, check=lambda value: True):
    value = get(key, DEFAULTS[key])
    if value is None:
        return DEFAULTS[key]
    if kind is float and isinstance(value, int) and not isinstance(value, bool):
        value = float(value)
    if not isinstance(value, kind) or (isinstance(value, bool) and kind is not bool) or not check(value):
        _warn_once('setting %s=%r is invalid; using %r', key, value, DEFAULTS[key])
        return DEFAULTS[key]
    return value


def load_settings(get_config: Callable) -> Settings:
    """Build :class:`Settings` from ``ctx.get_config``."""
    mode = get_config('mode', DEFAULTS['mode'])
    if mode is None:
        mode = DEFAULTS['mode']
    elif mode not in MODES:
        # An unknown mode must not start replying to everyone.
        _warn_once('setting mode=%r is invalid; using %r', mode, MENTION_ONLY)
        mode = MENTION_ONLY
    bot_user_id = _typed(get_config, 'bot_user_id', str, lambda v: v == '' or valid_id(v.strip())).strip()
    return Settings(
        mode=mode,
        channels=parse_channels(get_config('channels', None)),
        threshold=_typed(get_config, 'threshold', float, lambda v: math.isfinite(v) and 0 <= v <= 1),
        assistant_name=_typed(get_config, 'assistant_name', str),
        assistant_role=_typed(get_config, 'assistant_role', str),
        extra_instructions=_typed(get_config, 'extra_instructions', str),
        classifier_model=_typed(get_config, 'classifier_model', str, lambda v: bool(v.strip())).strip(),
        context_messages=_typed(get_config, 'context_messages', int, lambda v: 0 <= v <= MAX_HISTORY),
        context_max_age_seconds=_typed(get_config, 'context_max_age_seconds', int, lambda v: v > 0),
        max_classifications_per_minute=_typed(get_config, 'max_classifications_per_minute', int,
                                              lambda v: v > 0),
        reply_counts_as_mention=_typed(get_config, 'reply_counts_as_mention', bool),
        busy_guard=_typed(get_config, 'busy_guard', bool),
        bot_user_id=bot_user_id or None,
    )
