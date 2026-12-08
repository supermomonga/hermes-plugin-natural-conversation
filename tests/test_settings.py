import pytest

from natural_conversation import settings as s
from tests.helpers import BOT, CHANNEL, GUILD


def config(**values):
    return lambda key, default=None: values.get(key, default)


@pytest.mark.parametrize('entry, expected', [
    (CHANNEL, (CHANNEL, None)),
    (int(CHANNEL), (CHANNEL, None)),
    (f'{GUILD}/{CHANNEL}', (CHANNEL, GUILD)),
    (f'https://discord.com/channels/{GUILD}/{CHANNEL}', (CHANNEL, GUILD)),
    (f'https://ptb.discord.com/channels/{GUILD}/{CHANNEL}/', (CHANNEL, GUILD)),
    ('*', ('*', None)),
    (f'{GUILD}/*', ('*', GUILD)),
    ('123', None),
    (f'bad/{CHANNEL}', None),
    ('bad/*', None),
    ('*/*', None),
    (True, None),
])
def test_parse_channel(entry, expected):
    assert s.parse_channel(entry) == expected


def test_defaults():
    loaded = s.load_settings(config())
    assert loaded.mode == s.LIVE
    assert loaded.channels == s.ChannelRules()
    assert loaded.threshold == 0.8
    assert loaded.context_messages == 10
    assert loaded.busy_guard is True
    assert loaded.reply_counts_as_mention is True
    assert loaded.bot_user_id is None


def test_channel_scope():
    other = '110000000000000002'
    loaded = s.load_settings(config(channels=[f'{GUILD}/{CHANNEL}', other]))
    assert loaded.channel_scope(CHANNEL, GUILD) == s.ALLOWED
    assert loaded.channel_scope(CHANNEL, '100000000000000002') == s.DENIED
    assert loaded.channel_scope(CHANNEL, None) == s.DENIED
    assert loaded.channel_scope(other, None) == s.ALLOWED
    assert loaded.channel_scope('110000000000000003', GUILD) == s.IGNORED


def test_conflicting_channel_entries_are_denied():
    loaded = s.load_settings(config(channels=[f'{GUILD}/{CHANNEL}', CHANNEL]))
    assert loaded.channel_scope(CHANNEL, GUILD) == s.DENIED


def test_invalid_values_fall_back_to_safe_defaults():
    loaded = s.load_settings(config(mode='reply_to_everything', threshold=2, context_messages=11,
                                    busy_guard='yes', bot_user_id='abc', channels='not-a-list'))
    assert loaded.mode == s.MENTION_ONLY
    assert loaded.threshold == 0.8
    assert loaded.context_messages == 10
    assert loaded.busy_guard is True
    assert loaded.bot_user_id is None
    assert loaded.channels == s.ChannelRules()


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
    assert loaded.channel_scope(CHANNEL, GUILD) == s.ALLOWED
    assert loaded.channel_scope('110000000000000009', '100000000000000009') == s.ALLOWED
    assert loaded.channel_scope('not-an-id', GUILD) == s.IGNORED


def test_server_wildcard():
    loaded = s.load_settings(config(channels=[f'{GUILD}/*']))
    assert loaded.channel_scope(CHANNEL, GUILD) == s.ALLOWED
    assert loaded.channel_scope('110000000000000009', GUILD) == s.ALLOWED
    assert loaded.channel_scope(CHANNEL, '100000000000000009') == s.IGNORED
    assert loaded.channel_scope(CHANNEL, None) == s.IGNORED


def test_explicit_server_pin_wins_over_wildcards():
    other_guild = '100000000000000009'
    loaded = s.load_settings(config(channels=['*', f'{other_guild}/*', f'{GUILD}/{CHANNEL}']))
    assert loaded.channel_scope(CHANNEL, GUILD) == s.ALLOWED
    assert loaded.channel_scope(CHANNEL, other_guild) == s.DENIED


def test_threads_follow_their_parent_channel():
    thread, other_guild = '120000000000000001', '100000000000000009'
    loaded = s.load_settings(config(channels=[f'{GUILD}/{CHANNEL}']))
    assert loaded.channel_scope(thread, GUILD, CHANNEL) == s.ALLOWED
    assert loaded.channel_scope(thread, other_guild, CHANNEL) == s.DENIED
    assert loaded.channel_scope(thread, GUILD, '110000000000000009') == s.IGNORED
    assert loaded.channel_scope(thread, GUILD) == s.IGNORED
    listed = s.load_settings(config(channels=[thread]))
    assert listed.channel_scope(thread, GUILD, '110000000000000009') == s.ALLOWED
    pinned = s.load_settings(config(channels=['*', f'{other_guild}/{CHANNEL}']))
    assert pinned.channel_scope(thread, GUILD, CHANNEL) == s.DENIED
