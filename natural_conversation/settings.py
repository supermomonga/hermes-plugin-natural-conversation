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

from . import discord_api, kokoroio
from .classifier import DEFAULT_MODEL, Persona
from .core import MAX_HISTORY

LOG = logging.getLogger('natural_conversation')

LIVE = 'live'
SHADOW = 'shadow'
MENTION_ONLY = 'mention_only'
MODES = (LIVE, SHADOW, MENTION_ONLY)

IGNORED = 'ignored'   # not a configured channel: the plugin stays out of the way
DENIED = 'denied'     # configured, but the server does not match: stay silent
ALLOWED = 'allowed'

WILDCARD = '*'

DISCORD = 'discord'
KOKOROIO = kokoroio.NAME
# How each platform's channel IDs look. Entries without a platform prefix are Discord entries.
CHANNEL_IDS = {DISCORD: discord_api.valid_id, KOKOROIO: kokoroio.valid_channel_id}

DEFAULTS = {
    'mode': LIVE,
    'channels': (),
    'threshold': 0.8,
    'assistant_name': '',
    'assistant_role': 'assistant',
    'extra_instructions': '',
    'soul_to_classifier': True,
    'classifier_model': DEFAULT_MODEL,
    'context_messages': MAX_HISTORY,
    'context_max_age_seconds': 3600,
    'max_classifications_per_minute': 60,
    'reply_counts_as_mention': True,
    'busy_guard': True,
    'bot_user_id': '',
}

_DISCORD_URL = re.compile(r'https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/channels/([0-9]+)/([0-9]+)/?')
_KOKOROIO_URL = re.compile(r'https://kokoro\.io/channels/([A-Za-z0-9]+)/?')
_warned: set[str] = set()


def _warn_once(message: str, *args) -> None:
    key = message % args
    if key not in _warned:
        _warned.add(key)
        LOG.warning('natural-conversation ' + message, *args)


def _discord_channel(entry: str) -> tuple[str, str | None] | None:
    if entry == WILDCARD:
        return WILDCARD, None
    match = _DISCORD_URL.fullmatch(entry)
    if match:
        guild, channel = match.groups()
    else:
        guild, _, channel = entry.rpartition('/')
    valid_id = discord_api.valid_id
    if channel == WILDCARD:
        return (WILDCARD, guild) if valid_id(guild) else None
    if not valid_id(channel) or (guild and not valid_id(guild)):
        return None
    return channel, guild or None


def _kokoroio_channel(entry: str) -> tuple[str, None] | None:
    match = _KOKOROIO_URL.fullmatch(entry)
    channel = match.group(1) if match else entry
    if channel == WILDCARD or kokoroio.valid_channel_id(channel):
        return channel, None
    return None


_CHANNEL_PARSERS = {DISCORD: _discord_channel, KOKOROIO: _kokoroio_channel}


def parse_channel(entry) -> tuple[str, str, str | None] | None:
    """Parse one ``channels`` entry into ``(platform, channel, server)``.

    Discord: ``channel_id``, ``server_id/channel_id``, a channel link
    (``https://discord.com/channels/<server>/<channel>``), ``server_id/*`` (every channel in that
    server, returned as ``('*', server_id)``) and ``*`` (every channel, returned as ``('*', None)``),
    optionally prefixed with ``discord:``.

    kokoro.io: ``kokoroio:<channel_id>``, ``kokoroio:*`` and a channel link
    (``https://kokoro.io/channels/<channel>``). kokoro.io has no servers.
    """
    if isinstance(entry, int) and not isinstance(entry, bool):
        entry = str(entry)
    if not isinstance(entry, str):
        return None
    entry = entry.strip()
    platform, sep, rest = entry.partition(':')
    if not sep or platform not in _CHANNEL_PARSERS:
        platform, rest = (KOKOROIO, entry) if _KOKOROIO_URL.fullmatch(entry) else (DISCORD, entry)
    parsed = _CHANNEL_PARSERS[platform](rest.strip())
    return None if parsed is None else (platform, *parsed)


@dataclass(frozen=True)
class ChannelRules:
    """Which channels of one platform the plugin manages.

    A thread follows its parent channel unless the thread itself is listed. A channel listed on
    its own wins over the wildcards, so ``server_id/channel_id`` still rejects that channel in
    another server even when ``*`` is also listed.
    """

    platform: str = DISCORD
    channels: Mapping[str, str | None] = field(default_factory=lambda: MappingProxyType({}))
    servers: frozenset[str] = field(default_factory=frozenset)
    every_channel: bool = False

    def scope(self, chat_id, guild_id=None, parent_id=None) -> str:
        valid_id = CHANNEL_IDS[self.platform]
        if not valid_id(chat_id):
            return IGNORED
        for channel in (chat_id, parent_id):
            if valid_id(channel) and channel in self.channels:
                expected = self.channels[channel]
                if expected is None:
                    return ALLOWED
                # ``expected`` is a server ID checked by the parser, or '' for a conflicting entry.
                return ALLOWED if expected and guild_id == expected else DENIED
        if self.every_channel or (isinstance(guild_id, str) and guild_id in self.servers):
            return ALLOWED
        return IGNORED


