import pytest

from natural_conversation import discord_context as context
from tests.helpers import BOT, CHANNEL, OTHER, USER, message, snowflake

NOW = 1_700_000_000_000


def test_ambient_text_accepts_plain_recent_message():
    mid = snowflake(NOW - 1000)
    assert context.ambient_text(message(mid, content=' hi there '), mid, 'hi there', NOW) == 'hi there'


@pytest.mark.parametrize('extra', [
    {'mentions': [{'id': OTHER}]},
    {'mention_roles': ['1']},
    {'mention_everyone': True},
    {'attachments': [{'id': '1'}]},
    {'embeds': [{}]},
    {'webhook_id': '1'},
    {'type': 19, 'message_reference': {'message_id': '1'}},
    {'author': {'id': OTHER, 'bot': True}},
])
def test_ambient_text_rejects_non_plain_messages(extra):
    mid = snowflake(NOW - 1000)
    assert context.ambient_text(message(mid, **extra), mid, 'hello', NOW) is None


def test_ambient_text_rejects_stale_future_enriched_and_long_messages():
    stale = snowflake(NOW - context.CURRENT_MAX_AGE_MS - 1)
    assert context.ambient_text(message(stale), stale, 'hello', NOW) is None
    future = snowflake(NOW + context.DECISION_DEADLINE_MS)
    assert context.ambient_text(message(future), future, 'hello', NOW) is None
    mid = snowflake(NOW - 1000)
    assert context.ambient_text(message(mid), mid, 'hello [reply context]', NOW) is None
    long_text = 'x' * (context.MAX_TEXT_LENGTH + 1)
    assert context.ambient_text(message(mid, content=long_text), mid, long_text, NOW) is None


def test_select_context_aliases_and_filters():
    current = snowflake(NOW, 50)
    rows = [
        message(snowflake(NOW - 9000, 1), content='old but allowed', author=OTHER),
        message(snowflake(NOW - 8000, 2), content='from me', author=USER),
        message(snowflake(NOW - 7000, 3), content='bot answer', author=BOT, bot=True, type=19,
                message_reference={'message_id': '1'}, mentions=[{'id': USER}]),
        message(snowflake(NOW - 6000, 4), content=f'<@{BOT}> mention', author=USER, mentions=[{'id': BOT}]),
        message(snowflake(NOW - 5000, 5), content='other bot', author='400000000000000001', bot=True),
        message(snowflake(NOW - 4000, 6), content='with file', author=OTHER, attachments=[{}]),
        message(snowflake(NOW - 3000, 7), content='third person', author='300000000000000003'),
        message(snowflake(NOW - 2000, 8), content='elsewhere', channel='110000000000000002'),
        message(snowflake(NOW + 1000, 9), content='after current'),
    ]
    result = context.select_context(rows, CHANNEL, current, since_ms=NOW - 10_000,
                                    current_author_id=USER, bot_id=BOT)
    assert result == [
        {'speaker': 'participant_1', 'text': 'old but allowed'},
        {'speaker': 'current_author', 'text': 'from me'},
        {'speaker': 'assistant', 'text': 'bot answer'},
        {'speaker': 'participant_2', 'text': 'third person'},
    ]


def test_select_context_respects_age_and_limit():
    current = snowflake(NOW, 50)
    rows = [message(snowflake(NOW - 1000 * i, i), content=f'm{i}', author=OTHER) for i in range(1, 6)]
    assert [r['text'] for r in context.select_context(rows, CHANNEL, current, since_ms=NOW - 2500,
                                                      current_author_id=USER, bot_id=BOT)] == ['m2', 'm1']
    assert [r['text'] for r in context.select_context(rows, CHANNEL, current, since_ms=0,
                                                      current_author_id=USER, bot_id=BOT, limit=2)] == ['m2', 'm1']


def test_select_context_rejects_bad_input():
    with pytest.raises(ValueError):
        context.select_context({}, CHANNEL, snowflake(NOW), since_ms=0, current_author_id=USER, bot_id=BOT)
    with pytest.raises(ValueError):
        context.select_context([], CHANNEL, snowflake(NOW), since_ms=0, current_author_id=BOT, bot_id=BOT)
