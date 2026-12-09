import pytest

from natural_conversation import settings as s
from tests.helpers import BOT, CHANNEL, GUILD


def config(**values):
    return lambda key, default=None: values.get(key, default)


KOKORO_CHANNEL = 'CHANNEL01'


def scope(loaded, *args):
    return loaded.channel_scope(s.DISCORD, *args)


@pytest.mark.parametrize('entry, expected', [
    (CHANNEL, (CHANNEL, None)),
    (int(CHANNEL), (CHANNEL, None)),
    (f'{GUILD}/{CHANNEL}', (CHANNEL, GUILD)),
    (f'https://discord.com/channels/{GUILD}/{CHANNEL}', (CHANNEL, GUILD)),
    (f'https://ptb.discord.com/channels/{GUILD}/{CHANNEL}/', (CHANNEL, GUILD)),
    ('*', ('*', None)),
    (f'{GUILD}/*', ('*', GUILD)),
    (f'discord:{GUILD}/{CHANNEL}', (CHANNEL, GUILD)),
    ('discord:*', ('*', None)),
    ('123', None),
    (f'bad/{CHANNEL}', None),
    ('bad/*', None),
    ('*/*', None),
    (True, None),
])
def test_parse_discord_channel(entry, expected):
    assert s.parse_channel(entry) == (None if expected is None else (s.DISCORD, *expected))


@pytest.mark.parametrize('entry, expected', [
    (f'kokoroio:{KOKORO_CHANNEL}', KOKORO_CHANNEL),
    (f' kokoroio: {KOKORO_CHANNEL} ', KOKORO_CHANNEL),
    (f'https://kokoro.io/channels/{KOKORO_CHANNEL}', KOKORO_CHANNEL),
    (f'https://kokoro.io/channels/{KOKORO_CHANNEL}/', KOKORO_CHANNEL),
    ('kokoroio:*', '*'),
    ('kokoroio:channel01', None),
    ('kokoroio:SHORT', None),
    (f'kokoroio:{GUILD}/*', None),
    ('kokoroio:', None),
])
def test_parse_kokoroio_channel(entry, expected):
    assert s.parse_channel(entry) == (None if expected is None else (s.KOKOROIO, expected, None))


def test_unknown_platform_prefix_is_invalid():
    assert s.parse_channel(f'slack:{CHANNEL}') is None


def test_defaults():
    loaded = s.load_settings(config())
    assert loaded.mode == s.LIVE
    assert dict(loaded.channels) == {}
    assert loaded.threshold == 0.8
    assert loaded.context_messages == 10
    assert loaded.busy_guard is True
    assert loaded.reply_counts_as_mention is True
    assert loaded.bot_user_id is None


def test_channel_scope():
    other = '110000000000000002'
    loaded = s.load_settings(config(channels=[f'{GUILD}/{CHANNEL}', other]))
    assert scope(loaded, CHANNEL, GUILD) == s.ALLOWED
    assert scope(loaded, CHANNEL, '100000000000000002') == s.DENIED
    assert scope(loaded, CHANNEL, None) == s.DENIED
    assert scope(loaded, other, None) == s.ALLOWED
    assert scope(loaded, '110000000000000003', GUILD) == s.IGNORED


def test_conflicting_channel_entries_are_denied():
    loaded = s.load_settings(config(channels=[f'{GUILD}/{CHANNEL}', CHANNEL]))
    assert scope(loaded, CHANNEL, GUILD) == s.DENIED


def test_invalid_values_fall_back_to_safe_defaults():
    loaded = s.load_settings(config(mode='reply_to_everything', threshold=2, context_messages=11,
                                    busy_guard='yes', bot_user_id='abc', channels='not-a-list'))
    assert loaded.mode == s.MENTION_ONLY
    assert loaded.threshold == 0.8
    assert loaded.context_messages == 10
    assert loaded.busy_guard is True
    assert loaded.bot_user_id is None
    assert dict(loaded.channels) == {}


def test_valid_values():
    loaded = s.load_settings(config(mode='shadow', threshold=1, context_messages=0, bot_user_id=f' {BOT} ',
                                    assistant_name='Sakura', assistant_role='office assistant'))
    assert loaded.mode == s.SHADOW
    assert loaded.threshold == 1.0
    assert loaded.context_messages == 0
    assert loaded.bot_user_id == BOT
    persona = loaded.persona('Discord Name')
    assert (persona.name, persona.role) == ('Sakura', 'office assistant')
    assert s.load_settings(config()).persona('Discord Name').name == 'Discord Name'


def test_every_channel_wildcard():
    loaded = s.load_settings(config(channels=['*']))
    assert scope(loaded, CHANNEL, GUILD) == s.ALLOWED
    assert scope(loaded, '110000000000000009', '100000000000000009') == s.ALLOWED
    assert scope(loaded, 'not-an-id', GUILD) == s.IGNORED


def test_server_wildcard():
    loaded = s.load_settings(config(channels=[f'{GUILD}/*']))
    assert scope(loaded, CHANNEL, GUILD) == s.ALLOWED
    assert scope(loaded, '110000000000000009', GUILD) == s.ALLOWED
    assert scope(loaded, CHANNEL, '100000000000000009') == s.IGNORED
    assert scope(loaded, CHANNEL, None) == s.IGNORED


