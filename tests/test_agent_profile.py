import logging
import sys
import types
from pathlib import Path

import pytest

import natural_conversation as nc
from natural_conversation import agent_profile
from tests import test_kokoroio as kokoro_tests

SOUL = '# オタクに優しいギャル\n\nあなたはオタクに優しいギャルです。'

scores = kokoro_tests.scores


def plugin_with(read, **settings):
    settings.setdefault('channels', [f'kokoroio:{kokoro_tests.CHANNEL}'])
    return nc.NaturalConversation(lambda key, default=None: settings.get(key, default),
                                  secret=lambda name: kokoro_tests.SECRETS.get(name, ''), read_agent_profile=read)


@pytest.fixture
def hermes(monkeypatch, tmp_path):
    """The Hermes modules the plugin reads the profile through, for one profile home."""
    state = {'meta': {'display_name': ' ギャル ', 'bot_title': ' オタクに優しいギャル '}, 'soul': SOUL, 'homes': []}

    def module(name, **attrs):
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, mod)

    def read_profile_meta(path):
        state['homes'].append(path)
        return state['meta']

    module('hermes_constants', get_hermes_home=lambda: Path(tmp_path))
    module('hermes_cli')
    module('hermes_cli.profiles', read_profile_meta=read_profile_meta)
    module('agent')
    module('agent.prompt_builder', load_soul_md=lambda: state['soul'])
    return state


def test_read_uses_the_profile_home(hermes, tmp_path):
    assert agent_profile.read() == (('オタクに優しいギャル', 'ギャル'), SOUL)
    assert hermes['homes'] == [Path(tmp_path)]


def test_read_takes_the_names_that_are_set(hermes):
    hermes['meta'] = {'display_name': 'ギャル', 'bot_title': ''}
    assert agent_profile.agent_names() == ('ギャル',)
    hermes['meta'] = {'display_name': '', 'bot_title': 'オタクに優しいギャル'}
    assert agent_profile.agent_names() == ('オタクに優しいギャル',)


def test_read_leaves_missing_values_empty(hermes):
    hermes['meta'] = {}
    hermes['soul'] = None
    assert agent_profile.read() == ((), '')


def test_read_outside_hermes(monkeypatch):
    for name in ('hermes_cli.profiles', 'agent.prompt_builder'):
        monkeypatch.setitem(sys.modules, name, None)
    assert agent_profile.read() == ((), '')


def test_classifier_gets_the_agent_name_and_soul(scores):
    plugin = plugin_with(lambda: (('オタクに優しいギャル', 'ギャル'), SOUL))
    scores.scores = [0.9]
    assert kokoro_tests.deliver(plugin, kokoro_tests.payload()) is None
    persona = scores.states[0][1]
    assert (persona.name, persona.aliases) == ('オタクに優しいギャル', ('ギャル', 'hermes'))
    assert persona.profile == '# オタクに優しいギャル あなたはオタクに優しいギャルです。'


def test_assistant_name_and_soul_setting_win(scores):
    plugin = plugin_with(lambda: (('オタクに優しいギャル',), SOUL), assistant_name='ギャル', soul_to_classifier=False)
    scores.scores = [0.9]
    kokoro_tests.deliver(plugin, kokoro_tests.payload())
    persona = scores.states[0][1]
    assert (persona.name, persona.aliases, persona.profile) == ('ギャル', ('オタクに優しいギャル', 'hermes'), '')


def test_profile_failures_do_not_stop_the_decision(scores, caplog):
    def broken():
        raise OSError('unreadable')

    plugin = plugin_with(broken)
    scores.scores = [0.9]
    with caplog.at_level(logging.WARNING, logger='natural_conversation'):
        assert kokoro_tests.deliver(plugin, kokoro_tests.payload()) is None
    assert scores.states[0][1].name == 'hermes'
    assert 'could not read the Hermes agent profile (OSError)' in caplog.text


def test_persona_is_logged_when_it_changes(scores, caplog):
    profile = {'value': (('オタクに優しいギャル',), SOUL)}
    plugin = plugin_with(lambda: profile['value'])
    scores.scores = [0.1, 0.1, 0.1]
    with caplog.at_level(logging.INFO, logger='natural_conversation'):
        kokoro_tests.deliver(plugin, kokoro_tests.payload(101))
        kokoro_tests.deliver(plugin, kokoro_tests.payload(102))
        profile['value'] = (('ギャル',), '')
        kokoro_tests.deliver(plugin, kokoro_tests.payload(103))
    lines = [r.getMessage() for r in caplog.records if 'classifier persona' in r.getMessage()]
    assert lines == [
        "natural-conversation classifier persona name='オタクに優しいギャル' aliases=('hermes',) soul_chars=30",
        "natural-conversation classifier persona name='ギャル' aliases=('hermes',) soul_chars=0",
    ]
