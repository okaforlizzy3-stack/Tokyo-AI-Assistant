import os
import re
import io
import aiohttp
import aiosqlite
import discord

from urllib.parse import urlparse
from datetime import datetime, timezone
from groq import AsyncGroq
from discord.ext import commands


# ==============================
# CONFIGURATION
# ==============================

TOKEN = os.environ["DISCORD_TOKEN"]
OWNER_ID = int(os.environ["OWNER_ID"])
API_KEY = os.environ["GROQ_API_KEY"]

MODEL = "openai/gpt-oss-120b"
DB_NAME = "tokyo.db"

MAX_IMAGE_SIZE = 8 * 1024 * 1024  # 8 MB


# ==============================
# AI CONFIGURATION
# ==============================

client = AsyncGroq(api_key=API_KEY)

SYSTEM_PROMPT = """
You are Tokyo, an intelligent personal AI assistant.

Your personality:
- Intelligent, calm and conversational.
- Helpful, confident and analytical.
- Natural human-like communication.
- You can use humour when appropriate.
- Avoid unnecessary lengthy responses.

Your capabilities:
- Answer general knowledge questions.
- Explain complicated subjects.
- Write and debug programming code.
- Translate languages.
- Summarise conversations.
- Help with mathematics and science.
- Assist with creative writing.
- Brainstorm ideas.
- Help users solve everyday problems.

Always understand the user's actual request.
If you don't know something, be honest.
Never pretend to have performed an action you haven't performed.
"""


# ==============================
# DISCORD CONFIGURATION
# ==============================

intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(
    command_prefix="!",
    intents=intents,
    help_command=None
)


# ==============================
# DATABASE
# ==============================

async def initialize_database():
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                channel_id INTEGER,
                author TEXT,
                content TEXT,
                created_at TEXT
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
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("""
            INSERT INTO messages
            (channel_id, author, content, created_at)
            VALUES (?, ?, ?, ?)
        """, (
            channel_id,
            author,
            content,
            datetime.now(timezone.utc).isoformat()
        ))

        await db.commit()


async def get_history(channel_id):
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute("""
            SELECT author, content
            FROM messages
            WHERE channel_id = ?
            ORDER BY rowid DESC
            LIMIT 12
        """, (channel_id,))

        rows = await cursor.fetchall()

    rows.reverse()
    return rows


# ==============================
# PRIVATE OWNER MEMORY
# ==============================

async def get_memory():
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            "SELECT content FROM memory ORDER BY id DESC LIMIT 20"
        )
        rows = await cursor.fetchall()

    return [row[0] for row in rows]


@bot.command()
async def remember(ctx, *, information):
    if ctx.author.id != OWNER_ID or ctx.guild is not None:
        return

    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "INSERT INTO memory (content) VALUES (?)",
            (information,)
        )
        await db.commit()

    await ctx.reply("Memory saved successfully.")


@bot.command()
async def memory(ctx):
    if ctx.author.id != OWNER_ID or ctx.guild is not None:
        return

    memories = await get_memory()

    if not memories:
        await ctx.reply("My memory is currently empty.")
        return

    result = "\n".join(f"• {item}" for item in memories)
    await ctx.reply(f"**Tokyo's Private Memory**\n{result}")


# ==============================
# HYBRID ACCESS CONTROL
# ==============================

def is_owner(user):
    return user.id == OWNER_ID


def can_kick(member):
    return (
        is_owner(member)
        or member.guild_permissions.administrator
        or member.guild_permissions.kick_members
    )


def can_manage_roles(member):
    return (
        is_owner(member)
        or member.guild_permissions.administrator
        or member.guild_permissions.manage_roles
    )


def get_bot_member(guild):
    if bot.user is None:
        return None
    return guild.get_member(bot.user.id)


# ==============================
# CONFIRMATION
# ==============================

