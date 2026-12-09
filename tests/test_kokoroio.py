import asyncio
import sys
import types
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

import natural_conversation as nc
from natural_conversation import classifier, kokoroio, kokoroio_api
from natural_conversation.core import AMBIENT, EXPLICIT, UNKNOWN

CHANNEL = 'CHANNEL01'
OTHER_CHANNEL = 'CHANNEL02'
BOT_PROFILE = 'BOTPROF01'
USER_PROFILE = 'USERPROF1'
OTHER_PROFILE = 'USERPROF2'
SECRETS = {'KOKOROIO_BOT_SCREEN_NAME': '@Hermes', 'KOKOROIO_ACCESS_TOKEN': 'kokoro-token',
           'TYPESAFE_API_KEY': 'typesafe-key'}


def published(age_seconds: float = 1.0) -> str:
    return (datetime.now(UTC) - timedelta(seconds=age_seconds)).isoformat()


def payload(mid: int = 101, *, content='could someone check the build?', channel=CHANNEL, profile_type='user',
            profile=USER_PROFILE, screen_name='alice', status='active', streaming=False, embed_contents=None,
            age_seconds=1.0) -> dict:
    """A kokoro.io Message as the bot sees it (over the WebSocket or from the history API)."""
    return {
        'id': mid, 'status': status, 'streaming': streaming, 'raw_content': content,
        'embed_contents': embed_contents or [], 'published_at': published(age_seconds),
        'channel': {'id': channel, 'channel_name': 'general', 'kind': 'public_channel', 'archived': False},
        'profile': {'id': profile, 'type': profile_type, 'screen_name': screen_name,
                    'display_name': screen_name.title()},
    }


def from_bot(mid: int, content: str, **extra) -> dict:
    return payload(mid, content=content, profile=BOT_PROFILE, profile_type='bot', screen_name='hermes', **extra)


def adapter_text(data: dict, screen_name='hermes') -> str:
    """The text the kokoro.io adapter hands to the gateway: the bot mention removed, markup made readable."""
    content = kokoroio._MENTION_MARKUP.sub(lambda m: '' if m.group(2) == screen_name else m.group(0),
                                           data['raw_content'])
    content = kokoroio.re.sub(rf'(?<![\w@<|-])@{screen_name}(?![\w-])', '', content, flags=kokoroio.re.IGNORECASE)
    return kokoroio.readable_text(content).strip()


def event_for(data: dict, *, text=None, channel=CHANNEL, chat_type='group', media_urls=(), message_type='text'):
    source = SimpleNamespace(platform=SimpleNamespace(value='kokoroio'), chat_type=chat_type, chat_id=channel,
                             parent_chat_id=None, scope_id=None, guild_id=None)
    return SimpleNamespace(source=source, raw_message=data, message_id=str(data['id']),
                           text=adapter_text(data) if text is None else text, media_urls=list(media_urls),
                           internal=False, message_type=SimpleNamespace(value=message_type),
                           get_command=lambda: None)


class FakeKokoro:
    """The bot message history API and the classifier."""

    def __init__(self, monkeypatch):
        self.history = []
        self.history_calls = []
        self.scores = []
        self.states = []
        monkeypatch.setattr(kokoroio_api, 'get_messages_before', self.get_messages_before)
        monkeypatch.setattr(classifier, 'request_score', self.request_score)

    def get_messages_before(self, token, base, channel, mid, limit):
        self.history_calls.append((token, base, channel, mid, limit))
        if isinstance(self.history, Exception):
            raise self.history
        return self.history

    def request_score(self, api_key, state, persona, model):
        assert api_key == 'typesafe-key'
        self.states.append((state, persona, model))
        return self.scores.pop(0)


@pytest.fixture
def scores(monkeypatch):
    return FakeKokoro(monkeypatch)


def make_plugin(secrets=SECRETS, **settings):
    settings.setdefault('channels', [f'kokoroio:{CHANNEL}'])
    return nc.NaturalConversation(lambda key, default=None: settings.get(key, default),
                                  secret=lambda name: secrets.get(name, ''))


