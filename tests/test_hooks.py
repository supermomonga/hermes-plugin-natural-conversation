import asyncio
import sys
import types
from types import SimpleNamespace

import pytest

import natural_conversation as nc
from natural_conversation import classifier, discord_api
from tests.helpers import BOT, CHANNEL, GUILD, OTHER, THREAD, USER, message, now_ms, snowflake

SECRETS = {'DISCORD_BOT_TOKEN': 'discord-token', 'TYPESAFE_API_KEY': 'typesafe-key'}


class FakeDiscord:
    def __init__(self, monkeypatch):
        self.messages = {}
        self.history = []
        self.user_calls = 0
        self.scores = []
        self.states = []
        monkeypatch.setattr(discord_api, 'get_current_user', self.get_current_user)
        monkeypatch.setattr(discord_api, 'get_message', self.get_message)
        monkeypatch.setattr(discord_api, 'get_messages_before', self.get_messages_before)
        monkeypatch.setattr(classifier, 'request_score', self.request_score)

    def get_current_user(self, token):
        assert token == 'discord-token'
        self.user_calls += 1
        return {'id': BOT, 'bot': True, 'username': 'helper', 'global_name': 'Helper'}

    def get_message(self, token, channel, mid):
        return self.messages[mid]

    def get_messages_before(self, token, channel, mid, limit):
        return self.history

    def request_score(self, api_key, state, persona, model):
        assert api_key == 'typesafe-key'
        self.states.append((state, persona, model))
        return self.scores.pop(0)


@pytest.fixture
def discord(monkeypatch):
    return FakeDiscord(monkeypatch)


def make_plugin(secrets=SECRETS, **settings):
    settings.setdefault('channels', [f'{GUILD}/{CHANNEL}'])
    return nc.NaturalConversation(lambda key, default=None: settings.get(key, default),
                                  secret=lambda name: secrets.get(name, ''))


def admit(plugin, mid, text, *, channel=CHANNEL, guild=GUILD, chat_type='group', platform='discord', **extra):
    source = {'chat_id': channel, 'chat_type': chat_type, 'scope_id': guild, 'guild_id': guild, **extra}
    return asyncio.run(plugin.on_admission(session_key='k', platform=platform, source=source,
                                           message_id=mid, text=text))


def new_message(discord, content='could someone check the build?', **extra):
    mid = snowflake(now_ms() - 500)
    discord.messages[mid] = message(mid, content=content, **extra)
    return mid


def test_unmanaged_messages_pass_through(discord):
    plugin = make_plugin()
    mid = new_message(discord)
    assert admit(plugin, mid, 'x', channel='110000000000000009') is None
    assert admit(plugin, mid, 'x', chat_type='dm') is None
    assert admit(plugin, mid, 'x', platform='telegram') is None
    assert discord.user_calls == 0


@pytest.mark.parametrize('channels', [['*'], [f'{GUILD}/*']])
def test_wildcard_channels_are_managed(discord, channels):
    plugin = make_plugin(channels=channels, mode='mention_only')
    mid = new_message(discord)
    assert admit(plugin, mid, 'x', channel='110000000000000009') == {'action': 'handled'}
    assert admit(plugin, mid, 'x', chat_type='dm') is None


def test_server_wildcard_leaves_other_servers_alone(discord):
    plugin = make_plugin(channels=[f'{GUILD}/*'])
    mid = new_message(discord)
    assert admit(plugin, mid, 'x', guild='100000000000000009') is None
    assert discord.user_calls == 0


def test_server_mismatch_is_silent(discord):
    plugin = make_plugin()
    mid = new_message(discord)
    assert admit(plugin, mid, 'x', guild='100000000000000009') == {'action': 'handled'}


def test_explicit_mention_runs_the_agent(discord):
    plugin = make_plugin(mode='mention_only')
    mid = new_message(discord, content=f'<@{BOT}> deploy please', mentions=[{'id': BOT}])
    assert admit(plugin, mid, 'deploy please') is None
    assert discord.states == []


def test_reply_to_bot_runs_the_agent_unless_disabled(discord):
    ref = snowflake(now_ms() - 60_000)
    reply = {'type': 19, 'message_reference': {'channel_id': CHANNEL, 'message_id': ref},
             'referenced_message': message(ref, author=BOT, bot=True)}
    mid = new_message(discord, content='what about staging?', **reply)
    assert admit(make_plugin(mode='mention_only'), mid, 'what about staging?') is None
    assert admit(make_plugin(reply_counts_as_mention=False), mid, 'what about staging?') == {'action': 'handled'}
    assert discord.states == []


def test_live_mode_replies_when_the_classifier_agrees(discord):
    plugin = make_plugin(assistant_role='office assistant')
    discord.history = [message(snowflake(now_ms() - 5000), content='we should ask the bot', author=OTHER)]
    discord.scores = [0.93]
    mid = new_message(discord)
    assert admit(plugin, mid, 'could someone check the build?') is None
    state, persona, model = discord.states[0]
    assert state == {'current_message': 'could someone check the build?',
                     'previous_messages': [{'speaker': 'participant_1', 'text': 'we should ask the bot'}]}
    assert (persona.name, persona.role, model) == ('Helper', 'office assistant', 'jev-latest')