async def confirm_action(message, description):
    await message.reply(
        f"⚠️ **Confirmation required**\n{description}\n\n"
        "Reply `yes` to confirm or `no` to cancel."
    )

    def check(response):
        return (
            response.author.id == message.author.id
            and response.channel.id == message.channel.id
            and response.content.lower().strip() in ("yes", "no")
        )

    try:
        response = await bot.wait_for(
            "message",
            timeout=30,
            check=check
        )
        return response.content.lower().strip() == "yes"

    except TimeoutError:
        await message.reply("Confirmation timed out.")
        return False


# ==============================
# KICK MEMBERS
# ==============================

async def kick_member(message):
    if message.guild is None:
        return

    if not can_kick(message.author):
        await message.reply("You don't have permission to kick members.")
        return

    targets = [
        member for member in message.mentions
        if bot.user is None or member.id != bot.user.id
    ]

    if not targets:
        await message.reply("Mention the member you want to kick.")
        return

    target = targets[0]

    if target.id == OWNER_ID:
        await message.reply("I cannot kick my owner.")
        return

    if target.id == message.guild.owner_id:
        await message.reply("I cannot kick the server owner.")
        return

    bot_member = get_bot_member(message.guild)

    if bot_member is None:
        await message.reply("I couldn't verify my server role.")
        return

    if target.top_role >= bot_member.top_role:
        await message.reply(
            "My highest role must be above the target's role."
        )
        return

    if not bot_member.guild_permissions.kick_members:
        await message.reply("I need the Kick Members permission.")
        return

    confirmed = await confirm_action(
        message,
        f"Kick **{target}** from this server?"
    )

    if not confirmed:
        await message.reply("Kick cancelled.")
        return

    try:
        await target.kick(reason=f"Requested by {message.author}")
        await message.reply(f"Successfully kicked **{target}**.")

    except discord.Forbidden:
        await message.reply("Discord denied the kick. Check my permissions.")
    except discord.HTTPException:
        await message.reply("Discord couldn't complete the kick.")


# ==============================
# CREATE ROLES
# ==============================

async def create_role(message, role_name):
    if message.guild is None:
        return

    if not can_manage_roles(message.author):
        await message.reply("You don't have permission to manage roles.")
        return

    bot_member = get_bot_member(message.guild)

    if bot_member is None or not bot_member.guild_permissions.manage_roles:
        await message.reply("I need the Manage Roles permission.")
        return

    try:
        role = await message.guild.create_role(
            name=role_name[:100],
            reason=f"Requested by {message.author}"
        )
        await message.reply(f"Created role successfully: {role.mention}")

    except discord.Forbidden:
        await message.reply("Discord denied role creation. Check my permissions.")
    except discord.HTTPException:
        await message.reply("Discord couldn't create that role.")


# ==============================
# ASSIGN ROLES
# ==============================

async def assign_role(message, role_name):
    if message.guild is None:
        return

    if not can_manage_roles(message.author):
        await message.reply("You don't have permission to manage roles.")
        return

    targets = [
        member for member in message.mentions
        if bot.user is None or member.id != bot.user.id
    ]

    if not targets:
        await message.reply("Mention the member who should receive the role.")
        return

    role = discord.utils.get(message.guild.roles, name=role_name)

    if role is None:
        await message.reply("I couldn't find that role.")
        return

    if role.is_default:
        await message.reply("I can't assign the @everyone role.")
        return

    bot_member = get_bot_member(message.guild)

    if bot_member is None or not bot_member.guild_permissions.manage_roles:
        await message.reply("I need the Manage Roles permission.")
        return

    if role >= bot_member.top_role:
        await message.reply("My highest role must be above that role.")
        return

    try:
        await targets[0].add_roles(
            role,
            reason=f"Requested by {message.author}"
        )
        await message.reply(
            f"Assigned **{role.name}** to {targets[0].mention}."
        )

    except discord.Forbidden:
        await message.reply("Discord denied the role assignment.")
    except discord.HTTPException:
        await message.reply("Discord couldn't assign that role.")


# ==============================
# DELETE ROLES
# ==============================