def deliver(plugin, data, *, text=None, channel=CHANNEL, chat_type='group', observe=True):
    """pre_gateway_dispatch (no gateway: busy guard off), then post_gateway_admission."""
    event = event_for(data, text=text, channel=channel, chat_type=chat_type)
    if observe:
        assert plugin.on_pre_dispatch(event=event, gateway=None) is None
    source = {'chat_id': channel, 'chat_type': chat_type, 'platform': 'kokoroio'}
    return asyncio.run(plugin.on_admission(session_key='k', platform='kokoroio', source=source,
                                           message_id=event.message_id, text=event.text))


# -- message parsing -----------------------------------------------------------------------------

def test_mentions_bot_reads_markup_and_typed_names():
    assert kokoroio.mentions_bot(f'<@{BOT_PROFILE}|hermes> deploy', 'hermes')
    assert kokoroio.mentions_bot('@Hermes, deploy', 'hermes')
    assert not kokoroio.mentions_bot(f'<@{USER_PROFILE}|alice> deploy', 'hermes')
    assert not kokoroio.mentions_bot('mail hermes@example.com', 'hermes')
    assert not kokoroio.mentions_bot('@hermes-dev deploy', 'hermes')


def test_readable_text_and_mentions_anyone():
    text = f'see <#{OTHER_CHANNEL}|random> and ask <@{USER_PROFILE}|alice>'
    assert kokoroio.readable_text(text) == 'see #random and ask @alice'
    assert kokoroio.mentions_anyone(text)
    assert kokoroio.mentions_anyone('@bob what do you think?')
    assert not kokoroio.mentions_anyone(f'see <#{OTHER_CHANNEL}|random>, mail bob@example.com')


@pytest.mark.parametrize('value, expected', [('@Hermes ', 'hermes'), ('hermes_bot', 'hermes_bot'),
                                             ('has space', ''), ('', ''), (None, '')])
def test_normalize_screen_name(value, expected):
    assert kokoroio.normalize_screen_name(value) == expected


def test_observe_payload_checks_the_ids():
    data = payload()
    assert kokoroio.observe_payload(data, '101', CHANNEL) is not None
    assert kokoroio.observe_payload(data, '102', CHANNEL) is None
    assert kokoroio.observe_payload(data, '101', OTHER_CHANNEL) is None
    assert kokoroio.observe_payload('not a dict', '101', CHANNEL) is None


def test_classify_mention():
    def observe(content, **extra):
        return kokoroio.observe_payload(payload(content=content, **extra), '101', CHANNEL)

    assert kokoroio.classify_mention(observe(f'<@{BOT_PROFILE}|hermes> hi'), 'hermes') == EXPLICIT
    assert kokoroio.classify_mention(observe('hi all'), 'hermes') == AMBIENT
    assert kokoroio.classify_mention(observe(''), 'hermes') == UNKNOWN
    assert kokoroio.classify_mention(observe('hi', status='deleted_by_publisher'), 'hermes') == UNKNOWN


@pytest.mark.parametrize('extra', [
    {'content': f'<@{USER_PROFILE}|alice> could you check?'},
    {'content': '@bob could you check?'},
    {'embed_contents': [{'url': None, 'position': 0, 'image': {'url': '/x.png', 'content_type': 'image/png'}}]},
    {'profile_type': 'bot'},
    {'age_seconds': 600},
    {'age_seconds': -60},
    {'content': 'x' * 501},
])
def test_ambient_text_rejects_what_must_not_be_classified(extra):
    data = payload(**extra)
    observed = kokoroio.observe_payload(data, '101', CHANNEL)
    assert kokoroio.ambient_text(observed, adapter_text(data), nc._now_ms()) is None


def test_ambient_text_requires_the_text_kokoro_holds():
    data = payload(content=f'see <#{OTHER_CHANNEL}|random>')
    observed = kokoroio.observe_payload(data, '101', CHANNEL)
    assert kokoroio.ambient_text(observed, 'see #random', nc._now_ms()) == 'see #random'
    assert kokoroio.ambient_text(observed, 'see #random\nand more', nc._now_ms()) is None


