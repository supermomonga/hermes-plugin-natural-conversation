"""Choose which Discord messages the classifier may see.

The classifier only receives plain human text: no attachments, embeds, webhooks, mentions or
replies (other than the bot's own replies in the context). Speakers are replaced with aliases
(``assistant``, ``current_author``, ``participant_N``) so no Discord user IDs leave the gateway.
"""
from __future__ import annotations

import re

from .discord_api import DEFAULT_MESSAGE, MAX_HISTORY, REPLY_MESSAGE, snowflake_ms, valid_id

MAX_TEXT_LENGTH = 500
# A message older than this when it reaches the plugin (a replay after a restart, a long
# queue) is no longer worth a reply.
CURRENT_MAX_AGE_MS = 120_000
# Allowed clock skew for "future" messages, and the time budget for the whole decision.
DECISION_DEADLINE_MS = 12_000

_MENTION_TOKEN = re.compile(r'<(?:@|#)[!&]?\d+>')


def ambient_text(data, message_id: str, event_text, now_ms: int) -> str | None:
    """Return the text to classify, or ``None`` when the message must not be classified."""
    if not isinstance(data, dict) or not valid_id(message_id) or type(now_ms) is not int:
        return None
    created = snowflake_ms(message_id)
    if not now_ms - CURRENT_MAX_AGE_MS <= created < now_ms + DECISION_DEADLINE_MS:
        return None
    author, content = data.get('author'), data.get('content')
    if (not isinstance(author, dict) or not valid_id(author.get('id')) or author.get('bot')
            or data.get('webhook_id') or data.get('type') != DEFAULT_MESSAGE or data.get('message_reference')
            or data.get('attachments') or data.get('mentions') or data.get('mention_roles')
            or data.get('mention_everyone') or data.get('embeds') or not isinstance(content, str)
            # The gateway may merge or enrich messages; only classify what Discord actually holds.
            or not isinstance(event_text, str) or content.strip() != event_text.strip()):
        return None
    body = content.strip()
    return body if 0 < len(body) <= MAX_TEXT_LENGTH else None


def select_context(rows, channel_id: str, message_id: str, *, since_ms: int, current_author_id: str,
                   bot_id: str, limit: int = MAX_HISTORY) -> list[dict]:
    """Build the ``previous_messages`` list from Discord history, oldest first."""
    if (not isinstance(rows, list) or not valid_id(message_id) or type(since_ms) is not int
            or not valid_id(current_author_id) or not valid_id(bot_id) or current_author_id == bot_id
            or type(limit) is not int or not 1 <= limit <= MAX_HISTORY):
        raise ValueError('invalid context input')
    before = int(message_id)
    by_id = {int(row['id']): row for row in rows if isinstance(row, dict)
             and row.get('channel_id') == channel_id and valid_id(row.get('id'))
             and int(row['id']) < before}
    aliases = {current_author_id: 'current_author', bot_id: 'assistant'}
    result = []
    for mid in sorted(by_id)[-limit:]:
        if snowflake_ms(str(mid)) < since_ms:
            continue
        row = by_id[mid]
        author, text = row.get('author'), row.get('content')
        if not isinstance(author, dict) or not valid_id(author.get('id')) or not isinstance(text, str):
            continue
        uid = author['id']
        own_reply = uid == bot_id and row.get('type') == REPLY_MESSAGE
        if (row.get('webhook_id') or (row.get('type') != DEFAULT_MESSAGE and not own_reply)
                or row.get('attachments') or ((row.get('message_reference') or row.get('mentions')) and not own_reply)
                or row.get('mention_roles') or row.get('mention_everyone') or row.get('embeds')):
            continue
        if author.get('bot') and uid != bot_id:
            continue
        body = text.strip()
        if _MENTION_TOKEN.search(body) or not 0 < len(body) <= MAX_TEXT_LENGTH:
            continue
        if uid not in aliases:
            aliases[uid] = f'participant_{len(aliases) - 1}'
        result.append({'speaker': aliases[uid], 'text': body})
    return result
