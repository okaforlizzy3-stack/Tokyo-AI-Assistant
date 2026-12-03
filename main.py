import os
import re
import discord
import aiosqlite

from groq import AsyncGroq
from discord.ext import commands
from datetime import datetime, timezone


# ==============================
# CONFIGURATION
# ==============================

TOKEN = os.environ["DISCORD_TOKEN"]
OWNER_ID = int(os.environ["OWNER_ID"])
API_KEY = os.environ["GROQ_API_KEY"]

MODEL = "openai/gpt-oss-120b"

DB_NAME = "tokyo.db"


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
intents.guild_messages = True
intents.dm_messages = True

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

        await db.execute(
            """
            INSERT INTO messages
            (channel_id, author, content, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                channel_id,
                author,
                content,
                datetime.now(timezone.utc).isoformat()
            )
        )

        await db.commit()


async def get_history(channel_id):

    async with aiosqlite.connect(DB_NAME) as db:

        cursor = await db.execute(
            """
            SELECT author, content
            FROM messages
            WHERE channel_id = ?
            ORDER BY rowid DESC
            LIMIT 12
            """,
            (channel_id,)
        )

        rows = await cursor.fetchall()

    rows.reverse()

    return rows


# ==============================
# PERSONAL MEMORY
# ==============================

async def get_memory():

    async with aiosqlite.connect(DB_NAME) as db:

        cursor = await db.execute(
            "SELECT content FROM memory ORDER BY id DESC"
        )

        rows = await cursor.fetchall()

    return [row[0] for row in rows]


@bot.command()
async def remember(ctx, *, information):

    if ctx.author.id != OWNER_ID:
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

    if ctx.author.id != OWNER_ID:
        return

    memories = await get_memory()

    if not memories:
        await ctx.reply("My memory is currently empty.")
        return

    result = "\n".join(
        f"• {item}" for item in memories[-20:]
    )

    await ctx.reply(
        f"**Tokyo's Memory**\n{result}"
    )


# ==============================
# AI RESPONSE ENGINE
# ==============================

async def ask_tokyo(question, channel_id, user):

    history = await get_history(channel_id)

    messages = [
        {
            "role": "system",
            "content": SYSTEM_PROMPT
        }
    ]

    # Only inject private owner memory
    # into the owner's conversations.

    if user.id == OWNER_ID:

        memories = await get_memory()

        if memories:

            messages.append({
                "role": "system",
                "content": (
                    "Private information about your owner:\n"
                    + "\n".join(memories[-20:])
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

    answer = response.choices[0].message.content

    return answer or "I couldn't generate a response."


# ==============================
# SEND LONG RESPONSES
# ==============================

async def send_response(message, response):

    response = str(response)

    chunks = [
        response[i:i + 1900]
        for i in range(0, len(response), 1900)
    ]

    for chunk in chunks:

        await message.reply(
            chunk,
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

    # Allow prefix commands.

    if message.content.startswith("!"):
        await bot.process_commands(message)
        return

    # Respond to the owner in DMs.

    is_owner_dm = (
        message.guild is None
        and message.author.id == OWNER_ID
    )

    # Respond to mentions in EVERY server.

    is_mentioned = (
        bot.user is not None
        and bot.user in message.mentions
    )

    if not is_mentioned and not is_owner_dm:
        return

    # Remove Tokyo's mention from the question.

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

    # Save user's message.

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
# CONVERSATION SUMMARY
# ==============================

@bot.command()
async def summary(ctx):

    if ctx.author.id != OWNER_ID:
        return

    async with aiosqlite.connect(DB_NAME) as db:

        cursor = await db.execute(
            """
            SELECT author, content
            FROM messages
            WHERE channel_id = ?
            ORDER BY rowid DESC
            LIMIT 20
            """,
            (ctx.channel.id,)
        )

        rows = await cursor.fetchall()

    if not rows:

        await ctx.reply("There is nothing to summarise.")
        return

    conversation = "\n".join(
        f"{author}: {content}"
        for author, content in reversed(rows)
    )

    async with ctx.channel.typing():

        result = await client.chat.completions.create(
            model=MODEL,
            messages=[
                {
                    "role": "system",
                    "content": "Summarise conversations clearly."
                },
                {
                    "role": "user",
                    "content": conversation
                }
            ],
            max_tokens=700
        )

    await ctx.reply(
        result.choices[0].message.content
    )


# ==============================
# CLEAR CONVERSATION
# ==============================

@bot.command()
async def clear(ctx):

    if ctx.author.id != OWNER_ID:
        return

    async with aiosqlite.connect(DB_NAME) as db:

        await db.execute(
            "DELETE FROM messages WHERE channel_id = ?",
            (ctx.channel.id,)
        )

        await db.commit()

    await ctx.reply(
        "Conversation history cleared."
    )


# ==============================
# HELP COMMAND
# ==============================

@bot.command()
async def help(ctx):

    help_text = """
**TOKYO AI ASSISTANT**

Mention me to interact with my AI.

**Examples**
• @Tokyo Explain quantum physics
• @Tokyo Translate this into Korean
• @Tokyo Write a Python program
• @Tokyo Summarise this discussion
• @Tokyo Help me brainstorm business ideas
• @Tokyo Explain this mathematics problem

**Commands**

`!help` - Display commands
`!summary` - Summarise channel conversation
`!remember <text>` - Save private memory (owner)
`!memory` - View saved memory (owner)
`!clear` - Clear channel conversation history (owner)

Just tag me and talk naturally.
"""

    await ctx.reply(help_text)


# ==============================
# STARTUP
# ==============================

@bot.event
async def on_ready():

    await initialize_database()

    print("--------------------------------")
    print(f"Tokyo is online as {bot.user}")
    print(f"Connected to {len(bot.guilds)} servers")
    print("--------------------------------")


bot.run(TOKEN)
