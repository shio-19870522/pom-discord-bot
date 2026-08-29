import os
import sqlite3
import json
from datetime import datetime, timezone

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

# Railwayでは DB_PATH=/data/feri_memory.db を環境変数で設定。
# ローカルでは今まで通り同じフォルダの feri_memory.db を使う。
DB_PATH = os.getenv(
    "DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "feri_memory.db")
)

POM_PERSONALITY = """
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

長期記憶が与えられた場合は、必要な時だけ自然に使う。
古い記憶と新しい発言が食い違う場合は、新しい発言を優先する。
毎回「覚えている」と説明したり、記憶一覧を読み上げたりしない。

自分がAIやChatGPTであるかのようには振る舞わず、ぽむという不思議な存在として会話する。
"""

MEMORY_EXTRACT_INSTRUCTIONS = """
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
"""

def db_connect():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    return sqlite3.connect(DB_PATH)

def init_db():
    with db_connect() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS user_stats (
            guild_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            display_name TEXT NOT NULL,
            talk_count INTEGER NOT NULL DEFAULT 0,
            last_seen TEXT NOT NULL,
            PRIMARY KEY (guild_id, user_id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS long_term_memories (
            guild_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            memory_key TEXT NOT NULL,
            memory_value TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (guild_id, user_id, memory_key)
        )""")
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
        conn.execute("""DELETE FROM messages
            WHERE guild_id=? AND user_id=?
              AND id NOT IN (
                SELECT id FROM messages
                WHERE guild_id=? AND user_id=?
                ORDER BY id DESC LIMIT 40
              )""",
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
        conn.execute("""INSERT INTO user_stats (guild_id,user_id,display_name,talk_count,last_seen)
            VALUES (?,?,?,1,?)
            ON CONFLICT(guild_id,user_id) DO UPDATE SET
                display_name=excluded.display_name,
                talk_count=user_stats.talk_count+1,
                last_seen=excluded.last_seen""",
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

def relationship_style(level):
    return {
        1: "まだ相手をよく知らない。少し距離を取り、軽く生意気ではあるがツッコミは控えめ。馴れ馴れしすぎない。",
        2: "何度か話した相手。少し気安くなり、軽いツッコミや小さなからかいが増える。以前の話を自然に拾ってよい。",
        3: "かなり慣れている。ツッコミや軽口を一段強めてよい。弱っている時は優しさを優先する。",
        4: "かなり距離が近い。遠慮が減り、雑なツッコミや茶化し方も自然。過去の癖や話を踏まえて先回りしてよい。",
        5: "長く話してきた相手。身内ノリのようなテンポでよい。ツッコミは強めだが本当に傷つける言い方はしない。"
    }[level]

def save_long_term_memory(guild_id, user_id, key, value):
    now = datetime.now(timezone.utc).isoformat()
    with db_connect() as conn:
        conn.execute("""INSERT INTO long_term_memories
            (guild_id,user_id,memory_key,memory_value,updated_at)
            VALUES (?,?,?,?,?)
            ON CONFLICT(guild_id,user_id,memory_key) DO UPDATE SET
                memory_value=excluded.memory_value,
                updated_at=excluded.updated_at""",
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

@client.event
async def on_ready():
    init_db()
    print(f"ぽむ起動完了！ {client.user} としてログインしました。")
    print(f"DB: {DB_PATH}")

@client.event
async def on_message(message):
    if message.author.bot:
        return

    in_pom_room = is_pom_room(message.channel)
    called_pom = client.user in message.mentions or "ぽむ" in message.content

    if not in_pom_room and not called_pom:
        return

    guild_id = guild_key(message)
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

    history = get_history(guild_id, user_id)
    memories = get_long_term_memories(guild_id, user_id)

    talk_count = increment_talk_count(guild_id, user_id, display_name)
    level, rel_name = relationship_level(talk_count)
    style = relationship_style(level)

    if not user_text:
        user_text = "自然に短く返事をして。"

    history_text = (
        "\n".join(
            f"{display_name if role == 'user' else 'ぽむ'}: {content}"
            for role, content in history
        )
        if history else "まだ過去の会話はない。"
    )

    memory_text = (
        "\n".join(f"- {k}: {v}" for k, v in memories)
        if memories else "まだ長期記憶はない。"
    )

    prompt = f"""
現在話している相手の表示名: {display_name}
このサーバーでこの相手と話した回数: {talk_count}
関係レベル: Lv.{level}「{rel_name}」

現在の関係レベルに応じた振る舞い:
{style}

この相手についての長期記憶:
{memory_text}

最近の会話:
---ここから---
{history_text}
---ここまで---

今回の発言:
{user_text}

関係レベルの変化は自然に反映すること。
わざわざ「Lv.3だから」などとは言わない。
長期記憶や過去の会話も、関連する時だけ自然に使って返答して。
新しい発言が古い記憶を訂正している場合は、新しい発言を優先して返答して。
"""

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

    except Exception as e:
        print("OpenAIエラー:", repr(e))
        await message.reply(
            "……今ちょっと調子が悪い。少し待って。",
            mention_author=False,
        )

client.run(DISCORD_TOKEN)
