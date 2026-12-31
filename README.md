# Hira's Doppler plugins

A plugin source for [Doppler](https://github.com/omka-1337/doppler), a self-hosted Discord bot. Every plugin here can have its own page in Doppler's dashboard.

| Plugin | ID | What it does |
|---|---|---|
| 🎫 Tickets | `tickets` | Members open private support threads from a button panel. Staff claim and close them in Discord or from the dashboard. |

The plugins are written and tested against Doppler commit [`bc21b85`](https://github.com/omka-1337/doppler/commit/bc21b85fc22d7a1433f602bc9e2f2a76a382e03a) (plugin API 2.2).

## Install

1. In the dashboard, open **Plugins > Sources**.
2. Enter the short name `hira`, the repository `HSinghHira/Doppler-Plugins` and the branch `main`, then press **Add source**.
3. Mark the source **Trusted**. Read the next section first.
4. Open **Browse** and install the plugin.

This repository must stay public, because Doppler downloads it without signing in.

### What trusting a source allows

Any installed plugin, trusted or not, runs inside the bot. It can read the bot's token and files and use the network, so only install plugins from people you trust.

Marking a source as trusted also lets its plugins:

- show their own pages in your dashboard
- answer requests from those pages, behind your dashboard login
- start extra containers they declare. No plugin in this repository does.

Without trust, Tickets still works in Discord and keeps its settings form, but has no dashboard page.

## Set up Tickets

1. In the plugin's settings, choose a **ticket channel** (a normal text channel), a **support role** and, if you like, a **log channel**.
2. In the ticket channel, give the bot View Channel, Send Messages, Send Messages in Threads, Create Private Threads, Manage Threads, Embed Links and Read Message History. In the log channel it needs View Channel, Send Messages and Embed Links.
3. Let members view the ticket channel and send messages in threads there. They do not need to send messages in the channel itself.
4. Make the support role mentionable, or give the bot Mention Everyone, so that staff are notified.
5. Open the **Tickets** page. The overview lists anything still missing. Edit the panel and press **Publish**.

| Command | Who can use it |
|---|---|
| `/ticket-panel` | Manage Server. Posts the panel in the current channel and removes the previous one. |
| `/ticket add`, `/ticket remove` | Support role and administrators, inside a ticket |

There is one panel at a time. Tickets stores who opened, claimed and closed each ticket, its subject and its category. It does not store the form's description or any messages. Actions from the dashboard are recorded as "Dashboard", because Doppler does not tell plugins who is signed in.

## Development

You need Python 3.11 and a checkout of Doppler at the commit named in `.doppler-commit`:

```sh
git clone https://github.com/omka-1337/doppler .bot
git -C .bot checkout "$(cat .doppler-commit)"
pip install -r .bot/requirements.txt -r requirements-dev.txt
```

**Create** a plugin. It works as generated, with a command, a setting, a table and a page:

```sh
python scripts/new_plugin.py my_plugin --name "My Plugin" --icon 🧩
```

Add `--no-page` to leave out the page.

**Preview** a page at <http://127.0.0.1:8765>, in the same sandbox as the dashboard:

```sh
python scripts/preview_page.py tickets
```

The answers come from `tests/fixtures/<id>.json`. The bar at the top simulates slow, failed and empty responses, and a 400 px wide page.

**Test**:

```sh
python scripts/build_index.py --bot .bot --check
ruff check .
pytest
```

**Release**: raise `version` in the plugin's `plugin.json`, describe the change in `CHANGELOG.md`, run `python scripts/build_index.py --bot .bot`, and merge to `main`. Doppler installs from that branch.

To move to a newer Doppler, change `.doppler-commit`, update `.bot` to match and run the tests.

## Troubleshooting

**The plugin's tab is missing.** The tab only appears when the source is trusted and the plugin is running. After trusting a source, reload the plugin so it can register its page, then refresh the dashboard.

**Slash commands are missing.** Doppler sends them to Discord after a plugin starts, and Discord may delay that by a minute. Restart your Discord client if they still do not show. `/ticket-panel` is only visible with Manage Server.

**An update does not appear.** GitHub can serve the old `index.json` for about five minutes. If it still does not appear, check that `version` was raised and `index.json` was rebuilt on `main`. Press **Reinstall** in **Browse** to update; the plugin's settings and data are kept.

**Members cannot open tickets.** Look at the notices on the Tickets overview.