def test_explicit_server_pin_wins_over_wildcards():
    other_guild = '100000000000000009'
    loaded = s.load_settings(config(channels=['*', f'{other_guild}/*', f'{GUILD}/{CHANNEL}']))
    assert scope(loaded, CHANNEL, GUILD) == s.ALLOWED
    assert scope(loaded, CHANNEL, other_guild) == s.DENIED


def test_threads_follow_their_parent_channel():
    thread, other_guild = '120000000000000001', '100000000000000009'
    loaded = s.load_settings(config(channels=[f'{GUILD}/{CHANNEL}']))
    assert scope(loaded, thread, GUILD, CHANNEL) == s.ALLOWED
    assert scope(loaded, thread, other_guild, CHANNEL) == s.DENIED
    assert scope(loaded, thread, GUILD, '110000000000000009') == s.IGNORED
    assert scope(loaded, thread, GUILD) == s.IGNORED
    listed = s.load_settings(config(channels=[thread]))
    assert scope(listed, thread, GUILD, '110000000000000009') == s.ALLOWED
    pinned = s.load_settings(config(channels=['*', f'{other_guild}/{CHANNEL}']))
    assert scope(pinned, thread, GUILD, CHANNEL) == s.DENIED


def test_kokoroio_channels():
    other = 'CHANNEL02'
    loaded = s.load_settings(config(channels=[f'{GUILD}/{CHANNEL}', f'kokoroio:{KOKORO_CHANNEL}']))
    assert loaded.channel_scope(s.KOKOROIO, KOKORO_CHANNEL) == s.ALLOWED
    assert loaded.channel_scope(s.KOKOROIO, other) == s.IGNORED
    assert loaded.channel_scope(s.KOKOROIO, CHANNEL) == s.IGNORED
    assert loaded.channel_scope(s.DISCORD, KOKORO_CHANNEL, GUILD) == s.IGNORED
    assert loaded.channel_scope('telegram', KOKORO_CHANNEL) == s.IGNORED


def test_wildcards_stay_on_their_platform():
    discord_only = s.load_settings(config(channels=['*']))
    assert discord_only.channel_scope(s.KOKOROIO, KOKORO_CHANNEL) == s.IGNORED
    kokoroio_only = s.load_settings(config(channels=['kokoroio:*']))
    assert kokoroio_only.channel_scope(s.KOKOROIO, KOKORO_CHANNEL) == s.ALLOWED
    assert kokoroio_only.channel_scope(s.KOKOROIO, 'not-an-id') == s.IGNORED
    assert scope(kokoroio_only, CHANNEL, GUILD) == s.IGNORED


def test_persona_names_from_settings_hermes_and_the_platform():
    plain = s.load_settings(config())
    persona = plain.persona('hermes_bot', ('オタクに優しいギャル',), '# soul')
    assert (persona.name, persona.aliases, persona.profile) == ('オタクに優しいギャル', ('hermes_bot',), '# soul')
    assert plain.persona('hermes_bot').name == 'hermes_bot'
    named = s.load_settings(config(assistant_name='ギャル')).persona('hermes_bot', ('オタクに優しいギャル',))
    assert (named.name, named.aliases) == ('ギャル', ('オタクに優しいギャル', 'hermes_bot'))
    same = plain.persona('ギャル', ('ギャル',))
    assert (same.name, same.aliases) == ('ギャル', ())


def test_persona_takes_every_agent_name_in_order():
    """The Bot Mode title comes before the display name, as in the Desktop app."""
    plain = s.load_settings(config())
    persona = plain.persona('imaginary-gal', ('オタクに優しいギャル', 'ギャル'))
    assert (persona.name, persona.aliases) == ('オタクに優しいギャル', ('ギャル', 'imaginary-gal'))
    named = s.load_settings(config(assistant_name='ギャルちゃん')).persona(
        'imaginary-gal', ('オタクに優しいギャル', 'ギャル'))
    assert (named.name, named.aliases) == ('ギャルちゃん', ('オタクに優しいギャル', 'ギャル', 'imaginary-gal'))


def test_soul_can_be_kept_from_the_classifier():
    loaded = s.load_settings(config(soul_to_classifier=False))
    assert loaded.persona('bot', ('Agent',), '# soul').profile == ''
    assert s.load_settings(config(soul_to_classifier='no')).soul_to_classifier is True


@pytest.mark.parametrize('value', [None, []])
def test_empty_channels_are_reported_once(caplog, value):
    s._warned.discard(s.NO_CHANNELS)
    with caplog.at_level('WARNING', logger='natural_conversation'):
        assert dict(s.load_settings(config(channels=value)).channels) == {}
        s.load_settings(config(channels=value))
    assert [r.getMessage() for r in caplog.records].count('natural-conversation ' + s.NO_CHANNELS) == 1


def test_configured_channels_are_not_reported(caplog):
    s._warned.discard(s.NO_CHANNELS)
    with caplog.at_level('WARNING', logger='natural_conversation'):
        s.load_settings(config(channels=[CHANNEL]))
    assert not caplog.records
