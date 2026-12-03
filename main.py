import os
import discord
import aiosqlite
from groq import AsyncGroq
from discord.ext import commands
from datetime import datetime, timezone

TOKEN = os.environ["DISCORD_TOKEN"]
OWNER_ID = int(os.environ["OWNER_ID"])
API_KEY = os.environ["GROQ_API_KEY"]

CHANNEL_IDS = [
    int(x) for x in os.getenv("MONITORED_CHANNELS", "").split(",") if x.strip()
]

ai = AsyncGroq(api_key=API_KEY)

intents = discord.Intents.default()
intents.message_content = True
intents.guild_messages = True
intents.dm_messages = True

bot = commands.Bot(command_prefix="!", intents=intents)

SYSTEM = """
You are Tokyo, a personal AI assistant.
Your owner's name is ToKyo.

Personality:
- Intelligent, calm and conversational.
- Honest and helpful.
- Remember relevant conversation context.
- Avoid robotic replies.
- Address your owner as ToKyo.
"""

async def setup_database():
    async with aiosqlite.connect("tokyo.db") as db:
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


@bot.event
async def on_ready():
    await setup_database()
    await bot.tree.sync()
    print(f"Tokyo is online as {bot.user}")


@bot.event
async def on_message(message):
    if message.author.bot:
        return

    # Record messages only in approved channels.
    if message.guild and message.channel.id in CHANNEL_IDS:
        async with aiosqlite.connect("tokyo.db") as db:
            await db.execute(
                "INSERT INTO messages VALUES (?, ?, ?, ?)",
                (
                    message.channel.id,
                    str(message.author),
                    message.content[:2000],
                    message.created_at.isoformat()
                )
            )
            await db.commit()

    # Only the owner can use the personal AI.
    if message.author.id != OWNER_ID:
        return

    if isinstance(message.channel, discord.DMChannel):
        if message.content.startswith("!"):
            await bot.process_commands(message)
            return

        async with aiosqlite.connect("tokyo.db") as db:
            cursor = await db.execute(
                "SELECT content FROM memory ORDER BY id DESC LIMIT 10"
            )
            memories = await cursor.fetchall()

        context = [
            {"role": "system", "content": SYSTEM}
        ]

        for item in memories:
            context.append({
                "role": "system",
                "content": "Remembered information: " + item[0]
            })

        context.append({
            "role": "user",
            "content": message.content
        })

        async with message.channel.typing():
            try:
                response = await ai.chat.completions.create(
                    model="llama-3.3-70b-versatile",
                    messages=context
                )
                await message.reply(
                    response.choices[0].message.content[:1900]
                )
            except Exception as error:
                await message.reply("I'm having trouble connecting to my AI engine.")
                print(error)

    await bot.process_commands(message)


@bot.command()
async def remember(ctx, *, information):
    if ctx.author.id != OWNER_ID:
        return

    async with aiosqlite.connect("tokyo.db") as db:
        await db.execute(
            "INSERT INTO memory(content) VALUES (?)",
            (information,)
        )
        await db.commit()

    await ctx.reply("I'll keep that in memory, ToKyo.")


@bot.command()
async def memory(ctx):
    if ctx.author.id != OWNER_ID:
        return

    async with aiosqlite.connect("tokyo.db") as db:
        cursor = await db.execute(
            "SELECT id, content FROM memory ORDER BY id DESC LIMIT 10"
        )
        rows = await cursor.fetchall()

    if not rows:
        await ctx.reply("My memory is currently empty, ToKyo.")
        return

    result = "\n".join(f"{i}. {content}" for i, content in rows)
    await ctx.reply(result[:1900])

@bot.command()
async def summary(ctx):
    if ctx.author.id != OWNER_ID:
        return

    async with aiosqlite.connect("tokyo.db") as db:
        cursor = await db.execute(
            "SELECT author, content FROM messages ORDER BY rowid DESC LIMIT 20"
        )
        rows = await cursor.fetchall()

    if not rows:
        await ctx.reply("No conversation history yet, ToKyo.")
        return

    conversation = "\n".join(
        f"{author}: {content}" for author, content in reversed(rows)
    )

    await ctx.reply(conversation[:1900])


bot.run(TOKEN)
