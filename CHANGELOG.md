# Changelog

Versions belong to each plugin, not to the repository.

## Auto React

### 1.0.0

- First version. Adds reactions to new messages by itself: everywhere or in some channels, categories, threads and forums.
- Choose by what a message holds (pictures, links, files, polls, stickers), by words, and by who writes it.
- Up to 20 emojis for each rule, also those of the server: all of them, or some at random. With a chance, a limit for busy channels, and reactions that go away again.
- Pause channels, try out a message on the page, and find out with `/auto-react why` why a message got its reactions.
- Dashboard page with the rules, a preview and **Auto Setup**.

## Question of the Day

### 1.0.0

- First version. Asks a question up to three times a day, on days of the week, every few weeks or every few days, in your time zone.
- Members answer in a thread, in the channel or in a forum. Questions with answers to choose from get a poll.
- 318 ready-made questions in ten categories, your own one by one or as a list, and those of members, which staff approve, change or deny.
- Streaks, a leaderboard, milestones and roles for them.
- Dashboard page with the next question, all questions, who answers, and **Auto Setup**.

## Games

### 1.6.1

- The lobby is shorter: only the banner, the open game rooms and the buttons.

### 1.6.0

- **Game rooms:** a game started in the lobby opens in a temporary channel that belongs to the member, like in Temp Voice Channels. The lobby's channel stays free for the buttons. In their room, members play as many games as they like, invite others, make it private or close it.
- A room closes by itself when nobody has played or written in it for a day. Choose the time in hours or days, the name, the category and how many rooms there can be under **Lobby**, where you also see and close those that are open. The owner is reminded 15 minutes before and can keep the room open. A running game is never interrupted.
- The bot needs Manage Channels and Manage Roles for this. Without them, games open in the lobby as before, and the page says what is missing.
- The lobby lists the open rooms, and no longer has a button for Counting, which has a channel of its own. The lobby names that channel instead.
- **Auto Setup** makes a lobby in which members only press buttons, and a category for game rooms.

### 1.5.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.

### 1.4.2

- Games can be installed together with Free Games. Until now, whichever came second failed to load.
- On versions of Doppler without server coins, Games now uses the coins of the Economy plugin (2.1.0 or newer). Once that is installed and turned on, gambling and coins as prizes can be turned on as anywhere else.
- If the Economy plugin is turned off or updated while bets are running there, the bets wait and are paid or given back when it is on again.

### 1.4.1

- Games can be installed on versions of Doppler that have no server coins, which refused it before. All games are played just for fun there, and the Games page says why gambling and coins as prizes cannot be turned on. Nothing changes where Doppler has coins.

### 1.4.0

- Five new games, each with its own logo and pictures. They are on from the start, for fun and, where gambling is on, for coins where that makes sense.
- **Word Guess:** five letters and six tries, with everybody in the channel or alone. Each day, there is one word for the whole server, with streaks and a result that can be shared without the word.
- **Guess the Flag:** the flags of 195 countries, by continent or only the well-known ones.
- **Horse Race:** everybody in the channel can choose a horse, and then the race is shown as an animation.
- **Battleship:** against a member or the bot on three levels.
- **Colour Clash:** a card game for two to six with bots, played from a private message.
- The settings for prizes and for the time to answer now also count for Word Guess and Guess the Flag. The leaderboard for Trivia shows the points of both quizzes.

### 1.3.0

- All games can now be played just for fun, without bets, coins or the Economy plugin. New servers start this way, with every game on except Counting.
- **Gambling** is a switch of its own at the top of the page, off at first, with a warning. It is only allowed on servers where every member is 18 or older, and turning it on asks you to confirm that. Bets show an 18+ note in Discord.
- **Coins as prizes** is a second switch for Trivia, Hangman and the Counting podium, also off at first.
- Without bets, rounds show a multiplier such as 3.2×, Lottery tickets are free, and everything about bets is hidden from members and from the settings.
- New on the leaderboard: most wins in a row and best multipliers.
- Servers that already had a game with bets turned on keep gambling on, and those whose members already got coins as rewards keep them.

### 1.2.0

- New game: **Counting**. Members count up together in a channel of its own, with sums, second chances, a record and a choice of what a mistake costs.
- Every 100 numbers, a podium picture shows the three members with the most right numbers, with their profile pictures. They share coins, if the server wants.
- A banner picture with the rules when Counting is new in a channel or turned on again, and one that shows how far everybody got when the count starts again from 1.
- Counting tab on the page: the next number, the best counters, the last podium, and the last mistakes with **Undo**.
- Take over the count, record, members and settings from the separate Counting Game plugin.
- **Auto Setup** can create the counting channel.

### 1.1.0

