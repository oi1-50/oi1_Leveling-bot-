import os
import re
import sqlite3
import time

import discord
from discord import app_commands
from discord.ext import tasks

TOKEN = os.getenv("DISCORD_TOKEN")

WORDS_PER_EXP = 2
SECONDS_PER_EXP = 2 
EXP_PER_LEVEL = 100 
PREFIX_RE = re.compile(r"^(Lv\d+\|)+")

db = sqlite3.connect(os.path.join(os.path.dirname(os.path.abspath(__file__)), "levels.db"))
db.execute("""CREATE TABLE IF NOT EXISTS users(
    guild_id INTEGER, user_id INTEGER,
    messages INTEGER DEFAULT 0, words INTEGER DEFAULT 0, voice INTEGER DEFAULT 0,
    PRIMARY KEY(guild_id, user_id))""")
db.commit()

TOTAL_EXP = f"(words / {WORDS_PER_EXP} + voice / {SECONDS_PER_EXP})"


def add_stats(member, messages=0, words=0, voice=0):
    db.execute("""INSERT INTO users VALUES(?,?,?,?,?)
        ON CONFLICT(guild_id, user_id) DO UPDATE SET
        messages = messages + excluded.messages,
        words = words + excluded.words,
        voice = voice + excluded.voice""",
               (member.guild.id, member.id, messages, words, voice))
    db.commit()


def get_level(member):
    row = db.execute(f"SELECT {TOTAL_EXP} FROM users WHERE guild_id=? AND user_id=?",
                     (member.guild.id, member.id)).fetchone()
    return (row[0] if row else 0) // EXP_PER_LEVEL


async def update_nick(member):
    """닉네임을 'Lv3|닉네임' 형식으로 맞춤"""
    prefix = f"Lv{get_level(member)}|"
    base = PREFIX_RE.sub("", member.display_name)
    nick = (prefix + base[:32 - len(prefix)]).strip()  # 디스코드 닉네임은 최대 32자
    if nick == member.display_name:
        return
    try:
        await member.edit(nick=nick)
    except discord.HTTPException:
        pass  # 서버 주인이나 봇보다 역할이 높은 사람은 변경 불가


voice_sessions = {}  # (서버ID, 유저ID) -> 마지막으로 정산한 시각


def in_voice(member, state):
    # 잠수(AFK) 채널은 제외
    return (not member.bot and state is not None and state.channel is not None
            and state.channel != member.guild.afk_channel)


def settle(member):
    """지난 정산 이후의 통화 시간을 저장"""
    key = (member.guild.id, member.id)
    if key not in voice_sessions:
        return
    seconds = int(time.monotonic() - voice_sessions[key])
    if seconds > 0:
        voice_sessions[key] += seconds
        add_stats(member, voice=seconds)


class LevelBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        await self.tree.sync()
        voice_loop.start()


bot = LevelBot()


@tasks.loop(seconds=10)
async def voice_loop():
    for guild_id, user_id in list(voice_sessions):
        guild = bot.get_guild(guild_id)
        member = guild and guild.get_member(user_id)
        if member:
            settle(member)
            await update_nick(member)


@voice_loop.before_loop
async def before_voice_loop():
    await bot.wait_until_ready()


@bot.event
async def on_ready():
    voice_sessions.clear()
    for guild in bot.guilds:
        for channel in guild.voice_channels + guild.stage_channels:
            for member in channel.members:
                if in_voice(member, member.voice):
                    voice_sessions[(guild.id, member.id)] = time.monotonic()
    print(f"{bot.user} 로그인 완료")


@bot.event
async def on_voice_state_update(member, before, after):
    key = (member.guild.id, member.id)
    if in_voice(member, after):
        voice_sessions.setdefault(key, time.monotonic())
    elif key in voice_sessions:
        settle(member)
        del voice_sessions[key]
        await update_nick(member)


@bot.event
async def on_message(message):
    if message.author.bot or not isinstance(message.author, discord.Member):
        return
    words = len(message.content.split())
    if words:
        add_stats(message.author, messages=1, words=words)
        await update_nick(message.author)


@bot.tree.command(name="리더보드", description="채팅, 통화량, 총 레벨 순위를 보여줍니다")
@app_commands.guild_only()
async def leaderboard(interaction: discord.Interaction):
    for guild_id, user_id in list(voice_sessions):
        member = interaction.guild.get_member(user_id)
        if guild_id == interaction.guild.id and member:
            settle(member)

    def ranking(column, order, formatter):
        rows = db.execute(
            f"SELECT user_id, {column} FROM users WHERE guild_id=? AND {order} > 0 "
            f"ORDER BY {order} DESC LIMIT 10", (interaction.guild.id,)).fetchall()
        lines = [f"**{i}.** <@{uid}> · {formatter(value)}"
                 for i, (uid, value) in enumerate(rows, 1)]
        return "\n".join(lines) or "아직 기록이 없어요."

    def voice_text(sec):
        return f"{sec // 3600}시간 {sec % 3600 // 60}분 {sec % 60}초"

    embed = discord.Embed(title="🏆 리더보드", color=discord.Color.gold())
    embed.add_field(name="💬 채팅 수", inline=False,
                    value=ranking("messages", "messages", lambda v: f"{v}회"))
    embed.add_field(name="🎙️ 통화량", inline=False,
                    value=ranking("voice", "voice", voice_text))
    embed.add_field(name="⭐ 총 레벨", inline=False,
                    value=ranking(TOTAL_EXP, TOTAL_EXP,
                                  lambda v: f"Lv{v // EXP_PER_LEVEL} ({v}exp)"))
    await interaction.response.send_message(embed=embed)


if not TOKEN:
    raise SystemExit("DISCORD_TOKEN 환경변수를 설정해 주세요.")
bot.run(TOKEN)
