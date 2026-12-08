# natural-conversation

A [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin that lets a Discord bot
take part in group-channel conversations the way a person would: it answers when it is
mentioned or replied to, and otherwise only speaks up when the message is actually meant for it.

In the channels you configure:

| Message | What happens |
| --- | --- |
| Mentions the bot (`@bot ...`) | The normal Hermes agent turn runs. |
| A Discord reply to one of the bot's messages | Same as a mention (can be turned off). |
| Any other plain text message | A classifier reads it with the recent conversation and decides whether the bot is being addressed. Only then does the agent turn run. |
| Anything that can't be judged safely (attachments, embeds, other people's mentions, replies to humans, edited/merged text, stale messages) | Consumed silently. |

Messages in other channels, DMs and threads are left alone, so the rest of the gateway behaves
as before.

## How it works

The plugin uses two gateway hooks:

- **`post_gateway_admission`** decides each admitted message in a configured channel. It
  fetches the message from the Discord API to tell a real mention from text that only looks
  like one, then either lets the agent turn run or consumes the message silently.
- **`pre_gateway_dispatch`** (busy guard) drops plain un-mentioned messages while the bot is
  already running a turn in that channel. Without it the gateway would pass them to the
  running turn as follow-up input before the classifier sees them. Mentions, replies,
  commands and answers to pending approval/clarify prompts still go through.