def test_live_mode_stays_silent_below_threshold(discord):
    plugin = make_plugin(threshold=0.95)
    discord.scores = [0.93]
    mid = new_message(discord)
    assert admit(plugin, mid, 'could someone check the build?') == {'action': 'handled'}


def test_shadow_mode_never_replies_to_ambient_messages(discord):
    plugin = make_plugin(mode='shadow')
    discord.scores = [0.99]
    mid = new_message(discord)
    assert admit(plugin, mid, 'could someone check the build?') == {'action': 'handled'}
    assert len(discord.states) == 1


def test_mention_only_mode_skips_the_classifier(discord):
    plugin = make_plugin(mode='mention_only')
    mid = new_message(discord)
    assert admit(plugin, mid, 'could someone check the build?') == {'action': 'handled'}
    assert discord.states == []


def test_context_can_be_disabled(discord):
    plugin = make_plugin(context_messages=0)
    discord.scores = [0.9]
    mid = new_message(discord)
    assert admit(plugin, mid, 'could someone check the build?') is None
    assert discord.states[0][0] == 'could someone check the build?'


def test_configured_name_wins_over_discord_name(discord):
    plugin = make_plugin(assistant_name='Sakura', bot_user_id=BOT)
    discord.scores = [0.9]
    mid = new_message(discord)
    admit(plugin, mid, 'could someone check the build?')
    assert discord.states[0][1].name == 'Sakura'
    assert discord.user_calls == 0


def test_missing_secrets_fail_closed(discord):
    mid = new_message(discord)
    assert admit(make_plugin(secrets={}), mid, 'could someone check the build?') == {'action': 'handled'}
    no_key = {'DISCORD_BOT_TOKEN': 'discord-token'}
    assert admit(make_plugin(secrets=no_key), mid, 'could someone check the build?') == {'action': 'handled'}
    assert discord.states == []


def test_classifier_errors_fail_closed(discord):
    plugin = make_plugin()
    discord.scores = []  # pop from empty list raises
    mid = new_message(discord)
    assert admit(plugin, mid, 'could someone check the build?') == {'action': 'handled'}


def test_duplicates_and_rate_limit(discord):
    plugin = make_plugin(max_classifications_per_minute=1)
    discord.scores = [0.9, 0.9]
    first = new_message(discord)
    assert admit(plugin, first, 'could someone check the build?') is None
    assert admit(plugin, first, 'could someone check the build?') == {'action': 'handled'}
    second = snowflake(now_ms() - 100, 7)
    discord.messages[second] = message(second, content='and the tests?')
    assert admit(plugin, second, 'and the tests?') == {'action': 'handled'}
    assert len(discord.states) == 1


def test_bot_identity_is_cached(discord):
    plugin = make_plugin(mode='mention_only')
    for _ in range(3):
        admit(plugin, new_message(discord), 'could someone check the build?')
    assert discord.user_calls == 1


def thread_message(discord, content='could someone check the build?', **extra):
    mid = snowflake(now_ms() - 500, 3)
    discord.messages[mid] = message(mid, content=content, channel=THREAD, **extra)
    return mid


def test_thread_under_a_managed_channel_is_decided_like_the_channel(discord):
    plugin = make_plugin()
    discord.history = [message(snowflake(now_ms() - 5000), content='earlier in the thread', author=OTHER,
                               channel=THREAD)]
    discord.scores = [0.2, 0.9]
    quiet = thread_message(discord)
    assert admit(plugin, quiet, 'could someone check the build?', channel=THREAD, chat_type='thread',
                 parent_chat_id=CHANNEL) == {'action': 'handled'}
    assert discord.states[0][0]['previous_messages'] == [{'speaker': 'participant_1', 'text': 'earlier in the thread'}]
    asked = snowflake(now_ms() - 400, 4)
    discord.messages[asked] = message(asked, content='bot, can you check it?', channel=THREAD)
    assert admit(plugin, asked, 'bot, can you check it?', channel=THREAD, chat_type='thread',
                 parent_chat_id=CHANNEL) is None


def test_mention_in_a_thread_runs_the_agent(discord):
    plugin = make_plugin(mode='mention_only')
    mid = thread_message(discord, content=f'<@{BOT}> summarize this', mentions=[{'id': BOT}])
    assert admit(plugin, mid, 'summarize this', channel=THREAD, chat_type='thread', parent_chat_id=CHANNEL) is None


def test_thread_under_an_unmanaged_channel_is_left_alone(discord):
    plugin = make_plugin()
    mid = thread_message(discord)
    assert admit(plugin, mid, 'x', channel=THREAD, chat_type='thread', parent_chat_id='110000000000000009') is None
    assert admit(plugin, mid, 'x', channel=THREAD, chat_type='thread') is None
    assert discord.user_calls == 0