def test_link_previews_do_not_block_classification():
    preview = {'url': 'https://example.com', 'position': 0, 'data': {'type': 'MixedContent'}, 'image': None}
    data = payload(content='is https://example.com down?', embed_contents=[preview])
    observed = kokoroio.observe_payload(data, '101', CHANNEL)
    assert kokoroio.ambient_text(observed, adapter_text(data), nc._now_ms()) == 'is https://example.com down?'


# -- decisions -----------------------------------------------------------------------------------

def test_mention_runs_the_agent(scores):
    plugin = make_plugin(mode='mention_only')
    assert deliver(plugin, payload(content=f'<@{BOT_PROFILE}|hermes> deploy please')) is None
    assert deliver(plugin, payload(102, content='@hermes: deploy please')) is None
    assert scores.states == []


def test_live_mode_classifies_with_the_earlier_conversation(scores):
    plugin = make_plugin(assistant_role='office assistant')
    scores.history = [  # newest first, as the API returns them
        from_bot(100, 'I can run the build for you.'),
        payload(99, content='the build is red again', profile=OTHER_PROFILE, screen_name='bob'),
    ]
    scores.scores = [0.93, 0.2]
    assert deliver(plugin, payload(content=f'could someone check <#{OTHER_CHANNEL}|builds>?')) is None
    state, persona, model = scores.states[0]
    assert state == {'current_message': 'could someone check #builds?', 'previous_messages': [
        {'speaker': 'participant_1', 'text': 'the build is red again'},
        {'speaker': 'assistant', 'text': 'I can run the build for you.'}]}
    assert (persona.name, persona.role, model) == ('hermes', 'office assistant', 'jev-latest')
    assert scores.history_calls[0] == ('kokoro-token', 'https://kokoro.io', CHANNEL, '101', 10)
    assert deliver(plugin, payload(102, content='lunch anyone?')) == {'action': 'handled'}


def test_context_can_be_disabled(scores):
    plugin = make_plugin(context_messages=0)
    scores.scores = [0.9]
    assert deliver(plugin, payload()) is None
    assert scores.states[0][0] == 'could someone check the build?'
    assert scores.history_calls == []


def test_history_failures_fail_closed(scores):
    scores.history = OSError('connection refused')
    assert deliver(make_plugin(), payload()) == {'action': 'handled'}
    no_token = {k: v for k, v in SECRETS.items() if k != 'KOKOROIO_ACCESS_TOKEN'}
    assert deliver(make_plugin(secrets=no_token), payload(102)) == {'action': 'handled'}
    bad_url = {**SECRETS, 'KOKOROIO_URL': 'kokoro.io'}
    assert deliver(make_plugin(secrets=bad_url), payload(103)) == {'action': 'handled'}
    assert scores.states == []
    assert len(scores.history_calls) == 1


def test_history_uses_the_adapter_server_url(scores):
    scores.scores = [0.9]
    deliver(make_plugin(secrets={**SECRETS, 'KOKOROIO_URL': 'http://localhost:3000/'}), payload())
    assert scores.history_calls[0][1] == 'http://localhost:3000'


def test_shadow_and_mention_only_modes(scores):
    scores.scores = [0.99]
    assert deliver(make_plugin(mode='shadow'), payload()) == {'action': 'handled'}
    assert deliver(make_plugin(mode='mention_only'), payload(102)) == {'action': 'handled'}
    assert len(scores.states) == 1


def test_configured_name_wins_over_the_screen_name(scores):
    scores.scores = [0.9]
    deliver(make_plugin(assistant_name='Sakura'), payload())
    assert scores.states[0][1].name == 'Sakura'


def test_unobserved_messages_fail_closed(scores):
    plugin = make_plugin()
    assert deliver(plugin, payload(), observe=False) == {'action': 'handled'}
    data = payload(102)
    deliver(plugin, data, text='hi')  # observed and decided
    assert deliver(plugin, data, observe=False) == {'action': 'handled'}  # decided once only
    assert scores.states == []


def test_missing_screen_name_fails_closed(scores):
    plugin = make_plugin(secrets={'TYPESAFE_API_KEY': 'typesafe-key'})
    assert deliver(plugin, payload(content=f'<@{BOT_PROFILE}|hermes> deploy please')) == {'action': 'handled'}
    assert scores.states == []