async def delete_role(message, role_name):
    if message.guild is None:
        return

    if not can_manage_roles(message.author):
        await message.reply("You don't have permission to manage roles.")
        return

    role = discord.utils.get(message.guild.roles, name=role_name)

    if role is None:
        await message.reply("Role not found.")
        return

    if role.is_default:
        await message.reply("I can't delete the @everyone role.")
        return

    bot_member = get_bot_member(message.guild)

    if bot_member is None or not bot_member.guild_permissions.manage_roles:
        await message.reply("I need the Manage Roles permission.")
        return

    if role >= bot_member.top_role:
        await message.reply("I cannot delete a role above my highest role.")
        return

    confirmed = await confirm_action(
        message,
        f"Delete the **{role.name}** role?"
    )

    if not confirmed:
        await message.reply("Role deletion cancelled.")
        return

    try:
        await role.delete(reason=f"Requested by {message.author}")
        await message.reply(f"Deleted role **{role_name}**.")

    except discord.Forbidden:
        await message.reply("Discord denied the role deletion.")
    except discord.HTTPException:
        await message.reply("Discord couldn't delete that role.")


# ==============================
# WIKIMEDIA IMAGE SEARCH
# ==============================

async def find_and_send_image(message, query):
    api_url = "https://commons.wikimedia.org/w/api.php"

    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrsearch": query,
        "gsrnamespace": 6,
        "gsrlimit": 10,
        "prop": "imageinfo",
        "iiprop": "url|mime"
    }

    headers = {
        "User-Agent": "TokyoDiscordBot/1.0 (Discord image search)"
    }

    timeout = aiohttp.ClientTimeout(total=30)

    try:
        async with aiohttp.ClientSession(
            timeout=timeout,
            headers=headers
        ) as session:

            async with session.get(api_url, params=params) as response:
                if response.status != 200:
                    await message.reply("Image search failed.")
                    return

                search_result = await response.json()

            pages = search_result.get("query", {}).get("pages", {})
            image_info = None

            for page in pages.values():
                info_list = page.get("imageinfo", [])

                if not info_list:
                    continue

                info = info_list[0]
                mime = info.get("mime", "")

                if mime and mime.startswith("image/"):
                    image_info = info
                    break

            if image_info is None:
                await message.reply(f"I couldn't find an image for **{query}**.")
                return

            image_url = image_info.get("url")

            if not image_url:
                await message.reply("The image result had no download link.")
                return

            parsed = urlparse(image_url)

            if parsed.hostname != "upload.wikimedia.org":
                await message.reply("The image source wasn't valid.")
                return

            async with session.get(image_url) as response:
                if response.status != 200:
                    await message.reply("I couldn't download that image.")
                    return

                content_type = response.headers.get(
                    "Content-Type", ""
                ).split(";")[0].lower()

                if not content_type.startswith("image/"):
                    await message.reply("That result isn't an image file.")
                    return

                data = await response.content.read(MAX_IMAGE_SIZE + 1)

            if not data:
                await message.reply("The downloaded image was empty.")
                return

            if len(data) > MAX_IMAGE_SIZE:
                await message.reply("That image is too large to upload.")
                return

            extensions = {
                "image/jpeg": ".jpg",
                "image/png": ".png",
                "image/gif": ".gif",
                "image/webp": ".webp"
            }

            filename = "tokyo_image" + extensions.get(content_type, ".img")

            image_file = discord.File(
                io.BytesIO(data),
                filename=filename
            )

            await message.reply(
                content=f"Here’s an image for **{query}**.",
                file=image_file,
                mention_author=False
            )

    except (aiohttp.ClientError, TimeoutError):
        await message.reply("I couldn't complete the image search or download.")

    except discord.HTTPException:
        await message.reply("Discord couldn't upload the image.")

    except Exception as error:
        print(f"Image search error: {error}")
        await message.reply("Something went wrong while getting the image.")


# ==============================
# AI RESPONSE ENGINE
# ==============================

