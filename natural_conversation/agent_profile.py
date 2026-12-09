"""The Hermes agent's own names and character, so the classifier knows whom people talk to.

People in the chat call the bot by the Hermes agent's name as often as by its name on the
platform, and the agent's ``SOUL.md`` says who it is. The Desktop app titles an agent with its
Bot Mode title (``ui_meta['hermes-bots'].title`` in the profile's ``profile.yaml``), else its
``display_name`` ("Name and color"), else the profile ID; the plugin reads the first two the
same way, through the Hermes functions that read them. The profile ID is left out: it is an
identifier, not a name people use. Anything unavailable is left empty.
"""
from __future__ import annotations


def agent_names() -> tuple[str, ...]:
    """The Hermes agent's Bot Mode title and display name, those that are set, in that order."""
    try:
        from hermes_cli.profiles import read_profile_meta
        from hermes_constants import get_hermes_home
        meta = read_profile_meta(get_hermes_home())
    except Exception:
        return ()
    if not isinstance(meta, dict):
        return ()
    names = (meta.get('bot_title'), meta.get('display_name'))
    return tuple(name.strip() for name in names if isinstance(name, str) and name.strip())


def soul() -> str:
    """The agent's ``SOUL.md`` as the agent reads it, or ``''``."""
    try:
        from agent.prompt_builder import load_soul_md
        content = load_soul_md()
    except Exception:
        return ''
    return content.strip() if isinstance(content, str) else ''


def read() -> tuple[tuple[str, ...], str]:
    """``(agent_names, soul)``."""
    return agent_names(), soul()