NO_CHANNELS = ('setting channels is empty, so the plugin manages no channel and leaves every message alone; '
               'list the channels to manage in plugins.entries.natural-conversation.settings.channels')


def parse_channels(value) -> Mapping[str, ChannelRules]:
    """The ``channels`` setting as :class:`ChannelRules` per platform (platforms with no entry are left out)."""
    if value is None or (isinstance(value, (list, tuple)) and not value):
        _warn_once(NO_CHANNELS)
        return MappingProxyType({})
    if not isinstance(value, (list, tuple)):
        _warn_once('setting channels must be a list; no channel is enabled')
        return MappingProxyType({})
    channels: dict[str, dict[str, str | None]] = {}
    servers: dict[str, set[str]] = {}
    every_channel: set[str] = set()
    for entry in value:
        parsed = parse_channel(entry)
        if parsed is None:
            _warn_once('ignoring invalid channels entry %r', entry)
            continue
        platform, channel, guild = parsed
        listed = channels.setdefault(platform, {})
        if channel == WILDCARD:
            if guild is None:
                every_channel.add(platform)
            else:
                servers.setdefault(platform, set()).add(guild)
            continue
        if channel in listed and listed[channel] != guild:
            _warn_once('channel %s is listed with different servers; it is disabled', channel)
            listed[channel] = ''  # matches no server
            continue
        listed[channel] = guild
    return MappingProxyType({
        platform: ChannelRules(platform, MappingProxyType(listed), frozenset(servers.get(platform, ())),
                               platform in every_channel)
        for platform, listed in channels.items()
    })


@dataclass(frozen=True)
class Settings:
    mode: str = LIVE
    channels: Mapping[str, ChannelRules] = field(default_factory=lambda: MappingProxyType({}))
    threshold: float = 0.8
    assistant_name: str = ''
    assistant_role: str = 'assistant'
    extra_instructions: str = ''
    soul_to_classifier: bool = True
    classifier_model: str = DEFAULT_MODEL
    context_messages: int = MAX_HISTORY
    context_max_age_seconds: int = 3600
    max_classifications_per_minute: int = 60
    reply_counts_as_mention: bool = True
    busy_guard: bool = True
    bot_user_id: str | None = None

    def channel_scope(self, platform: str, chat_id, server_id=None, parent_id=None) -> str:
        """``server_id`` is the Discord server; ``parent_id`` the parent channel when ``chat_id`` is a thread."""
        rules = self.channels.get(platform)
        return IGNORED if rules is None else rules.scope(chat_id, server_id, parent_id)

    def persona(self, platform_name: str = '', agent_names: tuple[str, ...] = (), soul: str = '') -> Persona:
        """How the classifier knows the bot.

        The name is ``assistant_name``, else the Hermes agent's first name (``agent_names``: its
        Bot Mode title, then its display name), else the bot's name on the platform
        (``platform_name``); the others become aliases. ``soul`` is the agent's ``SOUL.md``, sent
        only with ``soul_to_classifier``.
        """
        names = [name for name in (self.assistant_name, *agent_names, platform_name)
                 if isinstance(name, str) and name.strip()]
        return Persona(name=names[0] if names else '', role=self.assistant_role,
                       extra_instructions=self.extra_instructions, aliases=tuple(names[1:]),
                       profile=soul if self.soul_to_classifier else '')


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
    bot_user_id = _typed(get_config, 'bot_user_id', str,
                         lambda v: v == '' or discord_api.valid_id(v.strip())).strip()
    return Settings(
        mode=mode,
        channels=parse_channels(get_config('channels', None)),
        threshold=_typed(get_config, 'threshold', float, lambda v: math.isfinite(v) and 0 <= v <= 1),
        assistant_name=_typed(get_config, 'assistant_name', str),
        assistant_role=_typed(get_config, 'assistant_role', str),
        extra_instructions=_typed(get_config, 'extra_instructions', str),
        soul_to_classifier=_typed(get_config, 'soul_to_classifier', bool),
        classifier_model=_typed(get_config, 'classifier_model', str, lambda v: bool(v.strip())).strip(),
        context_messages=_typed(get_config, 'context_messages', int, lambda v: 0 <= v <= MAX_HISTORY),
        context_max_age_seconds=_typed(get_config, 'context_max_age_seconds', int, lambda v: v > 0),
        max_classifications_per_minute=_typed(get_config, 'max_classifications_per_minute', int,
                                              lambda v: v > 0),
        reply_counts_as_mention=_typed(get_config, 'reply_counts_as_mention', bool),
        busy_guard=_typed(get_config, 'busy_guard', bool),
        bot_user_id=bot_user_id or None,
    )