- Nine more games, each with a switch, logo, pictures and odds of its own: Poker, Baccarat, Video Poker, Tower, Keno, Scratch Cards, Lottery, Tic-Tac-Toe and Hangman.
- **Poker:** Texas Hold'em for two to six members or bots, with private cards, side pots, a clock for each turn, and blinds that double. For coins if you allow it, and members can leave with their chips at any time.
- **Lottery:** one draw for the whole server, with three prizes, a price and a time that you choose, and a message with the winners. Tickets outlive a restart.
- **Hangman:** 240 words in eight categories, for everybody or alone, with coins for those who solve it.
- The Games tab shows the pot and the time of the next lottery.
- **Auto Setup** can create a channel for lottery results.
- Rewards in Hangman have the same daily limit as those in Trivia, each on its own.

### 1.0.0

- Ten games, each with a switch of its own: Blackjack, Slots, Roulette, Crash, Mines, Plinko, Higher or Lower, Rock Paper Scissors, Connect 4 and Trivia.
- Logos, pictures and animations made for this plugin.
- Bets in the coins of the server, which Economy gives. Games with bets start turned off.
- A lowest and a highest bet, a highest bet for each game, a limit for losses in 24 hours and for what one round can pay.
- Members can give themselves a lower limit, or take a break from betting.
- Bets go back when the bot restarts during a round or nobody plays on.
- Trivia for everybody in the channel, with 270 questions in nine categories and your own.
- Play friends or the bot in Rock Paper Scissors and Connect 4, for coins if you allow it.
- `/game` starts a game, and `/games` shows the lobby, which can also be posted in a channel.
- Dashboard page with switches, a leaderboard, all rounds, statistics, questions, the lobby and settings.
- **Auto Setup** and **Check permissions** buttons.

## Advanced Embed Builder

### 1.0.0

- Write messages on the dashboard next to a live preview: texts with up to 10 embeds, or Discord's newer cards with texts, pictures, lines and buttons in any order. One can be converted into the other.
- Buttons and menus that open a website, answer privately, open another saved message, or give and take roles. With the number of presses.
- Post a message in several channels, threads and forums, and change all copies at once later.
- Post under another name and picture.
- Placeholders, and live messages that keep their numbers up to date.
- Upload pictures. Those from Discord messages are kept, because their addresses stop working after a day.
- Import messages from a link or from the JSON of Discohook and other builders, and take over what the bot posted before. Export as well.
- Undo and redo, 25 earlier versions of each message, and seven examples to start from.
- `/embed-builder create`, `post`, `update`, `show`, `import` and `list`.

## StatsBot

### 1.1.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.

### 1.0.0

- Counts messages and voice time for each day, channel and member, joins and leaves, and the number of members.
- Dashboard page with charts, the busy hours of each weekday, all channels and when they were last used, the most active and the quiet members, and details of each channel and member.
- Roles for members who write or talk a lot, or who were quiet, which come and go by themselves.
- A weekly or monthly report with a chart.
- `/stats server`, `member`, `channel` and `top` show the numbers in Discord, without channels that others there cannot see.
- `/stats privacy` lets members take their name off all statistics.
- `/stats-admin status`, `quiet` and `report` for staff.
- **Auto Setup** and **Check permissions** buttons.

## Server Guard

### 1.2.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.

### 1.1.0

- **Raid mode** pauses invites and turns slow mode on. It starts when many members join at once, or with a button. Afterwards everything is put back as it was, also if the bot restarts in between.
- Kick or ban everybody who joined in a raid at once. On the page you can keep members you know, and take bans back.
- **Raid** tab on the page, and `/guard raid on`, `off` and `remove`.

### 1.0.0

- A trap channel for hacked accounts. Whoever writes there is timed out, removed or banned, and their recent messages are deleted in all channels.
- Limits for deleted channels and roles, bans, kicks, new channels and new webhooks. An account that reaches one loses its staff roles and is timed out.
- Alerts in a private channel and as a direct message to the owner, with a button to give everything back.
- Bans and kicks with the bot's commands count for whoever used them. What the plugins here do by themselves does not count.
- Dashboard page with what happened, everybody with staff permissions and whether they can be stopped, and the settings.
- **Auto Setup** and **Check permissions** buttons.
- `/guard status` and `/guard release`.

## Server Backup

### 1.0.4

- Leaves out the temporary game rooms of Games, as it does with those of Temp Voice Channels.

### 1.0.3

- Names Games among the plugins to check after a restore.

### 1.0.2

- Names StatsBot and Advanced Embed Builder among the plugins to check after a restore.

### 1.0.1

- Names the new lists of Economy when you have to look at them after a restore.

### 1.0.0

- Saves roles, channels, categories and permissions, and who has which role, every day or as often as you choose. Nothing is saved twice when nothing has changed.
- Shows what was deleted, changed or added since a backup, and restores what you tick. It never deletes a channel or role.
- Deleted roles go back to their members. For staff roles, only when you ask for it.
- Keeps the last good backup when many channels and roles are suddenly missing.
- Points the settings of other plugins at the restored channels and roles, and names the plugins that you have to look at yourself.
- Dashboard page with the backups, a comparison, the progress and result of a restore, and the settings.
- `/backup create`, `list`, `check`, `restore` and `stop` for administrators.

