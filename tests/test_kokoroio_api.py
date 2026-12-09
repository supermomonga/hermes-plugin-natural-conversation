import pytest

from natural_conversation import kokoroio_api as api
from tests.helpers import FakeTransport

CHANNEL = 'CHANNEL01'


def test_get_messages_before_builds_the_request():
    transport = FakeTransport([{'id': 100}])
    assert api.get_messages_before('token', 'https://kokoro.io', CHANNEL, '101', 5, transport) == [{'id': 100}]
    request, timeout = transport.requests[0]
    assert request.full_url == f'https://kokoro.io/api/v1/bot/channels/{CHANNEL}/messages?before_id=101&limit=5'
    assert request.get_method() == 'GET'
    assert request.get_header('X-access-token') == 'token'
    assert timeout == api.REQUEST_TIMEOUT


@pytest.mark.parametrize('channel, mid, limit, base', [
    ('channel01', '101', 5, 'https://kokoro.io'),
    ('CHANNEL01/../x', '101', 5, 'https://kokoro.io'),
    (CHANNEL, '0', 5, 'https://kokoro.io'),
    (CHANNEL, '101&limit=100', 5, 'https://kokoro.io'),
    (CHANNEL, '101', 0, 'https://kokoro.io'),
    (CHANNEL, '101', 11, 'https://kokoro.io'),
    (CHANNEL, '101', 5, 'https://kokoro.io/'),
    (CHANNEL, '101', 5, 'kokoro.io'),
])
def test_get_messages_before_rejects_bad_input(channel, mid, limit, base):
    with pytest.raises(ValueError):
        api.get_messages_before('token', base, channel, mid, limit, FakeTransport([]))


def test_response_size_is_bounded():
    transport = FakeTransport(b'[' + b' ' * api.MAX_RESPONSE_BYTES + b']')
    with pytest.raises(ValueError):
        api.get_messages_before('token', 'https://kokoro.io', CHANNEL, '101', 5, transport)


@pytest.mark.parametrize('value, expected', [
    ('https://kokoro.io', 'https://kokoro.io'),
    (' https://kokoro.io/ ', 'https://kokoro.io'),
    ('http://localhost:3000', 'http://localhost:3000'),
    ('https://chat.example/kokoro/', 'https://chat.example/kokoro'),
    ('kokoro.io', None),
    ('ftp://kokoro.io', None),
    ('https://kokoro.io?x=1', None),
    ('', None),
    (None, None),
])
def test_base_url(value, expected):
    assert api.base_url(value) == expected


@pytest.mark.parametrize('value, valid', [('101', True), ('0', False), ('01', False), (101, False)])
def test_valid_message_id(value, valid):
    assert api.valid_message_id(value) is valid


@pytest.mark.parametrize('value, valid', [(CHANNEL, True), ('channel01', False), ('SHORT', False), (None, False)])
def test_valid_channel_id(value, valid):
    assert api.valid_channel_id(value) is valid
