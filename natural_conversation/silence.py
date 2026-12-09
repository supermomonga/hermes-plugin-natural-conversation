"""Let the agent stay quiet on the un-addressed messages the classifier lets through.

The classifier can be wrong, and the agent may decide that a message it was handed is not for
it. Hermes then needs two things to keep the chat quiet: the agent has to answer with a silence
token (``NO_REPLY``) rather than nothing, and the gateway has to know the message was not
addressed to the bot, or it replaces the token with a visible notice. This module covers both:

- ``mark_unaddressed`` sets ``MessageEvent.reply_expected = False`` on plain messages that
  neither mention the bot nor reply to anything, which lets a bare silence token stand without
  any ``allow_silence`` setting.
- For the agent turns of the messages the classifier let through, the plugin tells the agent how
  to decline (``pre_llm_call``) and turns an empty reply into ``NO_REPLY.``
  (``transform_llm_output``); otherwise an empty reply becomes Hermes' "no reply" notice.

The turn is matched to the message through the gateway's session context (platform and message
ID). It is only readable in the gateway process; under ``plugins.isolation: host`` nothing here
applies, and a declined message gets Hermes' notice as it would without the plugin.
"""
from __future__ import annotations

from collections import OrderedDict

NO_REPLY = 'NO_REPLY'
# What an empty reply becomes. After an empty turn, Hermes treats a short reply that does not end
# a sentence as a cut-off fragment and appends its "no reply" notice to it; the period ends the
# sentence, and the gateway still reads ``NO_REPLY.`` as the silence token (it ignores edge
# punctuation).
EMPTY_REPLACEMENT = 'NO_REPLY.'
EMPTY_SENTINEL = '(empty)'
EMPTY_EXIT_REASON = 'empty_response_exhausted'
TURN_LIMIT = 512

INSTRUCTION = (
    'Nobody mentioned you or replied to you in this message. It reached you because it may be meant '
    'for you, but that guess can be wrong. If it is not for you, or you have nothing to add, reply '
    f'with exactly {NO_REPLY} and nothing else. Never send an empty reply.'
)


def mark_unaddressed(event) -> bool:
    """Record on the gateway's event that the message was not addressed to the bot.

    Only an unknown value (``None``) is changed: an adapter that knows better keeps its answer.
    Returns whether the event was changed.
    """
    if getattr(event, 'reply_expected', True) is not None:
        return False
    try:
        event.reply_expected = False
    except Exception:
        return False
    return True


def turn_message() -> tuple[str, str] | None:
    """``(platform, message_id)`` of the gateway turn running in this context, else ``None``."""
    try:
        from gateway.session_context import get_session_env
        platform = get_session_env('HERMES_SESSION_PLATFORM', '')
        message_id = get_session_env('HERMES_SESSION_MESSAGE_ID', '')
    except Exception:
        return None
    if not isinstance(platform, str) or not isinstance(message_id, str) or not platform or not message_id:
        return None
    return platform, message_id


def empty_replies(model) -> set[str]:
    """What an agent turn delivers when the model produced nothing, even after retries.

    ``(empty)`` with ``display.turn_completion_explainer`` off; otherwise Hermes' explanation,
    built by the same function the agent uses.
    """
    replies = {EMPTY_SENTINEL}
    try:
        from agent.turn_explainers import TurnExplainersMixin
        explanation = TurnExplainersMixin._format_turn_completion_explanation(
            EMPTY_EXIT_REASON, model=str(model or ''))
    except Exception:
        explanation = ''
    if isinstance(explanation, str) and explanation.strip():
        replies.add(explanation.strip())
    return replies


class AmbientTurns:
    """The messages the classifier let through to the agent, most recent last (bounded)."""

    def __init__(self, limit: int = TURN_LIMIT):
        self._limit = limit
        self._keys: OrderedDict[tuple[str, str], None] = OrderedDict()

    def add(self, platform: str, message_id) -> None:
        key = (platform, str(message_id))
        self._keys[key] = None
        self._keys.move_to_end(key)
        while len(self._keys) > self._limit:
            self._keys.popitem(last=False)

    def __contains__(self, key) -> bool:
        return key in self._keys
