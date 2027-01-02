---
name: doppler-plugin
description: Rules and workflow for Doppler Discord bot plugins in this repository. Use when creating, changing, reviewing, previewing, testing or releasing a plugin, its dashboard page, its endpoints or its settings.
---

# Doppler plugins

These rules come from Doppler's source at the commit in `.doppler-commit` (plugin API 2.2). When this file and the source disagree, follow the source and correct this file. The relevant source is `.bot/dopplerbot/plugins/`, `.bot/broker/sources.py` and "PLUGIN PAGES" in `.bot/web/static/script.js`. `tickets/` is the worked example.

## Workflow

1. **Create:** `python scripts/new_plugin.py <id> --name "My Plugin" --icon 🧩 [--no-page]`. The result already loads; replace its notes example with the real feature.
2. **Build:** keep Discord rules in one service module that commands, buttons and endpoints share, as `tickets/service.py` does.
3. **Preview:** put sample answers in `tests/fixtures/<id>.json`, run `python scripts/preview_page.py <id>`, and check Normal, Slow, Failed and Empty at full width and 400 px with the browser console open.
4. **Test:** use the `doppler` and `http` fixtures in `tests/conftest.py`. They run Doppler's real loader, context and database; only Discord is faked, in `tests/fakes.py`. Cover reloads, an untrusted source, bad input, string IDs, permissions, simultaneous actions and database upgrades.
5. **Picture:** the README's plugin table shows `docs/screenshots/<id>.png`. When a plugin is new or looks different, set it up in `scripts/take_screenshots.py` (pages) or `scripts/screenshot_messages.html` (no page), run `python scripts/take_screenshots.py <id>` and look at the result. In a cloud session, add `--chromium /opt/pw-browsers/chromium`.
6. **Release:** raise `version` in `plugin.json`, update `CHANGELOG.md`, run `python scripts/build_index.py --bot .bot`, then run every check in `CLAUDE.md`.

## Manifest

- `id` is 2-32 lowercase letters, digits and underscores, starts with a letter and equals the folder name.
- Use `api_version` `2.1`. Never ask for `2.2`, also with `ctx.economy`: some versions of Doppler have no wallets and refuse every plugin that does.
- `requirements` is only displayed. Nothing is installed, so use the standard library and what `.bot/requirements.txt` brings (`discord.py`, `aiohttp`, `httpx`, `aiosqlite`).
- Do not declare `services` (containers) unless asked.

## Loading and unloading

- Import Doppler code only from `dopplerbot.plugins.api`, and a plugin's own files relatively. Define exactly one `Plugin` subclass in the entrypoint.
- `setup()` runs before login on a normal start, but while connected after an install or reload. Never await `bot.wait_until_ready()` in it: start a task that waits.
- Register with `await ctx.add_cog(...)`, `ctx.add_view(...)` and `ctx.add_endpoint(...)`, never through the bot.
- When `setup()` raises, Doppler removes nothing. Do what can fail first, and call `await self.ctx._unregister()` before raising again. It is private, but there is no public way to take an endpoint back.
- Cancel every task in `teardown()`. Doppler closes the database before it removes cogs, and a late query would silently open it again, so refuse new work and wait for running work first.
- Sending a message with a view registers that view for the message, outside `ctx`. Call `view.stop()` after sending a persistent one, so that the view given to `ctx.add_view` answers. Otherwise old code keeps answering after a reload.
- Stop views and forms that are still waiting when the plugin unloads.

## Auto Setup

- A plugin that needs channels, roles or a posted message gets a `recipe.py`: a `Recipe` with its `pieces`, and `steps`, `finish`, `undo`, `message` and `problems` for what only this plugin does. Skip it when only the operator can supply the content.
- `auto_setup.py`, `auto_setup_command.py` (plugins without a page) and the "Auto Setup" block in `page.html` are copies. Change them in `template/shared/`, then run `python scripts/sync_shared.py`; a test compares them.
- Wire it up in `setup()` as `tickets/plugin.py` does: the hidden `MEMORY` setting, `add_endpoints()`, and `stop()` in `teardown()`.
- `steps()` must name everything `finish()` does, and leave out what is done already. `finish()` notes in `done` what it did as soon as it has done it, so that undo also works after a failure.
- Set `locked=True` on a channel where members only press buttons, and name other rights they need there in `uses`, such as `("threads",)` or `("commands",)`. Permissions come from `PRESETS` for the piece's `access`, plus its own `rights`, and the operator can change them.
- In a channel that the operator chose, permissions only change when the piece is `locked` or for staff, or when they ask for it. The plan names each change, and undo puts it back unless somebody changed it since.
- `tests/test_auto_setup.py` runs plan, setup, check and undo for every plugin with a recipe. Sample answers for the preview go in the plugin's fixture.

