import os
import re
import io
import asyncio
import aiohttp
import aiosqlite
import discord

from datetime import datetime, timezone
from groq import AsyncGroq
from discord.ext import commands


# ==============================
# CONFIGURATION
# ==============================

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
    api_key=GROQ_API_KEY
)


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


async def save_message(author, content):

    async with aiosqlite.connect(DATABASE) as db:

        await db.execute(
            "INSERT INTO messages VALUES (?, ?, ?)",
            (
                str(author),
                content,
                datetime.now(timezone.utc).isoformat()
            )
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

    if ctx.author.id != OWNER_ID:
        return

    if ctx.guild is not None:
        return

    await save_memory(content)

    await ctx.reply(
        "Saved to private memory."
    )


@bot.command()
async def memory(ctx):

    if ctx.author.id != OWNER_ID:
        return

    if ctx.guild is not None:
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

    if ctx.author.id == OWNER_ID:
        return True

    if ctx.guild is None:
        return False

    permissions = ctx.author.guild_permissions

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

        role = await ctx.guild.create_role(
            name=name
        )

        await ctx.reply(
            f"Created role **{role.name}**."
        )

    except discord.Forbidden:

        await ctx.reply(
            "I cannot create that role."
        )

    except discord.HTTPException:

        await ctx.reply(
            "Discord couldn't create that role."
        )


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
async def kick(ctx, member: discord.Member, *, reason="No reason provided"):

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

                image_info = page.get(
                    "imageinfo", []
                )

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

                if len(image_data) > 8 * 1024 * 1024:
                    continue

                filename = "tokyo_image"

                content_type = image_response.headers.get(
                    "Content-Type", ""
                )

                if "png" in content_type:
                    filename += ".png"
                elif "webp" in content_type:
                    filename += ".webp"
                else:
                    filename += ".jpg"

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

    except Exception as error:

        print("Image error:", error)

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
                    await ctx.reply("That URL doesn't point directly to an image.")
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

    except Exception as error:

        print("URL upload error:", error)

        await ctx.reply("I couldn't upload that image.")
        # ==============================
# AI ASSISTANT
# ==============================

async def ask_ai(user, message):

    history = await get_history()
    memories = await get_memory()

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
        {
            "role": "system",
            "content": system_prompt
        }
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

    try:

        completion = await client.chat.completions.create(
            model=MODEL,
            messages=messages,
            temperature=0.7,
            max_tokens=1500
        )

        answer = completion.choices[0].message.content

        return answer or "I couldn't generate a response."

    except Exception as error:

        print("Groq error:", error)

        return "I'm having trouble connecting to my AI service."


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

        await send_long_message(ctx, result)

    except Exception as error:

        print("Summary error:", error)

        await ctx.reply("I couldn't generate the summary.")


# ==============================
# CLEAR HISTORY
# ==============================

@bot.command()
async def clear(ctx):

    if ctx.author.id != OWNER_ID:
        return

    async with aiosqlite.connect(DATABASE) as db:

        await db.execute(
            "DELETE FROM messages"
        )

        await db.commit()

    await ctx.reply("Conversation history cleared.")


# ==============================
# NATURAL LANGUAGE IMAGE COMMANDS
# ==============================

async def handle_image_request(message):

    content = message.content

    image_match = re.search(
        r"(?:send|show|find|search for) (?:me )?(?:a )?(?:picture|photo|image) of (.+)",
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
# NATURAL LANGUAGE ACTIONS
# ==============================

async def handle_natural_action(message):

    if message.guild is None:
        return False

    content = message.content.lower()

    permissions = message.author.guild_permissions

    can_manage = (
        message.author.id == OWNER_ID
        or permissions.administrator
        or permissions.manage_roles
    )

    # CREATE ROLE

    match = re.search(
        r"create (?:a )?role called (.+)",
        content
    )

    if match:

        if not can_manage:
            await message.reply("Permission denied.")
            return True

        role_name = match.group(1).strip().strip('"')

        try:

            role = await message.guild.create_role(
                name=role_name
            )

            await message.reply(
                f"Created role **{role.name}**."
            )

        except discord.Forbidden:

            await message.reply("I cannot create that role.")

        return True

    # ASSIGN ROLE

    match = re.search(
        r"(?:assign|give) <@!?(\d+)> (?:the )?role (.+)",
        message.content,
        re.IGNORECASE
    )

    if match:

        if not can_manage:
            await message.reply("Permission denied.")
            return True

        member = message.guild.get_member(
            int(match.group(1))
        )

        role_name = match.group(2).strip().strip('"')

        role = discord.utils.get(
            message.guild.roles,
            name=role_name
        )

        if member is None or role is None:
            await message.reply("Member or role not found.")
            return True

        if role >= message.guild.me.top_role:
            await message.reply("That role is above my highest role.")
            return True

        try:

            await member.add_roles(role)

            await message.reply(
                f"Assigned **{role.name}** to {member.mention}."
            )

        except discord.Forbidden:

            await message.reply("I cannot assign that role.")

        return True

    # REMOVE ROLE

    match = re.search(
        r"remove <@!?(\d+)> from (?:the )?role (.+)",
        message.content,
        re.IGNORECASE
    )

    if match:

        if not can_manage:
            await message.reply("Permission denied.")
            return True

        member = message.guild.get_member(
            int(match.group(1))
        )

        role_name = match.group(2).strip().strip('"')

        role = discord.utils.get(
            message.guild.roles,
            name=role_name
        )

        if member is None or role is None:
            await message.reply("Member or role not found.")
            return True

        if role >= message.guild.me.top_role:
            await message.reply("That role is above my highest role.")
            return True

        try:

            await member.remove_roles(role)

            await message.reply(
                f"Removed **{role.name}** from {member.mention}."
            )

        except discord.Forbidden:

            await message.reply("I cannot remove that role.")

        return True

    # DELETE ROLE

    match = re.search(
        r"delete (?:the )?role (.+)",
        content
    )

    if match:

        if not can_manage:
            await message.reply("Permission denied.")
            return True

        role_name = match.group(1).strip().strip('"')

        role = discord.utils.get(
            message.guild.roles,
            name=role_name
        )

        if role is None:
            await message.reply("Role not found.")
            return True

        if role >= message.guild.me.top_role:
            await message.reply("That role is above my highest role.")
            return True

        try:

            await role.delete()

            await message.reply(
                f"Deleted role **{role_name}**."
            )

        except discord.Forbidden:

            await message.reply("I cannot delete that role.")

        return True

    # KICK MEMBER

    match = re.search(
        r"kick <@!?(\d+)>",
        message.content,
        re.IGNORECASE
    )

    if match:

        can_kick_member = (
            message.author.id == OWNER_ID
            or permissions.administrator
            or permissions.kick_members
        )

        if not can_kick_member:
            await message.reply("Permission denied.")
            return True

        member = message.guild.get_member(
            int(match.group(1))
        )

        if member is None:
            await message.reply("Member not found.")
            return True

        if member == message.guild.me:
            await message.reply("I cannot kick myself.")
            return True

        if member.top_role >= message.guild.me.top_role:
            await message.reply("That member is above my role hierarchy.")
            return True

        try:

            await member.kick(
                reason=f"Requested by {message.author}"
            )

            await message.reply(
                f"Kicked **{member}**."
            )

        except discord.Forbidden:

            await message.reply("I cannot kick that member.")

        return True

    return False


# ==============================
# MESSAGE HANDLER
# ==============================

@bot.event
async def on_message(message):

    if message.author.bot:
        return

    await bot.process_commands(message)

    # PRIVATE OWNER DM

    if message.guild is None:

        if message.author.id != OWNER_ID:
            return

        await save_message(
            str(message.author),
            message.content
        )

        response = await ask_ai(
            message.author,
            message.content
        )

        await save_message(
            "Tokyo",
            response
        )

        await send_long_message(
            message.channel,
            response
        )

        return

    # SERVER MENTIONS

    if bot.user and any(
    user.id == bot.user.id
    for user in message.mentions
):

        handled = await handle_natural_action(message)

        if handled:
            return

        image_handled = await handle_image_request(message)

        if image_handled:
            return

        cleaned_message = re.sub(
            r"<@!?\d+>",
            "",
            message.content
        ).strip()

        if not cleaned_message:
            cleaned_message = "Hello Tokyo."

        await save_message(
            str(message.author),
            cleaned_message
        )

        response = await ask_ai(
            message.author,
            cleaned_message
        )

        await save_message(
            "Tokyo",
            response
        )

        await send_long_message(
            message.channel,
            response
        )


# ==============================
# STARTUP
# ==============================

async def main():
    await initialize_database()

    async with bot:
        await bot.start(TOKEN)


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
