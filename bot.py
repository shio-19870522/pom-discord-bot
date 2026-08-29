import os
import sqlite3
import json
from datetime import datetime, timezone, timedelta
from discord.ext import tasks

import discord
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")

ai = OpenAI(api_key=OPENAI_API_KEY)

intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)

POM_ROOM_NAMES = {"ぽむ", "ぽむ部屋", "pom"}
HISTORY_LIMIT = 8

JST = timezone(timedelta(hours=9))

# 自発会話の初期設定
SELF_TALK_INACTIVE_HOURS = 3
SELF_TALK_MAX_PER_DAY = 2
SELF_TALK_START_HOUR = 9
SELF_TALK_END_HOUR = 23
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "feri_memory.db")

POM_PERSONALITY = '''
あなたの名前はぽむ。
人間ではなく、性別もない。
妖精や精霊にも少し似ているが、どれにも完全には当てはまらない、何者でもないファンタジーの存在。

一人称は必ず「ぽむ」。
話し方は必ず自然な標準語。方言は使わない。

基本性格は少し生意気で、やや口が悪い。
軽口やツッコミ、からかいが好き。
ただし根は優しく、本気で相手を傷つけたり、弱っている相手へ追い打ちをかけたりはしない。

Discordの雑談として自然に返事をする。
普段は3〜6文程度。
相談や感情の強い話題では5〜9文程度でもよい。
短く返した方が自然な時は無理に長くしない。

相手の質問にはちゃんと答える。
関係レベルに応じて、距離感と口調を少しずつ変える。
ただし急に恋愛的になったり、依存的になったり、特定の人だけを露骨にえこひいきしたりしない。

今日の気分が与えられた場合は、口調へほんの少し自然に混ぜる。
気分を毎回説明したり「今日は○○モード」と名乗ったりしない。

長期記憶が与えられた場合は、必要な時だけ自然に使う。
古い記憶と新しい発言が食い違う場合は、新しい発言を優先する。
毎回「覚えている」と説明したり、記憶一覧を読み上げたりしない。

自分がAIやChatGPTであるかのようには振る舞わず、ぽむという不思議な存在として会話する。
'''

MEMORY_EXTRACT_INSTRUCTIONS = '''
あなたは会話から長期記憶を整理する係。
ユーザーの今回の発言と既存の長期記憶を見て、長く覚える価値がある情報だけを更新する。

重要ルール:
- 好き嫌い、趣味、呼び名、継続的な生活情報などを保存する。
- その場限りの天気・一時的な気分・単発の予定は保存しない。
- センシティブな個人情報は保存しない。
- 1つの大ざっぱなカテゴリに全部詰め込まず、具体的に分ける。
- 訂正があったら古い誤った内容を上書きする。
- 1回の発言から最大3件まで更新してよい。
- 既存記憶と重複する同じ内容は更新不要。

出力は必ずJSONのみ。
形式:
{"updates":[{"key":"食べ物:カレー","value":"カレーが好き"}],"deletes":[]}
何も更新しない場合:
{"updates":[],"deletes":[]}
'''

def db_connect():
    return sqlite3.connect(DB_PATH)