## Settings and data

- Declare simple options in `SETTINGS`; lists, editors, live state and actions go on the page. Use `hidden=True` for state that persists but is not shown.
- A plugin with a page shows its settings there, in a Settings tab or card, and nowhere else. `settings_form.py` describes them for `GET /settings`, and `PUT /settings` checks and saves only what changed. A new setting of a kind listed in its `EDITABLE` appears on the page by itself; other kinds, such as secrets, stay in Doppler's form.
- Call `form.hide_generated_form()` only after every endpoint is registered. An untrusted source gets no page, so it needs Doppler's form. Never declare the settings `hidden=True` in `SETTINGS` for this.
- `settings_form.py` is the same file in every plugin with a page. Change `template/settings_form.py.tmpl`, then copy it to each; a test compares them.
- Keep setting keys when moving or renaming a form field: values are stored under the plugin ID and the key.
- `settings.get()` raises for an undeclared key. `settings.set()` and the dashboard form do not validate, so bring values back into range when reading them. The channel picker offers every kind of channel, so check the type.
- `ctx.db` has `execute`, `executemany`, `executescript`, `fetchone` and `fetchall`. Rows are plain tuples. Always use parameters.
- SQLite returns `1` for `True`. Turn it back with `bool()` before giving it to `discord.PermissionOverwrite`, which takes anything but a real `True` or `False` for "no rule".
- Create tables in `setup()` and track changes with `PRAGMA user_version`. Never change a released migration; add one. Run each inside `BEGIN`/`COMMIT`, and roll back with `execute("ROLLBACK")`, because `executescript` commits first.
- For anything that happens at a time of day, `scheduled/timing.py` works out the next moment, also when the clocks change. Store the next time before posting, so that a database error cannot post twice.
- Files go in `ctx.data_dir`. Do not read other plugins' data or Doppler's own database.

## Working next to other plugins

- Anything that gives members access must not let them around Verifier. `"verifier" in bot.plugins.manifests` tells whether it is installed, also while it is reloading or turned off. Let operators choose the role to wait for instead of reading Verifier's settings.
- To use a number that another plugin counts, call a public method of its running service, as `giveaways/neighbours.py` does for levels and invites, and handle that it is not running. Changing `leaderboard()` in `levels/` or `invites/` affects it; a test covers both.
- Before the bot posts a member's own text in a channel, ask Moderation's filters, as `reminders/neighbour.py` does. It calls `find()` in `automod/checker.py`, so keep that compatible.
- To make a GitHub issue, hand it to GitHub Issues Writer, which has the token and sends again what got lost: `offer()`, `hand_over()` and `handed_over()` in `githubissues/service.py`, used by `suggestions/neighbour.py`. Keep those compatible.
- Do not announce people in public before they are verified, as `welcome/` shows. Names are chosen by strangers: take links, mentions and formatting out of them.
- Server Guard stops accounts that delete channels or roles, ban, or kick too much. It ignores what the bot itself does, so plugins need not tell it anything, and counts `/ban` and `/kick` for whoever used them. Add a new command that bans or kicks to `COMMANDS` in `serverguard/cog.py`.
- Server Backup points settings at restored channels and roles. It finds 17 to 20 digit IDs in every setting that is not a secret, including hidden lists, through the running plugin's own `settings`. Read such settings each time instead of remembering them. A new plugin that keeps channels or roles in its database belongs in `LISTS` in `serverbackup/neighbours.py`, and one that creates and deletes channels by itself in `passing()`. That uses `rooms` of Temp Voice, `rooms.rooms` of Games, `search()` of Tickets and `describe()` of Server Stats, so keep those compatible.
- To pause invites, use `guild.edit(invites_disabled_until=...)`, as `serverguard/raid.py` does. It needs Manage Server, lasts 24 hours at most and ends by itself. Deleting invites cannot be taken back.
- Give each cog a class name that no other plugin here uses, like `<Plugin>Cog`. Doppler refuses a second cog with the same name.
- Coins are Doppler's, or the Economy plugin's where Doppler has none: use them like `games/coins.py`, which expects that they can be missing at any moment, never a table of your own, and `ctx.economy.currency()` for their name. Taking coins and writing to `ctx.db` are two databases, so note each step of a purchase, as `economy/shop.py` does.

## Endpoints