## Reminders

### 1.1.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.

### 1.0.0

- `/remind` reminds members of something at a time they write in their own words, such as `20m`, `tomorrow 9:00` or `24 dec 6pm`. Discord shows how the bot understands it while they type.
- In a direct message or in a channel, once or repeating.
- Buttons under each reminder to get it again later, to finish it and to stop it from repeating.
- **Remind me about this** in the menu of a message, with a link back to it.
- `/reminders` to list, change and delete your own, and to set your time zone.
- A channel for members who do not accept direct messages. Only they can open the reminder there.
- Reminders in channels follow the member's own permissions and the filters of the Moderation plugin.
- Dashboard page with everything that is waiting, the settings, **Auto Setup** and a permission check. Private reminders are shown without their text.

## Polls

### 1.1.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.

### 1.0.0

- Polls where members choose one answer or several, put the answers in order, or give a rating.
- Rankings are counted in rounds, and the page shows each of them.
- Anonymous polls. Who voted is shown to nobody, and deleted when the poll is over. Otherwise staff or everybody can see who voted for what.
- The result is visible always, after voting or at the end, and is announced in the channel.
- Members can add answers of their own if you allow it. The filters of the Moderation plugin apply.
- Limit polls to roles or to members who have been here for some days, let votes of some roles count more, and set how many members must vote.
- Plan polls ahead, and repeat them every day, week, 2 weeks or 4 weeks.
- Dashboard page with all polls, a preview, the results and the settings.
- **Auto Setup** and **Check permissions** buttons.
- `/polls` for everybody, and `/poll create`, `end` and `cancel` for staff.

## Events

### 1.2.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.

### 1.1.0

- **Auto Setup** button: creates #events and a role to notify, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.
- Settings for a usual channel and a usual role to notify, which new events start with.

### 1.0.0

- Members sign up for events with a button and can leave again. The message shows who is going, and everybody sees the time in their own time zone.
- Limited places with a waiting list. When somebody leaves, the next member gets the place and is told.
- Up to five reminders for each event, in the channel or as private messages.
- Events can repeat every day, week, 2 weeks or 4 weeks. The next one is posted when the last one is over.
- Close sign-ups before the start, and limit them to members with certain roles.
- Members who signed up are told when an event moves or is cancelled.
- Dashboard page with all events, a preview, who signed up and the settings.
- `/events` for everybody, and `/event create`, `cancel` and `remove` for staff.

## Economy

### 2.2.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.

### 2.1.0

- Economy can be installed on versions of Doppler that have no server coins, which refused it before. It keeps the wallets itself there, and the name and emoji of the coins are in its own settings.
- Where Doppler has server coins, nothing changes. If yours gets them with an update, the coins move there by themselves.

### 2.0.0

Your shop, purchases, coins and settings stay as they are. `/work` is on after the update, with built-in replies. You can turn it off under **Earning**. Everything else that is new starts turned off or empty. If you made a command called `/work`, `/buy` or one of the other new names with Custom Commands, rename it before you update.

- **Items** of your own, with a price, a stock and a limit for each member. When used, an item can give or take a role, contain coins or another item, raise what the member earns, protect from robbery, or tell staff to deliver something. Each effect can have a chance.
- Members see their items with `/inventory`, and use, sell, offer and give them away with `/item`. `/buy` buys roles and items by name.
- **Earning:** `/work`, and up to ten activities of your own, with your own replies. `/crime` can fail and cost a fine.
- **Role income** that members pick up with `/collect` or that is paid by itself, and **boosts** for roles that earn more.
- A **bank** and `/rob`, both off until you turn them on.
- Coins for new members, and a maximum for each member.
- For staff: give coins to everybody with a role, give and take items, delete the coins of members who left, and a list of requests to deliver.
- **Statistics** show where coins come from and where they go.
- Optional channels for requests and for the history.

### 1.1.0

- **Auto Setup** button: creates #economy, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.

### 1.0.0

- Members earn coins for messages and time in voice channels, and a daily reward that grows with each day in a row.
- A shop for roles, for good or for some days, with an optional number of places. Coins come back when Discord refuses a role.
- `/balance`, `/daily`, `/pay`, `/richest` and `/shop`, and `/economy-admin` for staff.
- Uses Doppler's own wallets, so other plugins can share the coins.
- Channels, categories and roles that earn nothing.
- The shop waits for a decision while Verifier is installed.
- Dashboard page with the members, shop, purchases, history and settings.

## Suggestions

### 1.2.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.
- In a channel that you already had, Auto Setup now keeps members from writing where they only need to read and press buttons.

### 1.1.0

- **Auto Setup** button: creates #suggestions and a Staff role, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.

### 1.0.0