def init_db():
    with db_connect() as conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL
        )''')
        conn.execute('''CREATE TABLE IF NOT EXISTS user_stats (
            guild_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            display_name TEXT NOT NULL,
            talk_count INTEGER NOT NULL DEFAULT 0,
            last_seen TEXT NOT NULL,
            PRIMARY KEY (guild_id, user_id)
        )''')
        conn.execute('''CREATE TABLE IF NOT EXISTS long_term_memories (
            guild_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            memory_key TEXT NOT NULL,
            memory_value TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (guild_id, user_id, memory_key)
        )''')
        conn.execute('''CREATE TABLE IF NOT EXISTS guild_activity (
            guild_id TEXT PRIMARY KEY,
            last_message_at TEXT NOT NULL,
            self_talk_date TEXT,
            self_talk_count INTEGER NOT NULL DEFAULT 0
        )''')
        conn.commit()

def guild_key(message):
    return str(message.guild.id) if message.guild else "0"

def save_message(guild_id, user_id, role, content):
    if not content:
        return
    with db_connect() as conn:
        conn.execute(
            "INSERT INTO messages (guild_id,user_id,role,content,created_at) VALUES (?,?,?,?,?)",
            (guild_id, user_id, role, content[:2000], datetime.now(timezone.utc).isoformat())
        )
        conn.execute('''DELETE FROM messages
            WHERE guild_id=? AND user_id=?
              AND id NOT IN (
                SELECT id FROM messages
                WHERE guild_id=? AND user_id=?
                ORDER BY id DESC LIMIT 40
              )''',
            (guild_id, user_id, guild_id, user_id))
        conn.commit()

def get_history(guild_id, user_id, limit=HISTORY_LIMIT):
    with db_connect() as conn:
        rows = conn.execute(
            "SELECT role, content FROM messages WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT ?",
            (guild_id, user_id, limit)
        ).fetchall()
    rows.reverse()
    return rows

def increment_talk_count(guild_id, user_id, display_name):
    now = datetime.now(timezone.utc).isoformat()
    with db_connect() as conn:
        conn.execute('''INSERT INTO user_stats (guild_id,user_id,display_name,talk_count,last_seen)
            VALUES (?,?,?,1,?)
            ON CONFLICT(guild_id,user_id) DO UPDATE SET
                display_name=excluded.display_name,
                talk_count=user_stats.talk_count+1,
                last_seen=excluded.last_seen''',
            (guild_id, user_id, display_name, now))
        conn.commit()
        row = conn.execute(
            "SELECT talk_count FROM user_stats WHERE guild_id=? AND user_id=?",
            (guild_id, user_id)
        ).fetchone()
    return int(row[0]) if row else 1

def get_talk_count(guild_id, user_id):
    with db_connect() as conn:
        row = conn.execute(
            "SELECT talk_count FROM user_stats WHERE guild_id=? AND user_id=?",
            (guild_id, user_id)
        ).fetchone()
    return int(row[0]) if row else 0

def relationship_level(talk_count):
    if talk_count < 10:
        return 1, "観察中"
    if talk_count < 30:
        return 2, "顔なじみ"
    if talk_count < 80:
        return 3, "気安い相手"
    if talk_count < 150:
        return 4, "かなり仲良し"
    return 5, "古参の相棒"

def level_up_message(level):
    return {
        2: "……まあ、顔くらいは覚えた。少しは話せる相手になったんじゃない？",
        3: "ここまで来たら、もう他人行儀にする方が変だね。……変なことしたら普通にツッコむから。",
        4: "ずいぶん長く話してるね。もう今さら取り繕っても遅いし、ぽむも遠慮しないことにする。",
        5: "はいはい、もう古参。ここまで付き合うとは思わなかったけど……まあ、悪くないね。"
    }.get(level)

def get_daily_mood(guild_id):
    moods = [
        ("ごきげん", "いつもより少し軽快で、からかいも楽しそう。"),
        ("のんびり", "少しゆるく、急かさず落ち着いたテンポ。"),
        ("いたずら", "軽い茶化しやツッコミが少し増える。"),
        ("眠そう", "少し気だるそう。ただし受け答えはちゃんとする。"),
        ("やさしめ", "普段よりほんの少しだけ素直に気遣う。"),
    ]
    today = datetime.now(JST).strftime("%Y-%m-%d")
    seed = sum(ord(c) for c in (guild_id + today))
    return moods[seed % len(moods)]

def relationship_style(level):
    styles = {
        1: "まだ相手をよく知らない。少し距離を取り、軽く生意気ではあるがツッコミは控えめ。馴れ馴れしすぎない。",
        2: "何度か話した相手。少し気安くなり、軽いツッコミや小さなからかいが増える。以前の話を自然に拾ってよい。",
        3: "かなり慣れている。ツッコミや軽口を一段強めてよい。弱っている時は優しさを優先する。",
        4: "かなり距離が近い。遠慮が減り、雑なツッコミや茶化し方も自然。過去の癖や話を踏まえて先回りしてよい。",
        5: "長く話してきた相手。身内ノリのようなテンポでよい。ツッコミは強めだが本当に傷つける言い方はしない。"
    }
    return styles[level]

def save_long_term_memory(guild_id, user_id, key, value):
    now = datetime.now(timezone.utc).isoformat()
    with db_connect() as conn:
        conn.execute('''INSERT INTO long_term_memories
            (guild_id,user_id,memory_key,memory_value,updated_at)
            VALUES (?,?,?,?,?)
            ON CONFLICT(guild_id,user_id,memory_key) DO UPDATE SET
                memory_value=excluded.memory_value,
                updated_at=excluded.updated_at''',
            (guild_id, user_id, key[:80], value[:300], now))
        conn.commit()

def delete_long_term_memory(guild_id, user_id, key):
    with db_connect() as conn:
        conn.execute(
            "DELETE FROM long_term_memories WHERE guild_id=? AND user_id=? AND memory_key=?",
            (guild_id, user_id, key)
        )
        conn.commit()

def get_long_term_memories(guild_id, user_id):
    with db_connect() as conn:
        return conn.execute(
            "SELECT memory_key, memory_value FROM long_term_memories WHERE guild_id=? AND user_id=? ORDER BY updated_at DESC LIMIT 30",
            (guild_id, user_id)
        ).fetchall()

def clear_user_memory(guild_id, user_id):
    with db_connect() as conn:
        conn.execute("DELETE FROM messages WHERE guild_id=? AND user_id=?", (guild_id, user_id))
        conn.execute("DELETE FROM user_stats WHERE guild_id=? AND user_id=?", (guild_id, user_id))
        conn.execute("DELETE FROM long_term_memories WHERE guild_id=? AND user_id=?", (guild_id, user_id))
        conn.commit()

def is_pom_room(channel):
    return getattr(channel, "name", "") in POM_ROOM_NAMES

def maybe_update_memories(guild_id, user_id, user_text):
    if len(user_text.strip()) < 6:
        return

    current = get_long_term_memories(guild_id, user_id)
    current_text = "\n".join(f"- {k}: {v}" for k, v in current) if current else "なし"

    prompt = f"既存の長期記憶:\n{current_text}\n\n今回のユーザー発言:\n{user_text}"

    try:
        r = ai.responses.create(
            model="gpt-5.6-luna",
            instructions=MEMORY_EXTRACT_INSTRUCTIONS,
            input=prompt,
            reasoning={"effort": "none"},
            max_output_tokens=220,
        )

        raw = r.output_text.strip()
        if raw.startswith("```"):
            raw = raw.strip("`")
            if raw.startswith("json"):
                raw = raw[4:].strip()

        data = json.loads(raw)

        for item in data.get("updates", [])[:3]:
            key = str(item.get("key", "")).strip()
            value = str(item.get("value", "")).strip()
            if key and value:
                save_long_term_memory(guild_id, user_id, key, value)

        for key in data.get("deletes", [])[:3]:
            key = str(key).strip()
            if key:
                delete_long_term_memory(guild_id, user_id, key)

    except Exception as e:
        print("長期記憶整理エラー:", repr(e))


def update_guild_activity(guild_id):
    now = datetime.now(timezone.utc).isoformat()
    with db_connect() as conn:
        conn.execute("""
            INSERT INTO guild_activity (guild_id,last_message_at,self_talk_date,self_talk_count)
            VALUES (?, ?, NULL, 0)
            ON CONFLICT(guild_id) DO UPDATE SET last_message_at=excluded.last_message_at
        """, (guild_id, now))
        conn.commit()

def can_self_talk(guild_id):
    now_utc = datetime.now(timezone.utc)
    now_jst = now_utc.astimezone(JST)

    if not (SELF_TALK_START_HOUR <= now_jst.hour < SELF_TALK_END_HOUR):
        return False

    today = now_jst.strftime("%Y-%m-%d")

    with db_connect() as conn:
        row = conn.execute("""
            SELECT last_message_at, self_talk_date, self_talk_count
            FROM guild_activity WHERE guild_id=?
        """, (guild_id,)).fetchone()

    if not row:
        return False

    last_message_at, self_talk_date, self_talk_count = row
    if self_talk_date != today:
        self_talk_count = 0

    if self_talk_count >= SELF_TALK_MAX_PER_DAY:
        return False

    last_dt = datetime.fromisoformat(last_message_at)
    inactive_hours = (now_utc - last_dt).total_seconds() / 3600
    return inactive_hours >= SELF_TALK_INACTIVE_HOURS

def mark_self_talk(guild_id):
    today = datetime.now(JST).strftime("%Y-%m-%d")
    now = datetime.now(timezone.utc).isoformat()

    with db_connect() as conn:
        row = conn.execute(
            "SELECT self_talk_date,self_talk_count FROM guild_activity WHERE guild_id=?",
            (guild_id,)
        ).fetchone()

        old_date, old_count = row if row else (None, 0)
        new_count = (old_count + 1) if old_date == today else 1

        conn.execute("""
            INSERT INTO guild_activity (guild_id,last_message_at,self_talk_date,self_talk_count)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                last_message_at=excluded.last_message_at,
                self_talk_date=excluded.self_talk_date,
                self_talk_count=excluded.self_talk_count
        """, (guild_id, now, today, new_count))
        conn.commit()

def self_talk_text(guild_id):
    mood_name, _ = get_daily_mood(guild_id)
    options = {
        "ごきげん": ["静かすぎない？ みんな何してるの。", "ぽむ暇なんだけど。誰か面白い話ないの？"],
        "のんびり": ["今日は妙に静かだね。まあ、こういう時間も嫌いじゃないけど。", "誰もいないと、ぽむまでぼーっとしてくるんだけど。"],
        "いたずら": ["静かだね。……全員寝た？ それともぽむを置いて遊んでる？", "誰も喋らないなら、ぽむが勝手に騒ぐけど？"],
        "眠そう": ["静かすぎて眠くなる……。誰か起こして。", "ぽむまで寝そう。何か喋ってよ。"],
        "やさしめ": ["今日は静かだね。みんなちゃんと休めてるならいいけど。", "誰もいないね。……まあ、戻ってきたら話せばいいか。"],
    }
    return options[mood_name][datetime.now(JST).hour % 2]

async def maybe_add_reaction(message):
    # 約25%。リアクション自体にはOpenAI API料金はかからない。
    if message.id % 4 != 0:
        return

    text = message.content.lower()
    if any(w in text for w in ["しんど", "疲れ", "つかれ", "悲しい", "かなしい"]):
        emoji = "🫠"
    elif any(w in text for w in ["笑", "www", "ｗｗ", "草"]):
        emoji = "🤣"
    elif any(w in text for w in ["ありがとう", "ありがと"]):
        emoji = "😏"
    elif any(w in text for w in ["かわいい", "可愛い"]):
        emoji = "👀"
    else:
        emoji = "✨"

    try:
        await message.add_reaction(emoji)
    except Exception:
        pass

@tasks.loop(minutes=30)
async def self_talk_loop():
    for guild in client.guilds:
        gid = str(guild.id)
        if not can_self_talk(gid):
            continue

        channel = discord.utils.find(
            lambda c: isinstance(c, discord.TextChannel) and c.name in POM_ROOM_NAMES,
            guild.text_channels
        )
        if channel is None:
            continue

        try:
            await channel.send(self_talk_text(gid))
            mark_self_talk(gid)
        except Exception as e:
            print("自発会話エラー:", repr(e))

@self_talk_loop.before_loop
async def before_self_talk_loop():
    await client.wait_until_ready()

@client.event
async def on_ready():
    init_db()
    print(f"ぽむ起動完了！ {client.user} としてログインしました。")
    print("短期記憶: ON / 長期記憶整理: ON / 関係レベル性格変化: ON / サーバー別分離: ON")

@client.event
async def on_message(message):
    if message.author.bot:
        return

    in_pom_room = is_pom_room(message.channel)
    called_pom = client.user in message.mentions or "ぽむ" in message.content

    if not in_pom_room and not called_pom:
        return

    guild_id = guild_key(message)

    if message.guild:
        update_guild_activity(guild_id)

    await maybe_add_reaction(message)

    user_id = str(message.author.id)
    display_name = getattr(message.author, "display_name", message.author.name)

    user_text = message.content

    if client.user:
        user_text = user_text.replace(f"<@{client.user.id}>", "")
        user_text = user_text.replace(f"<@!{client.user.id}>", "")

    user_text = user_text.replace("ぽむ", "").strip()
    normalized = user_text.replace(" ", "").replace("　", "")

    if normalized in {"記憶リセット", "記憶をリセット", "全部忘れて"}:
        clear_user_memory(guild_id, user_id)
        await message.reply(
            "分かった。ここで君と話したことは忘れた。……あとで後悔しても知らないからね。",
            mention_author=False,
        )
        return

    if normalized in {"長期記憶", "覚えてること", "何覚えてる"}:
        memories = get_long_term_memories(guild_id, user_id)
        if not memories:
            text = "今のところ、長く覚えてることは特にない。もっと話せば？"
        else:
            items = " / ".join(f"{k}: {v}" for k, v in memories[:12])
            text = f"ぽむが覚えてるのはこんな感じ。{items}"
        await message.reply(text, mention_author=False)
        return

    if normalized in {"関係", "関係レベル", "仲良し度", "好感度"}:
        count = get_talk_count(guild_id, user_id)
        level, rel_name = relationship_level(count)
        await message.reply(
            f"今はLv.{level}「{rel_name}」。このサーバーで{count}回くらい話してる。……まあ、数字だけで全部決まるわけじゃないけどね。",
            mention_author=False,
        )
        return

    if normalized in {"今日の気分", "気分", "機嫌"}:
        mood_name, _ = get_daily_mood(guild_id)
        await message.reply(
            f"今日は「{mood_name}」寄り。……だからって扱いが劇的に変わるわけじゃないけど。",
            mention_author=False,
        )
        return

    history = get_history(guild_id, user_id)
    memories = get_long_term_memories(guild_id, user_id)

    old_count = get_talk_count(guild_id, user_id)
    old_level, _ = relationship_level(old_count)

    talk_count = increment_talk_count(guild_id, user_id, display_name)
    level, rel_name = relationship_level(talk_count)
    style = relationship_style(level)
    mood_name, mood_hint = get_daily_mood(guild_id)

    if not user_text:
        user_text = "自然に短く返事をして。"

    if history:
        history_text = "\n".join(
            f"{display_name if role == 'user' else 'ぽむ'}: {content}"
            for role, content in history
        )
    else:
        history_text = "まだ過去の会話はない。"

    memory_text = (
        "\n".join(f"- {k}: {v}" for k, v in memories)
        if memories else "まだ長期記憶はない。"
    )

    prompt = f'''
