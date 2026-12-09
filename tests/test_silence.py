import sys
import types
from types import SimpleNamespace

import pytest

import natural_conversation as nc
from natural_conversation import silence
from tests import test_hooks as discord_tests
from tests import test_kokoroio as kokoro_tests
from tests.helpers import BOT

EXPLANATION = '⚠️ No reply: fake-model didn\'t produce a reply this time, even after retries.'


class Turn:
    """The gateway's session context: which message the running agent turn answers."""

    def __init__(self):
        self.current = None

    def __call__(self):
        return self.current


@pytest.fixture
def turn():
    return Turn()


@pytest.fixture
def explainer(monkeypatch):
    """``agent.turn_explainers`` as the plugin finds it in the gateway process."""
    calls = []

    class TurnExplainersMixin:
        @staticmethod
        def _format_turn_completion_explanation(reason, persistence_cause=None, db_path=None, model=''):
            calls.append((reason, model))
            return EXPLANATION if reason == 'empty_response_exhausted' else ''

    agent = types.ModuleType('agent')
    module = types.ModuleType('agent.turn_explainers')
    module.TurnExplainersMixin = TurnExplainersMixin
    monkeypatch.setitem(sys.modules, 'agent', agent)
    monkeypatch.setitem(sys.modules, 'agent.turn_explainers', module)
    return calls


def kokoro_plugin(turn, **settings):
    settings.setdefault('channels', [f'kokoroio:{kokoro_tests.CHANNEL}'])
    return nc.NaturalConversation(lambda key, default=None: settings.get(key, default),
                                  secret=lambda name: kokoro_tests.SECRETS.get(name, ''), turn_message=turn)


def kokoro_event(data, **extra):
    event = kokoro_tests.event_for(data, **extra)
    event.reply_expected = None
    return event


def discord_event(*args, **kwargs):
    event = discord_tests.busy_event(*args, **kwargs)
    event.reply_expected = None
    return event


# -- reply_expected --------------------------------------------------------------------------------

def test_mark_unaddressed_only_fills_an_unknown_value():
    unknown = SimpleNamespace(reply_expected=None)
    assert silence.mark_unaddressed(unknown) is True
    assert unknown.reply_expected is False
    addressed = SimpleNamespace(reply_expected=True)
    assert silence.mark_unaddressed(addressed) is False
    assert addressed.reply_expected is True
    assert silence.mark_unaddressed(SimpleNamespace()) is False


def test_mark_unaddressed_survives_read_only_events():
    class ReadOnly:
        reply_expected = None

        def __setattr__(self, name, value):
            raise AttributeError(name)

    assert silence.mark_unaddressed(ReadOnly()) is False


def test_plain_kokoroio_messages_are_marked_unaddressed(turn):
    plugin = kokoro_plugin(turn)
    plain = kokoro_event(kokoro_tests.payload())
    assert plugin.on_pre_dispatch(event=plain, gateway=None) is None
    assert plain.reply_expected is False

    mention = kokoro_event(kokoro_tests.payload(102, content=f'<@{kokoro_tests.BOT_PROFILE}|hermes> hi'))
    image = kokoro_event(kokoro_tests.payload(103), media_urls=['/tmp/x.png'])
    elsewhere = kokoro_event(kokoro_tests.payload(104, channel=kokoro_tests.OTHER_CHANNEL),
                             channel=kokoro_tests.OTHER_CHANNEL)
    for event in (mention, image, elsewhere):
        assert plugin.on_pre_dispatch(event=event, gateway=None) is None
        assert event.reply_expected is None


def test_plain_discord_messages_are_marked_unaddressed():
    plugin = discord_tests.make_plugin()
    plain = discord_event()
    assert plugin.on_pre_dispatch(event=plain, gateway=None) is None
    assert plain.reply_expected is False

    for event in (discord_event(f'<@{BOT}> deploy', mentions=[BOT]), discord_event(reference=object())):
        assert plugin.on_pre_dispatch(event=event, gateway=None) is None
        assert event.reply_expected is None


def test_busy_guard_still_skips_and_marks(approval_modules):
    plugin = discord_tests.make_plugin()
    plain = discord_event()
    assert plugin.on_pre_dispatch(event=plain, gateway=discord_tests.FakeGateway()) == {
        'action': 'skip', 'reason': 'natural-conversation-busy-ambient'}
    assert plain.reply_expected is False


approval_modules = discord_tests.approval_modules


# -- agent turns -----------------------------------------------------------------------------------