The reply decision comes from the [TypeSafe](https://typesafe.ai) classifier API
(`jev-latest` by default), which returns the probability that the assistant should reply. The
bot replies when that probability is at or above `threshold`.

The plugin fails closed: if Discord or the classifier can't be reached, times out, or returns
something unexpected, the message gets no reply.

## Requirements

- Hermes Agent with the Discord gateway set up (`DISCORD_BOT_TOKEN`).
- The managed channels listed in Hermes' `discord.free_response_channels`, so the gateway
  admits un-mentioned messages at all.
- A TypeSafe API key in `TYPESAFE_API_KEY` for the `live` and `shadow` modes.

## Install

### Desktop app

Open the "Install plugin" dialog and enter this in the Repository field:

```
supermomonga/hermes-plugin-natural-conversation/natural_conversation
```

Then choose the profile to install it into.

### CLI

```bash
hermes plugins install supermomonga/hermes-plugin-natural-conversation/natural_conversation --enable
```

Plugins are per profile: use `hermes -p <profile> plugins install ...` to install it into another
profile.

### Notes

- The plugin lives in the `natural_conversation/` directory of this repository; the rest of the
  repository is development tooling. Always include `/natural_conversation` in what you enter.
- A full GitHub URL also works, but only with `/tree/<branch>/` before the directory:
  `https://github.com/supermomonga/hermes-plugin-natural-conversation/tree/main/natural_conversation`.
  `https://github.com/supermomonga/hermes-plugin-natural-conversation/natural_conversation`
  fails with "repository not found", because Hermes tries to clone the whole URL as a repository.

## Configure

Settings live under `plugins.entries.natural-conversation.settings` in the profile's
`config.yaml`. You can also edit them with `hermes plugins config natural-conversation` or in the
Desktop app's plugin settings. Changes apply to the next message without a restart.

```yaml
discord:
  free_response_channels:
    - "222222222222222222"

plugins:
  entries:
    natural-conversation:
      settings:
        mode: live
        channels:
          - https://discord.com/channels/111111111111111111/222222222222222222
        assistant_role: office assistant
```

Put the API key in the profile's `.env` (or set it from `hermes plugins config`):

```bash
TYPESAFE_API_KEY=...
```

### Settings

| Key | Default | Description |
| --- | --- | --- |
| `mode` | `live` | `live`: reply when the classifier says so. `shadow`: classify and log, but never reply to un-mentioned messages (use it to tune `threshold`). `mention_only`: answer mentions and replies to the bot only; no classifier calls. |
| `channels` | `[]` | Channels to manage. Each entry is a channel ID, `server_id/channel_id`, or a channel link (`https://discord.com/channels/<server>/<channel>`, from "Copy Link"). With a server, messages that claim another server get no reply. |
| `threshold` | `0.8` | Reply when the classifier probability is at or above this value (0 to 1). |
| `assistant_name` | `""` | The name people use for the bot. Empty uses the bot's Discord display name. |
| `assistant_role` | `assistant` | What the bot is, as told to the classifier, e.g. `office assistant` or `support bot for the infra team`. |
| `extra_instructions` | `""` | Text appended to the classifier instructions, e.g. `This channel is for IT support. The chat is in Japanese.` |
| `classifier_model` | `jev-latest` | TypeSafe model to use. |
| `context_messages` | `10` | How many earlier messages (0 to 10) the classifier sees. `0` sends the message alone. |
| `context_max_age_seconds` | `3600` | Earlier messages older than this are left out of the context. |
| `max_classifications_per_minute` | `60` | Upper bound on classifier requests. Messages over the limit get no reply. |
| `reply_counts_as_mention` | `true` | Treat a Discord reply to the bot's message like a mention. |
| `busy_guard` | `true` | Enable the busy guard described above. |
| `bot_user_id` | `""` | The bot's Discord user ID. Detected from `DISCORD_BOT_TOKEN` when empty. |
| `typesafe_api_key` | – | Secret stored as `TYPESAFE_API_KEY`. |

Invalid values fall back to the defaults with a warning in the log; an unknown `mode` falls back
to `mention_only` so a typo never makes the bot reply to everything.

## What is sent where

- **Discord API** (with the bot token): the bot's own user (`/users/@me`, once), the message
  being decided, and up to `context_messages` messages before it. Read-only, 2 second
  timeout, redirects refused.
- **TypeSafe API**: the text of the message, the text of the selected earlier messages, and the
  classifier instructions (which include `assistant_name` and `assistant_role`). Speakers are
  replaced with `assistant`, `current_author` and `participant_N`; no Discord user IDs, names or
  attachments are sent. Messages that mention someone are left out of the context.
- **Logs**: message IDs, decisions, reasons and scores. No message text.

## Logs

```
natural-conversation message_id=... score=0.9312 threshold=0.80 context_count=4 would_reply=True
natural-conversation message_id=... decision=ambient reason=classifier-reply mode=live route=agent
natural-conversation message_id=... decision=explicit reason=mention mode=live route=agent
natural-conversation message_id=... decision=ambient reason=session-busy route=skip
```

`reason` tells why a message was or was not answered (`classifier-silent`,
`shadow-would-reply`, `not-classifiable`, `rate-limited`, `missing-classifier-key`,
`fetch-http-403`, `classifier-timeout`, ...).

## Limitations

- Only top-level messages in guild text channels are handled; threads and DMs are not.
- The busy guard relies on internal (non-public) Hermes gateway functions, so
  `hermes plugins validate` warns about private imports. If a Hermes update changes them, or
  plugins run with `plugins.isolation: host` (where the hook gets no live gateway), the guard
  logs `busy guard unavailable` once and stops intercepting; everything else keeps working.
- While the busy guard drops a message, that message is never classified, even if it was
  meant for the bot.

## Migrating from discord-mention-probe 0.0.9

Move the settings from `plugins.entries.discord-mention-probe.settings` to
`plugins.entries.natural-conversation.settings`, disable the old plugin, then:

| 0.0.9 | natural-conversation |
| --- | --- |
| `mode: jev_channel_live` | `mode: live` |
| `mode: reply_on_explicit` | `mode: mention_only` |
| `mode: jev_shadow`, `jev_context_shadow`, `jev_unmarked_shadow` | `mode: shadow`. It now classifies every plain message in the channel, and mentions still get replies. |
| `mode: jev_context_live`, `jev_unmarked_live` | Removed (they only handled test-marked or sample messages). |
| `approved_channels: {channel: server}` | `channels: ["server/channel"]` |
| `channel_id` | `channels: ["channel"]` |
| `production_since_ms` | `context_max_age_seconds` |
| `shadow_since_ms`, `shadow_until_ms`, `shadow_author_id`, `shadow_samples` | Removed. |
| `busy_guard` (default off) | `busy_guard` (default on) |
| `bot_user_id` (required) | `bot_user_id` (optional) |
| Assistant name and role written into the instructions | `assistant_name`, `assistant_role` |
| "Japanese" written into the instructions | Removed; add it with `extra_instructions` if needed. |

With `assistant_name` and `assistant_role` set to the old values, the classifier instructions
are the same as in 0.0.9 apart from the word "Japanese".

## Development

```bash
uv sync
mise run test    # uv run pytest
mise run lint    # uv run ruff check
```

The plugin uses only the standard library and must stay compatible with the Python versions
Hermes supports (3.11 and later).