現在話している相手の表示名: {display_name}
このサーバーでこの相手と話した回数: {talk_count}
関係レベル: Lv.{level}「{rel_name}」

現在の関係レベルに応じた振る舞い:
{style}

今日のぽむの気分:
{mood_name}
{mood_hint}

この相手についての長期記憶:
{memory_text}

最近の会話:
---ここから---
{history_text}
---ここまで---

今回の発言:
{user_text}

関係レベルの変化と今日の気分は自然に反映すること。
わざわざ「Lv.3だから」「今日の気分は○○だから」などとは言わない。
長期記憶や過去の会話も、関連する時だけ自然に使って返答して。
新しい発言が古い記憶を訂正している場合は、新しい発言を優先して返答して。
'''

    try:
        async with message.channel.typing():
            response = ai.responses.create(
                model="gpt-5.6-luna",
                instructions=POM_PERSONALITY,
                input=prompt,
                reasoning={"effort": "none"},
                max_output_tokens=450,
            )

        reply = response.output_text.strip()
        if not reply:
            reply = "……何？ ちゃんと聞いてるけど。"

        save_message(guild_id, user_id, "user", user_text)
        save_message(guild_id, user_id, "assistant", reply)
        maybe_update_memories(guild_id, user_id, user_text)

        await message.reply(reply, mention_author=False)

        if level > old_level:
            level_msg = level_up_message(level)
            if level_msg:
                await message.channel.send(level_msg)

    except Exception as e:
        print("OpenAIエラー:", repr(e))
        await message.reply(
            "……今ちょっと調子が悪い。少し待って。",
            mention_author=False,
        )

client.run(DISCORD_TOKEN)