- Members send ideas with `/suggest` or a button on a panel. Each is posted with 👍 and 👎 buttons and, if you like, a thread.
- Staff approve, decline, finish or reopen ideas with an answer, in Discord or on the page. Authors get a direct message, and decisions can be announced in a channel.
- Approved ideas can become GitHub issues through GitHub Issues Writer, one by one or all of them. When the issue is closed as completed, the idea is marked as done.
- Optional: staff check ideas before others see them, ideas without names, categories, and roles for sending and voting.
- Dashboard page with all ideas, search, the panel and the settings.
- `/suggestion top`, `mine` and `delete`.

## Staff Applications

### 1.2.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.
- In a channel that you already had, Auto Setup now keeps members from writing where they only need to read and press buttons.

### 1.1.0

- **Auto Setup** button: creates #apply, #staff-applications, a Staff role and a Trial Moderator role, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.

### 1.0.0

- Members apply with `/apply` or a button on a panel. Up to ten positions with ten questions each: one line, several lines or a choice.
- Staff accept or reject with a button or on the page, with an optional message. The bot gives up to three roles and tells the member.
- Nobody decides about themselves or gives away permissions they do not have, and the most powerful roles are never given.
- Days on the server, a needed role, and a waiting time after a rejection.
- Optional channel that welcomes new staff.
- Answers are deleted some time after the decision.
- Dashboard page with the applications, an editor for positions with a preview, the panel and the settings.
- `/application mine` and `withdraw`, and `/application-admin status`, `panel`, `open`, `close` and `role`.

## Giveaways

### 1.2.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.

### 1.1.0

- **Auto Setup** button: creates #giveaways and a role to notify, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.
- Settings for a usual channel and a usual role to notify, which new giveaways start with.

### 1.0.0

- Members enter with a button and can leave again. The bot draws up to 20 winners at the time you choose, and mentions them.
- Requirements: one or all of several roles, excluded roles, days on the server, age of the account, a level from Levels and invites from Invite Tracker. They are checked again in the draw.
- Draw somebody else for one winner or for all. Nobody is drawn twice.
- End early, cancel, change while it runs, and post the message again if it was deleted.
- Your own message to the winners, and optional private messages.
- Draws after a restart if the bot was offline, and announces again when Discord refuses.
- Dashboard page with all giveaways, a preview, who entered and who cannot win.
- `/giveaway start`, `list`, `end`, `reroll` and `cancel`.

## GitHub Issues Writer

### 1.4.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.
- In a channel that you already had, Auto Setup now keeps members from writing where they only need to read and press buttons.

### 1.3.0

- **Auto Setup** button: creates #report-a-bug, #report-review and a Staff role, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.

### 1.2.0

- Takes over approved ideas from Suggestions and makes issues from them.

### 1.1.0

- The panel has one button that opens a popup with a category, a title and a message. A button for each form is still possible, and panels that are already posted keep theirs until you change it.
- `/issue new` opens the same popup.

### 1.0.0

- Members report bugs and ideas with `/issue new` or buttons on a panel, and the bot creates GitHub issues from them.
- Staff approve or reject reports first, in a channel or on the page. This can be turned off.
- Up to ten forms with their own questions, labels and repository.
- Staff can make an issue from any message.
- Members get a direct message about decisions and closed issues. An optional channel lists the issues and shows their state.
- Reports are kept and sent later when GitHub cannot be reached, without creating an issue twice.
- Reports notify nobody on GitHub.
- Dashboard page with the reports, forms, panel, connection and settings.

## Custom Commands

### 1.2.5

- `/auto-react` is kept free for Auto React.

### 1.2.4

- `/weather` is kept free for Weather.

### 1.2.3

- `/quests` is kept free for Quests.

### 1.2.2

- `/tag`, `/tags`, `/faq` and `/autoresponder` are kept free for Auto Responder.

### 1.2.1

- `/qotd` and `/qotd-admin` are kept free for Question of the Day.

### 1.2.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.

### 1.1.6

- `/game` and `/games` are no longer available as names of your own, because Games uses them.

### 1.1.5

- `/embed-builder` is no longer available as a name of your own, because Advanced Embed Builder uses it.

### 1.1.4

- `/buy`, `/work`, `/crime`, `/activity`, `/rob`, `/collect`, `/bank`, `/inventory`, `/item`, `/stats` and `/stats-admin` are no longer available as names of your own, because Economy and StatsBot use them.

### 1.1.3

- `/backup` is no longer available as a name of your own, because Server Backup uses it.

### 1.1.2

- The name of Server Guard's command is no longer available for your own.

### 1.1.1

- The names of the commands of Reminders and Polls are no longer available for your own.

### 1.1.0

- **Auto Setup** button: creates #command-log and a Staff role, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.

### 1.0.5

- The names of Events' commands are no longer available for your own.

### 1.0.4

- The names of Staff Applications' commands are no longer available for your own.

### 1.0.3

- The names of Economy's commands are no longer available for your own.

### 1.0.2

- The names of Suggestions' commands are no longer available for your own.

### 1.0.1

- The names of GitHub Issues Writer's commands are no longer available for your own.

### 1.0.0