def test_auto_created_thread_reads_the_message_from_the_parent(discord):
    plugin = make_plugin(mode='mention_only')
    mid = new_message(discord, content=f'<@{BOT}> deploy please', mentions=[{'id': BOT}])
    assert admit(plugin, mid, 'deploy please', channel=THREAD, chat_type='thread', parent_chat_id=CHANNEL,
                 auto_thread_created=True) is None


def test_register_wires_every_hook():
    hooks = {}
    ctx = SimpleNamespace(get_config=lambda key, default=None: default,
                          register_hook=lambda name, callback: hooks.setdefault(name, callback))
    nc.register(ctx)
    assert set(hooks) == {'pre_gateway_dispatch', 'post_gateway_admission', 'pre_llm_call', 'transform_llm_output'}


# -- busy guard ----------------------------------------------------------------------------------

def busy_event(text='anyone around?', *, mentions=(), reference=None, thread=False):
    mid = snowflake(now_ms())
    chat_id = THREAD if thread else CHANNEL
    raw = SimpleNamespace(id=int(mid), channel=SimpleNamespace(id=int(chat_id)), content=text,
                          mentions=[SimpleNamespace(id=int(u)) for u in mentions], reference=reference,
                          guild=SimpleNamespace(me=SimpleNamespace(id=int(BOT))))
    source = SimpleNamespace(platform=SimpleNamespace(value='discord'), chat_type='thread' if thread else 'group',
                             chat_id=chat_id, parent_chat_id=CHANNEL if thread else None,
                             scope_id=GUILD, guild_id=GUILD)
    return SimpleNamespace(source=source, raw_message=raw, text=text, message_id=mid, media_urls=[],
                           internal=False, message_type=SimpleNamespace(value='text'), get_command=lambda: None)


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
    pending = {'clarify': None}
    approval = types.ModuleType('approval')
    approval.clarify_gateway = SimpleNamespace(get_pending_for_session=lambda key, **_: pending['clarify'])
    approval.slash_confirm = SimpleNamespace(get_pending=lambda key: None)
    gate = types.ModuleType('approval.gate')
    gate.has_blocking_approval = lambda key: False
    monkeypatch.setitem(sys.modules, 'approval', approval)
    monkeypatch.setitem(sys.modules, 'approval.gate', gate)
    return pending


def test_busy_guard_skips_plain_messages_while_running(approval_modules):
    plugin = make_plugin()
    assert plugin.on_pre_dispatch(event=busy_event(), gateway=FakeGateway()) == {
        'action': 'skip', 'reason': 'natural-conversation-busy-ambient'}


def test_busy_guard_lets_through_mentions_replies_idle_and_pending_prompts(approval_modules):
    plugin = make_plugin()
    assert plugin.on_pre_dispatch(event=busy_event(f'<@{BOT}> stop', mentions=[BOT]), gateway=FakeGateway()) is None
    assert plugin.on_pre_dispatch(event=busy_event(reference=object()), gateway=FakeGateway()) is None
    assert plugin.on_pre_dispatch(event=busy_event(), gateway=FakeGateway(running=False)) is None
    approval_modules['clarify'] = object()
    assert plugin.on_pre_dispatch(event=busy_event(), gateway=FakeGateway()) is None


def test_busy_guard_respects_settings_and_fails_open(monkeypatch):
    assert make_plugin(busy_guard=False).on_pre_dispatch(event=busy_event(), gateway=FakeGateway()) is None
    assert make_plugin(channels=[]).on_pre_dispatch(event=busy_event(), gateway=FakeGateway()) is None
    monkeypatch.setitem(sys.modules, 'approval', None)  # internal API missing -> do not intercept
    assert make_plugin().on_pre_dispatch(event=busy_event(), gateway=FakeGateway()) is None


@pytest.mark.parametrize('channels', [['*'], [f'{GUILD}/*']])
def test_busy_guard_with_wildcard_channels(approval_modules, channels):
    plugin = make_plugin(channels=channels)
    assert plugin.on_pre_dispatch(event=busy_event(), gateway=FakeGateway())['action'] == 'skip'


def test_busy_guard_in_a_managed_thread(approval_modules):
    assert make_plugin().on_pre_dispatch(event=busy_event(thread=True), gateway=FakeGateway())['action'] == 'skip'
    other = make_plugin(channels=['110000000000000009'])
    assert other.on_pre_dispatch(event=busy_event(thread=True), gateway=FakeGateway()) is None


def test_busy_guard_uses_configured_bot_id(approval_modules):
    event = busy_event(f'<@{USER}> are you there?', mentions=[USER])
    event.raw_message.guild = None
    assert make_plugin().on_pre_dispatch(event=event, gateway=FakeGateway()) is None  # bot ID unknown
    plugin = make_plugin(bot_user_id=BOT)
    assert plugin.on_pre_dispatch(event=event, gateway=FakeGateway())['action'] == 'skip'
