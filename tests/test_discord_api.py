import pytest

from natural_conversation import core
from natural_conversation import discord_api as api
from tests.helpers import BOT, CHANNEL, USER, FakeTransport, message, snowflake


def test_valid_id():
    assert api.valid_id(BOT)
    assert not api.valid_id('123')
    assert not api.valid_id(int(BOT))
    assert not api.valid_id('0' + BOT[1:])


def test_snowflake_ms_round_trip():
    assert api.snowflake_ms(snowflake(1_700_000_000_000)) == 1_700_000_000_000


def test_get_message_request_shape():
    mid = snowflake(1_700_000_000_000)
    transport = FakeTransport(message(mid))
    assert api.get_message('tok', CHANNEL, mid, transport)['id'] == mid
    request, timeout = transport.requests[0]
    assert request.full_url == f'https://discord.com/api/v10/channels/{CHANNEL}/messages/{mid}'
    assert request.get_header('Authorization') == 'Bot tok'
    assert timeout == api.REQUEST_TIMEOUT


def test_get_messages_before_validates_input():
    mid = snowflake(1_700_000_000_000)
    transport = FakeTransport([])
    api.get_messages_before('tok', CHANNEL, mid, 5, transport)
    assert transport.requests[0][0].full_url.endswith(f'/messages?before={mid}&limit=5')
    with pytest.raises(ValueError):
        api.get_messages_before('tok', CHANNEL, mid, 11, transport)
    with pytest.raises(ValueError):
        api.get_message('tok', 'not-an-id', mid, transport)


def test_response_size_cap():
    transport = FakeTransport(b' ' * (api.MAX_RESPONSE_BYTES + 1))
    with pytest.raises(ValueError, match='too large'):
        api.get_current_user('tok', transport)


def test_redirects_are_refused():
    assert core.NoRedirect().redirect_request(None, None, 302, 'Found', {}, 'https://evil.example') is None


def test_parse_bot_identity():
    assert api.parse_bot_identity({'id': BOT, 'bot': True, 'username': 'helper', 'global_name': 'Helper'}) \
        == api.BotIdentity(BOT, 'Helper')
    assert api.parse_bot_identity({'id': BOT, 'bot': True, 'username': 'helper', 'global_name': None}).name == 'helper'
    assert api.parse_bot_identity({'id': USER, 'username': 'human'}) is None


def test_classify_explicit_mention():
    mid = snowflake(1_700_000_000_000)
    data = message(mid, content=f'<@{BOT}> help', mentions=[{'id': BOT}])
    assert api.classify_mention(data, CHANNEL, mid, BOT) == core.EXPLICIT
    data = message(mid, content=f'<@!{BOT}> help', mentions=[{'id': BOT}])
    assert api.classify_mention(data, CHANNEL, mid, BOT) == core.EXPLICIT


def test_classify_inline_mention_without_metadata_is_unknown():
    mid = snowflake(1_700_000_000_000)
    data = message(mid, content=f'`<@{BOT}>` in code', mentions=[])
    assert api.classify_mention(data, CHANNEL, mid, BOT) == core.UNKNOWN


def test_classify_reply_to_bot():
    mid = snowflake(1_700_000_000_000)
    ref = snowflake(1_699_999_000_000)
    data = message(mid, content='thanks, and one more thing', type=19, mentions=[{'id': BOT}],
                   message_reference={'channel_id': CHANNEL, 'message_id': ref},
                   referenced_message=message(ref, author=BOT, bot=True))
    assert api.classify_mention(data, CHANNEL, mid, BOT) == core.REPLY
    data['referenced_message'] = message(ref, author=USER)
    assert api.classify_mention(data, CHANNEL, mid, BOT) == core.AMBIENT


def test_classify_ambient_and_unknown():
    mid = snowflake(1_700_000_000_000)
    assert api.classify_mention(message(mid), CHANNEL, mid, BOT) == core.AMBIENT
    assert api.classify_mention(message(mid, content='  '), CHANNEL, mid, BOT) == core.UNKNOWN
    assert api.classify_mention(message(mid), CHANNEL, snowflake(1_700_000_000_001), BOT) == core.UNKNOWN
    assert api.classify_mention(None, CHANNEL, mid, BOT) == core.UNKNOWN