- `/clear` deletes all messages in a channel, or only the newest ones, those of one member, or those from bots, with links or with files. It shows its progress and can be stopped.
- `/lock` and `/unlock`, `/say`, `/move-all`, `/avatar`, `/roll` and `/coin-flip`. Each can be turned off.
- Up to 25 slash commands of your own, with a text or card as the answer, for everyone, a role or staff.
- Answers can include names, a chosen member or an entered text, and the bot can pick one of several.
- Optional log of who cleared, locked, moved or spoke as the bot.
- Dashboard page with the commands, a preview, examples, the ready-made commands and the settings.
- `/custom-command add`, `edit`, `list` and `delete`.

## Sticky Message

### 1.0.0

- Keeps a message at the bottom of a channel: when members write below it, it is posted again and the old copy is deleted.
- One for each text channel, as a normal message or a card with a title, colour and picture.
- Choose after how many messages it moves, how often at most, and whether other bots count.
- Comes back when the channel is cleared, and catches up after a restart. Notifies nobody.
- Tries again when something fails, and says on the page what is wrong.
- Dashboard page with all sticky messages and a preview.
- `/sticky write`, `on`, `off`, `delete` and `list`.

## Starboard

### 1.2.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.

### 1.1.0

- **Auto Setup** button: creates #starboard, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.

### 1.0.0

- Messages that enough members star are reposted to a highlights channel, with their pictures, the author and a button to the original. The number of stars stays up to date.
- Up to 5 emojis, standard ones or the server's own. Every member counts once, bots never, and authors only if you like.
- Messages from channels that some readers of the highlights channel cannot see are left out, as are private threads and age-restricted channels. The page lists the channels that are left out, and why.
- Edited messages are updated. Deleted ones disappear, unless you keep them.
- What staff take down does not come back. Ignored channels, and a role for members who do not want to appear.
- Stars given while the bot was away are counted when it is back, and a search finds messages that were popular before.
- Dashboard page with the highlights, the members with the most stars, and the settings.
- `/starboard top` and `random`, and `/starboard-admin add`, `remove` and `ignore`.

## Scheduled Messages

### 1.1.0

- **Auto Setup** button: creates #announcements and a role to notify. It shows a plan first, and names, permissions and existing channels can be chosen.
- **Check permissions** button, with **Fix permissions** for what is wrong.
- Settings for a usual channel and a usual role to notify, which new messages start with.

### 1.0.0

- Posts messages once, every few minutes or hours, daily, weekly, monthly or yearly, in your own time zone and with an optional last day.
- Weekly messages on any weekdays, and monthly ones on a day, the last day or a weekday such as the second Friday.
- Normal messages, or cards with a title, colour and picture, which can mention a role, @everyone or @here.
- Can delete the previous post, wait until somebody has written since, post silently and publish in announcement channels.
- Posts late if the bot was offline, tries again when something fails, and says on the page what is wrong.
- Dashboard page with all messages, a preview and the next five times.
- `/schedule add`, `list`, `post`, `skip`, `pause`, `resume` and `delete`.

## Birthdays

### 1.2.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.

### 1.1.0

- **Auto Setup** button: creates #birthdays and a Birthday role, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.

### 1.0.0

- Members enter their birthday with `/birthday set`. The year is optional.
- One message on each day with a birthday, at the time and in the time zone you choose, as a card or plain text.
- A role for the day, from midnight to midnight.
- Nobody is celebrated twice by changing the date, and nobody before they are verified.
- Birthdays on 29 February are celebrated on 28 February or 1 March in other years.
- Dashboard page to see who is next, add, correct and delete birthdays, post a test message and change the settings.
- `/birthday set`, `remove`, `show` and `next`, and `/birthday-admin set`, `remove`, `test` and `status`.

## Temp Voice Channels

### 1.2.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.

### 1.1.0

- **Auto Setup** button: creates a category, the voice channel to join and #voice-controls, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.
- A message with the control buttons can be posted in a text channel. The buttons work on the channel of whoever presses them.

### 1.0.0

- Members join a creator channel and get a voice channel of their own, which is deleted when everybody has left.
- Up to 20 creator channels, each with its own names, user limit, sound quality, category, role and permissions.
- Control panel with buttons in every channel: name, limit, status, sound quality, lock, hide, allow, block, reset, kick, transfer, claim and delete. The `/voice` commands do the same.
- Owners can close their channel, but never open it to people who have no access to the creator channel.
- A channel whose owner left can be claimed, goes to whoever has been there the longest, or stays theirs.
- Members' choices are remembered for their next channel, if you like.
- No links in names, a list of forbidden words, a wait between new channels, a role that may not create any, and a log channel.
- Dashboard page to set up creator channels, see and control the open channels, and change the settings.
- `/voice-admin setup`, `add`, `remove` and `list`.

## Invite Tracker

### 1.2.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.

### 1.1.0

- **Auto Setup** button: creates #invite-rewards, #invite-log and a Staff role, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.

### 1.0.0

