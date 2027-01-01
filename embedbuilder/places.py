"""Where messages can go, and talking to Discord about them: posting, changing and deleting."""

import discord

from .errors import BuilderError
from .payload import Rendered, mentions
from .spec import CARDS

WEBHOOK = "Advanced Embed Builder"
KINDS = (discord.TextChannel, discord.VoiceChannel, discord.StageChannel, discord.ForumChannel, discord.Thread)
MAX_TITLE = 100


def sent_by_webhook(spec: dict) -> bool:
    return bool(spec["sender"]["name"] or spec["sender"]["avatar"])


def missing(channel, *, webhook: bool = False, files: bool = False) -> list[str]:
    """Names of the permissions that the bot does not have there."""
    permissions = channel.permissions_for(channel.guild.me)
    in_thread = isinstance(channel, discord.Thread)
    needed = [("view_channel", "View Channel"),
              ("send_messages_in_threads", "Send Messages in Threads") if in_thread
              else ("send_messages", "Create Posts" if isinstance(channel, discord.ForumChannel) else "Send Messages"),
              ("embed_links", "Embed Links")]
    if files:
        needed.append(("attach_files", "Attach Files"))
    if webhook:
        needed.append(("manage_webhooks", "Manage Webhooks"))
    return [name for key, name in needed if not getattr(permissions, key)]


def explain(error: Exception, channel, doing: str) -> BuilderError:
    name = f"#{channel.name}" if getattr(channel, "name", None) else "the channel"
    if isinstance(error, discord.NotFound):
        return BuilderError(f"The message or channel no longer exists ({name}).", 404)
    if isinstance(error, discord.Forbidden):
        return BuilderError(f"Discord does not let the bot {doing} in {name}. Check its permissions.", 403)
    if isinstance(error, discord.HTTPException):
        # Discord names the part of the message it does not like.
        detail = " ".join(str(error.text or "").split())[:400]
        return BuilderError(f"Discord did not accept the message in {name}. {detail}".strip(), 502)
    return BuilderError("Discord could not be reached. Try again in a moment.", 502)