def test_classified_turns_get_the_instruction(scores, turn):
    plugin = kokoro_plugin(turn)
    scores.scores = [0.9]
    assert kokoro_tests.deliver(plugin, kokoro_tests.payload(101)) is None

    turn.current = ('kokoroio', '101')
    assert plugin.on_pre_llm_call(session_id='s', user_message='could someone check the build?') == {
        'context': silence.INSTRUCTION}
    assert 'NO_REPLY' in silence.INSTRUCTION


def test_other_turns_get_nothing(scores, turn):
    plugin = kokoro_plugin(turn)
    mention = kokoro_tests.payload(102, content=f'<@{kokoro_tests.BOT_PROFILE}|hermes> hi')
    assert kokoro_tests.deliver(plugin, mention) is None  # a mention runs the agent, unclassified
    scores.scores = [0.1]
    assert kokoro_tests.deliver(plugin, kokoro_tests.payload(103)) == {'action': 'handled'}

    for current in (None, ('kokoroio', '102'), ('kokoroio', '103'), ('discord', '101')):
        turn.current = current
        assert plugin.on_pre_llm_call() is None
        assert plugin.on_transform_output(response_text='(empty)', model='m') is None


def test_shadow_mode_turns_never_reach_the_agent(scores, turn):
    plugin = kokoro_plugin(turn, mode='shadow')
    scores.scores = [0.9]
    assert kokoro_tests.deliver(plugin, kokoro_tests.payload(101)) == {'action': 'handled'}
    turn.current = ('kokoroio', '101')
    assert plugin.on_pre_llm_call() is None


def test_empty_replies_become_a_silence_token(scores, turn, explainer):
    plugin = kokoro_plugin(turn)
    scores.scores = [0.9]
    kokoro_tests.deliver(plugin, kokoro_tests.payload(101))
    turn.current = ('kokoroio', '101')

    assert plugin.on_transform_output(response_text='(empty)', model='fake-model') == 'NO_REPLY.'
    assert plugin.on_transform_output(response_text=f'{EXPLANATION}\n', model='fake-model') == 'NO_REPLY.'
    assert ('empty_response_exhausted', 'fake-model') in explainer
    assert plugin.on_transform_output(response_text='Sure, I will check the build.', model='m') is None
    assert plugin.on_transform_output(response_text='NO_REPLY', model='m') is None
    assert plugin.on_transform_output(response_text=None, model='m') is None


def test_classified_discord_turns(discord, turn):
    plugin = nc.NaturalConversation(
        lambda key, default=None: {'channels': [f'{discord_tests.GUILD}/{discord_tests.CHANNEL}']}.get(key, default),
        secret=lambda name: discord_tests.SECRETS.get(name, ''), turn_message=turn)
    mid = discord_tests.new_message(discord)
    discord.scores = [0.9]
    assert discord_tests.admit(plugin, mid, 'could someone check the build?') is None
    turn.current = ('discord', mid)
    assert plugin.on_pre_llm_call() == {'context': silence.INSTRUCTION}
    assert plugin.on_transform_output(response_text='(empty)', model='m') == 'NO_REPLY.'


scores = kokoro_tests.scores
discord = discord_tests.discord


# -- helpers ---------------------------------------------------------------------------------------

def test_empty_replies_without_hermes(monkeypatch):
    monkeypatch.setitem(sys.modules, 'agent.turn_explainers', None)
    assert silence.empty_replies('m') == {'(empty)'}


def test_turn_message_reads_the_gateway_session(monkeypatch):
    values = {'HERMES_SESSION_PLATFORM': 'kokoroio', 'HERMES_SESSION_MESSAGE_ID': '101'}
    gateway = types.ModuleType('gateway')
    module = types.ModuleType('gateway.session_context')
    module.get_session_env = lambda name, default='': values.get(name, default)
    monkeypatch.setitem(sys.modules, 'gateway', gateway)
    monkeypatch.setitem(sys.modules, 'gateway.session_context', module)
    assert silence.turn_message() == ('kokoroio', '101')
    values.pop('HERMES_SESSION_MESSAGE_ID')
    assert silence.turn_message() is None


def test_turn_message_outside_the_gateway(monkeypatch):
    monkeypatch.setitem(sys.modules, 'gateway.session_context', None)
    assert silence.turn_message() is None


def test_ambient_turns_are_bounded():
    turns = silence.AmbientTurns(limit=2)
    for mid in ('1', '2', '3'):
        turns.add('kokoroio', mid)
    assert ('kokoroio', '1') not in turns
    assert ('kokoroio', '3') in turns