- Finds out who invited each new member, also for links with a single use and for most joins while the bot was offline.
- An invite counts once the new member has stayed for as many days as you choose. Whoever leaves earlier does not count.
- Role rewards for a number of invites, which are taken back when invites are lost, if you like.
- New accounts, people who were on the server before and people who invite themselves do not count.
- Dashboard page with a leaderboard, everybody who joined and whether they count, rewards and settings.
- Optional messages for rewards, and a log channel for staff.
- `/invites`, `/invite-leaderboard`, `/invite-reward add`, `remove` and `list`, and `/invite-admin who`, `assign` and `bonus`.

## Counting Game

### Removed

- Counting is part of Games now, which can take over the count, record, members and settings. Installed copies keep working, but get no more updates.

### 1.1.0

- **Auto Setup** button: creates #counting, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.

### 1.0.0

- Members count up together in one channel. The bot reacts to every number, celebrates milestones and keeps the record.
- Choose what a wrong number costs: everything, back to the last full hundred or ten, or nothing. Optional second chances and a pause for whoever made the mistake.
- Sums such as `6*7` count, too.
- Two members who write the same number at once are not punished, and the bot says so when the last number is deleted or edited.
- Numbers written while the bot was away are counted when it is back.
- Dashboard page with the next number, the best counters and the last mistakes, which can be undone.
- `/counting status`, `top` and `stats`, and `/counting-admin set` and `rules` for staff.

## Rules Writer

### 1.2.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.
- In a channel that you already had, Auto Setup now keeps members from writing where they only need to read and press buttons.

### 1.1.0

- **Auto Setup** button: creates #rules, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.

### 1.0.0

- Dashboard page to write rules, with 28 ready-made rules, six examples, drag and drop, formatting buttons and a live preview with a character counter.
- Four looks, seven ways to number the rules, a colour, a banner, a small picture, a footer and the date of the last change.
- Posted rules are changed in place, or moved to another channel.
- `/rule` shows a single rule in the chat and can notify a member.
- `/rules create`, `add`, `edit`, `remove`, `design`, `post`, `list` and `delete`, which also work without the page.

## Free Games Alert

### 1.3.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.

### 1.2.0

- **Auto Setup** button: creates #free-games and a role to notify, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.

### 1.1.0

- The daily message starts with the date in large letters, in your time zone, instead of "Free games today".
- Lines between the stores.
- Games are numbered with 1️⃣ 2️⃣ 3️⃣ instead of marked with 🆕. New ones still come first.

### 1.0.0

- One message a day with the games that are free to keep, grouped by store with each store's logo, usual price, end date and link.
- 13 stores: Epic Games, Steam, GOG, Ubisoft Connect, EA app, Battle.net, itch.io, IndieGala, PlayStation, Xbox, Nintendo Switch, Google Play and App Store. Others are listed together.
- Dashboard page with everything that is free right now, a switch for each store and a button to post at once.
- Choose the time, time zone and a role to notify. Optionally post only new games, include DLC, or keep only the newest message.
- `/free-games` and `/free-games-post`.

## Server Stats

### 1.0.0

- Voice channels that nobody can join and whose names show numbers about the server. There are 15 statistics, such as members, online, in voice, members with a role, the next member goal and boosts.
- Three templates that create a set of counters at once, on the dashboard page or with `/server-stats setup`.
- The text of a counter can be changed on the page or by renaming its channel in Discord.
- Five ways to write numbers and 10 kinds of digits.
- Updates every 10 minutes, or as often as you choose, and stays within Discord's limit for new names.
- `/server-stats setup`, `add`, `remove`, `remove-all` and `status`.

## Fancy Channels

### 1.0.0

- Creates text, voice, announcement, forum and stage channels and categories with an emoji, one of 28 separators or your own, and 19 kinds of fancy letters.
- Dashboard page that shows the whole server. Drag channels and categories to plan it, with a live preview of every name, then create, move and rename everything with one button.
- Emoji picker with search and suggestions that fit the name.
- `/fancy-channel create` and `rename`.

## Levels

### 1.3.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.

### 1.2.0

- **Auto Setup** button: creates #level-ups, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.

### 1.1.0

- Rank and level-up cards are much smaller: 450 by 120 pixels instead of 1000 by 300. All layouts are redrawn for that size, and the page shows the card as big as Discord does.
- Saved designs and uploaded backgrounds are made smaller by themselves. Check yours under **Cards**, as small texts may need adjusting.

### 1.0.0

- Members earn 15 to 25 XP for a message, once per minute at most, with a rate from x0.25 to x3. Channels, categories and roles can be left out.
- `/rank` shows a rank card, and level-ups are announced with a card in the same channel, another channel or a private message.
- Both cards are designed on the dashboard page, with layouts, backgrounds, a progress bar and a live preview.
- Role rewards that add up or replace each other, and follow when XP is given or removed. They wait for Verifier.
- `/levels` and the dashboard page show the leaderboard. `/give-xp`, `/remove-xp` and the page change XP.
- `/level-reward` sets rewards without the page.