class Places:
    def __init__(self, bot, pictures):
        self.bot, self.pictures = bot, pictures

    def connected(self) -> discord.Guild:
        guild = self.bot.guilds[0] if self.bot.is_ready() and self.bot.guilds else None
        # Without its own member the server is unavailable, and every channel would look deleted.
        if guild is None or guild.me is None:
            raise BuilderError("The bot is not connected to Discord yet. Try again in a moment.", 503)
        return guild

    async def find(self, channel_id: int):
        """A channel or thread of this server, also an archived one."""
        guild = self.connected()
        channel = guild.get_channel(channel_id) or guild.get_thread(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except (discord.HTTPException, discord.InvalidData) as error:
                if isinstance(error, discord.DiscordServerError):
                    raise explain(error, None, "look") from None
                raise BuilderError("The channel no longer exists, or the bot cannot see it.", 404) from None
            except (OSError, TimeoutError) as error:
                raise explain(error, None, "look") from None
        if not isinstance(channel, KINDS) or channel.guild.id != guild.id:
            raise BuilderError("Messages cannot be posted in this kind of channel.")
        return channel

    # --------------------------------------------------------------- webhooks

    async def _webhooks(self, channel) -> list[discord.Webhook]:
        """The bot's own. Their tokens come from Discord each time and are never stored."""
        home = channel.parent if isinstance(channel, discord.Thread) else channel
        if home is None:
            raise BuilderError("The channel of this thread no longer exists.", 404)
        me = self.bot.user.id
        return [hook for hook in await home.webhooks() if hook.token and hook.user and hook.user.id == me]

    async def _webhook(self, channel) -> discord.Webhook:
        for hook in await self._webhooks(channel):
            if hook.name == WEBHOOK:
                return hook
        home = channel.parent if isinstance(channel, discord.Thread) else channel
        try:
            return await home.create_webhook(name=WEBHOOK, reason="To post with another name and picture")
        except discord.HTTPException as error:
            if error.code == 30007:
                raise BuilderError(f"#{home.name} already has as many webhooks as Discord allows. Delete one in the "
                                   "channel's settings, or post without another name.") from None
            raise

    async def _existing_webhook(self, channel, webhook_id: int) -> discord.Webhook:
        for hook in await self._webhooks(channel):
            if hook.id == webhook_id:
                return hook
        raise BuilderError("The webhook that posted this copy was deleted, so it cannot be changed any more. "
                           "Delete it and post the message again.")

    async def owns_webhook(self, channel, webhook_id: int) -> bool:
        try:
            return any(hook.id == webhook_id for hook in await self._webhooks(channel))
        except (discord.HTTPException, OSError, TimeoutError, BuilderError):
            return False

    # --------------------------------------------------------------- messages

    async def send(self, channel, spec: dict, rendered: Rendered, *, silent: bool, title: str,
                   tags: list[discord.ForumTag]) -> tuple[int, int, int, discord.Message]:
        """Returns where it is: channel, message and webhook (0 when the bot posted it itself)."""
        webhook, forum = sent_by_webhook(spec), isinstance(channel, discord.ForumChannel)
        if gone := missing(channel, webhook=webhook, files=bool(rendered.uploads)):
            raise BuilderError(f"The bot needs {', '.join(gone)} in #{channel.name}.", 403)
        if isinstance(channel, discord.Thread) and (channel.archived or channel.locked):
            raise BuilderError(f"The thread “{channel.name}” is closed. Open it again first.")
        options = {"allowed_mentions": mentions(spec), "silent": silent}
        if rendered.content:
            options["content"] = rendered.content
        if rendered.embeds:
            options["embeds"] = rendered.embeds
        if rendered.view:
            options["view"] = rendered.view
        if rendered.uploads:
            options["files"] = self.pictures.files(rendered.uploads)
        try:
            if webhook:
                return await self._send_as(channel, spec, options, title, tags)
            if forum:
                thread, message = await channel.create_thread(name=title, applied_tags=tags, **options)
                return thread.id, message.id, 0, message
            message = await channel.send(**options)
            return channel.id, message.id, 0, message
        except (discord.HTTPException, OSError, TimeoutError) as error:
            raise explain(error, channel, "post") from None

    async def _send_as(self, channel, spec: dict, options: dict, title: str, tags: list):
        hook, forum = await self._webhook(channel), isinstance(channel, discord.ForumChannel)
        name, avatar = spec["sender"]["name"], spec["sender"]["avatar"]
        me, icon = channel.guild.me, channel.guild.icon
        if avatar == "{server_icon}" or avatar == "{user_avatar}":
            avatar = icon.url if icon else ""
        options |= {"username": name or me.display_name, "avatar_url": avatar or me.display_avatar.url, "wait": True}
        if forum:
            options |= {"thread_name": title, "applied_tags": tags}
        elif isinstance(channel, discord.Thread):
            options["thread"] = channel
        message = await hook.send(**options)
        # The first message of a forum post has the same ID as the post.
        return message.id if forum else channel.id, message.id, hook.id, message

    async def change(self, post: dict, rendered: Rendered):
        """Make a posted copy look like the message does now. Nobody is notified by that."""
        if post["layout"] == CARDS and rendered.layout != CARDS:
            raise BuilderError("This copy was posted as cards, and Discord cannot turn it back into a message with "
                               "embeds. Delete it and post the message again.")
        channel = await self.find(post["channel_id"])
        if isinstance(channel, discord.Thread) and channel.archived:
            raise BuilderError(f"The thread “{channel.name}” is closed. Open it again to change this copy.")
        options = {
            "content": rendered.content, "embeds": rendered.embeds, "view": rendered.view,
            "attachments": self.pictures.files(rendered.uploads), "allowed_mentions": discord.AllowedMentions.none(),
        }
        try:
            if post["webhook_id"]:
                hook = await self._existing_webhook(channel, post["webhook_id"])
                if isinstance(channel, discord.Thread):
                    options["thread"] = channel
                await hook.edit_message(post["message_id"], **options)
            else:
                await channel.get_partial_message(post["message_id"]).edit(**options)
        except (discord.HTTPException, OSError, TimeoutError) as error:
            raise explain(error, channel, "change the message") from None

    async def delete(self, post: dict):
        """Succeeds as well when it is gone already."""
        try:
            channel = await self.find(post["channel_id"])
            if isinstance(channel, discord.Thread) and channel.archived:
                raise BuilderError(f"The thread “{channel.name}” is closed. Open it again to delete this copy.")
            if post["webhook_id"] and await self.owns_webhook(channel, post["webhook_id"]):
                hook = await self._existing_webhook(channel, post["webhook_id"])
                where = {"thread": channel} if isinstance(channel, discord.Thread) else {}
                await hook.delete_message(post["message_id"], **where)
            else:
                # With Manage Messages, this also works for a webhook that is gone.
                await channel.get_partial_message(post["message_id"]).delete()
        except discord.NotFound:
            return
        except BuilderError as error:
            if error.status != 404:
                raise
        except (discord.HTTPException, OSError, TimeoutError) as error:
            raise explain(error, None, "delete the message") from None