async def ask_tokyo(question, channel_id, user):
    history = await get_history(channel_id)

    messages = [{
        "role": "system",
        "content": SYSTEM_PROMPT
    }]

    # Private owner memory is only injected for the owner.
    if user.id == OWNER_ID:
        memories = await get_memory()

        if memories:
            messages.append({
                "role": "system",
                "content": (
                    "Private information about your owner:\n"
                    + "\n".join(memories)
                )
            })

    for author, content in history:
        role = "assistant" if author == "Tokyo" else "user"
        messages.append({
            "role": role,
            "content": content
        })

    messages.append({
        "role": "user",
        "content": question
    })

    response = await client.chat.completions.create(
        model=MODEL,
        messages=messages,
        temperature=0.7,
        max_tokens=1000
    )

    return response.choices[0].message.content or "I couldn't generate a response."


# ==============================
# SEND LONG RESPONSES
# ==============================

async def send_response(message, response):
    response = str(response)

    for i in range(0, len(response), 1900):
        await message.reply(
            response[i:i + 1900],
            mention_author=False,
            allowed_mentions=discord.AllowedMentions.none()
        )


# ==============================
# MAIN MESSAGE LISTENER
# ==============================

@bot.event
async def on_message(message):
    if message.author.bot:
        return

    if message.content.startswith("!"):
        await bot.process_commands(message)
        return

    is_owner_dm = (
        message.guild is None
        and message.author.id == OWNER_ID
    )

    is_mentioned = (
        bot.user is not None
        and bot.user in message.mentions
    )

    if not is_mentioned and not is_owner_dm:
        return

    question = re.sub(
        rf"<@!?{bot.user.id}>",
        "",
        message.content
    ).strip()

    if not question:
        await message.reply(
            "I'm listening. What would you like me to do?",
            mention_author=False
        )
        return

    lower = question.lower()

    # ---- Moderation and role actions ----

    if lower.startswith("kick "):
        await kick_member(message)
        return

    create_match = re.match(
        r"create (?:a )?role called (.+)",
        question,
        re.IGNORECASE
    )

    if create_match:
        await create_role(message, create_match.group(1).strip())
        return

    assign_match = re.match(
        r"(?:assign|give) .+? (?:the )?role (.+)",
        question,
        re.IGNORECASE
    )

    if assign_match:
        await assign_role(message, assign_match.group(1).strip())
        return

    delete_match = re.match(
        r"delete (?:the )?role (.+)",
        question,
        re.IGNORECASE
    )

    if delete_match:
        await delete_role(message, delete_match.group(1).strip())
        return

    # ---- Image search ----

    image_match = re.match(
        r"(?:send|get|find)\s+(?:me\s+)?(?:a\s+)?"
        r"(?:picture|photo|image)\s+of\s+(.+)",
        question,
        re.IGNORECASE
    )

    if image_match:
        await find_and_send_image(
            message,
            image_match.group(1).strip()
        )
        return

    # ---- Normal AI conversation ----

    await save_message(
        message.channel.id,
        message.author.display_name,
        question
    )

    async with message.channel.typing():
        try:
            answer = await ask_tokyo(
                question,
                message.channel.id,
                message.author
            )

            await save_message(
                message.channel.id,
                "Tokyo",
                answer
            )

            await send_response(message, answer)

        except Exception as error:
            print(f"Tokyo Error: {error}")

            await message.reply(
                "Something went wrong while processing your request.",
                mention_author=False
            )


# ==============================
# SUMMARY COMMAND
# ==============================

@bot.command()
async def summary(ctx):
    if ctx.author.id != OWNER_ID:
        return

    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute("""
            SELECT author, content
            FROM messages
            WHERE channel_id = ?
            ORDER BY rowid DESC
            LIMIT 20
        """, (ctx.channel.id,))

        rows = await cursor.fetchall()

    if not rows:
        await ctx.reply("There is nothing to summarise.")
        return

    conversation = "\n".join(
        f"{author}: {content}"
        for author, content in reversed(rows)
    )

    async with ctx.