## Social Alerts

### 1.2.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.

### 1.1.0

- **Auto Setup** button: creates #social-alerts and a role to notify, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.
- Settings for a usual channel and a usual role to notify, which new alerts start with.

### 1.0.0

- Announces new videos from YouTube, streams on Twitch and Kick, posts on Bluesky and X, game news on Steam, podcast episodes and anything with an RSS or Atom feed.
- Dashboard page to follow accounts, with a channel, a role to notify, a message of your own and a preview for each.
- Keys for platforms that need one are checked when they are saved, and never shown again.
- Posts are announced once, also after a restart, and tried again when a platform or Discord does not answer. Problems are shown next to the alert.
- `/alerts list`, `add`, `remove` and `test`.

## Reaction Roles

### 1.4.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.
- In a channel that you already had, Auto Setup now keeps members from writing where they only need to read and press buttons.

### 1.3.0

- **Auto Setup** button: creates #roles, and roles for Announcements, Events, Giveaways and Free Games, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.

### 1.2.0

- Emoji reactions, buttons and the dropdown menu are three visual options at the top of the editor, and one message can combine them.
- A large image, a small picture in the corner and a footer, uploaded or from an address, all shown in the preview.
- Each answer can give a role or take one away, also with `/role-panel add-role`.
- New examples: continents, pronouns and platforms.
- Messages from earlier versions keep working as they are.

### 1.1.0

- Emoji reactions: members react to a message to get a role, and take the reaction back to lose it. With "Only one", a new reaction replaces the old one.
- Dashboard page to make, preview, post, move and delete messages, with an emoji picker and examples for gender, age, notifications, games, colours and polls.
- The page can create missing roles, and answers can count votes without giving a role.
- The settings are on the page instead of in Doppler's form, unless the source is not trusted. Panels made with 1.0.0 keep working and can be edited on the page.

### 1.0.0

- Panels where members choose their own roles, with a button for each role or a private dropdown menu that shows what they already have.
- `/role-panel` creates, changes, previews, posts, lists and deletes panels. Posted panels follow changes and renamed or deleted roles.
- An optional limit on the roles a member can have from a panel. A limit of 1 swaps them.
- Never gives roles with staff permissions, and lets nobody choose before verification unless told to.

## Moderation

### 2.2.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.

### 2.1.1

- Moderation and Custom Commands can be installed together. Until now, whichever came second failed to load.

### 2.1.0

- **Auto Setup** button: creates #mod-log and a Staff role, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.

Called AutoMod before 2.0.0. The ID is still `automod`, so settings are kept.

### 2.0.0

- New commands to warn, mute, unmute, kick, ban and unban, with bans and mutes for a time or without an end, and to delete messages, set slowmode and show information. They replace Doppler's Moderation Essentials. If both are on, this plugin leaves the shared commands to the other one and says so.
- Every warning and punishment is kept in a history that staff can view, correct and clear. It is stored for 365 days unless you change that.
- Warnings from staff and filters count together and survive a restart. Automatic kicks and bans can be turned on.
- New filters for links, capital letters, emojis, spoilers and distorted text, all off at first.
- Each filter can delete, warn or both, and have its own excluded channels and roles.
- Roles whose members cannot be punished.
- A log of edited and deleted messages, off at first.
- Dashboard page for the history, the filters and the settings, which are no longer in Doppler's own form.

### 1.0.0

- Removes banned words, invites to other servers, spam, repeated messages and mass mentions, also in edited and forwarded messages.
- Short notices to members, timeouts after repeated violations, and reports in a log channel.
- `/automod status` shows the setup and problems, `/automod test` tries a text, and `/automod ignore` leaves out channels and categories.

## Welcome

### 1.3.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.

### 1.2.0

- **Auto Setup** button: creates #welcome, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.

### 1.1.0

- Image cards with the member's profile picture and name, drawn by the plugin itself.
- Dashboard page with a card designer: layouts, sample and uploaded backgrounds, colours, picture shapes, up to six texts, six fonts, dragging, and a preview with sample people or real members.
- Separate designs for the welcome and the goodbye card, and a separate style for goodbye messages.
- The settings are on the page instead of in Doppler's form, unless the source is not trusted. Existing settings are kept, and messages look the same until you switch to image cards.

### 1.0.0

- Welcome and goodbye messages in channels of your choice, as a card or plain text, and an optional private message.
- Welcomes members when they join or once they have another role, such as Verifier's verified role. Whoever never gets in is not announced.
- A limit per minute, so that a raid does not flood the channel, and names that cannot post links or notify anybody.
- `/welcome status` shows the setup and problems, and `/welcome preview` shows a message without posting it.

## Server Log

### 1.3.0

- `/serverlog setup` can use a channel you have, or give a new one another name and a category.
- It also sets the permissions of a channel you have, so that only staff see it. The plan names each change, and undo puts them back.

### 1.2.0