- `ctx.add_endpoint("GET", "/items", handler)` answers at `/api/plugin/<id>/items`. Paths match exactly: pass IDs in the query or JSON body.
- It raises `PermissionError` for an untrusted source. Catch it, log one warning and keep the Discord features working.
- `request.read()` stops at 1 MB. For uploads, read `request.content` in pieces with a limit of your own, as `welcome/endpoints.py` does.
- Return a dict, or `aiohttp.web.json_response({"message": "..."}, status=400)` for an expected error. The text of an unhandled exception is shown to the user, so wrap handlers.
- Check types, lengths and allowed values on the server. `True` is an `int` in Python, and SQLite integers stop at 64 bits.
- There is no Pillow. `welcome/png.py`, `font.py` and `card.py` read and write PNG and draw text with the standard library. Let the browser turn other formats into PNG, and draw with `asyncio.to_thread`. `levels/`, `statsbot/` and `games/` have the same `png.py` and `font.py`, and tests compare them: change all four. `statsbot/chart.py` draws bar charts. For pictures with artwork, `scripts/draw_games.py` draws the parts once with a browser, and `games/canvas.py` puts them together while the bot runs. `games/gif.py` writes animations.
- A plugin that takes coins for something that lasts longer than one answer notes first what it is about to do, as `games/bank.py` and `games/store.py` do. Then a restart in between gives back what was taken, and never pays twice.
- Send Discord IDs as strings.
- The dashboard gives up after 60 seconds. Run longer work in the background and let the page ask for its status.
- Endpoints are not told who is signed in. Record such actions as "Dashboard".

## Pages

Every page adds a button to the dashboard's top bar, which has no menus. Leave the page out (`--no-page`) when settings and commands are enough, as `autorole/` does.

A page is one HTML file in an iframe with `sandbox="allow-scripts allow-modals"`.

- Inline all CSS and JavaScript. Do not load Tailwind or anything else the page needs from the internet.
- There is no storage, cookies, form submission, popups, new tabs or downloads. Use `type="button"`, handle Enter yourself, and show URLs as selectable text.
- `await doppler.call(method, path, body)` reaches this plugin's endpoints and `await doppler.bot()` returns `username`, `global_name` and `avatar_url`. Both reject on failure: handle it.
- The dashboard refuses any path containing `..`, even in a query string. Encode dots in search text as `%2E`.
- Do not call `focus()` before the user has clicked: the browser logs an error.
- The page loads once, when its tab is first opened. Add a refresh button, and pause polling while `document.hidden`.
- Offer channels or roles through an `/options` endpoint, and handle a bot that is not connected yet.
- Needed on every page: loading, empty, error and success states; confirmation before anything destructive, including settings that close or kick by themselves; a warning before unsaved changes are lost; buttons disabled during a request; labelled inputs; visible focus; readable contrast; a layout that works at 400 px.
- Insert user text with `textContent`, never `innerHTML`.
- Colours: background `#1e1f22`, panels `#2b2d31`, borders `#3f4147`, hover `#35373c`, primary `#4f46e5`. Compact cards with small uppercase labels.

## Discord

