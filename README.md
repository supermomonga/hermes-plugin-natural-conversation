# natural-conversation

A [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin that lets a bot take part
in group-channel conversations the way a person would: it answers when it is mentioned or
replied to, and otherwise only speaks up when the message is actually meant for it.

Supported chat platforms:

- **Discord**, with the Discord adapter that ships with Hermes.
- **kokoro.io**, with the [kokoro.io adapter plugin](https://github.com/supermomonga/hermes-plugin-kokoroio-adapter).

In the channels you configure (on Discord also in threads and forum posts under them):

| Message | What happens |
| --- | --- |
| Mentions the bot (`@bot ...`) | The normal Hermes agent turn runs. |
| A Discord reply to one of the bot's messages | Same as a mention (can be turned off). |
| Any other plain text message | A classifier reads it with the recent conversation and decides whether the bot is being addressed. Only then does the agent turn run. |
| Anything that can't be judged safely (attachments and images, embeds, other people's mentions, replies to humans, edited/merged text, stale messages) | Consumed silently. |

Messages in other channels (and their threads) and DMs are left alone, so the rest of the gateway
behaves as before.

## How it works

The plugin uses four hooks:

- **`post_gateway_admission`** decides each admitted message in a configured channel: it either
  lets the agent turn run or consumes the message silently. The gateway's text has the bot's
  mention removed and may be merged with other messages, so the decision reads the platform's
  own copy of the message:
  - **Discord**: fetched from the Discord API, which also tells a real mention from text that
    only looks like one. The earlier messages for the classifier come from the API too.
  - **kokoro.io**: kokoro.io bots cannot read a single message through the API, so the plugin
    uses the message the adapter received over the bot WebSocket, which `pre_gateway_dispatch`
    keeps until the decision. The earlier messages come from the bot message history API
    (`GET /api/v1/bot/channels/{channel_id}/messages`) with the bot's access token.
- **`pre_gateway_dispatch`** keeps that kokoro.io message, marks plain un-mentioned messages as
  not addressed to the bot (see [When the agent declines](#when-the-agent-declines)), and runs the
  busy guard: it drops plain un-mentioned messages while the bot is already running a turn in
  that channel. Without it the gateway would pass them to the running turn as follow-up input
  before the classifier sees them. Mentions, replies, commands and answers to pending
  approval/clarify prompts still go through.
- **`pre_llm_call`** and **`transform_llm_output`** apply only to the agent turns of messages the
  classifier let through; see below.

The reply decision comes from the [TypeSafe](https://typesafe.ai) classifier API
(`jev-latest` by default), which returns the probability that the assistant should reply. The
bot replies when that probability is at or above `threshold`.

The classifier is told who the bot is, so that it recognizes when people call it:

- **Its names.** `assistant_name` if set, the Hermes agent's names, and the bot's name on the
  platform (its Discord display name, or its kokoro.io screen name). The agent's names are its
  Bot Mode title (`ui_meta.hermes-bots.title` in the profile's `profile.yaml`, the name the
  Desktop app shows at the top of the agent's page) and its display name (`display_name`, shown
  under "Name and color"); the profile ID is not used. The first one that is set is the bot's
  name; the others are given as names it is also called.
- **Its character.** The agent's `SOUL.md` (the first 1000 characters), as a description of the
  assistant rather than instructions for the classifier. Turn it off with
  `soul_to_classifier: false`.

The plugin fails closed: if Discord or the classifier can't be reached, times out, or returns
something unexpected, the message gets no reply.

### When the agent declines

The classifier can be wrong, and the agent may still decide that a message it was handed is not
for it. Hermes keeps quiet only when the agent answers with a bare silence token such as
`NO_REPLY` and the gateway knows the message was not addressed to the bot. Otherwise it posts a
notice instead: an empty reply becomes "⚠️ No reply: ... didn't produce a reply", and a bare
`NO_REPLY` becomes a notice about the unexpected silence. The plugin takes care of both, so no
`allow_silence` or `channel_prompts` setting is needed:

- It marks plain un-mentioned messages as not addressed to the bot (the gateway's
  `reply_expected = False`), which lets a bare silence token stand. Mentions, replies and DMs are
  not marked, so a silence token there still gets the notice.
- In the turns of the messages the classifier let through, it tells the agent that nobody
  mentioned it and to answer with exactly `NO_REPLY` if the message is not for it. The note goes
  with that turn's request only and is not saved in the conversation history.
- If the model still returns nothing in such a turn, the plugin replaces Hermes' empty-reply
  notice with `NO_REPLY.`, which the gateway treats as silence.

## Requirements

- Hermes Agent with the gateway for your platform set up:
  - Discord: `DISCORD_BOT_TOKEN`, and the Discord adapter set up so that the managed channels
    need no mention. See [Discord adapter settings](#discord).
  - kokoro.io: the kokoro.io adapter plugin (`KOKOROIO_ACCESS_TOKEN`) with the bot's screen
    name set, and the managed channels free-response. See [kokoro.io adapter settings](#kokoroio).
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

### 1. Adapter settings

These belong to the platform adapter, outside the plugin's own settings. Restart the gateway
after changing them.

#### Discord

These go in the profile's `config.yaml`.

For specific channels:

```yaml
discord:
  free_response_channels:          # required: deliver un-mentioned messages to the plugin
    - "222222222222222222"
```

For every channel (with `channels: ["*"]` in the plugin settings):

```yaml
discord:
  free_response_channels: "*"
```

- **`free_response_channels` (required).** By default the Discord adapter drops channel messages
  that don't mention the bot, so the plugin never sees them. List every managed channel here, or
  use `"*"` for every channel.
- **Don't use `require_mention: false`** (`DISCORD_REQUIRE_MENTION=false`) instead. It does not
  make channels free-response: with the default `auto_thread: true`, the adapter then opens a new
  thread for every top-level message before the plugin decides anything, so the channel fills up
  with threads, mostly empty, and replies land in those threads instead of the conversation.
  Free-response channels skip auto-threading, which is why the plugin relies on them. For the same
  reason, leave `free_response_auto_thread` at its default `false`.
- **`"*"` covers every server the bot is in.** The adapter has no per-server wildcard, so pair
  `free_response_channels: "*"` with `channels: ["*"]` in the plugin. With `channels:
  ["server_id/*"]`, channels in the bot's other servers would become mention-free without the
  plugin deciding for them, and the bot would answer every message there. Use `server_id/*` only
  when the bot is in that one server, or list that server's channels in `free_response_channels`.
- **No `allow_silence` or `channel_prompts` needed.** The plugin lets the agent decline the
  messages it was handed without a notice; see [When the agent declines](#when-the-agent-declines).
  Earlier versions recommended both; they do no harm, but `discord.allow_silence` set for the
  whole platform also applies to DMs, where an agent that answers with only a silence token then
  leaves the question unanswered.

#### kokoro.io

In the profile's `.env` (or the adapter's Desktop settings page, or the `kokoroio:` block in
`config.yaml`; see the [adapter's README](https://github.com/supermomonga/hermes-plugin-kokoroio-adapter#configure)):

```bash
KOKOROIO_ACCESS_TOKEN=...                      # the adapter's bot token, already set
KOKOROIO_BOT_SCREEN_NAME=hermes                # required
KOKOROIO_FREE_RESPONSE_CHANNELS=XXXXXXXXX      # required: the managed channels, or "*"
```

- **`KOKOROIO_ACCESS_TOKEN`.** The plugin reads the earlier messages with the adapter's bot
  token, from the server in `KOKOROIO_URL` (`https://kokoro.io` by default), like the adapter.
- **`KOKOROIO_BOT_SCREEN_NAME` (required).** The plugin needs the bot's screen name to tell when
  the bot is mentioned, and reads it from the same places the adapter does: this variable, then
  `kokoroio.bot_screen_name` in `config.yaml`, then the adapter's Desktop settings page. Unlike
  the adapter, the plugin cannot learn the name from the bot's own posts. Without it, messages
  in managed kokoro.io channels get no reply.
- **`KOKOROIO_FREE_RESPONSE_CHANNELS` (required).** By default the adapter drops channel
  messages that don't mention the bot, so the plugin never sees them. List every managed channel
  here (comma-separated; a channel ID is the `XXXXXXXXX` in
  `https://kokoro.io/channels/XXXXXXXXX`), or use `*` with `kokoroio:*` in the plugin's
  `channels`. kokoro.io has no servers, so `*` is just every channel the bot is in.
- **Leave `KOKOROIO_REQUIRE_MENTION` at its default `true`.** Setting it to `false` makes every
  channel free-response, and the bot answers every message in the channels the plugin does not
  manage.
- **No `allow_silence` or `channel_prompts` needed**, as on Discord.

### 2. Plugin settings

Settings live under `plugins.entries.natural-conversation.settings` in the profile's
`config.yaml`. You can also edit them with `hermes plugins config natural-conversation` or in the
Desktop app's plugin settings. Changes apply to the next message without a restart.

```yaml
plugins:
  entries:
    natural-conversation:
      settings:
        mode: live
        channels:
          - https://discord.com/channels/111111111111111111/222222222222222222
          - https://kokoro.io/channels/XXXXXXXXX
        assistant_role: office assistant
```

Put the API key in the profile's `.env`, or enter it in the plugin's settings page in the Desktop
app (the "TypeSafe API key" field) or with `hermes plugins config`:

```bash
TYPESAFE_API_KEY=...
```

### Settings reference

| Key | Default | Description |
| --- | --- | --- |
| `mode` | `live` | `live`: reply when the classifier says so. `shadow`: classify and log, but never reply to un-mentioned messages (use it to tune `threshold`). `mention_only`: answer mentions and replies to the bot only; no classifier calls. |
| `channels` | `[]` | Channels to manage. **Discord**: a channel ID, `server_id/channel_id`, a channel link (`https://discord.com/channels/<server>/<channel>`, from "Copy Link"), `server_id/*` (every channel in that server) or `*` (every Discord channel), optionally prefixed with `discord:`. Threads and forum posts follow their parent channel. An entry with a server only works in that server, even when a wildcard is also listed. See [Discord adapter settings](#discord) before using wildcards. **kokoro.io**: `kokoroio:<channel_id>`, a channel link (`https://kokoro.io/channels/<channel_id>`) or `kokoroio:*` (every kokoro.io channel). Channel names are not accepted. |
| `threshold` | `0.8` | Reply when the classifier probability is at or above this value (0 to 1). |
| `assistant_name` | `""` | The name people use for the bot. Empty uses the Hermes agent's name (its Bot Mode title, or else its display name), or else the bot's Discord display name or kokoro.io screen name. The other names are passed as names the bot is also called. |
| `assistant_role` | `assistant` | What the bot is, as told to the classifier, e.g. `office assistant` or `support bot for the infra team`. |
| `extra_instructions` | `""` | Text appended to the classifier instructions, e.g. `This channel is for IT support. The chat is in Japanese.` |
| `soul_to_classifier` | `true` | Send the agent's `SOUL.md` (the first 1000 characters) to the classifier as a description of the bot. |
| `classifier_model` | `jev-latest` | TypeSafe model to use. |
| `context_messages` | `10` | How many earlier messages (0 to 10) the classifier sees. `0` sends the message alone. |
| `context_max_age_seconds` | `3600` | Earlier messages older than this are left out of the context. |
| `max_classifications_per_minute` | `60` | Upper bound on classifier requests. Messages over the limit get no reply. |
| `reply_counts_as_mention` | `true` | Treat a Discord reply to the bot's message like a mention. kokoro.io has no replies. |
| `busy_guard` | `true` | Enable the busy guard described above. |
| `bot_user_id` | `""` | The bot's Discord user ID. Detected from `DISCORD_BOT_TOKEN` when empty. |
| `typesafe_api_key` | – | Secret stored as `TYPESAFE_API_KEY`. |

Invalid values fall back to the defaults with a warning in the log; an unknown `mode` falls back
to `mention_only` so a typo never makes the bot reply to everything.

## What is sent where

- **Discord API** (with the bot token): the bot's own user (`/users/@me`, once), the message
  being decided, and up to `context_messages` messages before it. Read-only, 2 second
  timeout, redirects refused.
- **kokoro.io API** (with the bot token): up to `context_messages` messages before the message
  being decided (`GET /api/v1/bot/channels/{channel_id}/messages`). Read-only, 2 second timeout,
  redirects refused. The message itself is not fetched: the plugin reads the one the adapter
  received and keeps a few of its fields in memory (the author's profile ID, the text, when it
  was posted, whether it has images) until it is decided, for at most the last 1024 messages.
- **TypeSafe API**: the text of the message, the text of the selected earlier messages, and the
  classifier instructions. The instructions include the bot's names (`assistant_name`, the
  Hermes agent's Bot Mode title and display name, the bot's name on the platform),
  `assistant_role`, `extra_instructions` and, unless `soul_to_classifier` is off, the first 1000
  characters of the agent's `SOUL.md`.
  Speakers are replaced with `assistant`, `current_author` and `participant_N`; no user IDs,
  user names or attachments are sent. Messages that mention someone are left out of the context.
- **Logs**: message IDs, decisions, reasons and scores, and the bot's names as given to the
  classifier. No message text and no `SOUL.md` text.

## Logs

```
natural-conversation message_id=... score=0.9312 threshold=0.80 context_count=4 would_reply=True
natural-conversation platform=discord message_id=... decision=ambient reason=classifier-reply mode=live route=agent
natural-conversation platform=kokoroio message_id=... decision=explicit reason=mention mode=live route=agent
natural-conversation platform=discord message_id=... decision=ambient reason=session-busy route=skip
natural-conversation platform=kokoroio message_id=... empty_reply=replaced route=silent
natural-conversation classifier persona name='オタクに優しいギャル' aliases=('imaginary-gal',) soul_chars=249
```

The `classifier persona` line appears at the first classification and whenever the names or
`SOUL.md` change: the name and aliases the classifier gets, and how many characters of
`SOUL.md` it gets.

A warning `setting channels is empty, so the plugin manages no channel ...` at the first
message means `channels` is not set: the plugin then leaves every message alone, and in the
adapter's free-response channels the bot answers everything.

`empty_reply=replaced` means the model returned nothing for a message the classifier let
through, and the plugin kept the bot silent instead of posting Hermes' empty-reply notice.

`reason` tells why a message was or was not answered (`classifier-silent`,
`shadow-would-reply`, `not-classifiable`, `rate-limited`, `missing-classifier-key`,
`fetch-http-403`, `classifier-timeout`, `bot-identity-unavailable`, `message-not-observed`, ...).

## Limitations

- DMs are not handled. Threads are handled only under a managed channel (or when the thread
  itself is listed in `channels`).
- In a thread started from a channel message, that starting message is not part of the
  classifier's context; the thread's own messages are.
- The kokoro.io context needs the bot message history API. A kokoro.io server without it answers
  404, and messages that go to the classifier get no reply (`context-http-404`); set
  `context_messages: 0` for such a server.
- On kokoro.io the decision needs the message the adapter received, which the plugin reads in
  `pre_gateway_dispatch`. A message admitted without passing through that hook (which should not
  happen) gets no reply (`message-not-observed`).
- The busy guard relies on internal (non-public) Hermes gateway functions, so
  `hermes plugins validate` warns about private imports. If a Hermes update changes them, or
  plugins run with `plugins.isolation: host` (where the hook gets no live gateway), the guard
  logs `busy guard unavailable` once and stops intercepting; everything else keeps working.
- To find the kokoro.io bot's screen name in `config.yaml`, the plugin reads the Hermes config
  with `hermes_cli.config.load_config_readonly`, which is not a documented plugin API. If a
  Hermes update changes it, `KOKOROIO_BOT_SCREEN_NAME` in `.env` still works.
- While the busy guard drops a message, that message is never classified, even if it was
  meant for the bot.
- The Hermes agent's names and `SOUL.md` are read with Hermes functions that are not a documented
  plugin API (`hermes_cli.profiles.read_profile_meta`, `agent.prompt_builder.load_soul_md`). If a
  Hermes update changes them, the classifier gets only `assistant_name` and the platform name;
  set `assistant_name` and `extra_instructions` to make up for it.
- [When the agent declines](#when-the-agent-declines) relies on Hermes internals: the gateway
  session context that tells which message an agent turn answers (`gateway.session_context`),
  setting `reply_expected` on the event from `pre_gateway_dispatch`, and the exact text of the
  empty-reply notice (built with the same Hermes function the agent uses). With
  `plugins.isolation: host` none of these are reachable, and a message the agent declines gets
  Hermes' notice as without the plugin; set `allow_silence: true` per channel under the adapter's
  `channel_overrides`, and a `channel_prompts` entry telling the agent to answer `NO_REPLY`,
  instead.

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

With `assistant_name` and `assistant_role` set to the old values and `soul_to_classifier: false`,
the classifier instructions are the same as in 0.0.9 apart from the word "Japanese" and the
other names the bot goes by (the Hermes agent's name and its Discord display name, when they
differ from `assistant_name`).

## Development

```bash
uv sync
mise run test    # uv run pytest
mise run lint    # uv run ruff check
```

The plugin uses only the standard library and must stay compatible with the Python versions
Hermes supports (3.11 and later).