- `/serverlog setup`: creates a private #server-log for administrators and, if you name one, a staff role. It shows a plan first and can be undone.
- Check the permissions, settings and message with a button in the same answer.

### 1.1.0

- Can log members joining, leaving and switching voice channels. This is off at first.

### 1.0.0

- Logs members joining, leaving, being kicked or banned, and changes to their roles, nicknames, display names and usernames.
- Logs roles and channels being created, deleted or changed, including permissions.
- Says who made a change and why, taken from Discord's audit log.
- Each kind can be turned off, and changes by bots or in one category can be left out.
- `/serverlog status` shows the setup and problems, and `/serverlog test` sends a test entry.

## Auto Role

### 1.2.0

- `/autorole setup` can use roles you have, with `member_role` and `bot_role`, or give new ones another name.

### 1.1.0

- `/autorole setup`: creates a Member role and a Bots role without any permissions, and chooses them in the settings. It shows a plan first and can be undone.
- Check the permissions, settings and message with a button in the same answer.

### 1.0.0

- Up to three roles for new members, given when they join or once they have another role, such as Verifier's verified role.
- A separate role for new bots.
- Never gives roles with staff permissions, waits until the server's rules are accepted, and gives nothing before verification unless told to.
- `/autorole status` shows the setup and problems, and `/autorole give-all` covers members who are already here.

## Verifier

### 1.3.0

- **Auto Setup** button: creates #verify with the panel, the Verified role, a private review channel and a staff role. It shows a plan first, and names, permissions and existing channels can be chosen. Hiding the other channels still has its own button.
- **Check permissions** button, with **Fix permissions** for what is wrong.

### 1.2.0

- Server setup from the dashboard: creates the role and the verification channel, gives existing members and bots the role, and only then hides the other channels. It shows every change first, lets you keep channels visible, and stops before hiding anything if a member could not get the role.
- Undo puts the permissions back. Anything somebody changed since stays as it is and is listed. The role and channel can be deleted as well.
- An image captcha as another kind of check, with a way to ask staff for members who cannot read pictures. The emoji challenge stays the default.

### 1.1.0

- The settings are on the plugin's own page, in a new Settings tab. Saved settings are kept. Doppler's settings form no longer shows them, unless the source is not trusted and there is no page.
- Wrong values are refused with an explanation, and starting to kick unverified members sooner asks for confirmation.

### 1.0.0

- Verification panel with an emoji challenge or a single button press, posted with `/verify-panel` or from the dashboard.
- New accounts, likely spammers, join rushes, repeated mistakes and returning rejected members are held for staff, who approve or reject them in Discord or on the dashboard.
- `/verify-member`, giving the role to existing members, and optional kicking of members who never verify.
- Dashboard page with setup checks, a searchable member list with history, and a panel editor with a live preview.

## Tickets

### 1.4.0

- **Auto Setup** can be customised: names, topics, slow mode and categories of new channels, and names and colours of new roles.
- Choose for each channel what members, staff and up to 10 other roles can do there. The check goes by your choice.
- Auto Setup can also set the permissions of a channel you already have. The plan names each change, and undo puts them back.
- **Fix permissions** in the check puts right what is wrong.
- In a ticket channel that you already had, Auto Setup now keeps members from writing in the channel itself. They can still press the button and write in their ticket.

### 1.3.0

- **Auto Setup** button: creates #support, a Support role and #ticket-log, sets the permissions and posts the message. It shows a plan first, can use channels and roles you have, and can be undone.
- Check the permissions, settings and message with a button on the page.

### 1.2.0

- Up to ten panels, each with its own channel, and up to ten ticket types per panel, as buttons or in a dropdown menu.
- Tickets can be private channels instead of threads, sorted into Discord categories for new, claimed and closed tickets. Members can read a closed channel but not write in it.
- Every ticket type can have an opening message and staff roles of its own.
- Closed tickets have Reopen and Delete buttons for staff. Everything also works with `/ticket claim`, `close`, `reopen` and `delete`.
- Deleting a ticket can post its conversation as a file in a staff channel. This is off until you choose the channel.
- The ticket's name and first message show who claimed it, and the first message is pinned.
- Members who open three or more tickets in a row have to wait before the next one. An optional setting allows only one open ticket per type.
- Existing tickets, the published panel and the settings are kept. Its buttons keep working without publishing it again.

### 1.1.0

- The settings are on the plugin's own page, in a new Settings tab. Saved settings are kept. Doppler's settings form no longer shows them, unless the source is not trusted and there is no page.
- Wrong values are refused with an explanation, and closing inactive tickets sooner asks for confirmation.

### 1.0.0

- Button panel with up to five categories, posted with `/ticket-panel` or from the dashboard.
- Private ticket threads with Claim and Close buttons, `/ticket add` and `/ticket remove`.
- Limit on open tickets per member, optional closing after inactivity, and summaries in a log channel.
- Dashboard page with an overview, a searchable ticket list and a panel editor with a live preview.