def test_adapter_settings_are_read_in_the_adapter_order():
    def platform(env, **configured):
        return kokoroio.KokoroPlatform(secret=lambda name: env.get(name, ''), now_ms=nc._now_ms,
                                       configured=lambda key: configured.get(key, ()))

    assert platform({}, bot_screen_name=(None, '@Hermes')).screen_name() == 'hermes'
    from_env = platform({'KOKOROIO_BOT_SCREEN_NAME': 'from-env'}, bot_screen_name=('from-block', 'from-form'))
    assert from_env.screen_name() == 'from-env'
    assert platform({}).base_url() == 'https://kokoro.io'
    assert platform({}, url=('', 'https://chat.example/')).base_url() == 'https://chat.example'
    assert platform({'KOKOROIO_URL': 'ftp://chat.example'}).base_url() is None


def test_configured_reads_hermes_config(monkeypatch):
    config = {'kokoroio': {'bot_screen_name': 'block'},
              'plugins': {'entries': {'kokoroio': {'settings': {'bot_screen_name': 'form'}}}}}
    hermes_cli = types.ModuleType('hermes_cli')
    hermes_config = types.ModuleType('hermes_cli.config')
    hermes_config.load_config_readonly = lambda: config
    monkeypatch.setitem(sys.modules, 'hermes_cli', hermes_cli)
    monkeypatch.setitem(sys.modules, 'hermes_cli.config', hermes_config)
    assert kokoroio._configured('bot_screen_name') == ('block', 'form')
    assert kokoroio._configured('url') == (None, None)
    monkeypatch.setitem(sys.modules, 'hermes_cli.config', None)
    assert kokoroio._configured('bot_screen_name') == ()


def test_unmanaged_chats_pass_through(scores):
    plugin = make_plugin()
    assert deliver(plugin, payload(channel=OTHER_CHANNEL), channel=OTHER_CHANNEL) is None
    assert deliver(plugin, payload(102), chat_type='dm') is None
    assert deliver(make_plugin(channels=['*']), payload(103)) is None
    assert scores.states == []


def test_every_kokoroio_channel(scores):
    plugin = make_plugin(channels=['kokoroio:*'], mode='mention_only')
    assert deliver(plugin, payload(channel=OTHER_CHANNEL), channel=OTHER_CHANNEL) == {'action': 'handled'}


def test_images_and_mentions_of_others_are_not_classified(scores):
    plugin = make_plugin()
    image = {'url': None, 'position': 0, 'image': {'url': '/x.png', 'content_type': 'image/png'}}
    assert deliver(plugin, payload(embed_contents=[image])) == {'action': 'handled'}
    assert deliver(plugin, payload(102, content=f'<@{USER_PROFILE}|alice> check this')) == {'action': 'handled'}
    assert deliver(plugin, payload(103, content='')) == {'action': 'handled'}
    assert scores.states == []


def test_observed_messages_are_bounded(monkeypatch):
    monkeypatch.setattr(kokoroio, 'OBSERVED_LIMIT', 2)
    platform = kokoroio.KokoroPlatform(secret=lambda name: 'hermes', now_ms=nc._now_ms)
    for mid in (1, 2, 3):
        platform.observe(event_for(payload(mid)))
    assert list(platform._observed) == [(CHANNEL, '2'), (CHANNEL, '3')]


# -- busy guard ----------------------------------------------------------------------------------

class FakeGateway:
    def __init__(self, running=True):
        self.running = running

    def _session_key_for_source(self, source):
        return 'session-key'

    def _is_session_running(self, key):
        return self.running

    def _peek_session_state(self, key):
        return SimpleNamespace(persistent=SimpleNamespace(update_prompt_pending=False))


@pytest.fixture
def approval_modules(monkeypatch):
    approval = types.ModuleType('approval')
    approval.clarify_gateway = SimpleNamespace(get_pending_for_session=lambda key, **_: None)
    approval.slash_confirm = SimpleNamespace(get_pending=lambda key: None)
    gate = types.ModuleType('approval.gate')
    gate.has_blocking_approval = lambda key: False
    monkeypatch.setitem(sys.modules, 'approval', approval)
    monkeypatch.setitem(sys.modules, 'approval.gate', gate)


