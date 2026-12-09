"""The Hermes agent's own name and character, so the classifier knows whom people talk to.

People in the chat call the bot by the Hermes agent's name (``display_name`` in the profile's
``profile.yaml``, "Name and color" in the Desktop app) as often as by its name on the platform,
and the agent's ``SOUL.md`` says who it is. Both are read from the profile serving the message,
through the same Hermes functions the agent uses. Anything unavailable is left empty.
"""
from __future__ import annotations


def agent_name() -> str:
    """The Hermes agent's display name, or ``''``."""
    try:
        from hermes_cli.profiles import read_profile_meta
        from hermes_constants import get_hermes_home
        name = read_profile_meta(get_hermes_home()).get('display_name')
    except Exception:
        return ''
    return name.strip() if isinstance(name, str) else ''


def soul() -> str:
    """The agent's ``SOUL.md`` as the agent reads it, or ``''``."""
    try:
        from agent.prompt_builder import load_soul_md
        content = load_soul_md()
    except Exception:
        return ''
    return content.strip() if isinstance(content, str) else ''


def read() -> tuple[str, str]:
    """``(agent_name, soul)``."""
    return agent_name(), soul()