- One server per install. Intents: defaults, message content, voice states, guilds and members. There is no presence.
- Give admin commands both `@app_commands.default_permissions(...)` and a runtime check.
- `defer()` before work that may take more than 3 seconds.
- Persistent views need `timeout=None` and fixed `custom_id`s that start with the plugin ID.
- When buttons differ per message, a cog's `on_interaction` listener can answer them by `custom_id` instead of a registered view, as `reactionroles/` does. Call `view.stop()` before sending, so that discord.py does not listen as well.
- Roles that staff hand out through the bot must not exceed what those staff have themselves, and nobody decides about themselves: `_roles` and `undecided` in `applications/service.py`.
- A form cannot open another form. A button in between can, as `Continue` in `applications/cog.py` does, and five questions fit in each.
- A command name can exist once. Registering a taken one raises, and leaves the other plugin's listeners behind on a normal start. `automod/clash.py` lets the official Moderation Essentials go first.
- The Moderation plugin lives in `automod/`, its ID from before 2.0.0: Doppler ties settings and data to the ID.
- Renaming a channel more than twice in ten minutes makes discord.py wait for minutes. Put a time limit around it, as `fancychannels/service.py` does.
- When setting a channel's permissions, Discord refuses any that the bot does not have in its own role, and Manage Roles unless it is an administrator. `tempvoice/access.py` leaves those out and names them on the page.
- Channels that bots create do not take over their category's permissions by themselves. Pass `overwrites`.
- `channel.edit()` does not change the cached channel; Discord's event does, a moment later. Until then `channel.name` is the old name, which `serverstats/service.py` allows for.
- Discord does not say which invite link somebody used. `invites/links.py` compares how often each was used before and after, and credits nobody when it could have been two people. Listing links needs Manage Server; the events for new and deleted links need Manage Channels.
- Numbers for each day belong to a day in the operator's time zone, as `statsbot/service.py` counts them: collected in memory, written once a minute and when the plugin stops. Voice time is added by looking who is there every minute, which needs no memory of who came when.
- There is no presence, but `bot.fetch_guild(id, with_counts=True)` gives an estimate of who is online.
- For pictures inside a message's text, upload them as the bot's own emojis, as `freegames/logos.py` does. They work in descriptions, but not in an embed's author or footer.
- An embed has no lines between its parts. `freegames/messages.py` shows a `LayoutView` with a `Container` and `Separator`s, which looks the same. Such a message takes no `content` or `embed`, 4,000 characters and 40 parts in all.
- Set `allowed_mentions` wherever user text is sent.
- Handle `Forbidden`, `NotFound` and `HTTPException`, and name the missing permission.
- Command names already taken: `bot-info`, `embed`, `kick`, `ban`, `unban`, `mute`, `unmute`, `warn`, `history`, `purge`, `slowmode`, `user-info`, `role-info`, `server-info`, `play`, `ticket`, `ticket-panel`, `verify-panel`, `verify-member`, `autorole`, `automod`, `welcome`, `role-panel`, `serverlog`, `alerts`, `rank`, `levels`, `give-xp`, `remove-xp`, `level-reward`, `fancy-channel`, `server-stats`, `free-games`, `free-games-post`, `rules`, `rule`, `counting`, `counting-admin`, `invites`, `invite-leaderboard`, `invite-admin`, `invite-reward`, `voice`, `voice-admin`, `birthday`, `birthday-admin`, `schedule`, `starboard`, `starboard-admin`, `sticky`, `custom-command`, `clear`, `lock`, `unlock`, `say`, `move-all`, `avatar`, `roll`, `coin-flip`, `giveaway`, `issue`, `issue-panel`, `suggest`, `suggestion`, `suggestion-panel`, `balance`, `daily`, `pay`, `richest`, `shop`, `economy-admin`, `buy`, `work`, `crime`, `activity`, `rob`, `collect`, `bank`, `inventory`, `item`, `apply`, `application`, `application-admin`, `event`, `events`, `remind`, `reminders`, `poll`, `polls`, `qotd`, `qotd-admin`, `weather`, `quests`, `tag`, `tags`, `faq`, `autoresponder`, `guard`, `backup`, `stats`, `stats-admin`, `embed-builder`, `auto-react`, `game`, `games`. Add new ones to `RESERVED` in `customcommands/spec.py` as well, so that nobody gives a command of their own that name; a test compares them.
- A cog does not register entries in the menu of messages by itself, nor take them away. `githubissues/cog.py` does both, and also cleans up after a start that failed.
- To add or remove slash commands while the bot runs, see `customcommands/registry.py`. Add them after other plugins had their turn, keep them in the cog's `__cog_app_commands__` so that they go away with it, and tell Discord the way Doppler's `sync_commands()` does.
- Only messages of the last 14 days can be deleted 100 at a time. `customcommands/clearing.py` deletes older ones one by one in the background.
- Discord may announce a message that the bot sends before `send()` returns. Compare IDs, which grow with time, instead of waiting for the new one, as `sticky/service.py` does.
- Reaction events do not say how many reactions there are, and a reaction's count includes bots and the author. Read the message again, and list the people with `reaction.users()`, once for normal and once for super reactions, as `starboard/service.py` does.
- To post under another name, use a webhook that the bot made itself, as `embedbuilder/places.py` does. Ask Discord for it each time instead of storing its token. Buttons only work on webhooks of the bot, and only that webhook can change the message later.
- A message with the newer components can never go back to `content` and embeds. The other way works when `content` is `None` and `embeds` is empty.
- Addresses of files in Discord messages stop working after a day. Keep the picture itself, as `embedbuilder/pictures.py` does, and ask no other host for it.
- Before the bot reacts to or answers messages by itself, leave out its own, also those through its webhooks, and private threads: `_general_reason` in `autoreact/service.py`. Reactions on its panels and tickets have a meaning there.
- Before showing a message from one channel in another, check that everybody who sees the second can see the first: `hidden_from` in `starboard/service.py`.

## Other websites

- `socialalerts/web.py` is the example. Addresses that people enter must not reach private networks: check them while resolving names, follow redirects yourself, and limit the size. Doppler's own services are reachable from the bot.
- Send keys in headers, not in addresses, and never log a request or an exception that holds one.
- Text from strangers that goes to GitHub must not notify people or leave links in other repositories: `harmless` in `githubissues/text.py`. Before sending something again whose answer got lost, look whether it arrived, as `githubissues/service.py` does.
- Keys are `SECRET` settings. A page may save them, but only ever learns whether they are set.

## Security

- Plugin code runs in the bot's process and can read its token. Never log, return or store tokens or secrets.
- No `eval`, `exec`, shell commands or code downloaded at runtime.