def test_busy_guard_skips_plain_messages_while_running(approval_modules):
    plugin = make_plugin()
    assert plugin.on_pre_dispatch(event=event_for(payload()), gateway=FakeGateway()) == {
        'action': 'skip', 'reason': 'natural-conversation-busy-ambient'}


def test_busy_guard_lets_through_mentions_images_and_idle_sessions(approval_modules):
    plugin = make_plugin()
    mention = payload(content=f'<@{BOT_PROFILE}|hermes> stop')
    assert plugin.on_pre_dispatch(event=event_for(mention), gateway=FakeGateway()) is None
    assert plugin.on_pre_dispatch(event=event_for(payload(), media_urls=['/tmp/x.png']), gateway=FakeGateway()) is None
    assert plugin.on_pre_dispatch(event=event_for(payload()), gateway=FakeGateway(running=False)) is None
    no_name = make_plugin(secrets={})
    assert no_name.on_pre_dispatch(event=event_for(payload()), gateway=FakeGateway()) is None


def test_busy_guard_fails_open_without_gateway_internals():
    event = event_for(payload())
    del event.get_command  # a plugin-host record has no methods
    assert make_plugin().on_pre_dispatch(event=event, gateway=FakeGateway()) is None


def test_plugin_host_records_are_read_like_live_objects(scores):
    """In the plugin host, enums arrive as their values and the source as a record."""
    plugin = make_plugin()
    data = payload()
    event = event_for(data)
    event.source.platform = 'kokoroio'
    event.message_type = 'text'
    assert plugin.on_pre_dispatch(event=event, gateway=None) is None
    scores.scores = [0.9]
    source = {'chat_id': CHANNEL, 'chat_type': 'group', 'platform': 'kokoroio'}
    assert asyncio.run(plugin.on_admission(session_key='k', platform='kokoroio', source=source,
                                           message_id='101', text=event.text)) is None
    assert scores.states[0][0]['current_message'] == 'could someone check the build?'


# -- context selection ---------------------------------------------------------------------------

def select(rows, **extra):
    options = dict(since_ms=nc._now_ms() - 3_600_000, current_author_id=USER_PROFILE, bot_screen_name='hermes')
    options.update(extra)
    return kokoroio.select_context(rows, CHANNEL, '101', **options)


def test_select_context_aliases_speakers_oldest_first():
    rows = [
        payload(100, content='me again', profile=USER_PROFILE),
        from_bot(99, 'Shall I deploy?'),
        payload(98, content='hi', profile=OTHER_PROFILE, screen_name='bob'),
        payload(97, content='and me', profile='USERPROF3', screen_name='carol'),
    ]
    assert select(rows) == [
        {'speaker': 'participant_1', 'text': 'and me'},
        {'speaker': 'participant_2', 'text': 'hi'},
        {'speaker': 'assistant', 'text': 'Shall I deploy?'},
        {'speaker': 'current_author', 'text': 'me again'},
    ]


@pytest.mark.parametrize('row', [
    payload(100, content=f'<@{BOT_PROFILE}|hermes> deploy'),
    payload(100, content='@bob look'),
    payload(100, embed_contents=[{'url': None, 'position': 0, 'image': {'url': '/x.png'}}]),
    payload(100, age_seconds=7200),
    payload(100, status='deleted_by_publisher'),
    from_bot(100, 'still writing', streaming=True),
    payload(100, profile='BOTPROF02', profile_type='bot', screen_name='otherbot'),
    payload(100, channel=OTHER_CHANNEL),
    payload(101),
    payload(102),
    payload(100, content='x' * 501),
    payload(100, content='   '),
    'not a message',
])
def test_select_context_leaves_out_what_must_not_be_sent(row):
    assert select([row]) == []


def test_select_context_keeps_the_newest_within_the_limit():
    rows = [payload(mid, content=f'm{mid}', profile=OTHER_PROFILE) for mid in range(90, 101)]
    assert [m['text'] for m in select(rows, limit=3)] == ['m98', 'm99', 'm100']


def test_select_context_rejects_invalid_input():
    with pytest.raises(ValueError):
        select('not a list')
    with pytest.raises(ValueError):
        select([], limit=11)
    with pytest.raises(ValueError):
        select([], bot_screen_name='')
