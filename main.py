import os
import re
import io
import asyncio
import logging
import aiohttp
import aiosqlite
import discord
from datetime import datetime, timezone
from groq import (
    AsyncGroq,
    RateLimitError,
    AuthenticationError,
    APIConnectionError,
    APITimeoutError,
    InternalServerError,
    APIStatusError,
)
from discord.ext import commands

# ==============================
# CONFIGURATION
# ==============================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)

logger = logging.getLogger("tokyo")

TOKEN = os.environ["DISCORD_TOKEN"]
OWNER_ID = int(os.environ["OWNER_ID"])
GROQ_API_KEY = os.environ["GROQ_API_KEY"]

MODEL = "openai/gpt-oss-120b"
DATABASE = "tokyo.db"

intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(
    command_prefix="!",
    intents=intents
)

client = AsyncGroq(
    api_key=GROQ_API_KEY,
    max_retries=0,
    timeout=30.0,
)

AI_SEMAPHORE = asyncio.Semaphore(2)

# ==============================
# DATABASE
# ==============================

async def initialize_database():
    async with aiosqlite.connect(DATABASE) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                author TEXT,
                content TEXT,
                timestamp TEXT
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content TEXT
            )
        """)

        await db.commit()


async def save_message(channel_id, author, content):
    async with aiosqlite.connect(DATABASE) as db:
        await db.execute(
            """
            INSERT INTO messages
            (channel_id, author, content, created_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            """,
            (channel_id, author, content)
        )
        await db.commit()
        

async def get_history(limit=15):
    async with aiosqlite.connect(DATABASE) as db:
        cursor = await db.execute(
            """
            SELECT author, content
            FROM messages
            ORDER BY rowid DESC
            LIMIT ?
            """,
            (limit,)
        )
        rows = await cursor.fetchall()

    return list(reversed(rows))


# ==============================
# PRIVATE MEMORY
# ==============================

async def save_memory(content):
    async with aiosqlite.connect(DATABASE) as db:
        await db.execute(
            "INSERT INTO memory (content) VALUES (?)",
            (content,)
        )
        await db.commit()


async def get_memory():
    async with aiosqlite.connect(DATABASE) as db:
        cursor = await db.execute(
            """
            SELECT content
            FROM memory
            ORDER BY id DESC
            LIMIT 30
            """
        )
        rows = await cursor.fetchall()

    return [row[0] for row in rows]


@bot.command()
async def remember(ctx, *, content):
    if ctx.author.id != OWNER_ID or ctx.guild is not None:
        return

    await save_memory(content)
    await ctx.reply("Saved to private memory.")


@bot.command()
async def memory(ctx):
    if ctx.author.id != OWNER_ID or ctx.guild is not None:
        return

    memories = await get_memory()

    if not memories:
        await ctx.reply("My memory is empty.")
        return

    result = "\n".join(
        f"• {item}" for item in memories
    )

    await ctx.reply(result)


# ==============================
# PERMISSION CHECKS
# ==============================

def can_moderate(ctx):
    author = getattr(ctx, "author", ctx)

    if author.id == OWNER_ID:
        return True

    guild = getattr(ctx, "guild", None)

    if guild is None:
        guild = getattr(author, "guild", None)

    if guild is None:
        return False

    permissions = author.guild_permissions

    return (
        permissions.administrator
        or permissions.manage_roles
    ) 
    

def can_kick(ctx):
    if ctx.author.id == OWNER_ID:
        return True

    if ctx.guild is None:
        return False

    permissions = ctx.author.guild_permissions

    return (
        permissions.administrator
        or permissions.kick_members
        ) 

# ==============================
# ROLE COMMANDS
# ==============================

@bot.command()
async def createrole(ctx, *, name):
    if not can_moderate(ctx):
        await ctx.reply("Permission denied.")
        return

    try:
        role = await ctx.guild.create_role(name=name)

        await ctx.reply(
            f"Created role **{role.name}**."
        )

    except discord.Forbidden:
        await ctx.reply("I cannot create that role.")

    except discord.HTTPException:
        await ctx.reply("Discord couldn't create that role.")


@bot.command()
async def assign(ctx, member: discord.Member, *, role_name):
    if not can_moderate(ctx):
        await ctx.reply("Permission denied.")
        return

    role = discord.utils.get(
        ctx.guild.roles,
        name=role_name
    )

    if role is None:
        await ctx.reply("Role not found.")
        return

    if role >= ctx.guild.me.top_role:
        await ctx.reply("That role is above my highest role.")
        return

    try:
        await member.add_roles(role)

        await ctx.reply(
            f"Assigned **{role.name}** to {member.mention}."
        )

    except discord.Forbidden:
        await ctx.reply("I cannot assign that role.")


@bot.command()
async def removerole(ctx, member: discord.Member, *, role_name):
    if not can_moderate(ctx):
        await ctx.reply("Permission denied.")
        return

    role = discord.utils.get(
        ctx.guild.roles,
        name=role_name
    )

    if role is None:
        await ctx.reply("Role not found.")
        return

    if role >= ctx.guild.me.top_role:
        await ctx.reply("That role is above my highest role.")
        return

    try:
        await member.remove_roles(role)

        await ctx.reply(
            f"Removed **{role.name}** from {member.mention}."
        )

    except discord.Forbidden:
        await ctx.reply("I cannot remove that role.")


# ==============================
# DELETE ROLE
# ==============================

@bot.command()
async def deleterole(ctx, *, role_name):
    if not can_moderate(ctx):
        await ctx.reply("Permission denied.")
        return

    role = discord.utils.get(
        ctx.guild.roles,
        name=role_name
    )

    if role is None:
        await ctx.reply("Role not found.")
        return

    if role >= ctx.guild.me.top_role:
        await ctx.reply("That role is above my highest role.")
        return

    try:
        await role.delete()

        await ctx.reply(
            f"Deleted role **{role_name}**."
        )

    except discord.Forbidden:
        await ctx.reply("I cannot delete that role.")


# ==============================
# KICK MEMBER
# ==============================

@bot.command()
async def kick(
    ctx,
    member: discord.Member,
    *,
    reason="No reason provided"
):
    if not can_kick(ctx):
        await ctx.reply("Permission denied.")
        return

    if member == ctx.author:
        await ctx.reply("You cannot kick yourself.")
        return

    if member == ctx.guild.me:
        await ctx.reply("I cannot kick myself.")
        return

    if member.top_role >= ctx.guild.me.top_role:
        await ctx.reply("That member is above my role hierarchy.")
        return

    try:
        await member.kick(reason=reason)

        await ctx.reply(
            f"Kicked **{member}**.\nReason: {reason}"
        )

    except discord.Forbidden:
        await ctx.reply("I cannot kick that member.")

# ==============================
# IMAGE SEARCH
# ==============================

async def send_image(ctx, query):
    search_url = "https://commons.wikimedia.org/w/api.php"

    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrsearch": query,
        "gsrnamespace": 6,
        "gsrlimit": 10,
        "prop": "imageinfo",
        "iiprop": "url"
    }

    headers = {
        "User-Agent": "TokyoDiscordBot/1.0"
    }

    try:
        async with aiohttp.ClientSession(
            headers=headers
        ) as session:

            async with session.get(
                search_url,
                params=params,
                timeout=20
            ) as response:

                if response.status != 200:
                    await ctx.reply("Image search failed.")
                    return

                data = await response.json()

            pages = data.get(
                "query", {}
            ).get("pages", {})

            if not pages:
                await ctx.reply("No images found.")
                return

            for page in pages.values():
                image_info = page.get("imageinfo", [])

                if not image_info:
                    continue

                image_url = image_info[0].get("url")

                if not image_url:
                    continue

                async with session.get(
                    image_url,
                    timeout=30
                ) as image_response:

                    if image_response.status != 200:
                        continue

                    image_data = await image_response.read()
                    content_type = image_response.headers.get(
                        "Content-Type", ""
                    )

                if len(image_data) > 8 * 1024 * 1024:
                    continue

                if "png" in content_type:
                    filename = "tokyo_image.png"
                elif "webp" in content_type:
                    filename = "tokyo_image.webp"
                else:
                    filename = "tokyo_image.jpg"

                image_file = discord.File(
                    io.BytesIO(image_data),
                    filename=filename
                )

                await ctx.reply(
                    content=f"Here's an image of **{query}**.",
                    file=image_file
                )
                return

            await ctx.reply("Couldn't download a suitable image.")

    except asyncio.TimeoutError:
        await ctx.reply("Image search timed out.")

    except Exception:
        logger.exception("Image search failed.")
        await ctx.reply("Something went wrong with image search.")


# ==============================
# SEND IMAGE FROM URL
# ==============================

async def send_image_url(ctx, url):
    if not url.startswith(("https://", "http://")):
        await ctx.reply("Invalid image URL.")
        return

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                url,
                timeout=30
            ) as response:

                if response.status != 200:
                    await ctx.reply("I couldn't access that URL.")
                    return

                content_type = response.headers.get(
                    "Content-Type", ""
                )

                if not content_type.startswith("image/"):
                    await ctx.reply(
                        "That URL doesn't point directly to an image."
                    )
                    return

                image_data = await response.read()

                if len(image_data) > 8 * 1024 * 1024:
                    await ctx.reply("That image is too large.")
                    return

                extension = {
                    "image/png": ".png",
                    "image/webp": ".webp",
                    "image/gif": ".gif"
                }.get(content_type.split(";")[0], ".jpg")

                image_file = discord.File(
                    io.BytesIO(image_data),
                    filename="tokyo_upload" + extension
                )

                await ctx.reply(
                    "Image uploaded.",
                    file=image_file
                )

    except Exception:
        logger.exception("Image URL upload failed.")
        await ctx.reply("I couldn't upload that image.")

# ==============================
# AI ASSISTANT
# ==============================

async def ask_ai(user, message, include_private_memory=False):
    history = await get_history()

    memories = (
        await get_memory()
        if user.id == OWNER_ID and include_private_memory
        else []
    )

    system_prompt = """
You are Tokyo, a smart, helpful and conversational Discord AI assistant.

Personality:
- Calm, intelligent and witty.
- Speak naturally.
- Be helpful and honest.
- Keep responses clear and useful.
- Never pretend you performed an action you did not perform.

Capabilities:
- General conversations.
- Answer questions.
- Explain topics.
- Help with coding.
- Gaming discussions.
- Writing and brainstorming.
- Remember information using private owner memory.

You are running inside Discord.
"""

    if user.id == OWNER_ID:
        system_prompt += "\nYou are speaking with your owner."

        if memories:
            system_prompt += "\nPrivate owner memories:\n"
            system_prompt += "\n".join(memories)

    messages = [
        {"role": "system", "content": system_prompt}
    ]

    for author, content in history:
        role = "assistant" if author == "Tokyo" else "user"

        messages.append({
            "role": role,
            "content": content
        })

    messages.append({
        "role": "user",
        "content": message
    })

    messages = [messages[0]] + messages[1:][-11:]

    async with AI_SEMAPHORE:
        for attempt in range(3):
            try:
                completion = await client.chat.completions.create(
                    model=MODEL,
                    messages=messages,
                    temperature=0.7,
                    max_tokens=1200,
                )

                answer = completion.choices[0].message.content

                return answer or "I couldn't generate a response."

            except RateLimitError as error:
                logger.warning("Groq rate limit reached: %s", error)

                return (
                    "⚠️ I've reached the current limit on my free AI "
                    "service. Please try again later when the limit resets."
                )

            except AuthenticationError:
                logger.exception("Groq rejected the API key.")

                return (
                    "⚠️ My AI service could not authenticate. "
                    "The bot owner needs to check the Groq API key."
                )

            except (
                APITimeoutError,
                APIConnectionError,
                InternalServerError
            ) as error:

                logger.warning(
                    "Temporary Groq error (attempt %s/3): %s",
                    attempt + 1,
                    error
                )

                if attempt < 2:
                    await asyncio.sleep(2 ** attempt)
                    continue

                return (
                    "⚠️ My AI service is temporarily unavailable. "
                    "Please try again shortly."
                )

            except APIStatusError as error:
                logger.exception(
                    "Groq API returned HTTP %s",
                    error.status_code
                )

                if error.status_code >= 500 and attempt < 2:
                    await asyncio.sleep(2 ** attempt)
                    continue

                return (
                    f"⚠️ My AI service returned an error "
                    f"(HTTP {error.status_code}). Please try again later."
                )

            except Exception:
                logger.exception(
                    "Unexpected error while contacting Groq."
                )

                return (
                    "⚠️ Something went wrong while I was generating "
                    "a response. Please try again later."
                )

    return "⚠️ My AI service is temporarily unavailable."

# ==============================
# LONG MESSAGE HANDLER
# ==============================

async def send_long_message(destination, message):
    limit = 1900

    for index in range(0, len(message), limit):
        await destination.send(
            message[index:index + limit]
        )


# ==============================
# CONVERSATION SUMMARY
# ==============================

@bot.command()
async def summary(ctx):
    if ctx.author.id != OWNER_ID:
        return

    history = await get_history(30)

    if not history:
        await ctx.reply("No conversation history found.")
        return

    conversation = "\n".join(
        f"{author}: {content}"
        for author, content in history
    )

    try:
        completion = await client.chat.completions.create(
            model=MODEL,
            messages=[
                {
                    "role": "system",
                    "content": "Summarize conversations clearly."
                },
                {
                    "role": "user",
                    "content": conversation
                }
            ],
            temperature=0.5,
            max_tokens=1000
        )

        result = completion.choices[0].message.content

        await send_long_message(
            ctx,
            result or "I couldn't create a summary."
        )

    except RateLimitError:
        await ctx.reply(
            "⚠️ I've reached the current free AI limit. "
            "Please try again later."
        )

    except Exception:
        logger.exception("Summary generation failed.")
        await ctx.reply(
            "I couldn't generate the summary right now."
        )


# ==============================
# CLEAR HISTORY
# ==============================

@bot.command()
async def clear(ctx):
    if ctx.author.id != OWNER_ID:
        return

    async with aiosqlite.connect(DATABASE) as db:
        await db.execute("DELETE FROM messages")
        await db.commit()

    await ctx.reply("Conversation history cleared.")

# ==============================
# NATURAL LANGUAGE IMAGE COMMANDS
# ==============================

async def handle_image_request(message):
    content = message.content

    image_match = re.search(
        r"(?:send|show|find|search for) "
        r"(?:me )?(?:a )?(?:picture|photo|image) of (.+)",
        content,
        re.IGNORECASE
    )

    if image_match:
        query = re.sub(
            r"<@!?\d+>",
            "",
            image_match.group(1)
        ).strip()

        await send_image(message, query)
        return True

    url_match = re.search(
        r"https?://\S+",
        content
    )

    if url_match and re.search(
        r"(?:upload|send|post) (?:this )?image",
        content,
        re.IGNORECASE
    ):
        await send_image_url(
            message,
            url_match.group(0)
        )
        return True

    return False

# ==============================
# NATURAL-LANGUAGE MODERATION
# ==============================

async def handle_natural_action(message):
    if message.guild is None:
        return False

    content = message.content.lower()

    if not can_moderate(message.author):
        return False

    guild = message.guild

    # CREATE ROLE
    if "create role" in content or "make a role" in content:
        match = re.search(
            r"(?:create|make) (?:a )?role (?:called|named) (.+)",
            content
        )

        if not match:
            await message.reply("Tell me the name of the role to create.")
            return True

        role_name = match.group(1).strip()

        try:
            role = await guild.create_role(name=role_name)
            await message.reply(
                f"Created the role **{role.name}**."
            )
        except discord.Forbidden:
            await message.reply("I don't have permission to create roles.")
        except discord.HTTPException:
            await message.reply("I couldn't create that role.")

        return True
    # ASSIGN ROLE
    if "give" in content or "assign" in content:
        members = [
            m for m in message.mentions
            if m.id != bot.user.id
        ]

        if not members:
            await message.reply("Please mention the member.")
            return True

        member = members[0]

        if message.role_mentions:
            role = message.role_mentions[0]
        else:
            clean = re.sub(r"<@!?&?\d+>", "", message.content)

            match = re.search(
                r"(?:give|assign)\s+(?:the\s+)?role\s+(.+?)\s+to\b",
                clean,
                re.IGNORECASE
            )

            if not match:
                await message.reply("Please mention or name the role.")
                return True

            role_name = match.group(1).strip()

            role = discord.utils.find(
                lambda r: r.name.lower() == role_name.lower(),
                guild.roles
            )

        if role is None:
            await message.reply("I couldn't find that role.")
            return True

        if role >= guild.me.top_role:
            await message.reply("That role is above my highest role.")
            return True

        try:
            await member.add_roles(role)
            await message.reply(
                f"Assigned **{role.name}** to {member.mention}."
            )
        except discord.Forbidden:
            await message.reply("I don't have permission to assign that role.")

        return True 

      # REMOVE ROLE FROM MEMBER
    if "remove" in content and "role" in content:
        members = [
            m for m in message.mentions
            if m.id != bot.user.id
        ]

        if not members:
            await message.reply("Please mention the member.")
            return True

        member = members[0]

        if message.role_mentions:
            role = message.role_mentions[0]
        else:
            clean = re.sub(r"<@!?&?\d+>", "", message.content)

            match = re.search(
                r"remove (?:the )?role (.+?) from\b",
                clean,
                re.IGNORECASE
            )

            if not match:
                await message.reply("Please mention or name the role.")
                return True

            role_name = match.group(1).strip()

            role = discord.utils.find(
                lambda r: r.name.lower() == role_name.lower(),
                guild.roles
            )

        if role is None:
            await message.reply("I couldn't find that role.")
            return True

        if role >= guild.me.top_role:
            await message.reply("That role is above my highest role.")
            return True

        try:
            await member.remove_roles(role)
            await message.reply(
                f"Removed **{role.name}** from {member.mention}."
            )
        except discord.Forbidden:
            await message.reply("I don't have permission to remove that role.")

        return True

    # DELETE ROLE
    if "delete role" in content:
        match = re.search(
            r"delete (?:the )?role (?:called|named)?\s*(.+)",
            content
        )

        if not match:
            await message.reply("Tell me the exact role name to delete.")
            return True

        role_name = match.group(1).strip()
        role = discord.utils.find(
            lambda r: r.name.lower() == role_name,
            guild.roles
        )

        if not role:
            await message.reply("I couldn't find that role.")
            return True

        if role >= guild.me.top_role:
            await message.reply("That role is above my highest role.")
            return True

        await message.reply(
            f"Please confirm deletion of **{role.name}** by typing "
            f"`!deleterole {role.id}`."
        )
        return True

    # KICK MEMBER
    if "kick" in content and message.mentions:
        member = message.mentions[0]

        if member.id == OWNER_ID:
            await message.reply("I can't kick the bot owner.")
            return True

        if member.top_role >= guild.me.top_role:
            await message.reply("That member's highest role is above mine.")
            return True

        await message.reply(
            f"Please confirm the kick by typing `!kick {member.id}`."
        )
        return True

    return False

# ==============================
# MESSAGE HANDLING
# ==============================

@bot.event
async def on_message(message):

    if message.author.bot:
        return

    try:
        # Process existing commands
        await bot.process_commands(message)

        if message.content.startswith("!"):
            return

        # ==============================
        # PRIVATE DM
        # ==============================

        if message.guild is None:

            if message.author.id != OWNER_ID:
                return

            if await handle_image_request(message):
                return

            await save_message(
                message.channel.id,
                message.author.display_name,
                message.content
            )

            response = await ask_ai(
                message.author,
                message.content,
                include_private_memory=True
            )

            await save_message(
                message.channel.id,
                "Tokyo",
                response
            )

            await send_long_message(
                message.channel,
                response
            )

            return

        # ==============================
        # SERVER MENTION
        # ==============================

        if bot.user not in message.mentions:
            return

        logger.info(
            "Tokyo mentioned by %s in %s",
            message.author,
            message.channel
        )

        # Moderation requests
        if await handle_natural_action(message):
            return

        # Image requests
        if await handle_image_request(message):
            return

        # Remove Tokyo's mention
        clean_message = re.sub(
            rf"<@!?{bot.user.id}>",
            "",
            message.content
        ).strip()

        if not clean_message:
            clean_message = "Hello!"

        await save_message(
            message.channel.id,
            message.author.display_name,
            clean_message
        )

        response = await ask_ai(
            message.author,
            clean_message
        )

        await save_message(
            message.channel.id,
            "Tokyo",
            response
        )

        await send_long_message(
            message.channel,
            response
        )

    except Exception:
        logger.exception(
            "Error while handling a message"
        )

        try:
            await message.reply(
                "Something went wrong while processing that message."
            )
        except discord.HTTPException:
            pass


# ==============================
# BOT STARTUP
# ==============================

@bot.event
async def on_ready():
    logger.info("Tokyo is online as %s", bot.user)
    logger.info(
        "Message Content Intent in code: %s",
        bot.intents.message_content
    )


async def main():
    await initialize_database()
    await bot.start(TOKEN)


if __name__ == "__main__":
    asyncio.run(main()) 
