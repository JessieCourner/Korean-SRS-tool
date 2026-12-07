import base64
import json
import re
import random
import sqlite3
import time
from html import escape
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
except ImportError:
    psycopg2 = None
    RealDictCursor = None


APP_DIR = Path(__file__).resolve().parent
# Resolve the database and lesson packs beside this script.  Streamlit Cloud
# can start the script with a working directory different from the repository
# root; relative paths then silently skipped the seed files and left an old
# database's card text on screen.
DB_PATH = APP_DIR / "korean_bunpro.db"
try:
    SUPABASE_DB_URL = st.secrets.get("SUPABASE_DB_URL", "")
except Exception:
    SUPABASE_DB_URL = ""


class CompatRow(dict):
    """A dict row that also supports SQLite-style numeric indexing."""
    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


def postgres_sql(sql):
    sql = sql.replace("INSERT OR IGNORE INTO", "INSERT INTO")
    sql = sql.replace("INSERT OR REPLACE INTO settings", "INSERT INTO settings")
    sql = sql.replace("id INTEGER PRIMARY KEY AUTOINCREMENT", "id BIGSERIAL PRIMARY KEY")
    sql = sql.replace("AUTOINCREMENT", "")
    sql = sql.replace("?", "%s")
    if "INSERT INTO settings" in sql and "ON CONFLICT" not in sql:
        sql = sql.rstrip().rstrip(';') + " ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value"
    elif "INSERT INTO" in sql and "ON CONFLICT" not in sql and "INSERT OR" not in sql:
        # INSERT OR IGNORE was normalized above; this marker is added by the
        # cursor for those statements so ordinary inserts remain unchanged.
        pass
    return sql


class PostgresCursor:
    def __init__(self, connection):
        self.connection = connection
        self.cursor = connection.raw.cursor(cursor_factory=RealDictCursor)
        connection._open_cursors.add(self)
        self.ignore_conflict = False

    def execute(self, sql, params=()):
        self.ignore_conflict = "INSERT OR IGNORE INTO" in sql
        transformed = postgres_sql(sql)
        if self.ignore_conflict and "ON CONFLICT" not in transformed:
            transformed = transformed.rstrip().rstrip(';') + " ON CONFLICT DO NOTHING"
        if transformed.lstrip().upper().startswith("PRAGMA TABLE_INFO"):
            table = re.search(r"PRAGMA TABLE_INFO\(([^)]+)\)", transformed, re.I).group(1).strip()
            transformed = "SELECT ordinal_position AS cid, column_name AS name FROM information_schema.columns WHERE table_schema='public' AND table_name=%s ORDER BY ordinal_position"
            params = (table,)
        try:
            self.cursor.execute(transformed, params)
        except Exception:
            # A failed PostgreSQL statement aborts the whole transaction.  If
            # the same Streamlit session reuses its connection, roll it back
            # immediately so the next button click can still work.
            self.connection.raw.rollback()
            raise
        # Bootstrap runs a deliberately large, single migration transaction
        # (all lesson/card packs must be synchronized together).  Mark the
        # connection as active after every successful statement so the
        # liveness guard cannot mistake that long transaction for an idle
        # socket and reconnect halfway through it.  Reconnecting there would
        # roll back the first lessons and make verify_live_card_content report
        # a misleading card_missing error.
        self.connection.last_used = time.monotonic()
        return self

    def executescript(self, sql):
        self.cursor.execute(postgres_sql(sql))
        return self

    def fetchone(self):
        try:
            row = self.cursor.fetchone()
            return CompatRow(row) if row is not None else None
        finally:
            self.close()

    def fetchall(self):
        try:
            return [CompatRow(row) for row in self.cursor.fetchall()]
        finally:
            self.close()

    @property
    def rowcount(self):
        value = self.cursor.rowcount
        self.close()
        return value

    @property
    def lastrowid(self):
        try:
            self.cursor.execute("SELECT LASTVAL() AS id")
            return self.cursor.fetchone()["id"]
        finally:
            self.close()

    def close(self):
        if not self.cursor.closed:
            self.cursor.close()
        self.connection._open_cursors.discard(self)


class PostgresConnection:
    def __init__(self, url):
        # Bootstrap serialization below uses nonblocking database lock retries
        # so a startup session is not canceled while waiting for another one.
        self.url = url
        self._connect()
        self._open_cursors = set()

    def _connect(self):
        # Allow a cold-start schema/content sync to finish. The prior
        # 60-second timeout canceled a session while it waited for the
        # transaction-scoped startup lock.
        connect_options = "-c statement_timeout=300000 -c lock_timeout=300000"
        self.raw = psycopg2.connect(self.url, connect_timeout=15, options=connect_options) if "sslmode=" in self.url else psycopg2.connect(self.url, sslmode="require", connect_timeout=15, options=connect_options)
        self.last_used = time.monotonic()

    def ensure_alive(self):
        # Mobile browsers can suspend the Streamlit websocket while the phone
        # is locked.  Reopen an idle PostgreSQL socket before the next query.
        if getattr(self.raw, "closed", 1) or time.monotonic() - self.last_used > 45:
            try:
                self.raw.close()
            except Exception:
                pass
            self._connect()

    def execute(self, sql, params=()):
        self.ensure_alive()
        return PostgresCursor(self).execute(sql, params)

    def executescript(self, sql):
        self.ensure_alive()
        return PostgresCursor(self).executescript(sql)

    def commit(self):
        self.raw.commit()
        self.last_used = time.monotonic()
        for cursor in list(self._open_cursors):
            cursor.close()

    def close(self):
        # Keep one network connection per Streamlit browser session, but do
        # finish the current PostgreSQL transaction when a helper is done.
        # psycopg2 otherwise leaves a read transaction open after SELECT;
        # that idle transaction holds an AccessShareLock and can make a later
        # one-time ALTER TABLE migration wait until Supabase cancels it.
        if getattr(self.raw, "closed", 1):
            return None
        try:
            self.raw.commit()
        except Exception:
            # A failed statement leaves PostgreSQL in an aborted transaction.
            # Release it before the persistent session is reused.
            self.raw.rollback()
        self.last_used = time.monotonic()


def is_postgres_connection(connection):
    """Recognize cached connections even after Streamlit reloads this module."""
    return hasattr(connection, "raw") and hasattr(connection, "commit")
BTS_ASSET_DIR = APP_DIR / "bts_chibi"
SEED_PATH = APP_DIR / "unit2_lessons_26_33.json"
EXTENDED_SEED_PATHS = [APP_DIR / name for name in (
    "unit0_1_lessons_0_25.json",
    "unit2_lessons_34_50.json",
    "unit3_lessons_51_75.json",
    "unit4_lessons_76_100.json",
    "unit5_lessons_101_116.json",
    "unit5_lessons_117_125.json",
    "unit6_lessons_126_133.json",
    "unit6_lessons_134_150.json",
    "unit7_lessons_151_175.json",
    "unit8_lessons_176_200.json",
    "unit9_lessons_201_208.json",
)]
# Lessons whose main teaching goal is a set of lexical items. Their cards
# must not collapse into one repeated answer; each card must ask for a
# different target word or lexical expression.
VOCABULARY_LESSON_NUMBERS = frozenset({11, 12, 25, 34, 59, 60, 79, 101, 130, 134, 135, 151, 152})
# A complete card answer must include the lexical stem and the grammar. These
# grammar-only tails appeared in older deployed databases when the blank was
# placed too late in the sentence. Keep this guard close to the seed validator
# so a future content edit cannot reintroduce that regression.
INCOMPLETE_GRAMMAR_TAILS = frozenset({
    "것 같아", "것 같아요", "것 같다", "것 같았어", "것 같았어요",
    "것 같을 거야", "거예요", "거야", "수 있도록", "수 없도록",
    "채로", "거라니까", "말이야", "말이지", "라고 했어요",
    "뻔 했어요", "뻔했어요", "만해요", "만한", "리가 없어요",
    "걸까 싶어요", "중이오니",
    "듯하다", "듯해", "듯해요", "요",
    # Split tails found in the second full-span audit.  These must not be
    # accepted as an answer when the lexical predicate is still before the
    # blank (for example, 보존하지 ___ -> 보존하지 않으면).
    "않으면", "않았으면 좋겠다", "않을까 봐", "고프니까",
    "않은 경우", "않기에 말이지", "아닐까 싶어요", "않기 마련이에요",
    "않는단다", "않았단다",
})
# Bunpro-style review ladder. The level is the current consecutive-correct
# streak. Each submitted answer is graded once; there is no local attempt
# counter and a failed card is not held on screen for another try.
BUNPRO_INTERVALS = {
    0: timedelta(hours=4), 1: timedelta(hours=8), 2: timedelta(days=1),
    3: timedelta(days=2), 4: timedelta(days=4), 5: timedelta(days=8),
    6: timedelta(days=12), 7: timedelta(days=24), 8: timedelta(days=48),
    9: timedelta(days=96), 10: timedelta(days=176),
}
SRS_MAX_LEVEL = 11
UNIT_INFO = {
    0: ("Learn How to Read Korean", "Lessons 1–3", "completed"),
    1: ("Basic Korean Grammar", "Lessons 1–25", "completed"),
    2: ("Lower-Intermediate Korean Grammar", "Lessons 26–50", "current"),
    3: ("Intermediate Korean Grammar", "Lessons 51–75", "locked"),
    4: ("Upper-Intermediate Korean Grammar", "Lessons 76–100", "locked"),
    5: ("Lower-Advanced Korean Grammar", "Lessons 101–125", "locked"),
    6: ("Advanced Korean Grammar", "Lessons 126–150", "locked"),
    7: ("Upper-Advanced Korean Grammar", "Lessons 151–175", "locked"),
    8: ("Near-Expert Korean Grammar", "Lessons 176–200", "locked"),
    9: ("Expert Korean Grammar", "Lessons 201–208", "locked"),
}
HTSK_GROUPS = {
    2: [("Lessons 26–33", "https://www.howtostudykorean.com/unit-2-lower-intermediate-korean-grammar/unit-2-lessons-26-33/"), ("Lessons 34–41", "https://www.howtostudykorean.com/unit-2-lower-intermediate-korean-grammar/unit-2-lessons-34-41/"), ("Lessons 42–50", "https://www.howtostudykorean.com/unit-2-lower-intermediate-korean-grammar/unit-2-lessons-42-50/")],
    3: [("Lessons 51–58", "https://www.howtostudykorean.com/unit-3-intermediate-korean-grammar/unit-3-lessons-51-58/"), ("Lessons 59–66", "https://www.howtostudykorean.com/unit-3-intermediate-korean-grammar/unit-3-lessons-59-66/"), ("Lessons 67–75", "https://www.howtostudykorean.com/unit-3-intermediate-korean-grammar/unit-3-lessons-67-75/")],
    4: [("Lessons 76–83", "https://www.howtostudykorean.com/upper-intermediate-korean-grammar/unit-4-lessons-76-83/"), ("Lessons 84–91", "https://www.howtostudykorean.com/upper-intermediate-korean-grammar/unit-4-lessons-84-91/"), ("Lessons 92–100", "https://www.howtostudykorean.com/upper-intermediate-korean-grammar/unit-4-lessons-92-100/")],
    5: [("Lessons 101–108", "https://www.howtostudykorean.com/unit-5/lessons-101-108/"), ("Lessons 109–116", "https://www.howtostudykorean.com/unit-5/lessons-109-116/"), ("Lessons 117–125", "https://www.howtostudykorean.com/unit-5/lessons-117-125/")],
    6: [("Lessons 126–133", "https://www.howtostudykorean.com/unit-6/lessons-126-133/"), ("Lessons 134–141", "https://www.howtostudykorean.com/unit-6/lessons-134-141/"), ("Lessons 142–150", "https://www.howtostudykorean.com/unit-6/lessons-142-150/")],
    7: [("Lessons 151–158", "https://www.howtostudykorean.com/unit-7/lessons-151-158/"), ("Lessons 159–166", "https://www.howtostudykorean.com/unit-7/lessons-159-166/"), ("Lessons 167–175", "https://www.howtostudykorean.com/unit-7/lessons-167-175/")],
    8: [("Lessons 176–183", "https://www.howtostudykorean.com/unit-8/lessons-176-183/"), ("Lessons 184–191", "https://www.howtostudykorean.com/unit-8/lessons-184-191/"), ("Lessons 192–200", "https://www.howtostudykorean.com/unit-8/lessons-192-200/")],
    9: [("Lessons 201–208", "https://www.howtostudykorean.com/unit-9/lessons-201-208/")],
}

# Each lesson's shortened HTSK guide is embedded in its unit JSON record.
FRAME_STYLES = {
    "frame_sakura": {
        "border": "#efb8d6",
        "background": "#fff7fc",
        "accent": "#ef8fbb",
        "decor": "🌸",
        "label": "Sakura petals",
    },
    "frame_cloud": {
        "border": "#b9d9ed",
        "background": "#f5fbff",
        "accent": "#77bdda",
        "decor": "☁️",
        "label": "Cloudy sky",
    },
    "frame_hearts": {
        "border": "#f2a9c4",
        "background": "#fff4f8",
        "accent": "#ed6f9e",
        "decor": "💗",
        "label": "Heart confetti",
    },
    "frame_rainbow": {
        "border": "#c4a8ed",
        "background": "#fff9f2",
        "accent": "#a27be0",
        "decor": "🌈",
        "label": "Rainbow ribbon",
    },
    "frame_blossom": {
        "border": "#e8ae91",
        "background": "#fff8f2",
        "accent": "#dc8d68",
        "decor": "🌺",
        "label": "Peach blossom",
    },
}
TRACKER_COLORS = {
    "tracker_mochi": "#f5a6c8",
    "tracker_stars": "#c1a7f1",
    "tracker_bubbles": "#8dd9e5",
    "tracker_rainbow": "#f0a6a6",
    "tracker_sakura": "#e8a7c5",
}
BTS_IMAGE_HTML_CACHE = {}

# These are original in-app encouragements written for the chibi companions.
# The two daily friends rotate through the requested pairs: Jimin with Jung
# Kook, V (Taehyung) with Jin, and all three pairings among RM, SUGA and
# j-hope.  They are not presented as real quotations or official BTS content.
BTS_PAIR_ROTATION = (
    ("Jimin", "🐣", "Jung Kook", "🐰"),
    ("V", "🐯", "Jin", "🐹"),
    ("RM", "🐨", "SUGA", "🐱"),
    ("RM", "🐨", "j-hope", "🐿️"),
    ("SUGA", "🐱", "j-hope", "🐿️"),
)
BTS_MOTIVATION = [
    {"level": 1, "ko_member": "Jimin", "ko_icon": "🐣", "en_member": "Jung Kook", "en_icon": "🐰", "ko": "오늘도 한 문장만 읽어도 충분해요.", "en": "Reading just one sentence today is already enough."},
    {"level": 1, "ko_member": "V", "ko_icon": "🐯", "en_member": "Jin", "en_icon": "🐹", "ko": "천천히 해도 괜찮아요. 매일 조금씩 나아지고 있어요.", "en": "It is okay to go slowly. You are getting better little by little every day."},
    {"level": 1, "ko_member": "Jimin", "ko_icon": "🐣", "en_member": "Jung Kook", "en_icon": "🐰", "ko": "작은 성공도 소중한 성공이에요.", "en": "A small success is still a precious success."},
    {"level": 2, "ko_member": "V", "ko_icon": "🐯", "en_member": "Jin", "en_icon": "🐹", "ko": "틀린 답은 멈춤이 아니라 다음 시도를 위한 힌트예요.", "en": "A wrong answer is not a stop; it is a hint for your next attempt."},
    {"level": 2, "ko_member": "Jimin", "ko_icon": "🐣", "en_member": "Jung Kook", "en_icon": "🐰", "ko": "익숙한 표현을 직접 써 볼 때 실력이 더 단단해져요.", "en": "Your skills become stronger when you use a familiar expression yourself."},
    {"level": 2, "ko_member": "V", "ko_icon": "🐯", "en_member": "Jin", "en_icon": "🐹", "ko": "오늘 배운 문법을 한 문장으로 만들어 보면 기억에 오래 남아요.", "en": "If you make one sentence with today's grammar, it will stay with you longer."},
    {"level": 3, "ko_member": "Jimin", "ko_icon": "🐣", "en_member": "Jung Kook", "en_icon": "🐰", "ko": "꾸준히 복습하면 어제 어렵던 문장도 자연스럽게 읽을 수 있어요.", "en": "With steady review, you can read naturally even the sentences that felt difficult yesterday."},
    {"level": 3, "ko_member": "V", "ko_icon": "🐯", "en_member": "Jin", "en_icon": "🐹", "ko": "새로운 문법을 이해할 때마다 한국어로 표현할 수 있는 생각이 넓어져요.", "en": "Every time you understand new grammar, more of your thoughts become expressible in Korean."},
    {"level": 3, "ko_member": "Jimin", "ko_icon": "🐣", "en_member": "Jung Kook", "en_icon": "🐰", "ko": "실수한 부분을 다시 살펴보는 습관이 실력을 오래 지켜 줘요.", "en": "The habit of revisiting your mistakes protects your progress for the long term."},
    {"level": 4, "ko_member": "V", "ko_icon": "🐯", "en_member": "Jin", "en_icon": "🐹", "ko": "문맥 속에서 표현의 뉘앙스를 비교하면 더 정확하게 선택할 수 있어요.", "en": "Comparing nuances in context helps you choose the most accurate expression."},
    {"level": 4, "ko_member": "Jimin", "ko_icon": "🐣", "en_member": "Jung Kook", "en_icon": "🐰", "ko": "익숙한 문법을 새로운 상황에 옮겨 쓰는 순간, 지식이 진짜 실력이 돼요.", "en": "When you carry familiar grammar into a new situation, knowledge becomes real skill."},
    {"level": 4, "ko_member": "V", "ko_icon": "🐯", "en_member": "Jin", "en_icon": "🐹", "ko": "긴 문장도 관계를 하나씩 나누어 보면 핵심 의미가 선명해져요.", "en": "Even a long sentence becomes clear when you separate its relationships one by one."},
    {"level": 5, "ko_member": "Jimin", "ko_icon": "🐣", "en_member": "Jung Kook", "en_icon": "🐰", "ko": "복잡한 문장일수록 화자의 의도와 문법의 기능을 함께 살펴보면 의미가 정확해져요.", "en": "The more complex a sentence is, the more accurately you understand it by considering the speaker's intent and the grammar's function together."},
    {"level": 5, "ko_member": "V", "ko_icon": "🐯", "en_member": "Jin", "en_icon": "🐹", "ko": "배운 표현을 자기 경험과 연결해 사용할 때 언어가 수동적인 지식에서 능동적인 감각으로 바뀌어요.", "en": "When you connect a learned expression to your own experience, language shifts from passive knowledge to active intuition."},
    {"level": 5, "ko_member": "Jimin", "ko_icon": "🐣", "en_member": "Jung Kook", "en_icon": "🐰", "ko": "한 번에 완벽하려고 하기보다 반복 속에서 의미와 뉘앙스를 정교하게 다듬어 가면 돼요.", "en": "You do not need to be perfect at once; refine meaning and nuance gradually through repetition."},
]
BTS_ASSET_FILES = {
    "RM": "rm.png",
    "Jin": "jin.png",
    "SUGA": "suga.png",
    "j-hope": "jhope.png",
    "Jimin": "jimin.png",
    "V": "v.png",
    "Jung Kook": "jungkook.png",
}
BTS_VECTOR_PALETTE = {
    "RM": ("#9276c9", "#5a477d"),
    "Jin": ("#f2a2ba", "#d27999"),
    "SUGA": ("#556fa9", "#303c69"),
    "j-hope": ("#f3a53c", "#e77925"),
    "Jimin": ("#f4a9b9", "#df7893"),
    "V": ("#4f9d91", "#2f6c68"),
    "Jung Kook": ("#4b86d8", "#28539b"),
}
# The daily pair uses a stable date-based layout, so a Streamlit rerun does
# not make the characters jump around while the learner is reading.  The
# layout changes on the next day and keeps the two friends in different parts
# of the app.
BTS_SCENE_LAYOUTS = [
    ("left:2.5%;top:102px;", "right:2.5%;bottom:10px;"),
    ("left:8%;bottom:12px;", "right:7%;top:94px;"),
    ("left:1%;top:150px;", "right:4%;bottom:20px;"),
    ("left:14%;top:86px;", "right:1%;bottom:4px;"),
    ("left:3%;bottom:4px;", "right:15%;top:116px;"),
    ("left:10%;top:118px;", "right:2%;bottom:34px;"),
]
SHOP_ITEMS = [
    ("face_bunny", "Sleepy Bunny", "face", 0, "૮ ˶ᵔ ᵕ ᵔ˶ ა", "Your starter study buddy"),
    ("face_cat", "Happy Cat", "face", 180, "ฅ^•ﻌ•^ฅ", "Smiles when you finish a review"),
    ("face_bear", "Tiny Bear", "face", 240, "ʕ•ᴥ•ʔ", "A calm little learning bear"),
    ("character_rabbit", "Bunny Scholar", "character", 320, "🐰", "Cheerful character for your dashboard"),
    ("character_penguin", "Study Penguin", "character", 400, "🐧", "A brave penguin who loves review days"),
    ("design_sakura", "Sakura Dream", "design", 220, "🌸", "Pink sakura study room"),
    ("design_lavender", "Lavender Cloud", "design", 260, "☁️", "Soft purple cloud theme"),
    ("design_peach", "Peach Soda", "design", 320, "🍑", "Warm peachy study theme"),
    ("frame_sakura", "Sakura Border", "frame", 180, "🌸", "A delicate blossom frame for review cards"),
    ("frame_cloud", "Cloudy Border", "frame", 220, "☁️", "A soft cloud border for calm study sessions"),
    ("tracker_mochi", "Mochi Tracker", "tracker", 240, "🍡", "A cute mochi progress-bar style"),
    ("tracker_stars", "Starry Tracker", "tracker", 280, "⭐", "A sparkling progress-bar style"),
    ("face_fox", "Shy Fox", "face", 300, "ᵔᴥᵔ", "A bashful fox study buddy"),
    ("face_puppy", "Happy Puppy", "face", 360, "◕ᴥ◕", "A puppy who celebrates every answer"),
    ("face_mochi", "Mochi Smile", "face", 440, "●ᴗ●", "A round little mochi companion"),
    ("character_koala", "Boba Koala", "character", 360, "🐨", "A sleepy koala with a boba treat"),
    ("character_tiger", "Tiger Scholar", "character", 460, "🐯", "A brave tiger for difficult grammar"),
    ("character_dango", "Dango Fairy", "character", 560, "🍡", "A tiny dango fairy for your study room"),
    ("design_mint", "Mint Matcha", "design", 360, "🍵", "Fresh mint and matcha study room"),
    ("design_sky", "Sky Kawaii", "design", 420, "🌤️", "A bright blue afternoon theme"),
    ("design_night", "Moonlit Seoul", "design", 520, "🌙", "A soft evening city theme"),
    ("frame_hearts", "Heart Confetti", "frame", 300, "💗", "A cheerful heart frame for reviews"),
    ("frame_rainbow", "Rainbow Ribbon", "frame", 380, "🌈", "A colorful ribbon around your study space"),
    ("frame_blossom", "Peach Blossom", "frame", 460, "🌺", "A warm floral frame"),
    ("tracker_bubbles", "Bubble Tracker", "tracker", 340, "🫧", "A bubbly progress journey"),
    ("tracker_rainbow", "Rainbow Tracker", "tracker", 420, "🌈", "A colorful progress journey"),
    ("tracker_sakura", "Sakura Petals", "tracker", 500, "🌸", "Petals bloom as your review grows"),
]

APP_TIMEZONE = ZoneInfo("Europe/Budapest")

st.set_page_config(page_title="Mochi Hangul", page_icon="🍡", layout="wide", initial_sidebar_state="expanded")
st.markdown("""
<style>
    html, body, [data-testid="stAppViewContainer"], [data-testid="stMain"] {background: linear-gradient(135deg, #fff8fc 0%, #f6f1ff 52%, #eefaff 100%) !important;}
    header[data-testid="stHeader"] {background: transparent !important;}
    [data-testid="stToolbar"] {visibility: hidden; height: 0;}
    [data-testid="stDecoration"] {display: none;}
    .stApp {background: transparent !important; color: #5b4770 !important;}
    h1, h2, h3, h4, h5, h6, p, label, [data-testid="stMarkdownContainer"], [data-testid="stMetricLabel"], [data-testid="stMetricValue"], [data-testid="stCaptionContainer"], [data-testid="stWidgetLabel"] {color: #5b4770 !important;}
    code, .stMarkdown code {background:#fff8fc !important; color:#5a4050 !important; border:2px solid #f2b8d5; border-radius:16px; padding:.35rem .75rem; box-shadow:0 4px 12px rgba(217,143,179,.16); font-size:clamp(1.05rem,2.5vw,1.35rem); font-weight:700; line-height:1.45; overflow-wrap:anywhere;}
    .block-container {max-width: 1100px; padding-top: .45rem !important;}
    [data-testid="stSidebar"] {background: linear-gradient(180deg, #ffe9f2 0%, #eee7ff 100%);}
    [data-testid="stSidebar"] * {color: #5b4770 !important;}
    [data-testid="stMetric"] {background: rgba(255,255,255,.78); border: 2px solid #f4d8e7; border-radius: 22px; padding: 14px 18px; box-shadow: 0 6px 18px rgba(140,105,150,.08);}
    /* Shared Mochi palette for dashboard review panels and default Streamlit controls. */
    [class*="st-key-dashboard_grammar_review_card"] [data-testid="stVerticalBlockBorderWrapper"],
    [class*="st-key-dashboard_vocabulary_review_card"] [data-testid="stVerticalBlockBorderWrapper"] {
        min-height:190px !important; border:2px solid #f0c5df !important; border-radius:24px !important;
        background:linear-gradient(115deg,#fff8fc,#f6f1ff 65%,#eefaff) !important;
        box-shadow:0 8px 20px rgba(134,101,156,.10) !important; padding:14px 16px !important;
    }
    [data-testid="stTextInput"] input, [data-testid="stTextArea"] textarea,
    [data-testid="stDateInput"] input, [data-testid="stTimeInput"] input,
    [data-testid="stNumberInput"] input {
        background:#fff9fd !important; background-color:#fff9fd !important; color:#59446d !important;
        -webkit-text-fill-color:#59446d !important; caret-color:#59446d !important;
        border-color:#eac7df !important; color-scheme:light !important;
    }
    [data-testid="stTextArea"] textarea {border:2px solid #eac7df !important; border-radius:14px !important;}
    [data-baseweb="input"] > div, [data-baseweb="base-input"] > div {
        background:#fff9fd !important; border-color:#eac7df !important; color:#59446d !important;
    }
    [data-testid="stButton"] button, [data-testid="stFormSubmitButton"] button,
    button[kind="primary"], button[kind="secondary"] {
        color:#59446d !important; border-color:#eac7df !important; color-scheme:light !important;
    }
    [data-testid="stButton"] button[kind="primary"], [data-testid="stFormSubmitButton"] button,
    button[kind="primary"] {background:linear-gradient(110deg,#fbe7f3,#eee7ff) !important;}
    [data-testid="stButton"] button[kind="primary"]:hover, [data-testid="stFormSubmitButton"] button:hover,
    button[kind="primary"]:hover {background:linear-gradient(110deg,#f6d8ea,#e3dcfb) !important;}
    [data-testid="stCheckbox"] input, [data-testid="stRadio"] input {accent-color:#d66ea8 !important;}
    [data-testid="stSlider"] [role="slider"] {background:#d66ea8 !important; border-color:#fff !important;}
    [data-testid="stSlider"] [data-baseweb="slider"] div[role="progressbar"] {background:#eac7df !important;}
    [data-testid="stTabs"] [role="tab"] {color:#765e87 !important;}
    [data-testid="stTabs"] [role="tab"][aria-selected="true"] {color:#d66ea8 !important; border-bottom-color:#d66ea8 !important;}

    /* Music pack upload: match Mochi Hangul pastel theme. */
    [data-testid="stFileUploader"] [data-testid="stFileUploaderDropzone"],
    [data-testid="stFileUploader"] section[data-testid="stFileUploaderDropzone"] {
        background: #fff8fc !important;
        border: 2px dashed #dfb8db !important;
        border-radius: 18px !important;
        color: #654b78 !important;
    }
    [data-testid="stFileUploader"] [data-testid="stFileUploaderDropzone"] *,
    [data-testid="stFileUploader"] [data-testid="stFileUploaderDropzoneInstructions"],
    [data-testid="stFileUploader"] small {
        color: #654b78 !important;
    }
    [data-testid="stFileUploader"] [data-testid="stFileUploaderDropzone"] button {
        background: #fbe5f3 !important;
        color: #654b78 !important;
        border: 1px solid #ddb5d5 !important;
        border-radius: 12px !important;
    }
    [data-testid="stFileUploader"] [data-testid="stFileUploaderDropzone"] button:hover {
        background: #f5d5ea !important;
    }
    [data-testid="stMetricLabel"] {color: #9b7090 !important;}
    [data-testid="stMetricValue"] {color: #654b78 !important;}
    .stButton > button {border-radius: 18px; border: 2px solid #e9c8dd; background: #fff !important; color: #684d7b !important; font-weight: 700; transition: .15s ease;}
    .stButton > button:hover {border-color: #d99ac0; background: #fff3fa; transform: translateY(-1px);}
    [data-testid="stProgressBar"] > div {background: #eadff2 !important; border-radius: 12px;}
    [data-testid="stProgressBar"] > div > div {background: linear-gradient(90deg, #f4a8c9, #b9a7ee) !important; border-radius: 12px;}
    .review-progress {position:relative; display:block; clear:both; z-index:2; padding:12px 18px 10px; border:2px solid #f0c5df; border-radius:24px; background:linear-gradient(110deg,#fff7fc,#f4efff); box-shadow:0 8px 20px rgba(134,101,156,.10); margin:0 0 28px; width:100%; box-sizing:border-box;}
    .review-progress-title {display:flex; justify-content:space-between; align-items:center; color:#654b78; font-weight:800; margin-bottom:8px;}
    .review-progress-track {height:20px; position:relative; border-radius:99px; background:#eadff2; overflow:visible; border:1px solid #e2cbe1; margin:8px 10px 14px;}
    .review-progress-fill {height:100%; border-radius:99px; background:linear-gradient(90deg,#f5a6c8,#c1a7f1,#9edbe0); transition:width .35s ease;}
    .progress-mascot {position:absolute; left:0; top:50%; transform:translateY(-50%); z-index:3; display:flex; align-items:center; justify-content:center; width:38px; height:38px; border-radius:50%; background:#fff; border:3px solid #fff; box-shadow:0 4px 12px rgba(104,77,123,.22); font-size:23px; line-height:1; transition:left .35s ease, transform .15s ease;}
    .review-page-heading {margin:2px 0 18px; color:#4f3d64; font-size:clamp(1.55rem,3vw,2rem); font-weight:900; line-height:1.2;}
    .review-frame {border:3px solid #efb8d6; border-radius:30px; padding:18px 22px 8px; background:rgba(255,255,255,.55); box-shadow:0 10px 25px rgba(134,101,156,.08);}
    .review-card-top {display:flex; align-items:center; justify-content:space-between; gap:12px; padding:5px 2px 14px; color:#654b78; font-weight:800; font-size:15px;}
    .review-card-top span {display:inline-flex; align-items:center; gap:7px;}
    .review-card-bottom {padding:14px 2px 2px; text-align:center; color:#987a9d; font-size:13px;}
    .review-question-paper {padding:13px 0 12px; margin:2px 0 10px; border:0; border-radius:0; background:transparent; box-shadow:none; text-align:center;}
    .review-question-paper .review-prompt {color:#4f3d64; font-family:"Noto Sans KR","Malgun Gothic","Apple SD Gothic Neo","Noto Sans CJK KR",sans-serif; font-size:clamp(1.25rem,2.8vw,1.6rem); font-weight:800; font-stretch:normal; letter-spacing:normal; line-height:1.8; overflow-wrap:anywhere; text-align:center; transform:none;}
    .review-question-paper .review-translation {margin-top:10px; color:#654b78; font-family:"Aptos","Segoe UI",sans-serif; font-size:clamp(1.04rem,2.3vw,1.16rem); font-weight:500; font-stretch:normal; letter-spacing:normal; line-height:1.75; overflow-wrap:anywhere; text-align:center; transform:none;}
    .grammar-target {color:#a43e82; font-weight:800; background:#fce4f1; padding:0 .18em; border-radius:.35em; box-decoration-break:clone; -webkit-box-decoration-break:clone;}
    .vocab-target {color:#9c326f !important; -webkit-text-fill-color:#9c326f !important; font-weight:850; background:#ffe1ef !important; padding:0 .2em; border-radius:.35em; box-decoration-break:clone; -webkit-box-decoration-break:clone;}
    .vocab-target-cue {display:inline-block; margin-top:5px; padding:.16em .55em !important; border:1px solid #efb6d4; background:#fff0f7 !important; color:#86305f !important; -webkit-text-fill-color:#86305f !important; font-size:.88em;}
    .vocab-progress {background:linear-gradient(115deg,#fff8fc 0%,#f5f0ff 55%,#effcff 100%); border-color:#e9c5e3; box-shadow:0 10px 24px rgba(121,91,151,.12);}
    .vocab-progress .review-progress-track {height:18px; background:linear-gradient(90deg,#f6e8f2,#e7e1f7,#e1f3f5); border-color:#decce8; box-shadow:inset 0 2px 4px rgba(91,71,112,.08);}
    .vocab-progress .review-progress-fill {background:linear-gradient(90deg,#f38dbb 0%,#c39ded 58%,#7cced0 100%); box-shadow:0 2px 9px rgba(177,111,178,.28);}
    .vocab-progress .progress-mascot {border-color:#fff !important; box-shadow:0 4px 13px rgba(104,77,123,.24);}
    .review-result-chip {margin:12px 0 16px; padding:10px 15px; border-radius:16px; text-align:center; font-weight:800; color:#58416f; background:linear-gradient(105deg,#fff3fa,#f2efff); border:1px solid #edc4dc;}
    .review-result-chip.is-correct {color:#286453; background:#eaf8f1; border-color:#b8e2d1;}
    .review-result-chip.is-retry {color:#80512f; background:#fff5e8; border-color:#f0d2aa;}
    .review-retry-hint {margin:8px auto 12px; padding:9px 13px; max-width:760px; border:1px solid #edc4dc; border-radius:14px; background:#fff5fa; color:#654b78; text-align:center; line-height:1.5;}
    .answer-form-note {margin-top:7px; color:#886d91; font-size:.9rem; line-height:1.4; text-align:center;}
    .grammar-review-note {width:min(100%, 760px); box-sizing:border-box; margin:4px auto 10px; padding:0 12px; color:#886d91; font-size:.9rem; line-height:1.5; text-align:center;}
    .grammar-review-cue {width:min(100%, 760px); box-sizing:border-box; margin:2px auto 10px; padding:8px 12px; color:#654b78; font-size:1rem; line-height:1.55; text-align:center;}
    .inline-answer-slot {display:inline-block; box-sizing:border-box; vertical-align:baseline; width:1em; min-width:1em; min-height:1.15em; text-align:left; white-space:pre;}
    .inline-answer-slot > .inline-answer-element {display:inline-flex !important; align-items:baseline; width:auto !important; min-width:0 !important; margin:0 !important; padding:0 !important; vertical-align:baseline;}
    .inline-answer-element[data-testid="stTextInput"], .inline-answer-element[data-baseweb="base-input"] {display:inline-flex !important; align-items:baseline !important; width:auto !important; min-width:0 !important; margin:0 !important; padding:0 !important; vertical-align:baseline !important;}
    .inline-answer-element[data-testid="stTextInput"] > div, .inline-answer-element[data-baseweb="base-input"] > div {display:inline-flex !important; align-items:baseline !important; width:auto !important; min-width:0 !important; margin:0 !important; padding:0 !important;}
    .inline-answer-element [data-testid="stTextInput"] {display:inline-flex !important; align-items:baseline; width:auto !important; min-width:0 !important; margin:0 !important; padding:0 !important;}
    .inline-answer-element [data-testid="stTextInput"] > div {display:inline-flex !important; width:auto !important; min-width:0 !important; margin:0 !important; padding:0 !important;}
    .inline-answer-element label, .inline-answer-element [data-testid="InputInstructions"] {display:none !important;}
    .inline-answer-element, .inline-answer-element *, .inline-answer-element [data-testid="stTextInput"], .inline-answer-element [data-baseweb="input"], .inline-answer-element [data-baseweb="base-input"], .inline-answer-element input, input.inline-answer-input, input[aria-label^="Answer for card "] {border:0 !important; border-width:0 !important; border-color:transparent !important; border-bottom:0 !important; border-radius:0 !important; outline:0 !important; background:transparent !important; background-color:transparent !important; background-image:none !important; box-shadow:none !important; color:inherit !important; -webkit-text-fill-color:inherit !important; text-decoration:none !important;}
    .inline-answer-element input, input.inline-answer-input, input[aria-label^="Answer for card "] {display:inline-block !important; width:1.35em; min-width:1.35em; max-width:none !important; height:1.45em; margin:0 !important; padding:0 !important; font:inherit !important; line-height:inherit !important; vertical-align:baseline !important; text-align:left; appearance:none !important; -webkit-appearance:none !important;}
    .inline-answer-element:focus-within, .inline-answer-element input:focus, input.inline-answer-input:focus, input[aria-label^="Answer for card "]:focus, .inline-answer-element input:hover, input.inline-answer-input:hover, input[aria-label^="Answer for card "]:hover {border:0 !important; border-width:0 !important; border-color:transparent !important; border-bottom:0 !important; outline:0 !important; box-shadow:none !important; background:transparent !important; background-color:transparent !important; background-image:none !important; color:inherit !important; -webkit-text-fill-color:inherit !important; text-decoration:none !important;}
    .inline-answer-element input::placeholder, input.inline-answer-input::placeholder, input[aria-label^="Answer for card "]::placeholder {color:inherit !important; -webkit-text-fill-color:inherit !important; opacity:1 !important;}
    /* Keep inline review-answer forms visually minimal without hiding the
       Apply buttons in the card editors, which are also Streamlit forms. */
    [class*="st-key-review_answer_form_"] [data-testid="stForm"],
    [class*="st-key-v2_vocab_form_"] [data-testid="stForm"] {border:0 !important; background:transparent !important; padding:0 !important;}
    [class*="st-key-review_answer_form_"] [data-testid="stFormSubmitButton"],
    [class*="st-key-v2_vocab_form_"] [data-testid="stFormSubmitButton"] {display:none !important; height:0 !important; min-height:0 !important; margin:0 !important; padding:0 !important; overflow:hidden !important;}
    .answer-widget-marker {display:none !important;}
    .answer-results {padding:8px 0; color:#514064; text-align:center; font-size:1.05rem; line-height:1.8;}
    .answer-results .answer-result-value, .review-prompt .answer-result-value {display:inline-block; box-sizing:border-box; vertical-align:baseline; color:#4f3d64; font-weight:800; white-space:pre; text-align:left;}
    .answer-part-correct {color:#176b4a !important; -webkit-text-fill-color:#176b4a !important; background:#e5f7ed; border-radius:.28em; padding:0 .08em; font-weight:850;}
    .answer-part-wrong {color:#b42318 !important; -webkit-text-fill-color:#b42318 !important; background:#fee8e6; border-radius:.28em; padding:0 .08em; font-weight:850; text-decoration:none !important;}
    .inline-answer-feedback {pointer-events:none; white-space:pre;}
    .correct-answer-line {margin:7px 0 13px; padding:9px 12px; border:1px solid #b8e2d1; border-radius:12px; background:#effaf4; color:#245d49; text-align:center; line-height:1.55;}
    .retry-answer-line {margin:6px auto 10px; color:#3f5264; text-align:center; line-height:1.65;}
    .retry-answer-line .answer-part-correct, .retry-answer-line .answer-part-wrong {font-size:1.04em;}
    @media (max-width: 700px) { .review-progress {padding:10px 12px 9px;} .review-progress-track {margin-left:4px; margin-right:4px;} }
    .frame-sparkles {letter-spacing:4px; color:#d98eb8; font-size:16px;}
    .streak-card {display:flex; align-items:center; justify-content:space-between; gap:16px; padding:13px 18px; margin:14px 0 18px; border:2px solid #f0c5df; border-radius:22px; background:linear-gradient(110deg,#fff7df,#fff3f8 55%,#f2edff); box-shadow:0 7px 18px rgba(134,101,156,.08);}
    .streak-main {display:flex; align-items:center; gap:10px; color:#654b78; font-weight:900; font-size:18px;}
    .streak-fire {font-size:28px; line-height:1;}
    .streak-meta {color:#987a9d; font-size:13px; text-align:right;}
    /* The daily chibi companions are real bundled transparent PNG cut-outs.
       They float above the page; the only outlined elements are the speech
       bubbles themselves, not character cards or frames. */
    /* This is only a DOM anchor. The characters themselves are fixed above
       the whole app, so no empty panel or daily chibi field is shown. */
    .bts-surface {position:relative; width:0; height:0; min-height:0; margin:0; padding:0; overflow:visible; background:transparent;}
    .bts-dialog-surface {position:fixed; inset:0; width:100vw; height:100vh; z-index:2147483002; pointer-events:none; overflow:visible;}
    .bts-dialog-surface .bts-scene {z-index:2147483003;}
    .bts-scene {position:fixed; z-index:2147483646 !important; display:flex; align-items:flex-end; gap:10px; width:max-content; max-width:calc(100vw - 20px); pointer-events:auto !important; cursor:grab; touch-action:none; user-select:none; -webkit-user-select:none; will-change:left,top;}
    .bts-scene.bts-dragging {cursor:grabbing; z-index:2147483646 !important;}
    .bts-scene-right {flex-direction:row-reverse;}
    .bts-character {width:128px; height:205px; flex:0 0 auto; object-fit:contain; pointer-events:auto !important; user-select:none; -webkit-user-select:none; -webkit-user-drag:none; filter:drop-shadow(0 9px 8px rgba(91,71,112,.18)); animation:bts-float 3.8s ease-in-out infinite;}
    .bts-scene-right .bts-character {animation-delay:-1.3s;}
    @keyframes bts-float {0%,100%{transform:translateY(0) rotate(-1deg)}50%{transform:translateY(-7px) rotate(1deg)}}
    .bts-character-fallback {display:flex; align-items:center; justify-content:center; width:92px; height:150px; flex:0 0 auto; font-size:54px;}
    .bts-vector-fallback {width:128px; height:205px; flex:0 0 auto; display:flex; align-items:flex-end; justify-content:center; pointer-events:auto; filter:drop-shadow(0 9px 8px rgba(91,71,112,.18)); animation:bts-float 3.8s ease-in-out infinite;}
    .bts-scene-right .bts-vector-fallback {animation-delay:-1.3s;}
    .bts-vector {width:100%; height:100%; overflow:visible;}
    .bts-speech {position:relative; width:max-content; max-width:250px; min-width:168px; padding:11px 14px 12px; border:2px solid #e9b9d7; border-radius:22px; background:rgba(255,255,255,.96); box-shadow:0 7px 16px rgba(134,101,156,.13); color:#5b4770; pointer-events:auto !important; cursor:grab;}
    .bts-scene-right .bts-speech {border-color:#cdb9ec;}
    .bts-scene-left .bts-speech::after, .bts-scene-right .bts-speech::after {content:""; position:absolute; top:54%; width:0; height:0; border-style:solid;}
    .bts-scene-left .bts-speech::after {left:-12px; border-width:9px 12px 9px 0; border-color:transparent #e9b9d7 transparent transparent;}
    .bts-scene-right .bts-speech::after {right:-12px; border-width:9px 0 9px 12px; border-color:transparent transparent transparent #cdb9ec;}
    .bts-speaker {display:none;}
    .bts-label {display:none;}
    .bts-quote {color:#5b4770; font-size:16px; line-height:1.55; overflow-wrap:anywhere;}
    .bts-character-alt {display:none;}
    .lesson-modal-heading {padding:8px 0 12px; border-bottom:2px dashed #efbdd8; color:#654b78;}
    .lesson-modal-heading h2 {margin:0; color:#654b78;}
    .lesson-modal-heading p {margin:5px 0 0; color:#987a9d; font-size:13px;}
    .lesson-guide-copy {padding:14px 16px; margin:12px 0 8px; border:1px solid #efd8e8; border-radius:20px; background:#fffaff; color:#514064; box-shadow:0 5px 14px rgba(134,101,156,.08); line-height:1.65; overflow-wrap:anywhere;}
    .lesson-guide-copy > div:last-child {color:#514064 !important;}
    .lesson-section-title {margin-top:18px; color:#654b78; font-size:18px; font-weight:900;}
    .lesson-example {padding:13px 15px; margin:10px 0; border:1px solid #efd8e8; border-left:5px solid #efb8d6; border-radius:0 17px 17px 0; background:#ffffff; color:#514064; box-shadow:0 5px 14px rgba(134,101,156,.08); overflow-wrap:anywhere;}
    .lesson-example > div:first-child {color:#514064 !important; font-size:16px; line-height:1.6;}
    [class*="st-key-review_card_shell"] {border:0 !important; border-radius:32px !important; background:#fffaff !important; box-shadow:0 12px 28px rgba(134,101,156,.14) !important; padding:9px 16px 12px !important;}
    [class*="st-key-review_card_shell"] [data-testid="stVerticalBlockBorderWrapper"] {border:3px solid #efb8d6 !important; border-radius:25px !important; background:#fffaff !important;}
    [class*="st-key-review_card_shell"] [data-testid="stMarkdownContainer"] {color:#514064 !important;}
    [class*="st-key-lesson_actions_"] {position:sticky; bottom:0; z-index:8; margin-top:12px; padding:10px 0 3px; background:linear-gradient(180deg,rgba(246,241,255,.25),rgba(246,241,255,.98) 28%); border-top:2px solid #efc8df;}
    .modal-kicker {display:flex; align-items:center; justify-content:space-between; gap:12px; padding:4px 0 12px; color:#987a9d; font-size:13px;}
    .modal-kicker strong {color:#654b78; font-size:18px;}
    /* Streamlit renders the modal as a full-screen .stDialog overlay, a panel,
       and a role=dialog content wrapper.  The overlay owns scrolling for long
       HTSK lessons; only the panel gets the visible border, so there is one
       frame and no dashboard/sidebar text can show through. */
    [data-testid="stDialog"], .stDialog {position:fixed !important; inset:0 !important; z-index:1000000 !important; display:flex !important; align-items:flex-start !important; justify-content:center !important; padding:4vh 0 !important; background:rgba(73,48,93,.28) !important; overflow-y:auto !important; overflow-x:hidden !important; opacity:1 !important;}
    [data-testid="stDialog"] > div, .stDialog > div {position:relative !important; isolation:isolate !important; width:96vw !important; max-width:96vw !important; min-width:0 !important; min-height:92vh !important; height:auto !important; max-height:none !important; margin:0 !important; padding:0 !important; border:3px solid #efb8d6 !important; border-radius:30px !important; background:transparent !important; box-shadow:0 22px 65px rgba(73,48,93,.28) !important; overflow:visible !important; display:flex !important; flex-direction:column !important;}
    [data-testid="stDialog"] > div::before, .stDialog > div::before {content:""; position:absolute; inset:3px; z-index:0; border-radius:27px; background:#fffaff; pointer-events:none;}
    [data-testid="stDialog"] [role="dialog"], .stDialog [role="dialog"] {position:relative !important; z-index:1 !important; width:100% !important; max-width:none !important; min-width:0 !important; min-height:100% !important; height:auto !important; max-height:none !important; margin:0 !important; padding:0 !important; border:0 !important; border-radius:0 !important; background:transparent !important; box-shadow:none !important; overflow:visible !important; display:flex !important; flex-direction:column !important;}
    [data-testid="stDialog"] [role="dialog"] > div, .stDialog [role="dialog"] > div {background:transparent !important;}
    [data-testid="stDialog"] [role="dialog"] > div:last-of-type, .stDialog [role="dialog"] > div:last-of-type {flex:1 1 auto !important; min-height:0 !important; overflow-y:auto !important; overflow-x:hidden !important; background:transparent !important; color:#514064 !important;}
    [data-testid="stDialog"] .block-container, .stDialog .block-container {position:relative !important; z-index:1 !important; width:100% !important; max-width:1180px !important; padding:1.4rem 2rem 2rem !important; background:transparent !important; border-radius:24px !important;}
    [data-testid="stDialog"] [data-testid="stMarkdownContainer"], .stDialog [data-testid="stMarkdownContainer"] {overflow-wrap:anywhere; word-break:normal; line-height:1.55;}
    .quest-card {padding:14px 18px 16px; margin:14px 0 20px; border:2px solid #f0c5df; border-radius:24px; background:linear-gradient(110deg,#fff1f7,#f4efff 65%,#effcff); box-shadow:0 8px 20px rgba(134,101,156,.10);}
    .quest-title {display:flex; justify-content:space-between; gap:12px; color:#654b78; font-weight:800; margin-bottom:9px;}
    .quest-track {height:18px; position:relative; border-radius:99px; background:#eadff2; overflow:visible; border:1px solid #e3cde1; margin:8px 10px 14px;}
    .quest-fill {height:100%; border-radius:99px; background:linear-gradient(90deg,#f5a6c8,#c1a7f1,#9edbe0);}
    .quest-caption {margin-top:7px; color:#886d91; font-size:13px;}
    .brand-logo {display:flex; align-items:center; gap:10px; padding:10px 12px 16px; margin-bottom:12px; border-bottom:2px dashed #efbdd8; color:#654b78;}
    .brand-mark {width:42px; height:42px; display:flex; align-items:center; justify-content:center; border-radius:15px; background:linear-gradient(135deg,#ffb7d4,#c5b2f5); font-size:25px; box-shadow:0 5px 12px rgba(140,105,150,.15);}
    .brand-name {font-weight:900; font-size:20px; line-height:1.05;}
    .brand-subtitle {font-size:11px; color:#987a9d; margin-top:3px;}
    [data-testid="stExpander"] {border:2px solid #efc4de !important; border-radius:22px !important; background:#fffaff !important; color:#654b78 !important; overflow:visible !important; margin:10px 0 !important;}
    [data-testid="stExpander"] details {background:#fffaff !important; color:#654b78 !important; border-radius:20px !important;}
    [data-testid="stExpander"] details > summary,
    [data-testid="stExpander"] summary[data-testid="stExpanderToggle"] {background:#fffaff !important; color:#654b78 !important; border-radius:20px !important; font-weight:800 !important;}
    [data-testid="stExpander"] details[open] > summary,
    [data-testid="stExpander"] details[open] summary[data-testid="stExpanderToggle"] {background:linear-gradient(110deg,#fbe7f3,#eee7ff) !important; color:#5b4770 !important;}
    [data-testid="stExpander"] summary:hover {background:#f8edf8 !important; color:#5b4770 !important;}
    [data-testid="stExpander"] summary > div,
    [data-testid="stExpander"] summary * {background:transparent !important; color:#654b78 !important;}
    [data-testid="stExpander"] summary span,
    [data-testid="stExpander"] summary p {color:#654b78 !important;}
    [data-testid="stExpander"] summary svg {color:#684d7b !important; fill:#684d7b !important;}
    .stTextInput input:not(.inline-answer-input):not([aria-label^="Answer for card "]) {font-size: 1.1rem; border-radius: 16px; border: 2px solid #e8cfe1; background: #ffffff !important; color: #5b4770 !important; -webkit-text-fill-color: #5b4770 !important;}
    .stTextInput input:not(.inline-answer-input):not([aria-label^="Answer for card "])::placeholder {color: #9b82a5 !important; -webkit-text-fill-color: #9b82a5 !important; opacity: 1 !important;}
    /* Keep Streamlit selectboxes on the Mochi light palette even when the
       browser or Cloud runtime prefers a dark color scheme. */

    /* Word page pagination: number input and its +/- buttons */
    [data-testid="stNumberInput"] [data-baseweb="input"] > div,
    [data-testid="stNumberInput"] [data-baseweb="input"] {
      background:#FFF9FD !important; color:#5B4770 !important;
      border-color:#E8CFE1 !important; border-radius:12px !important;
    }
    [data-testid="stNumberInput"] input {
      background:#FFF9FD !important; color:#5B4770 !important;
      -webkit-text-fill-color:#5B4770 !important; caret-color:#5B4770 !important;
    }
    [data-testid="stNumberInput"] button,
    [data-testid="stNumberInput"] [data-baseweb="button"] {
      background:#FBEAF5 !important; color:#5B4770 !important;
      border-color:#E8CFE1 !important;
    }
    [data-testid="stNumberInput"] button svg,
    [data-testid="stNumberInput"] button svg path {color:#5B4770 !important; stroke:#5B4770 !important;}
    [data-testid="stNumberInput"] button:hover {background:#F4DDEC !important;}
    [data-testid="stSelectbox"] [data-baseweb="select"] > div,
    [data-testid="stMultiSelect"] [data-baseweb="select"] > div {background:#fffaff !important; color:#5b4770 !important; border:2px solid #e8cfe1 !important; border-radius:14px !important;}
    [data-testid="stSelectbox"] [data-baseweb="select"] span,
    [data-testid="stMultiSelect"] [data-baseweb="select"] span {color:#5b4770 !important; -webkit-text-fill-color:#5b4770 !important;}
    [data-baseweb="popover"] [role="listbox"], [data-baseweb="menu"] {background:#fffaff !important; color:#5b4770 !important;}
    [data-baseweb="popover"] [role="option"], [data-baseweb="menu"] [role="option"] {background:#fffaff !important; color:#5b4770 !important;}
    [data-baseweb="popover"] [role="option"]:hover, [data-baseweb="menu"] [role="option"]:hover {background:#fbe7f3 !important; color:#5b4770 !important;}
    .chibi-table-wrap {overflow-x:auto; border:2px solid #f0cfe0; border-radius:20px; background:rgba(255,255,255,.82); box-shadow:0 8px 20px rgba(134,101,156,.08);}
    .chibi-table {width:100%; border-collapse:collapse; color:#5b4770; min-width:680px;}
    .chibi-table th {background:#f7dbea; color:#684d7b; text-align:left; padding:12px 14px; font-weight:800;}
    .chibi-table td {padding:11px 14px; border-top:1px solid #f1dce8; color:#5b4770;}
    .chibi-table tr:nth-child(even) td {background:#fffafd;}
    .chibi-hero {display:flex; align-items:center; gap:20px; padding:22px 26px; margin:8px 0 24px; border-radius:28px; background:linear-gradient(110deg,#ffdceb,#e9e0ff 58%,#dff7ff); border:2px solid #f2c8df; box-shadow:0 10px 24px rgba(134,101,156,.10);}
    .chibi-face {font-size:42px; line-height:1; white-space:nowrap;}
    .shop-item-icon {display:flex; align-items:center; justify-content:center; min-width:0; min-height:48px; font-size:30px; line-height:1.1; white-space:nowrap; overflow:visible;}
    .chibi-title {font-size:24px; font-weight:800; color:#654b78; margin-bottom:4px;}
    .chibi-subtitle {color:#886d91; font-size:15px;}
    .cute-note {padding:12px 16px; border-radius:18px; background:#fff7fc; border:2px dashed #e8b9d3; color:#765777; margin:10px 0 18px;}
    /* The phone launcher is a regular Streamlit button with a small
       server-backed panel.  It does not depend on popover/expander DOM
       details, so the tap target stays reliable across Streamlit versions. */
    .st-key-mobile_nav_button {position:fixed !important; top:8px; left:8px; z-index:2147483647 !important; width:48px; pointer-events:auto !important;}
    .st-key-mobile_nav_button button,
    .st-key-mobile_nav_button button:hover,
    .st-key-mobile_nav_button button:focus,
    .st-key-mobile_nav_button button:focus-visible,
    .st-key-mobile_nav_button button:active {border:0 !important; outline:none !important; box-shadow:none !important; background:transparent !important; color:#684d7b !important; font-size:27px; padding:2px 6px; min-height:42px; -webkit-tap-highlight-color:transparent;}
    .st-key-mobile_nav_button button p,
    .st-key-mobile_nav_button button span {font-size:27px !important; line-height:1 !important; margin:0 !important; color:#684d7b !important;}
    .st-key-mobile_nav_panel {position:fixed !important; top:55px; left:8px; z-index:2147483647 !important; width:min(280px,calc(100vw - 16px)); max-height:calc(100vh - 65px); overflow-y:auto; padding:10px 12px 12px; border:2px solid #efb8d6; border-radius:20px; background:rgba(255,250,255,.98); box-shadow:0 12px 28px rgba(91,71,112,.2); pointer-events:auto !important;}
    .st-key-mobile_nav_panel .stButton > button {width:100%; min-height:2.6rem; margin:3px 0; touch-action:manipulation;}
    @media (min-width: 701px) {
        /* Keep the app's own navigation launcher visible on desktop too. */
        .st-key-mobile_nav_button {display:block !important; visibility:visible !important; opacity:1 !important;}
        .st-key-mobile_nav_panel {display:block !important;}
        /* Keep the native collapsed-sidebar control available. The custom
           launcher is injected by an optional companion panel, so hiding this
           control made navigation disappear when that panel was disabled. */
        [data-testid="stSidebarCollapsedControl"] {
            display:block !important;
            visibility:visible !important;
            opacity:1 !important;
            pointer-events:auto !important;
        }
        [data-testid="stSidebarCollapsedControl"] button {
            display:flex !important;
            align-items:center !important;
            justify-content:center !important;
            width:44px !important;
            height:44px !important;
            min-width:44px !important;
            min-height:44px !important;
            padding:0 !important;
            border:2px solid #efb8d6 !important;
            border-radius:14px !important;
            background:#fffaff !important;
            color:#684d7b !important;
            box-shadow:0 8px 18px rgba(91,71,112,.18) !important;
            pointer-events:auto !important;
        }
        [data-testid="stSidebarCollapsedControl"] button:hover,
        [data-testid="stSidebarCollapsedControl"] button:focus,
        [data-testid="stSidebarCollapsedControl"] button:focus-visible {
            border-color:#d99ac0 !important;
            background:#fff1f8 !important;
            color:#5b4770 !important;
            outline:none !important;
        }
        [data-testid="stSidebarCollapsedControl"] svg {
            width:22px !important;
            height:22px !important;
            color:#684d7b !important;
            fill:#684d7b !important;
        }
    }
    @media (max-width: 700px) {
        .block-container {padding: .75rem .75rem 1.5rem !important;}
        /* Streamlit's desktop sidebar is hidden on a phone; the fixed
           launcher above is the single, tappable mobile navigation control. */
        [data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"] {display:none !important;}
        .st-key-mobile_nav_button {display:block !important; visibility:visible !important; opacity:1 !important;}
        h1 {font-size: 1.8rem;}
        h2 {font-size: 1.35rem;}
        .chibi-hero {padding:18px; gap:12px;}
        .chibi-face {font-size:30px;}
        .shop-item-icon {font-size:24px; min-height:42px;}
        .chibi-title {font-size:19px;}
        .stButton button {min-height: 2.8rem; width: 100%;}
        [data-testid="stDialog"], .stDialog {padding:2vh 0 !important;}
        [data-testid="stDialog"] > div, .stDialog > div {width:98vw !important; max-width:98vw !important; min-height:96vh !important; border-radius:24px !important;}
        [data-testid="stDialog"] .block-container, .stDialog .block-container {padding:1rem .85rem 1.5rem !important;}
        .bts-surface {width:0; height:0; min-height:0; margin:0; padding:0; overflow:visible;}
        .bts-scene, .bts-scene-left, .bts-scene-right {position:fixed !important; width:max-content; max-width:calc(100vw - 12px); margin:0;}
        .bts-scene-right {flex-direction:row-reverse;}
        .bts-character, .bts-vector-fallback {width:82px; height:132px;}
        .bts-speech {min-width:0; max-width:calc(100vw - 96px); flex:1 1 auto; padding:10px 12px;}
        .bts-quote {font-size:14px;}
        .streak-card {align-items:flex-start; flex-direction:column; gap:6px;}
        .streak-meta {text-align:left;}
    }

    /* Mochi music library: soft controls and inline clickable lyric vocabulary */
    [data-testid="stSelectbox"] [data-baseweb="select"] > div,
    [data-testid="stSelectbox"] [data-baseweb="select"] input,
    [data-testid="stSelectbox"] [data-baseweb="select"] span {
        background-color:#fffaff !important; color:#5b4770 !important;
        -webkit-text-fill-color:#5b4770 !important;
    }

    /* Selectbox: BaseWeb paints its inner combobox, not just the wrapper. */
    div[data-testid="stSelectbox"] div[data-baseweb="select"],
    div[data-testid="stSelectbox"] div[data-baseweb="select"] > div,
    div[data-testid="stSelectbox"] div[role="combobox"],
    div[data-testid="stSelectbox"] div[aria-haspopup="listbox"],
    div[data-testid="stSelectbox"] div[data-baseweb="select"] [data-baseweb="select"] {
        background:#fff9fd !important;
        background-color:#fff9fd !important;
        color:#59446d !important;
        border-color:#eac7df !important;
        box-shadow:none !important;
        color-scheme:light !important;
    }
    div[data-testid="stSelectbox"] div[data-baseweb="select"] > div {
        border:2px solid #eac7df !important;
        border-radius:14px !important;
    }
    div[data-testid="stSelectbox"] div[role="combobox"] *,
    div[data-testid="stSelectbox"] div[data-baseweb="select"] span,
    div[data-testid="stSelectbox"] div[data-baseweb="select"] svg {
        color:#59446d !important;
        fill:#59446d !important;
        -webkit-text-fill-color:#59446d !important;
    }
    div[data-baseweb="popover"] ul[role="listbox"],
    div[data-baseweb="popover"] li[role="option"],
    div[data-baseweb="popover"] div[role="option"] {
        background:#fff9fd !important;
        color:#59446d !important;
        color-scheme:light !important;
    }
    div[data-baseweb="popover"] li[role="option"]:hover,
    div[data-baseweb="popover"] div[role="option"]:hover {
        background:#f9e4f2 !important;
    }

    /* All vocabulary and music filters: force the actual BaseWeb control light. */
    div[data-testid="stSelectbox"] div[data-baseweb="select"] > div,
    div[data-testid="stSelectbox"] [role="combobox"],
    div[data-testid="stSelectbox"] [data-baseweb="select"] [role="combobox"],
    div[data-testid="stSelectbox"] [data-baseweb="select"] > div > div,
    div[data-testid="stSelectbox"] [data-baseweb="select"] input,
    div[data-testid="stMultiSelect"] div[data-baseweb="select"] > div,
    div[data-testid="stMultiSelect"] [role="combobox"] {
      background: #fff9fd !important;
      background-color: #fff9fd !important;
      color: #59446d !important;
      -webkit-text-fill-color: #59446d !important;
      color-scheme: light !important;
    }
    div[data-testid="stSelectbox"] [data-baseweb="select"] > div,
    div[data-testid="stMultiSelect"] [data-baseweb="select"] > div {
      border: 1.5px solid #e7bedc !important;
      border-radius: 12px !important;
      box-shadow: none !important;
    }
    div[data-testid="stSelectbox"] [data-baseweb="select"] *,
    div[data-testid="stMultiSelect"] [data-baseweb="select"] * {
      color: #59446d !important;
      -webkit-text-fill-color: #59446d !important;
    }
    div[data-baseweb="popover"] [role="listbox"],
    div[data-baseweb="popover"] [role="option"] {
      background: #fff9fd !important;
      color: #59446d !important;
    }
    div[data-baseweb="popover"] [role="option"]:hover {
      background: #f9e4f2 !important;
    }

    .mochi-lyric-line {color:#58416f; font-size:1.05rem; line-height:1.85; margin-top:.45rem;}
    .mochi-lyric-link, .mochi-lyric-link:visited {
        color:#a43e82 !important; font-weight:700; text-decoration:underline !important;
        text-decoration-color:#e6a2cb !important; text-underline-offset:3px;
        background:transparent !important; border:0 !important; padding:0 !important;
    }
    .mochi-lyric-link:hover {color:#772c76 !important; background:#fce4f1 !important; border-radius:3px;}

    /* Final widget pass: keep all interactive controls on Mochi colors after Streamlit defaults. */
    [data-testid="stTextInput"] input:not([aria-label^="Answer for card "]),
    [data-testid="stTextArea"] textarea,
    [data-testid="stDateInput"] input,
    [data-testid="stTimeInput"] input,
    [data-testid="stNumberInput"] input {
        background:#fff9fd !important; background-color:#fff9fd !important;
        border:2px solid #eac7df !important; border-radius:14px !important;
        color:#59446d !important; -webkit-text-fill-color:#59446d !important;
        caret-color:#59446d !important; color-scheme:light !important;
    }
    [data-testid="stTextInput"] input::placeholder,
    [data-testid="stTextArea"] textarea::placeholder {color:#9b82a5 !important; -webkit-text-fill-color:#9b82a5 !important; opacity:1 !important;}
    [data-testid="stTextInput"] [data-baseweb="base-input"] > div,
    [data-testid="stTextArea"] [data-baseweb="base-input"] > div,
    [data-testid="stDateInput"] [data-baseweb="input"] > div,
    [data-testid="stNumberInput"] [data-baseweb="input"] > div {
        background:#fff9fd !important; border-color:#eac7df !important; color:#59446d !important;
    }
    [data-testid="stButton"] button[kind="primary"],
    [data-testid="stFormSubmitButton"] button,
    button[kind="primary"] {background:linear-gradient(110deg,#fbe7f3,#eee7ff) !important; color:#59446d !important; border-color:#eac7df !important;}
    [data-testid="stButton"] button[kind="secondary"],
    [data-testid="stButton"] button:not([kind="primary"]) {background:#fff9fd !important; color:#59446d !important; border-color:#eac7df !important;}
    [data-testid="stAlert"] {background:#fff8fc !important; border-color:#efc4de !important; color:#59446d !important;}
    [data-testid="stAlert"] * {color:#59446d !important;}


    /* High-contrast Mochi colors for native selects, BaseWeb menus, and notices. */
    select, select option, select optgroup {
        background-color:#fff9fd !important;
        color:#59446d !important;
        color-scheme:light !important;
    }
    select:focus, select:focus-visible {
        outline-color:#d66ea8 !important;
    }
    [data-baseweb="popover"], [data-baseweb="popover"] > div,
    [data-baseweb="popover"] [role="listbox"],
    [data-baseweb="popover"] [role="option"],
    [data-baseweb="menu"], [data-baseweb="menu"] [role="option"],
    [role="listbox"], [role="option"] {
        color-scheme:light !important;
        background-color:#fff9fd !important;
        color:#59446d !important;
        -webkit-text-fill-color:#59446d !important;
    }
    [data-baseweb="popover"] [role="option"] *,
    [data-baseweb="menu"] [role="option"] *, [role="option"] * {
        background-color:transparent !important;
        color:#59446d !important;
        -webkit-text-fill-color:#59446d !important;
    }
    [data-baseweb="popover"] [role="option"][aria-selected="true"],
    [data-baseweb="menu"] [role="option"][aria-selected="true"],
    [role="option"][aria-selected="true"] {
        background-color:#f3dced !important;
        color:#59446d !important;
    }
    [data-baseweb="popover"] [role="option"]:hover,
    [data-baseweb="menu"] [role="option"]:hover, [role="option"]:hover {
        background-color:#f9e4f2 !important;
        color:#59446d !important;
    }
    [data-testid="stSelectbox"] [data-baseweb="select"] > div,
    [data-testid="stMultiSelect"] [data-baseweb="select"] > div {
        background:#fff9fd !important;
        background-color:#fff9fd !important;
        color:#59446d !important;
        border-color:#eac7df !important;
        color-scheme:light !important;
    }
    [data-testid="stSelectbox"] [aria-invalid="true"],
    [data-testid="stMultiSelect"] [aria-invalid="true"] {
        border-color:#d66ea8 !important;
        box-shadow:0 0 0 1px #d66ea8 !important;
    }
    [data-testid="stAlert"], .stAlert,
    [data-testid="stNotification"] {
        background:#fff8fc !important;
        background-color:#fff8fc !important;
        background-image:none !important;
        border-color:#efc4de !important;
        color:#59446d !important;
        color-scheme:light !important;
    }
    [data-testid="stAlert"] > div,
    [data-testid="stAlert"] [role="alert"],
    [data-testid="stAlert"] [data-testid="stMarkdownContainer"],
    .stAlert > div, [data-testid="stNotification"] > div {
        background:transparent !important;
        background-color:transparent !important;
        color:#59446d !important;
    }
    [data-testid="stAlert"] *, .stAlert *,
    [data-testid="stNotification"] * {
        color:#59446d !important;
        -webkit-text-fill-color:#59446d !important;
    }
    [data-testid="stAlert"] svg, .stAlert svg,
    [data-testid="stNotification"] svg {
        color:#a85d8e !important;
        fill:#a85d8e !important;
    }


    /* Final alert pass: Streamlit success/info children must not inherit dark theme fills. */
    html body [data-testid="stAlert"],
    html body [data-testid="stAlert"] > div,
    html body [data-testid="stAlert"] > div > div,
    html body [data-testid="stAlert"] [role="alert"],
    html body [data-testid="stAlert"] [data-baseweb="notification"],
    html body [data-testid="stNotification"],
    html body [data-baseweb="notification"] {
        background:#fff8fc !important;
        background-color:#fff8fc !important;
        background-image:none !important;
        border-color:#efc4de !important;
        color:#59446d !important;
        -webkit-text-fill-color:#59446d !important;
        color-scheme:light !important;
    }
    html body [data-testid="stAlert"] *,
    html body [data-testid="stNotification"] *,
    html body [data-baseweb="notification"] * {
        background-color:#fff8fc !important;
        background-image:none !important;
        color:#59446d !important;
        -webkit-text-fill-color:#59446d !important;
    }
    html body [data-testid="stAlert"]::before,
    html body [data-testid="stAlert"]::after,
    html body [data-testid="stAlert"] *::before,
    html body [data-testid="stAlert"] *::after {
        background-color:#fff8fc !important;
        background-image:none !important;
    }
    html body [data-testid="stAlert"] svg,
    html body [data-testid="stNotification"] svg,
    html body [data-baseweb="notification"] svg {
        color:#a85d8e !important;
        fill:#a85d8e !important;
    }
    :root, html, body, .stApp { color-scheme:light !important; }
    html body [data-baseweb="popover"], html body [data-baseweb="popover"] *,
    html body [data-baseweb="menu"], html body [data-baseweb="menu"] *,
    html body [role="listbox"], html body [role="listbox"] *,
    html body [role="option"], html body [role="option"] * {
        color-scheme:light !important; color:#59446d !important;
        -webkit-text-fill-color:#59446d !important;
    }
    html body [data-baseweb="popover"], html body [data-baseweb="menu"],
    html body [role="listbox"] { background:#fff9fd !important; background-color:#fff9fd !important; }
    html body [data-baseweb="popover"] [role="option"],
    html body [data-baseweb="menu"] [role="option"], html body [role="option"] {
        background:#fff9fd !important; background-color:#fff9fd !important;
    }
    html body [data-baseweb="popover"] [role="option"][aria-selected="true"],
    html body [data-baseweb="menu"] [role="option"][aria-selected="true"],
    html body [role="option"][aria-selected="true"] { background:#f4ddec !important; }
    html body [data-baseweb="popover"] [role="option"]:hover,
    html body [data-baseweb="menu"] [role="option"]:hover,
    html body [role="option"]:hover { background:#f9e4f2 !important; }
    html body [data-testid="stAlert"], html body [data-testid="stNotification"],
    html body [data-baseweb="notification"] {
        background:#fff8fc !important; background-color:#fff8fc !important;
        background-image:none !important; border-color:#efc4de !important;
        color:#59446d !important; color-scheme:light !important;
    }
    html body [data-testid="stAlert"] *, html body [data-testid="stNotification"] *,
    html body [data-baseweb="notification"] * {
        color:#59446d !important; -webkit-text-fill-color:#59446d !important;
    }
    /* Final high-specificity light-theme overrides for dropdowns and notices.
       Streamlit portals may sit outside the component's local DOM subtree. */
    html body div[data-baseweb="popover"], html body div[data-baseweb="popover"] > div,
    html body div[data-baseweb="popover"] [role="listbox"],
    html body div[data-baseweb="menu"], html body div[data-baseweb="menu"] [role="option"] {
        color-scheme:light !important; background:#fff9fd !important;
        background-color:#fff9fd !important; color:#514064 !important;
        -webkit-text-fill-color:#514064 !important;
    }
    html body div[data-baseweb="popover"] [role="option"] *,
    html body div[data-baseweb="menu"] [role="option"] * {
        color:#514064 !important; -webkit-text-fill-color:#514064 !important;
    }
    html body div[data-baseweb="popover"] [role="option"][aria-selected="true"],
    html body div[data-baseweb="menu"] [role="option"][aria-selected="true"] {background:#f4ddec !important;}
    html body [data-testid="stAlert"], html body [data-testid="stNotification"],
    html body [data-baseweb="notification"] {
        color-scheme:light !important; background:#fff8fc !important;
        background-color:#fff8fc !important; color:#514064 !important;
        -webkit-text-fill-color:#514064 !important;
    }
    html body [data-testid="stAlert"] *, html body [data-testid="stNotification"] *,
    html body [data-baseweb="notification"] * {color:#514064 !important; -webkit-text-fill-color:#514064 !important;}

</style>
""", unsafe_allow_html=True)


NAV_PAGES = ("Dashboard", "Review", "Lessons", "Progress")


def render_mobile_navigation():
    """Render a reliable tappable mobile menu before the sidebar radio."""
    def toggle_mobile_menu():
        st.session_state["mobile_menu_open"] = not st.session_state.get("mobile_menu_open", False)

    def select_mobile_page(page_name):
        st.session_state["nav"] = page_name
        st.session_state["nav_menu"] = page_name
        st.session_state["mobile_menu_open"] = False

    with st.container(key="mobile_nav_button"):
        st.button(
            "☰",
            key="mobile_nav_toggle",
            help="Open navigation",
            on_click=toggle_mobile_menu,
        )
    if not st.session_state.get("mobile_menu_open", False):
        return
    with st.container(key="mobile_nav_panel"):
        st.markdown("### Navigate")
        current = st.session_state.get("nav", "Dashboard")
        for page_name in NAV_MENU_PAGES:
            label = ("● " if page_name == current else "○ ") + page_name
            st.button(
                label,
                key=f"mobile_nav_{page_name}",
                use_container_width=True,
                on_click=select_mobile_page,
                args=(page_name,),
            )


def db():
    if SUPABASE_DB_URL:
        if psycopg2 is None:
            raise RuntimeError("SUPABASE_DB_URL is set, but psycopg2-binary is missing from requirements.txt")
        cached_connection = st.session_state.get("_supabase_connection")
        if cached_connection is not None and hasattr(cached_connection, "ensure_alive") and getattr(cached_connection.raw, "closed", 1) == 0:
            return cached_connection
        if cached_connection is not None:
            try:
                cached_connection.raw.close()
            except Exception:
                pass
        cached_connection = PostgresConnection(SUPABASE_DB_URL)
        st.session_state["_supabase_connection"] = cached_connection
        return cached_connection
    c = sqlite3.connect(DB_PATH)
    # Match the mapping-style rows returned by the Postgres adapter. Review
    # cards use .get() for optional migrated fields; sqlite3.Row has no .get()
    # and otherwise fails as soon as the local SQLite fallback renders one.
    c.row_factory = lambda cursor, values: CompatRow(
        {column[0]: values[index] for index, column in enumerate(cursor.description)}
    )
    return c


def today():
    return datetime.now(APP_TIMEZONE).date().isoformat()


def lock_bootstrap(c):
    """Serialize schema and seed migrations without a cancellable lock wait."""
    if is_postgres_connection(c):
        # pg_advisory_xact_lock blocks inside one statement. Supabase's
        # statement_timeout can cancel that wait and prevent the app rendering.
        # Try the transaction-scoped lock briefly, roll back the empty trial
        # transaction when busy, then retry until the other bootstrap finishes.
        deadline = time.monotonic() + 300
        delay = 0.5
        while True:
            row = c.execute(
                "SELECT pg_try_advisory_xact_lock(81620417) AS acquired"
            ).fetchone()
            if row and row["acquired"]:
                return
            c.raw.rollback()
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "Database startup is still busy after 5 minutes. "
                    "Close any other app sessions and restart the deployment."
                )
            time.sleep(delay)
            delay = min(delay * 1.5, 2.0)


def init_db():
    c = db()
    lock_bootstrap(c)
    c.executescript("""
    CREATE TABLE IF NOT EXISTS lessons (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        unit INTEGER NOT NULL,
        lesson_number INTEGER UNIQUE NOT NULL,
        title TEXT NOT NULL,
        pattern TEXT NOT NULL,
        explanation TEXT NOT NULL,
        source_url TEXT NOT NULL,
        status TEXT DEFAULT 'locked'
    );
    CREATE TABLE IF NOT EXISTS cards (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lesson_id INTEGER NOT NULL,
        prompt TEXT NOT NULL,
        translation TEXT NOT NULL,
        answer TEXT NOT NULL,
        hint TEXT NOT NULL,
        explanation TEXT NOT NULL,
        answer_form TEXT DEFAULT '',
        seed_index INTEGER,
        blank_text TEXT DEFAULT '',
        english_highlight TEXT DEFAULT '',
        free_grammar_variants TEXT DEFAULT '[]',
        noun_ending_rule TEXT DEFAULT '',
        flexible_grammar_span TEXT DEFAULT '',
        free_word_span TEXT DEFAULT '',
        related_grammar TEXT DEFAULT '',
        grammar_contrast TEXT DEFAULT '',
        speech_level_override TEXT DEFAULT '',
        show_base_form INTEGER NOT NULL DEFAULT 1
    );
    CREATE TABLE IF NOT EXISTS reviews (
        card_id INTEGER PRIMARY KEY,
        level INTEGER DEFAULT 0,
        next_review TEXT DEFAULT '2999-01-01',
        due_at TEXT DEFAULT '2999-01-01T00:00:00',
        last_review TEXT,
        last_result TEXT,
        mistakes INTEGER DEFAULT 0,
        active INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS answer_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        card_id INTEGER NOT NULL,
        result TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS wallet (id INTEGER PRIMARY KEY CHECK(id=1), crystals INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS reward_events (event_key TEXT PRIMARY KEY, amount INTEGER NOT NULL, created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS shop_items (id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, price INTEGER NOT NULL, icon TEXT NOT NULL, description TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS inventory (item_id TEXT PRIMARY KEY, purchased_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS daily_lessons (
        day TEXT NOT NULL,
        lesson_id INTEGER NOT NULL,
        status TEXT DEFAULT 'new',
        PRIMARY KEY(day, lesson_id)
    );
    CREATE TABLE IF NOT EXISTS study_activity (
        day TEXT PRIMARY KEY,
        lessons INTEGER NOT NULL DEFAULT 0,
        reviews INTEGER NOT NULL DEFAULT 0,
        last_activity TEXT NOT NULL
    );
    """)
    # A retired review row belongs to an old card that was removed from the
    # checked-in lesson pack.  Keep the row and its history for progress
    # safety, but never put it back into a deck when its lesson is activated.
    # ALTER TABLE is needed because deployed databases predate this column.
    review_migrations = {
        "due_at": "TEXT DEFAULT '2999-01-01T00:00:00'",
        "last_result": "TEXT",
        "retired": "INTEGER NOT NULL DEFAULT 0",
    }
    if is_postgres_connection(c):
        # Do not issue a no-op ALTER TABLE on every Streamlit startup.  Even
        # ``ADD COLUMN IF NOT EXISTS`` takes an ACCESS EXCLUSIVE lock on the
        # table in PostgreSQL.  A review query from another browser can then
        # hold that lock long enough for Supabase to cancel startup with
        # psycopg2.errors.QueryCanceled.  The advisory lock above serializes
        # the one real migration, so an explicit schema check is both safer
        # and faster for already-migrated databases.
        postgres_columns = lambda table: {
            row["name"]
            for row in c.execute(
                """
                SELECT column_name AS name
                FROM information_schema.columns
                WHERE table_schema='public' AND table_name=?
                """,
                (table,),
            ).fetchall()
        }
        card_columns = postgres_columns("cards")
        if "answer_form" not in card_columns:
            c.execute("ALTER TABLE cards ADD COLUMN answer_form TEXT DEFAULT ''")
        if "seed_index" not in card_columns:
            c.execute("ALTER TABLE cards ADD COLUMN seed_index INTEGER")
        for column, definition in {"blank_text":"TEXT DEFAULT ''", "english_highlight":"TEXT DEFAULT ''", "free_grammar_variants":"TEXT DEFAULT '[]'", "noun_ending_rule":"TEXT DEFAULT ''", "flexible_grammar_span":"TEXT DEFAULT ''", "free_word_span":"TEXT DEFAULT ''", "related_grammar":"TEXT DEFAULT ''", "grammar_contrast":"TEXT DEFAULT ''", "speech_level_override":"TEXT DEFAULT ''", "show_base_form":"INTEGER NOT NULL DEFAULT 1"}.items():
            if column not in card_columns:
                c.execute(f"ALTER TABLE cards ADD COLUMN {column} {definition}")
        review_columns = postgres_columns("reviews")
        for column, definition in review_migrations.items():
            if column not in review_columns:
                c.execute(f"ALTER TABLE reviews ADD COLUMN {column} {definition}")
    else:
        review_columns = {row[1] for row in c.execute("PRAGMA table_info(reviews)").fetchall()}
        card_columns = {row[1] for row in c.execute("PRAGMA table_info(cards)").fetchall()}
        if "answer_form" not in card_columns:
            c.execute("ALTER TABLE cards ADD COLUMN answer_form TEXT DEFAULT ''")
        if "seed_index" not in card_columns:
            c.execute("ALTER TABLE cards ADD COLUMN seed_index INTEGER")
        for column, definition in {"blank_text":"TEXT DEFAULT ''", "english_highlight":"TEXT DEFAULT ''", "free_grammar_variants":"TEXT DEFAULT '[]'", "noun_ending_rule":"TEXT DEFAULT ''", "flexible_grammar_span":"TEXT DEFAULT ''", "free_word_span":"TEXT DEFAULT ''", "related_grammar":"TEXT DEFAULT ''", "grammar_contrast":"TEXT DEFAULT ''", "speech_level_override":"TEXT DEFAULT ''", "show_base_form":"INTEGER NOT NULL DEFAULT 1"}.items():
            if column not in card_columns:
                c.execute(f"ALTER TABLE cards ADD COLUMN {column} {definition}")
        for column, definition in review_migrations.items():
            if column not in review_columns:
                c.execute(f"ALTER TABLE reviews ADD COLUMN {column} {definition}")
    c.execute("UPDATE reviews SET due_at=next_review || 'T00:00:00' WHERE due_at IS NULL")
    c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('start_unit','2')")
    c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('new_lessons_per_day','2')")
    # The current course plan is two new lessons per day. Keep this migration
    # explicit so an older database that used three is corrected as well.
    c.execute("UPDATE settings SET value='2' WHERE key='new_lessons_per_day'")
    c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('active_face','face_bunny')")
    c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('active_design','design_lavender')")
    c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('active_frame','frame_sakura')")
    c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('active_tracker','tracker_mochi')")
    c.commit()
    c.close()


def import_seed_once():
    if not SEED_PATH.exists():
        return
    c = db()
    lock_bootstrap(c)
    data = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    for lesson in data["lessons"]:
        # An older deployment could already contain Unit 2+ while never
        # importing the completed foundation lessons 0–25. A database that
        # contains any lesson is therefore not proof that this seed pack is
        # complete. Add only missing lesson numbers; existing lessons and
        # their review history remain untouched and are refreshed by the
        # content sync below.
        existing = c.execute(
            "SELECT id FROM lessons WHERE lesson_number=?",
            (lesson["lesson_number"],),
        ).fetchone()
        if existing:
            continue
        cur = c.execute("""
            INSERT INTO lessons(unit,lesson_number,title,pattern,explanation,source_url,status)
            VALUES(?,?,?,?,?,?,?)
        """, (lesson["unit"], lesson["lesson_number"], lesson["title"], lesson["pattern"],
              lesson["explanation"], lesson["source_url"],
              "available" if lesson["lesson_number"] >= 26 else "completed"))
        lesson_id = cur.lastrowid
        for seed_index, card in enumerate(lesson["cards"], start=1):
            card_id = c.execute("""
                INSERT INTO cards(lesson_id,prompt,translation,answer,hint,explanation,answer_form,seed_index,related_grammar,grammar_contrast)
                VALUES(?,?,?,?,?,?,?,?,?,?)
            """, (lesson_id, card["prompt"], card["translation"], card["answer"],
                  card["hint"], card["explanation"], card.get("answer_form", ""), seed_index,
                  card.get("related_grammar", ""), card.get("grammar_contrast", ""))).lastrowid
            c.execute("INSERT INTO reviews(card_id) VALUES(?)", (card_id,))
    c.commit()
    c.close()


def import_extended_seeds():
    """Add later lesson packs without rebuilding or overwriting the database."""
    c = db()
    lock_bootstrap(c)
    for seed_path in EXTENDED_SEED_PATHS:
        if not seed_path.exists():
            continue
        data = json.loads(seed_path.read_text(encoding="utf-8"))
        for lesson in data.get("lessons", []):
            # The app can have several browser sessions on first deployment.
            # Insert-or-ignore at the database level avoids the check-then-
            # insert race that previously blocked lessons_lesson_number_key.
            if is_postgres_connection(c):
                inserted = c.execute("""
                    INSERT INTO lessons(unit,lesson_number,title,pattern,explanation,source_url,status)
                    VALUES(?,?,?,?,?,?,?)
                    ON CONFLICT (lesson_number) DO NOTHING
                    RETURNING id
                """, (lesson["unit"], lesson["lesson_number"], lesson["title"], lesson["pattern"],
                      lesson["explanation"], lesson["source_url"], "available")).fetchone()
                if not inserted:
                    # Another session already owns this lesson.  Its cards
                    # are handled by sync_seed_card_content later in startup.
                    continue
                lesson_id = inserted["id"]
            else:
                existing = c.execute("SELECT id FROM lessons WHERE lesson_number=?", (lesson["lesson_number"],)).fetchone()
                if existing:
                    continue
                lesson_id = c.execute("""
                    INSERT INTO lessons(unit,lesson_number,title,pattern,explanation,source_url,status)
                    VALUES(?,?,?,?,?,?,?)
                """, (lesson["unit"], lesson["lesson_number"], lesson["title"], lesson["pattern"],
                      lesson["explanation"], lesson["source_url"], "available")).lastrowid
            for seed_index, card in enumerate(lesson.get("cards", []), start=1):
                card_id = c.execute("""
                    INSERT INTO cards(lesson_id,prompt,translation,answer,hint,explanation,answer_form,seed_index,related_grammar,grammar_contrast)
                    VALUES(?,?,?,?,?,?,?,?,?,?)
                """, (lesson_id, card["prompt"], card["translation"], card["answer"],
                      card["hint"], card["explanation"], card.get("answer_form", ""), seed_index,
                      card.get("related_grammar", ""), card.get("grammar_contrast", ""))).lastrowid
                c.execute("INSERT INTO reviews(card_id) VALUES(?)", (card_id,))
            # Keep each lesson's write short so a cancelled browser request
            # cannot hold the unique lesson index for the entire course.
            if is_postgres_connection(c):
                c.commit()
    c.commit()
    c.close()


def _card_content_key(value):
    """Normalize a stable human-readable card key without changing content."""
    return re.sub(r"\s+", " ", str(value or "").strip())


def _match_seed_cards(existing_rows, seed_cards):
    """Match seed cards to old rows before changing any card text.

    Card IDs are database history, not content identity.  Once a database has
    a ``seed_index``, that position is the authoritative identity inside a
    lesson.  Older databases do not have it, so their translation is used as
    the first migration key and position is the final controlled fallback.
    Matching by position first on already-migrated rows is important: a
    corrected card can legitimately have the same translation as another card
    or a translation can change while the learner's SRS row must remain.
    """
    by_seed_index = {}
    for row in existing_rows:
        value = row["seed_index"]
        if value is None:
            continue
        try:
            value = int(value)
        except (TypeError, ValueError):
            continue
        by_seed_index.setdefault(value, []).append(row)

    by_translation = {}
    for row in existing_rows:
        by_translation.setdefault(_card_content_key(row["translation"]), []).append(row)
    unused_ids = {row["id"] for row in existing_rows}
    matches = []
    for index, seed_card in enumerate(seed_cards):
        seed_position = index + 1
        candidate = next(
            (row for row in by_seed_index.get(seed_position, []) if row["id"] in unused_ids),
            None,
        )
        if candidate is None:
            translation_key = _card_content_key(seed_card.get("translation", ""))
            candidate = next(
                (row for row in by_translation.get(translation_key, []) if row["id"] in unused_ids),
                None,
            )
        if candidate is None:
            candidate = next(
                (row for row in existing_rows if row["id"] in unused_ids),
                None,
            )
        if candidate is not None:
            unused_ids.remove(candidate["id"])
        matches.append((seed_card, candidate))
    obsolete = [row for row in existing_rows if row["id"] in unused_ids]
    return matches, obsolete


def sync_seed_card_content():
    """Refresh checked-in card text while preserving every review record.

    The first version of the deployed app imported a card only once.  That
    meant a corrected HTSK example stayed wrong in an existing database.  We
    now assign every seed card a stable position inside its lesson and update
    only the card content.  The first assignment uses the old translation
    mapping so an already-reviewed card keeps its meaning; after that, the
    durable ``seed_index`` makes every later migration deterministic.  Level,
    dates, mistakes, active state, and answer history are intentionally
    untouched.
    """
    c = db()
    lock_bootstrap(c)
    for seed_path in [SEED_PATH, *EXTENDED_SEED_PATHS]:
        if not seed_path.exists():
            continue
        data = json.loads(seed_path.read_text(encoding="utf-8"))
        for lesson_data in data.get("lessons", []):
            lesson = c.execute(
                "SELECT id FROM lessons WHERE lesson_number=?",
                (lesson_data["lesson_number"],),
            ).fetchone()
            if not lesson:
                continue
            existing = c.execute(
                "SELECT id, translation, seed_index FROM cards WHERE lesson_id=? ORDER BY id",
                (lesson["id"],),
            ).fetchall()
            matches, obsolete = _match_seed_cards(existing, lesson_data.get("cards", []))
            for seed_index, (card, old_row) in enumerate(matches, start=1):
                values = (
                    card["prompt"],
                    card["translation"],
                    card["answer"],
                    card["hint"],
                    card["explanation"],
                    card.get("answer_form", ""),
                    card.get("related_grammar", ""),
                    card.get("grammar_contrast", ""),
                )
                if old_row is not None:
                    c.execute(
                        "UPDATE reviews SET retired=0 WHERE card_id=?",
                        (old_row["id"],),
                    )
                    # A very old database can contain a card without its
                    # review row.  Recreate only that missing row with the
                    # default SRS state; existing progress is not touched.
                    c.execute(
                        "INSERT OR IGNORE INTO reviews(card_id) VALUES(?)",
                        (old_row["id"],),
                    )
                    c.execute(
                        """UPDATE cards
                           SET seed_index=?, prompt=?, translation=?, answer=?, hint=?, explanation=?, answer_form=?,
                               related_grammar=CASE WHEN COALESCE(related_grammar,'')='' THEN ? ELSE related_grammar END,
                               grammar_contrast=CASE WHEN COALESCE(grammar_contrast,'')='' THEN ? ELSE grammar_contrast END
                           WHERE id=?""",
                        (seed_index, *values, old_row["id"]),
                    )
                else:
                    card_id = c.execute(
                        """INSERT INTO cards
                           (lesson_id,prompt,translation,answer,hint,explanation,answer_form,seed_index,related_grammar,grammar_contrast)
                           VALUES(?,?,?,?,?,?,?,?,?,?)""",
                        (lesson["id"], *values[:6], seed_index, *values[6:]),
                    ).lastrowid
                    c.execute(
                        "INSERT OR IGNORE INTO reviews(card_id) VALUES(?)",
                        (card_id,),
                    )
            # A repaired seed can intentionally contain fewer cards than an
            # older deployed database.  Keep the old review/history rows for
            # progress safety, but take obsolete cards out of the active deck
            # so stale examples cannot reappear after an app update.
            if obsolete:
                obsolete_ids = [row["id"] for row in obsolete]
                placeholders = ",".join("?" for _ in obsolete_ids)
                c.execute(
                    f"UPDATE cards SET seed_index=NULL WHERE id IN ({placeholders})",
                    obsolete_ids,
                )
                c.execute(
                    f"UPDATE reviews SET active=0, retired=1 WHERE card_id IN ({placeholders})",
                    obsolete_ids,
                )
    c.commit()
    c.close()


def sync_htsk_metadata():
    """Keep lesson labels, links and availability aligned with the HTSK manifest."""
    c = db()
    lock_bootstrap(c)
    for number, guide in HTSK_GUIDES.items():
        lesson = c.execute(
            "SELECT id, status FROM lessons WHERE lesson_number=?", (int(number),)
        ).fetchone()
        if not lesson:
            continue
        if guide.get("source_status") == "published":
            # Older databases used ``locked`` for lessons that were already
            # present in the course pack.  The current app unlocks the whole
            # published HTSK queue and lets the daily queue reveal it in
            # order, so those stale flags must not hide new lessons forever.
            status = "available" if lesson["status"] in {"unavailable", "locked"} else lesson["status"]
            c.execute(
                "UPDATE lessons SET title=?, pattern=?, source_url=?, status=? WHERE id=?",
                (
                    guide["source_title"],
                    guide["source_pattern"],
                    guide["source_url"],
                    status,
                    lesson["id"],
                ),
            )
        else:
            c.execute(
                "UPDATE lessons SET title=?, pattern=?, source_url=?, status='unavailable' WHERE id=?",
                (
                    guide["source_title"],
                    guide.get("source_pattern") or "—",
                    guide["source_url"],
                    lesson["id"],
                ),
            )
            c.execute(
                "UPDATE reviews SET active=0, retired=1 WHERE card_id IN (SELECT id FROM cards WHERE lesson_id=?)",
                (lesson["id"],),
            )
            c.execute(
                "DELETE FROM daily_lessons WHERE lesson_id=? AND status='new'",
                (lesson["id"],),
            )
    c.commit()
    c.close()


def verify_live_card_content():
    """Verify that the live database contains the checked-in card content.

    A stale Streamlit resource cache used to make an old prompt look valid
    after a deployment.  The sync now runs with an explicit version key, and
    this second pass proves that every seeded card actually reached the live
    database before the app renders a page.
    """
    c = db()
    mismatches = []
    fields = ("prompt", "translation", "answer", "hint", "explanation", "answer_form")
    for seed_path in [SEED_PATH, *EXTENDED_SEED_PATHS]:
        if not seed_path.exists():
            continue
        data = json.loads(seed_path.read_text(encoding="utf-8"))
        for lesson_data in data.get("lessons", []):
            lesson_number = lesson_data["lesson_number"]
            lesson = c.execute(
                "SELECT id FROM lessons WHERE lesson_number=?",
                (lesson_number,),
            ).fetchone()
            if not lesson:
                mismatches.append((lesson_number, 0, "lesson_missing"))
                continue
            # ``retired`` is a scheduling/availability flag, not a content
            # flag. Lessons that HTSK has not published yet (203–208) keep
            # their seed cards in the database but are intentionally retired
            # by sync_htsk_metadata(). Excluding them here made a valid
            # database fail startup with a false card_missing/card_count
            # mismatch. Verify the stored text for every seeded card;
            # availability is handled separately by lesson/status queries.
            live_rows = c.execute(
                """
                SELECT cards.id, cards.seed_index, cards.prompt, cards.translation,
                       cards.answer, cards.hint, cards.explanation, cards.answer_form
                FROM cards
                WHERE cards.lesson_id=?
                  AND cards.seed_index IS NOT NULL
                ORDER BY cards.seed_index, cards.id
                """,
                (lesson["id"],),
            ).fetchall()
            live_by_index = {}
            for row in live_rows:
                live_by_index.setdefault(int(row["seed_index"]), row)
            seed_cards = lesson_data.get("cards", [])
            for index, seed_card in enumerate(seed_cards, start=1):
                live = live_by_index.get(index)
                if live is None:
                    mismatches.append((lesson_number, index, "card_missing"))
                    continue
                for field in fields:
                    live_value = "" if live[field] is None else live[field]
                    seed_value = seed_card.get(field, "")
                    seed_value = "" if seed_value is None else seed_value
                    if live_value != seed_value:
                        mismatches.append((lesson_number, index, field))
                        break
            if len(live_by_index) != len(seed_cards):
                mismatches.append((lesson_number, 0, "card_count"))
    c.close()
    if mismatches:
        # Keep the diagnostic safe (lesson/card/field only): Streamlit redacts
        # exception messages that contain Korean card text, which used to hide
        # the actual location of a real migration failure.
        lesson_number, card_index, field = mismatches[0]
        raise RuntimeError(
            f"Card content sync failed at lesson {lesson_number}, "
            f"card {card_index}, field {field}"
        )


# Bump this whenever card prompts/answers change. Existing databases keep
# their SRS levels and history, but every card is re-synced from the checked-in
# lesson JSON on the next startup. This prevents an old split-answer record
# from surviving after the seed content has been corrected.
CONTENT_SYNC_VERSION = "2026-10-07-full-answer-spans-and-speech-forms-v41"


def ensure_seed_bundle():
    """Fail loudly instead of showing stale card text from an old database."""
    missing = [path.name for path in [SEED_PATH, *EXTENDED_SEED_PATHS] if not path.exists()]
    if missing:
        names = ", ".join(missing)
        raise RuntimeError(
            "The complete lesson bundle is required next to korean_bunpro_app.py; "
            f"missing: {names}"
        )


@st.cache_resource(show_spinner="Preparing your Korean course…")
def bootstrap_app_data(sync_version):
    """Run database setup and content synchronization once per app process.

    The resource cache makes this startup-only. Do not use the database's
    content marker as an early return: an earlier deployment could write the
    marker before the corrected seed files arrived, leaving old split answers
    in an otherwise valid database. Running the idempotent sync at startup
    repairs those records while preserving SRS levels and answer history.
    """
    ensure_seed_bundle()
    init_db()
    # A deployed database already contains the verified V41 seed.  Re-running
    # the full lesson-by-lesson migration on every fresh Cloud worker can
    # leave the browser on a blank loading surface for several minutes.
    # Content changes always use a new sync_version, so this fast path keeps
    # the existing SRS history while avoiding redundant writes.
    marker_connection = db()
    marker = marker_connection.execute(
        "SELECT value FROM settings WHERE key='content_sync_version'"
    ).fetchone()
    if marker and marker["value"] == sync_version:
        marker_connection.close()
        st.session_state.pop("_content_query_cache", None)
        return
    # Existing deployments already contain the complete V41 course.  If the
    # marker was lost during a cancelled Cloud restart, do not replay the
    # whole migration just to recreate it: the row counts are a cheap,
    # deterministic completeness check for this fixed course bundle.
    course_counts = marker_connection.execute(
        "SELECT (SELECT COUNT(*) FROM lessons) AS lessons, "
        "(SELECT COUNT(*) FROM cards WHERE seed_index IS NOT NULL) AS cards"
    ).fetchone()
    if course_counts and int(course_counts["lessons"] or 0) >= 209 and int(course_counts["cards"] or 0) >= 1017:
        marker_connection.execute(
            "INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",
            ("content_sync_version", sync_version),
        )
        marker_connection.commit()
        marker_connection.close()
        st.session_state.pop("_content_query_cache", None)
        return
    marker_connection.close()
    import_seed_once()
    import_extended_seeds()
    sync_seed_card_content()
    sync_htsk_metadata()
    verify_live_card_content()
    # Static lesson/card query results can survive a Streamlit rerun in the
    # same browser session.  Do not let those pre-sync rows remain visible.
    st.session_state.pop("_content_query_cache", None)
    c = db()
    c.execute(
        "INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)",
        ("content_sync_version", sync_version),
    )
    c.commit()
    c.close()


def setting(key, default):
    cache = st.session_state.setdefault("_settings_cache", {})
    if key in cache:
        return cache[key]
    c = db()
    row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    c.close()
    value = row["value"] if row else default
    cache[key] = value
    return value


def award_crystals(*_args, **_kwargs):
    """Crystal rewards are disabled; legacy stored balances are left untouched."""
    return None


def streak_info():
    """Return the current and best consecutive study-day streaks."""
    # Rebuild streak days from every durable activity source. Older app builds
    # recorded grammar activity in answer_history and lesson completion in
    # daily_lessons; vocabulary reviews store their last review on each card.
    # Reading these alongside study_activity prevents a UI/code update from
    # making an existing streak appear to reset.
    activity = rows("SELECT day FROM study_activity WHERE lessons>0 OR reviews>0")
    activity += rows("SELECT day FROM daily_lessons WHERE status='studied'")
    # Derive dates from durable timestamps in the app's Budapest timezone.
    # Taking SUBSTR(timestamp, 1, 10) misattributes reviews made near midnight
    # when Postgres stores UTC while the dashboard uses Europe/Budapest.
    activity += rows("SELECT created_at AS day FROM answer_history")
    # Older app versions sometimes updated the SRS row without keeping a
    # matching answer_history row. The persisted review timestamp is also a
    # real completed review, so include it when rebuilding historical streaks.
    activity += rows("SELECT last_review AS day FROM reviews WHERE last_review IS NOT NULL")
    activity += rows("SELECT last_review AS day FROM v2_vocab_progress WHERE reviews>0 AND last_review IS NOT NULL")
    days = set()
    for row in activity:
        try:
            raw_day = row["day"]
            if isinstance(raw_day, datetime):
                # PostgreSQL drivers may return timestamp columns as datetime
                # objects. Convert them to the learner's timezone before
                # taking the calendar date (UTC near midnight can be the
                # previous or next Budapest day).
                if raw_day.tzinfo is not None:
                    raw_day = raw_day.astimezone(APP_TIMEZONE)
                else:
                    raw_day = raw_day.replace(tzinfo=timezone.utc).astimezone(APP_TIMEZONE)
                days.add(raw_day.date())
            elif isinstance(raw_day, date):
                days.add(raw_day)
            else:
                raw = str(raw_day).strip()
                if "T" in raw or " " in raw:
                    stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                    if stamp.tzinfo is not None:
                        stamp = stamp.astimezone(APP_TIMEZONE)
                    else:
                        # Older deployments wrote naive UTC timestamps. Treat
                        # these as UTC before deriving the learner's local day.
                        stamp = stamp.replace(tzinfo=timezone.utc).astimezone(APP_TIMEZONE)
                    days.add(stamp.date())
                else:
                    days.add(date.fromisoformat(raw[:10]))
        except (TypeError, ValueError):
            continue

    today_value = datetime.now(APP_TIMEZONE).date()
    # Ignore malformed/future activity rows so they cannot make today's
    # consecutive streak look longer than the calendar allows.
    days = {day_value for day_value in days if day_value <= today_value}
    active_today = today_value in days
    cursor = today_value if active_today else today_value - timedelta(days=1)
    current = 0
    while cursor in days:
        current += 1
        cursor -= timedelta(days=1)

    best = 0
    ordered = sorted(days)
    run = 0
    previous = None
    for day_value in ordered:
        if previous is not None and day_value == previous + timedelta(days=1):
            run += 1
        else:
            run = 1
        best = max(best, run)
        previous = day_value
    return {"current": current, "best": max(best, current), "active_today": active_today}


def record_activity(kind):
    """Count a lesson or review as study activity for the streak."""
    if kind not in {"lesson", "review"}:
        return streak_info()
    column = "lessons" if kind == "lesson" else "reviews"
    now = datetime.now(APP_TIMEZONE).isoformat(timespec="seconds")
    day = today()
    c = db()
    c.execute(
        "INSERT OR IGNORE INTO study_activity(day,lessons,reviews,last_activity) VALUES(?,?,?,?)",
        (day, 0, 0, now),
    )
    c.execute(
        f"UPDATE study_activity SET {column}={column}+1, last_activity=? WHERE day=?",
        (now, day),
    )
    c.commit()
    c.close()
    current = streak_info()
    # The event key makes this idempotent: reviewing ten cards today does not
    # multiply the streak bonus ten times.
    return current


def record_review_activity_in_connection(connection, now=None):
    """Persist that a real review answer was entered, including free retries.

    Near-miss grammar corrections do not change SRS progress, but they are
    still genuine study activity and should keep the calendar streak alive.
    The caller owns the transaction so a graded card can record its progress
    and activity together.
    """
    activity_day = today()
    stamp = now or datetime.now(APP_TIMEZONE).isoformat(timespec="seconds")
    connection.execute(
        "INSERT OR IGNORE INTO study_activity(day,lessons,reviews,last_activity) VALUES(?,?,?,?)",
        (activity_day, 0, 0, stamp),
    )
    connection.execute(
        "UPDATE study_activity SET reviews=reviews+1,last_activity=? WHERE day=?",
        (stamp, activity_day),
    )


def learner_level():
    """Map the furthest started lesson to the difficulty of the daily message."""
    started = one("SELECT MAX(lesson_number) AS n FROM lessons WHERE status='studying'")
    active = one("""
        SELECT MAX(lessons.lesson_number) AS n
        FROM lessons JOIN cards ON cards.lesson_id=lessons.id
        JOIN reviews ON reviews.card_id=cards.id
        WHERE reviews.active=1 AND reviews.retired=0
    """)
    highest = max(int(started["n"] or 0), int(active["n"] or 0))
    if highest < 51:
        level = 1
    elif highest < 101:
        level = 2
    elif highest < 151:
        level = 3
    elif highest < 176:
        level = 4
    else:
        level = 5
    return level, highest


def daily_bts_message():
    """Select a deterministic daily two-member encouragement at the user level."""
    cached = st.session_state.get("_daily_bts_message_cache")
    if cached and cached.get("day") == today():
        return cached["message"], cached["level"], cached["highest"]
    level, highest = learner_level()
    choices = [item for item in BTS_MOTIVATION if item["level"] == level]
    if not choices:
        choices = [item for item in BTS_MOTIVATION if item["level"] <= level]
    # Choose the pair independently from the wording.  The previous code
    # selected from a list containing only Jimin/Jung Kook and V/Jin, so the
    # remaining three members could never appear.
    day_number = date.today().toordinal()
    choice = dict(choices[day_number % len(choices)])
    ko_member, ko_icon, en_member, en_icon = BTS_PAIR_ROTATION[day_number % len(BTS_PAIR_ROTATION)]
    choice.update(
        ko_member=ko_member,
        ko_icon=ko_icon,
        en_member=en_member,
        en_icon=en_icon,
    )
    st.session_state["_daily_bts_message_cache"] = {
        "day": today(),
        "message": choice,
        "level": level,
        "highest": highest,
    }
    return choice, level, highest


def bts_character_image(member, fallback_icon):
    """Return a bundled chibi or a self-contained human fallback.

    The PNGs are included in the full project archive.  The vector fallback
    is intentional: if somebody uploads only the Python file through GitHub,
    the dashboard still shows a full-body chibi instead of silently falling
    back to a small animal emoji.
    """
    filename = BTS_ASSET_FILES.get(member)
    asset_path = BTS_ASSET_DIR / filename if filename else None
    if asset_path and asset_path.is_file():
        cache_key = (member, asset_path.stat().st_mtime_ns, asset_path.stat().st_size)
        cached = BTS_IMAGE_HTML_CACHE.get(cache_key)
        if cached is not None:
            return cached
        encoded = base64.b64encode(asset_path.read_bytes()).decode("ascii")
        cached = f'<img class="bts-character" src="data:image/png;base64,{encoded}" alt="Daily chibi character">'
        BTS_IMAGE_HTML_CACHE[cache_key] = cached
        return cached
    hair, outfit = BTS_VECTOR_PALETTE.get(member, ("#9276c9", "#5a477d"))
    skin = "#f4c7ad"
    return f'''<div class="bts-vector-fallback" role="img" aria-label="Daily chibi character">
        <svg class="bts-vector" viewBox="0 0 120 180" aria-hidden="true">
            <ellipse cx="60" cy="171" rx="28" ry="6" fill="rgba(91,71,112,.18)"/>
            <path d="M45 125 L43 158 Q43 164 49 164 L55 164 L59 132 Z" fill="#f7f2f7" stroke="#5b4770" stroke-width="2"/>
            <path d="M61 132 L65 164 L72 164 Q77 164 76 158 L74 125 Z" fill="#f7f2f7" stroke="#5b4770" stroke-width="2"/>
            <path d="M43 158 Q49 154 56 162 L57 168 L38 168 Q37 162 43 158 Z" fill="#ffffff" stroke="#5b4770" stroke-width="2"/>
            <path d="M64 162 Q71 154 77 158 Q82 162 81 168 L62 168 Z" fill="#ffffff" stroke="#5b4770" stroke-width="2"/>
            <rect x="40" y="83" width="40" height="49" rx="16" fill="{outfit}" stroke="#5b4770" stroke-width="2"/>
            <path d="M43 91 Q31 95 32 111" fill="none" stroke="{skin}" stroke-width="10" stroke-linecap="round"/>
            <path d="M77 91 Q89 95 88 111" fill="none" stroke="{skin}" stroke-width="10" stroke-linecap="round"/>
            <circle cx="32" cy="112" r="5" fill="{skin}"/>
            <circle cx="88" cy="112" r="5" fill="{skin}"/>
            <circle cx="60" cy="55" r="29" fill="{skin}" stroke="#5b4770" stroke-width="2"/>
            <path d="M32 55 Q30 22 61 23 Q91 22 89 54 Q80 40 67 42 Q51 45 42 60 Z" fill="{hair}" stroke="#5b4770" stroke-width="2"/>
            <path d="M39 62 Q43 72 50 75" fill="none" stroke="{hair}" stroke-width="5" stroke-linecap="round"/>
            <circle cx="50" cy="57" r="3" fill="#463953"/>
            <circle cx="70" cy="57" r="3" fill="#463953"/>
            <path d="M54 69 Q60 74 66 69" fill="none" stroke="#b75f7f" stroke-width="2" stroke-linecap="round"/>
            <circle cx="41" cy="66" r="4" fill="#f3a2ac" opacity=".65"/>
            <circle cx="79" cy="66" r="4" fill="#f3a2ac" opacity=".65"/>
            <path d="M53 88 L60 100 L67 88" fill="#ffffff" opacity=".9"/>
            <circle cx="60" cy="102" r="3" fill="#ffe49b"/>
        </svg>
    </div>'''


def render_bts_motivation(in_dialog=False):
    """Render two draggable full-body chibis on the page or inside a dialog."""
    message, _, _ = daily_bts_message()
    ko_icon = escape(message["ko_icon"])
    en_icon = escape(message["en_icon"])
    ko_quote = escape(message["ko"])
    en_quote = escape(message["en"])
    ko_style, en_style = BTS_SCENE_LAYOUTS[date.today().toordinal() % len(BTS_SCENE_LAYOUTS)]
    ko_image = bts_character_image(message["ko_member"], message["ko_icon"])
    en_image = bts_character_image(message["en_member"], message["en_icon"])
    surface_class = "bts-surface bts-dialog-surface" if in_dialog else "bts-surface bts-global-surface"
    host_name = "dialog" if in_dialog else "global"
    st.markdown(
        f'''<div class="{surface_class}" data-bts-host="{host_name}" data-bts-day="{date.today().isoformat()}">
            <div class="bts-scene bts-scene-left" data-chibi-slot="ko" style="{ko_style}">
                {ko_image}
                <div class="bts-speech">
                    <div class="bts-quote">{ko_quote}</div>
                </div>
            </div>
            <div class="bts-scene bts-scene-right" data-chibi-slot="en" style="{en_style}">
                {en_image}
                <div class="bts-speech">
                    <div class="bts-quote">{en_quote}</div>
                </div>
            </div>
        </div>''',
        unsafe_allow_html=True,
    )
    components.html(
        """
        <script>
        (() => {
            const win = window.parent;
            const storagePrefix = "mochi-hangul-chibi-position-v3";
            const hiddenStorageKey = "mochi-hangul-chibis-hidden-v1";

            function chibisAreHidden() {
                try {
                    return win.localStorage.getItem(hiddenStorageKey) === "1";
                } catch (error) {
                    return false;
                }
            }

            function applyChibiVisibility() {
                const hidden = chibisAreHidden();
                win.document.querySelectorAll(".bts-scene").forEach((scene) => {
                    scene.style.visibility = hidden ? "hidden" : "";
                    scene.style.pointerEvents = hidden ? "none" : "";
                });
                const toggle = win.document.getElementById("mochi-chibi-toggle");
                if (toggle) {
                    toggle.textContent = hidden ? "👀" : "🙈";
                    toggle.title = hidden ? "Show chibis" : "Hide chibis";
                    toggle.setAttribute("aria-label", hidden ? "Show chibis" : "Hide chibis");
                }
            }

            function activeDialogSurface() {
                return Array.from(win.document.querySelectorAll(".bts-dialog-surface"))
                    .find((surface) => isVisible(surface)) || null;
            }

            function moveToggleToTopHost(modal) {
                const toggle = win.document.getElementById("mochi-chibi-toggle");
                if (!toggle) return;
                const host = modal || win.document.body;
                if (toggle.parentElement !== host) host.appendChild(toggle);
                toggle.style.setProperty("position", "fixed", "important");
                toggle.style.setProperty("right", "14px", "important");
                toggle.style.setProperty("top", modal ? "14px" : "auto", "important");
                toggle.style.setProperty("bottom", modal ? "auto" : "68px", "important");
                toggle.style.setProperty("z-index", "2147483647", "important");
                toggle.style.setProperty("pointer-events", "auto", "important");
            }

            function clamp(value, minimum, maximum) {
                return Math.min(Math.max(value, minimum), maximum);
            }

            function setPosition(scene, left, top) {
                scene.style.left = `${left}px`;
                scene.style.top = `${top}px`;
                scene.style.right = "auto";
                scene.style.bottom = "auto";
            }

            function sceneKey(day, slot) {
                return `${storagePrefix}-${day}-${slot}`;
            }

            function seededNumber(value) {
                let hash = 0;
                for (let index = 0; index < value.length; index += 1) {
                    hash = ((hash << 5) - hash) + value.charCodeAt(index);
                    hash |= 0;
                }
                const random = Math.sin(hash) * 10000;
                return random - Math.floor(random);
            }

            function placeRandomly(scene, day, slot) {
                const rect = scene.getBoundingClientRect();
                const maxLeft = Math.max(6, win.innerWidth - rect.width - 6);
                const maxTop = Math.max(6, win.innerHeight - rect.height - 6);
                const leftRange = Math.max(0, maxLeft - 12);
                const topRange = Math.max(0, maxTop - 72);
                const left = 6 + seededNumber(`${day}-${slot}-left`) * leftRange;
                const top = 72 + seededNumber(`${day}-${slot}-top`) * topRange;
                setPosition(scene, clamp(left, 6, maxLeft), clamp(top, 6, maxTop));
            }

            function savePosition(scene, key) {
                const rect = scene.getBoundingClientRect();
                try {
                    win.localStorage.setItem(key, JSON.stringify({left: rect.left, top: rect.top}));
                } catch (error) {}
            }

            function keepOnScreen(scene) {
                const rect = scene.getBoundingClientRect();
                const maxLeft = Math.max(6, win.innerWidth - rect.width - 6);
                const maxTop = Math.max(6, win.innerHeight - rect.height - 6);
                if (rect.left < 6 || rect.top < 6 || rect.right > win.innerWidth - 6 || rect.bottom > win.innerHeight - 6) {
                    setPosition(scene, clamp(rect.left, 6, maxLeft), clamp(rect.top, 6, maxTop));
                }
            }

            function isVisible(element) {
                if (!element) return false;
                const style = win.getComputedStyle ? win.getComputedStyle(element) : null;
                if (style && (style.display === "none" || style.visibility === "hidden" || style.opacity === "0")) return false;
                const rect = element.getBoundingClientRect ? element.getBoundingClientRect() : null;
                if (rect && rect.width === 0 && rect.height === 0) return false;
                return true;
            }

            function syncHosts() {
                const modal = activeDialogSurface();
                const modalOpen = Boolean(modal && isVisible(modal));
                // A dialog rerun can remove the old top-layer host together
                // with its children. Recreate the toggle before trying to
                // move it, otherwise the hide/show control disappears after
                // closing a Study or Review window.
                if (!win.document.getElementById("mochi-chibi-toggle")) {
                    installDesktopSidebarLauncher();
                }
                win.document.querySelectorAll(".bts-global-surface .bts-scene").forEach((scene) => {
                    scene.style.display = "";
                });
                win.document.querySelectorAll(".bts-dialog-surface .bts-scene").forEach((scene) => {
                    scene.style.display = modalOpen ? "" : "none";
                });
                moveToggleToTopHost(modalOpen ? modal : null);
                applyChibiVisibility();
                return modalOpen;
            }

            function installDesktopSidebarLauncher() {
                const doc = win.document;
                const sidebarLauncherVersion = "launcher-v3";
                if (win.__mochiSidebarLauncherObserverVersion !== sidebarLauncherVersion) {
                    if (win.__mochiSidebarLauncherObserver) win.__mochiSidebarLauncherObserver.disconnect();
                    if (win.__mochiSidebarLauncherResize) win.removeEventListener("resize", win.__mochiSidebarLauncherResize);
                    if (win.__mochiSidebarLauncherInterval) win.clearInterval(win.__mochiSidebarLauncherInterval);
                    win.__mochiSidebarLauncherObserver = null;
                    win.__mochiSidebarLauncherResize = null;
                    win.__mochiSidebarLauncherInterval = null;
                    win.__mochiSidebarLauncherObserverVersion = sidebarLauncherVersion;
                }
                let launcher = doc.getElementById("mochi-desktop-sidebar-launcher");
                if (!launcher) {
                    launcher = doc.createElement("button");
                    launcher.id = "mochi-desktop-sidebar-launcher";
                    launcher.type = "button";
                    launcher.textContent = "☰";
                    launcher.setAttribute("aria-label", "Open navigation menu");
                    launcher.title = "Open navigation menu";
                    Object.assign(launcher.style, {
                        position: "fixed",
                        top: "10px",
                        left: "10px",
                        zIndex: "2147483647",
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                        width: "44px",
                        height: "44px",
                        minWidth: "44px",
                        minHeight: "44px",
                        padding: "0",
                        border: "2px solid #efb8d6",
                        borderRadius: "14px",
                        background: "#fffaff",
                        color: "#684d7b",
                        boxShadow: "0 8px 18px rgba(91,71,112,.18)",
                        fontFamily: "inherit",
                        fontSize: "25px",
                        lineHeight: "1",
                        cursor: "pointer",
                        pointerEvents: "auto",
                        touchAction: "manipulation",
                    });
                    launcher.addEventListener("mouseenter", () => {
                        launcher.style.background = "#fff1f8";
                        launcher.style.borderColor = "#d99ac0";
                    });
                    launcher.addEventListener("mouseleave", () => {
                        launcher.style.background = "#fffaff";
                        launcher.style.borderColor = "#efb8d6";
                    });
                    launcher.addEventListener("click", () => {
                        const open = sidebarIsOpen();
                        const selectors = open ? [
                            '[data-testid="stSidebarCollapseButton"]',
                            'button[aria-label*="Close sidebar" i]',
                            'button[title*="Close sidebar" i]',
                        ] : [
                            '[data-testid="stExpandSidebarButton"]',
                            '[data-testid="stSidebarCollapsedControl"] button',
                            'button[aria-label*="Expand sidebar" i]',
                            'button[title*="Expand sidebar" i]',
                        ];
                        for (const selector of selectors) {
                            const sidebarButton = doc.querySelector(selector);
                            if (sidebarButton && (open ? isVisible(sidebarButton) : true) && typeof sidebarButton.click === "function") {
                                sidebarButton.click();
                                win.setTimeout(update, 80);
                                return;
                            }
                        }
                        const collapsed = doc.querySelector('[data-testid="stSidebarCollapsedControl"]');
                        if (!open && collapsed && typeof collapsed.click === "function") collapsed.click();
                        const sidebar = doc.querySelector('[data-testid="stSidebar"]');
                        const fallback = sidebar && sidebar.querySelector('button[aria-label*="sidebar" i], button[title*="sidebar" i]');
                        if (fallback && typeof fallback.click === "function") fallback.click();
                    });
                    doc.body.appendChild(launcher);
                }

                let toggle = doc.getElementById("mochi-chibi-toggle");
                if (!toggle) {
                    toggle = doc.createElement("button");
                    toggle.id = "mochi-chibi-toggle";
                    toggle.type = "button";
                    Object.assign(toggle.style, {
                        position: "fixed",
                        right: "14px",
                        bottom: "68px",
                        zIndex: "2147483647",
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                        width: "46px",
                        height: "46px",
                        minWidth: "46px",
                        minHeight: "46px",
                        padding: "0",
                        border: "2px solid #efb8d6",
                        borderRadius: "16px",
                        background: "#fffaff",
                        color: "#684d7b",
                        boxShadow: "0 8px 18px rgba(91,71,112,.18)",
                        fontFamily: "inherit",
                        fontSize: "23px",
                        lineHeight: "1",
                        cursor: "pointer",
                        pointerEvents: "auto",
                        touchAction: "manipulation",
                    });
                    toggle.style.setProperty("z-index", "2147483647", "important");
                    toggle.style.setProperty("pointer-events", "auto", "important");
                    toggle.addEventListener("click", () => {
                        const hidden = !chibisAreHidden();
                        try {
                            win.localStorage.setItem(hiddenStorageKey, hidden ? "1" : "0");
                        } catch (error) {}
                        applyChibiVisibility();
                    });
                    toggle.addEventListener("mouseenter", () => {
                        toggle.style.background = "#fff1f8";
                        toggle.style.borderColor = "#d99ac0";
                    });
                    toggle.addEventListener("mouseleave", () => {
                        toggle.style.background = "#fffaff";
                        toggle.style.borderColor = "#efb8d6";
                    });
                    doc.body.appendChild(toggle);
                }
                toggle.style.setProperty("z-index", "2147483647", "important");
                toggle.style.setProperty("pointer-events", "auto", "important");
                moveToggleToTopHost(activeDialogSurface());
                applyChibiVisibility();

                function sidebarIsOpen() {
                    if (win.innerWidth <= 700) return true;
                    const collapsedControl = doc.querySelector(
                        '[data-testid="stSidebarCollapsedControl"], [data-testid="stExpandSidebarButton"]'
                    );
                    if (collapsedControl && isVisible(collapsedControl)) return false;
                    const sidebar = doc.querySelector('[data-testid="stSidebar"]');
                    if (!sidebar) return false;
                    const expanded = sidebar.getAttribute("aria-expanded");
                    if (expanded === "true") return true;
                    if (expanded === "false") return false;
                    const style = win.getComputedStyle ? win.getComputedStyle(sidebar) : null;
                    if (style && (style.display === "none" || style.visibility === "hidden")) return false;
                    const rect = sidebar.getBoundingClientRect();
                    return rect.width > 120 && rect.right > 1 && rect.left > -20;
                }

                function update() {
                    const open = sidebarIsOpen();
                    const display = "flex";
                    const title = open ? "Close navigation menu" : "Open navigation menu";
                    if (launcher.style.display !== display) launcher.style.display = display;
                    if (launcher.title !== title) launcher.title = title;
                    if (launcher.getAttribute("aria-label") !== title) launcher.setAttribute("aria-label", title);
                }

                update();
                if (!win.__mochiSidebarLauncherInterval) {
                    win.__mochiSidebarLauncherResize = update;
                    win.addEventListener("resize", win.__mochiSidebarLauncherResize);
                    win.__mochiSidebarLauncherInterval = win.setInterval(update, 500);
                }
            }

            function bindChibis() {
                const modalOpen = syncHosts();
                const stage = win.document.querySelector(".bts-surface[data-bts-host]");
                if (!stage) return false;
                const day = stage.dataset.btsDay || "today";
                win.document.querySelectorAll(".bts-scene").forEach((scene, index) => {
                    scene.querySelectorAll("img").forEach((image) => {
                        image.draggable = false;
                        image.setAttribute("draggable", "false");
                        image.style.userSelect = "none";
                        image.style.webkitUserDrag = "none";
                    });
                    const slot = scene.dataset.chibiSlot || String(index);
                    scene.style.position = "fixed";
                    scene.style.zIndex = "2147483646";
                    const key = sceneKey(day, slot);
                    scene.dataset.chibiStorageKey = key;
                    scene.style.setProperty("pointer-events", "auto", "important");
                    if (scene.dataset.chibiPositionBound === "1") {
                        keepOnScreen(scene);
                        return;
                    }
                    scene.dataset.chibiPositionBound = "1";
                    scene.addEventListener("pointerdown", beginDrag, eventOptions);
                    scene.addEventListener("mousedown", beginDrag, eventOptions);
                    scene.addEventListener("touchstart", beginDrag, eventOptions);
                    scene.addEventListener("dragstart", preventNativeDrag, eventOptions);
                    controller.sceneBindings.push({scene, events: [
                        ["pointerdown", beginDrag],
                        ["mousedown", beginDrag],
                        ["touchstart", beginDrag],
                        ["dragstart", preventNativeDrag],
                    ]});
                    let hasSavedPosition = false;
                    try {
                        const saved = JSON.parse(win.localStorage.getItem(key) || "null");
                        if (saved && Number.isFinite(saved.left) && Number.isFinite(saved.top)) {
                            setPosition(scene, saved.left, saved.top);
                            hasSavedPosition = true;
                        }
                    } catch (error) {}
                    if (!hasSavedPosition) {
                        placeRandomly(scene, day, slot);
                        savePosition(scene, key);
                    }
                    keepOnScreen(scene);
                });
                return true;
            }

            // Keep one controller for the whole app. A Study/Review dialog
            // creates another HTML host, but must not destroy the controller
            // that owns the global chibis. Otherwise closing the dialog can
            // leave the global characters hidden and no longer draggable.
            // Force one clean binding after deployments that loaded an older
            // controller; otherwise an old page can keep the non-draggable
            // handlers alive until the browser is manually refreshed.
            const dragControllerVersion = "drag-v7";
            if (win.__mochiBtsDragController && win.__mochiBtsDragController.version === dragControllerVersion && win.__mochiBtsDragController.refresh) {
                installDesktopSidebarLauncher();
                win.__mochiBtsDragController.refresh();
                return;
            }
            if (win.__mochiBtsDragController && win.__mochiBtsDragController.destroy) {
                win.__mochiBtsDragController.destroy();
            }
            if (win.__mochiBtsDragObserver) win.__mochiBtsDragObserver.disconnect();
            win.__mochiBtsDragObserver = null;
            if (win.__mochiBtsDragResize) win.removeEventListener("resize", win.__mochiBtsDragResize);

            const controller = {drag: null, sceneBindings: [], version: dragControllerVersion};
            const eventOptions = {capture: true, passive: false};

            function sceneFromTarget(target) {
                if (!target) return null;
                if (target.closest) {
                    const scene = target.closest(".bts-scene");
                    if (scene) return scene;
                }
                return target.matches && target.matches(".bts-scene") ? target : null;
            }

            function pointFromEvent(event) {
                if (event.touches && event.touches.length) return event.touches[0];
                if (event.changedTouches && event.changedTouches.length) return event.changedTouches[0];
                return event;
            }

            function preventNativeDrag(event) {
                event.preventDefault();
                event.stopPropagation();
            }

            function beginDrag(event) {
                if (controller.drag) return;
                const scene = sceneFromTarget(event.target) || sceneFromTarget(event.currentTarget);
                if (!scene) return;
                if (event.type === "mousedown" && event.button !== 0) return;
                const point = pointFromEvent(event);
                if (!point || !Number.isFinite(point.clientX) || !Number.isFinite(point.clientY)) return;
                const rect = scene.getBoundingClientRect();
                setPosition(scene, rect.left, rect.top);
                controller.drag = {
                    scene,
                    key: scene.dataset.chibiStorageKey,
                    pointerId: event.pointerId,
                    source: event.type.startsWith("touch") ? "touch" : event.type.startsWith("pointer") ? "pointer" : "mouse",
                    dx: point.clientX - rect.left,
                    dy: point.clientY - rect.top,
                };
                scene.classList.add("bts-dragging");
                if (event.pointerId !== undefined && scene.setPointerCapture) {
                    try { scene.setPointerCapture(event.pointerId); } catch (error) {}
                }
                event.preventDefault();
                event.stopPropagation();
            }

            function moveDrag(event) {
                const drag = controller.drag;
                if (!drag) return;
                if (drag.source === "pointer" && (event.type !== "pointermove" || event.pointerId !== drag.pointerId)) return;
                if (drag.source === "mouse" && event.type !== "mousemove") return;
                if (drag.source === "touch" && event.type !== "touchmove") return;
                const point = pointFromEvent(event);
                if (!point) return;
                const rect = drag.scene.getBoundingClientRect();
                const maxLeft = Math.max(6, win.innerWidth - rect.width - 6);
                const maxTop = Math.max(6, win.innerHeight - rect.height - 6);
                setPosition(drag.scene, clamp(point.clientX - drag.dx, 6, maxLeft), clamp(point.clientY - drag.dy, 6, maxTop));
                event.preventDefault();
                event.stopPropagation();
            }

            function endDrag(event) {
                const drag = controller.drag;
                if (!drag) return;
                if (drag.source === "pointer" && ((event.type !== "pointerup" && event.type !== "pointercancel") || event.pointerId !== drag.pointerId)) return;
                if (drag.source === "mouse" && event.type !== "mouseup") return;
                if (drag.source === "touch" && event.type !== "touchend" && event.type !== "touchcancel") return;
                if (drag.key) savePosition(drag.scene, drag.key);
                drag.scene.classList.remove("bts-dragging");
                controller.drag = null;
                event.preventDefault();
                event.stopPropagation();
            }

            const listeners = {
                pointerdown: beginDrag,
                pointermove: moveDrag,
                pointerup: endDrag,
                pointercancel: endDrag,
                mousedown: beginDrag,
                mousemove: moveDrag,
                mouseup: endDrag,
                touchstart: beginDrag,
                touchmove: moveDrag,
                touchend: endDrag,
                touchcancel: endDrag,
            };
            Object.entries(listeners).forEach(([name, handler]) => {
                const target = ["pointermove", "pointerup", "pointercancel", "mousemove", "mouseup", "touchmove", "touchend", "touchcancel"].includes(name) ? win : win.document;
                target.addEventListener(name, handler, eventOptions);
            });
            controller.refresh = bindChibis;
            controller.destroy = () => {
                Object.entries(listeners).forEach(([name, handler]) => {
                    const target = ["pointermove", "pointerup", "pointercancel", "mousemove", "mouseup", "touchmove", "touchend", "touchcancel"].includes(name) ? win : win.document;
                    target.removeEventListener(name, handler, eventOptions);
                });
                controller.sceneBindings.forEach(({scene, events}) => {
                    events.forEach(([name, handler]) => scene.removeEventListener(name, handler, eventOptions));
                    delete scene.dataset.chibiPositionBound;
                });
                controller.sceneBindings = [];
                if (controller.drag) controller.drag.scene.classList.remove("bts-dragging");
                controller.drag = null;
                if (win.__mochiBtsDragObserver) win.__mochiBtsDragObserver.disconnect();
                if (win.__mochiBtsDragInterval) win.clearInterval(win.__mochiBtsDragInterval);
            };
            win.__mochiBtsDragController = controller;
            const stage = win.document.querySelector(".bts-surface[data-bts-host]");
            if (stage) {
                win.document.querySelectorAll(".bts-scene").forEach((scene, index) => {
                    scene.dataset.chibiStorageKey = sceneKey(stage.dataset.btsDay || "today", scene.dataset.chibiSlot || String(index));
                });
            }
            bindChibis();
            [0, 80, 250, 700].forEach((delay) => win.setTimeout(bindChibis, delay));
            // Polling is deliberately used instead of MutationObserver here.
            // It also handles dialogs that Streamlit hides by changing style
            // rather than removing them, without risking a DOM observer loop.
            if (win.setInterval) win.__mochiBtsDragInterval = win.setInterval(bindChibis, 500);
            win.__mochiBtsDragResize = () => win.document.querySelectorAll(".bts-scene").forEach(keepOnScreen);
            win.addEventListener("resize", win.__mochiBtsDragResize);
            installDesktopSidebarLauncher();
        })();
        </script>
        """,
        height=1,
    )


def active_item(kind):
    key = f"active_{kind}"
    defaults = {"face": "face_bunny", "design": "design_lavender", "frame": "frame_sakura", "tracker": "tracker_mochi"}
    item_id = setting(key, defaults.get(kind, ""))
    cache = st.session_state.setdefault("_active_item_cache", {})
    cache_key = (kind, item_id)
    if cache_key in cache:
        return cache[cache_key]
    definition = next((row for row in SHOP_ITEMS if row[0] == item_id), None)
    item = None if definition is None else dict(zip(
        ("id", "name", "kind", "price", "icon", "description"), definition
    ))
    cache[cache_key] = item
    return item


def is_static_content_query(sql):
    """Identify read-only lesson/card catalog queries safe to cache per session."""
    normalized = " ".join(sql.lower().split())
    if not normalized.startswith("select"):
        return False
    if any(name in normalized for name in ("reviews", "daily_lessons", "study_activity", "answer_history", "settings", "wallet", "inventory", "reward_events")):
        return False
    return "lessons" in normalized or "cards" in normalized or "shop_items" in normalized


def rows(sql, params=()):
    if is_static_content_query(sql):
        cache = st.session_state.setdefault("_content_query_cache", {})
        key = (sql, tuple(params))
        if key in cache:
            return cache[key]
    c = db()
    result = c.execute(sql, params).fetchall()
    c.close()
    if is_static_content_query(sql):
        cache[key] = result
    return result


def one(sql, params=()):
    if is_static_content_query(sql):
        cache = st.session_state.setdefault("_content_query_cache", {})
        key = (sql, tuple(params))
        if key in cache:
            return cache[key]
    c = db()
    result = c.execute(sql, params).fetchone()
    c.close()
    if is_static_content_query(sql):
        cache[key] = result
    return result


def normalize(text):
    return re.sub(r"\s+", " ", (text or "").strip())


def inline_blank_width_em(answer):
    """Return a stable inline blank width based on the expected Korean answer.

    Hangul syllables occupy about one em. Latin letters and punctuation take
    less space, so estimate them separately and add a little room for a short
    particle or ending. The width is written into the prompt HTML before the
    browser bridge positions the real Streamlit input over it.
    """
    value = str(answer or "").strip()
    if not value:
        return 3.2
    width = 0.0
    for char in value:
        if "가" <= char <= "힣":
            width += 1.0
        elif char.isspace():
            width += 0.36
        elif char.isalnum():
            width += 0.58
        else:
            width += 0.42
    return round(max(2.8, width + 0.65), 2)


def answer_diff_markup(user_answer, correct_answer, lexical_hint=""):
    """Color the learner's retained answer: recognized word/stem green, changed tail red."""
    raw = str(user_answer or "")
    expected = str(correct_answer or "")
    if not raw:
        return ""
    if normalize(raw).casefold() == normalize(expected).casefold():
        return f'<span class="answer-part-correct">{escape(raw)}</span>'

    raw_compact = re.sub(r"\s+", "", raw)
    expected_compact = re.sub(r"\s+", "", expected)
    split = 0

    # Prefer the dictionary-form word supplied with the card. This makes a
    # correct lexical base green even when only its ending/particle is wrong.
    hint = "".join(re.findall(r"[가-힣]+", str(lexical_hint or "")))
    if hint.endswith("다") and len(hint) > 1:
        hint = hint[:-1]
    if hint and raw_compact.startswith(hint) and expected_compact.startswith(hint):
        syllables = 0
        for index, char in enumerate(raw):
            if "가" <= char <= "힣":
                syllables += 1
                if syllables >= len(hint):
                    split = index + 1
                    break

    # Without a usable lemma, mark only a meaningful shared prefix. A single
    # common syllable is too weak to imply that the word itself was correct.
    if not split:
        shared = 0
        for left, right in zip(raw, expected):
            if left != right:
                break
            shared += 1
        common_hangul = len(re.findall(r"[가-힣]", raw[:shared]))
        if common_hangul >= 2:
            split = shared

    if split:
        return (f'<span class="answer-part-correct">{escape(raw[:split])}</span>'
                f'<span class="answer-part-wrong">{escape(raw[split:])}</span>')
    return f'<span class="answer-part-wrong">{escape(raw)}</span>'


def highlight_grammar_translation(translation, pattern):
    """Highlight a short English meaning cue for a grammar review card.

    Pattern matching ignores spaces while preserving the literal Korean labels,
    including parentheses such as (으), so a cue is not silently lost because
    a regex interpreted the label as syntax.
    """
    safe = escape(str(translation or ""))
    p = re.sub(r"\s+", "", str(pattern or ""))
    cue_rules = [
        (("~ㄴ/은/는데다가", "는데다가"), r"\b(?:not only|in addition|on top of that|also)\b"),
        (("바:prior-statement",), r"\b(?:as previously mentioned|according to|as stated|as announced|as specified|just as)\b"),
        (("바:opportunity", "바:prior-statement"), r"\b(?:might as well|rather than|if we(?:'re| are) going to)\b"),
        (("~(으)리라고", "~리라고"), r"\b(?:I think|I thought|I believe|predict|will|would)\b"),
        (("~(으)려니", "~려니"), r"\b(?:figuring(?:\s+[a-z]+){0,2}|assuming|assume|assumed|I figured)\b"),
        (("~ㄹ/을걸그랬다",), r"\b(?:should have|wish I had|regret)\b"),
        (("~고서야",), r"\b(?:only after|not until)\b"),
        (("~마저", "~조차"), r"\beven\b"),
        (("~(이)나마", "~이나마"), r"\bat least\b"),
        (("~치고",), r"\b(?:for a|for an|considering)\b"),
        (("~려다가",), r"\b(?:was about to|were about to|tried to)\b"),
        (("~고말았다", "~고말겠다", "~고야말겠다"), r"\b(?:ended up|end up|eventually)\b"),
        (("~ㄹ/을것같다", "~듯하다", "~나보다", "~는가보다"), r"\b(?:probably|likely|seem\w*|appear\w*|look\w*|think|guess|might)\b"),
        (("~같이보이다", "~처럼보이다"), r"\b(?:look like|looks like|look as if|looks as if)\b"),
        (("~아/어보이다",), r"\b(?:look\w*|seem\w*|appear\w*)\b"),
        (("~아/어서", "~기때문에", "~기에", "~길래", "~는바람에", "~(으)니까"), r"\b(?:because|since|due to|as a result|so)\b"),
        (("~세요", "~지마세요", "~(으)십시오"), r"\b(?:please|do not|don[’']t|must not|should not)\b"),
        (("~아/어주다",), r"\b(?:for me|for us|for him|for her|for them|as a favor|please)\b"),
        (("~ㄹ/을때",), r"\b(?:when|while|during|whenever)\b"),
        (("~(으)면", "~ㄴ/는다면", "~더라도", "~아/어야"), r"\b(?:if|only if|whenever|even if|even though|regardless of|regardless of if)\b"),
        (("~자", "~(으)ㅂ시다", "~ㄹ래요"), r"\b(?:let[’']s|shall we|how about)\b"),
        (("~고싶다",), r"\b(?:want to|would like to|wish to)\b"),
        (("~았/었어야하다",), r"\b(?:should have|had to|was supposed to|need to)\b"),
        (("~(으)로서",), r"\b(?:as (?:a|an|the)|in the role of|in one's capacity as)\b"),
        (("~(으)로써",), r"\b(?:by means of|by using|through|using|with)\b"),
        (("~ㄴ/는다니", "~다니", "~(이)라니"), r"\b(?:really|no way|you'?re .*\?|what a surprise|surprising)\b"),
        (("~ㄹ/을걸요", "~ㄹ/을걸(요)"), r"\b(?:probably|I bet|I suppose|I guess)\b"),
        (("~지뭐",), r"\b(?:I guess|I suppose|nothing I can do|have to accept)\b"),
        (("~란",), r"\b(?:refers to|means|called|what .* is)\b"),
        (("~(으)ㄹ수있다", "~(으)ㄹ수있다/없다", "~(으)ㄹ수없다"), r"\b(?:can|could|cannot|can't|unable|be able to)\b"),
        (("~아/어야하다", "~ㄹ필요가있다", "~아/어야되다"), r"\b(?:must|have to|need to|necessity|required to)\b"),
        (("~지만", "~(으)나", "~는데"), r"\b(?:but|although|though|while)\b"),
        (("~아/어도", "~(이)라도", "~(으)나마"), r"\b(?:even if|even though|regardless of if|regardless of|at least)\b"),
        (("~아/어도되다", "~았/었어도되다"), r"\b(?:may|can|allowed to|be allowed to|permission|could have|don[’']t need to|do not need to)\b"),
        (("~ㄹ/을예정", "계획이다", "준비가되다"), r"\b(?:plan|planned|planning|scheduled|intend|prepared)\w*\b"),
        (("~기도하다",), r"\b(?:also|sometimes|both)\b"),
        (("~다고하다", "~냐고", "~자고", "~(이)라고하다"), r"\b(?:said|asked|told|according to)\b"),
        (("~(으)라고하다",), r"\b(?:told|ordered|instructed|asked)\b"),
        (("~(이)나", "~거나"), r"\b(?:or|either|whether)\b"),
        (("~았/었으면좋겠다", "바라다"), r"\b(?:hope|wish|would like)\w*\b"),
        (("~(으)면서",), r"\b(?:while|at the same time|simultaneously)\b"),
        (("~(으)ㄹ지", "~는지"), r"\b(?:whether|if|wonder)\b"),
        (("~곤하다",), r"\b(?:usually|used to|often|would)\b"),
        (("~처럼", "~는듯이", "~듯이"), r"\b(?:like|as if|as though)\b"),
        (("~(으)로써",), r"\b(?:by means of|through|using)\b"),
        (("~(으)로서",), r"\b(?:as a|in the role of|in one's capacity as)\b"),
        (("~밖에", "~수밖에없다"), r"\b(?:only|nothing but|cannot help but|have no choice but)\b"),
        (("~뿐", "~뿐만아니라"), r"\b(?:only|not only|as well as)\b"),
        (("~(으)ㄹ수록",), r"\b(?:the more|increasingly)\b"),
        (("~아/어놓다",), r"\b(?:in advance|ahead of time|kept|left)\b"),
        (("~(으)ㄹ뻔하다",), r"\b(?:almost|nearly)\b"),
        (("하필",), r"\b(?:unfortunately|of all things|at the worst possible)\b"),
        (("어쩐지",), r"\b(?:no wonder|as expected|somehow)\b"),
        (("~(으)ㄹ만하다", "가치가있다"), r"\b(?:worth|deserve|good enough)\b"),
        (("~(으)ㄹ리가없다",), r"\b(?:no way|impossible|cannot possibly)\b"),
        (("~아/어야말이지",), r"\b(?:have to|must|if only)\b"),
        (("~(이)야말로",), r"\b(?:precisely|truly|exactly|the very)\b"),
        (("~(으)ㄹ까말까",), r"\b(?:whether to|can't decide|undecided)\b"),
        (("~(으)ㄹ락말락",), r"\b(?:on the verge|almost|about to)\b"),
        (("~은/는커녕",), r"\b(?:let alone|far from|not to mention)\b"),
        (("~답다",), r"\b(?:characteristic of|worthy of|like a)\b"),
        (("~롭다",), r"\b(?:full of|having the quality|characterized by)\b"),
        (("제~회", "제~차"), r"\b(?:first|second|third|edition|round|time)\b"),
        (("~기그지없다",), r"\b(?:extremely|utterly|incredibly|beyond description)\b"),
        (("겸",), r"\b(?:as well as|while also|both)\b"),
        (("~ㄴ/은셈이다",), r"\b(?:amounts to|effectively|it is as if|can be considered)\b"),
        (("~는둥마는둥",), r"\b(?:halfheartedly|barely|without focus)\b"),
        (("~(으)렴",), r"\b(?:please|go ahead|softly)\b"),
        (("~(으)ㄹ까봐",), r"\b(?:afraid|worried|for fear|in case)\b"),
        (("~(으)ㄹ걸요",), r"\b(?:probably|I bet|I suppose|I guess)\b"),
        (("~다보면", "~다보니"), r"\b(?:as you continue|after doing|as a result)\b"),
        (("~아/어보니까",), r"\b(?:after trying|when I tried|I found|I realized)\b"),
        (("~는김에", "~는길"), r"\b(?:while|on the way|taking the opportunity)\b"),
        (("~은/는채로",), r"\b(?:while still|with .* still)\b"),
        (("~(으)ㄴ/은/는말이다",), r"\b(?:I mean|the thing is|as I said)\b"),
        (("~(으)ㄴ/은/는데다가",), r"\b(?:not only|in addition|on top of that)\b"),
    ]
    for markers, cue_re in cue_rules:
        if not any(re.sub(r"\s+", "", marker) in p for marker in markers):
            continue
        match = re.search(cue_re, str(translation or ""), re.IGNORECASE)
        if match:
            phrase = re.escape(match.group(0))
            return re.sub(r"(?<![\w])(" + phrase + r")(?![\w])",
                          lambda m: f'<span class="grammar-target">{m.group(1)}</span>',
                          safe, count=1, flags=re.IGNORECASE)
    return safe


def highlight_explicit_english(translation, phrase):
    """Highlight every selected English word, including non-adjacent words.

    Spaces, commas, semicolons, pipes, and newlines separate terms. Thus a
    selection such as ``public holiday`` highlights both words independently
    wherever each appears in the sentence.
    """
    safe = escape(str(translation or ""))
    selected = str(phrase or "").strip()
    if not selected:
        return safe
    terms = re.findall(r"[\w]+(?:['’][\w]+)*(?:-[\w]+(?:['’][\w]+)*)*", selected, flags=re.UNICODE)
    terms = list(dict.fromkeys(term for term in terms if term))
    if not terms:
        return safe
    alternatives = "|".join(re.escape(term) for term in sorted(terms, key=len, reverse=True))
    matcher = re.compile(r"(?<![\w'’])(" + alternatives + r")(?![\w'’])", re.IGNORECASE | re.UNICODE)
    return matcher.sub(lambda m: f'<span class="grammar-target">{m.group(1)}</span>', safe)


def card_accepted_answers(card):
    """Return the canonical answer and explicitly curated exact alternatives."""
    value = card.get("answer", "") if hasattr(card, "get") else card["answer"]
    accepted = [normalize(value)] if normalize(value) else []
    raw = card.get("free_grammar_variants", "[]") if hasattr(card, "get") else card["free_grammar_variants"]
    if isinstance(raw, (list, tuple, set)):
        variants = raw
    else:
        try:
            parsed = json.loads(str(raw or "[]"))
            variants = parsed if isinstance(parsed, list) else str(raw or "").splitlines()
        except (json.JSONDecodeError, TypeError):
            variants = str(raw or "").splitlines()
    for variant in variants:
        candidate = normalize(str(variant or ""))
        if candidate and candidate.casefold() not in {item.casefold() for item in accepted}:
            accepted.append(candidate)
    return accepted


def matches_flexible_grammar_span(entered, expected, span, allow_empty=False):
    """Allow the marked answer substring to inflect while checking its context exactly.

    For Korean noun allomorphy, mark the noun together with its particle (e.g.
    학생이); this lets a batchim-conditioned form such as 학생은 differ without
    making the lexical material elsewhere in the answer permissive.
    """
    expected, entered, span = normalize(expected), normalize(entered), normalize(span)
    if not span or not expected or not entered:
        return False
    start = expected.find(span)
    if start < 0 or expected.find(span, start + len(span)) >= 0:
        return False
    prefix, suffix = expected[:start], expected[start + len(span):]
    # Retry detection may allow the learner to omit this substring. The caller
    # still checks that the vocabulary target is present, and a retry match
    # never marks the answer correct by itself.
    if len(entered) < len(prefix) + len(suffix):
        return False
    if not allow_empty and len(entered) == len(prefix) + len(suffix):
        return False
    return entered.startswith(prefix) and entered.endswith(suffix)


def noun_particle_answers(answer, configured):
    """Return only batchim-correct alternatives for a configured particle family."""
    answer = normalize(answer)
    raw_endings = configured if isinstance(configured, (list, tuple, set)) else re.split(r"[,;|\n]", str(configured or ""))
    endings = [normalize(part) for part in raw_endings if normalize(part)]
    families = ({"이", "가"}, {"은", "는"}, {"을", "를"}, {"과", "와"}, {"아", "야"})
    for family in families:
        present = [ending for ending in endings if ending in family]
        if not present:
            continue
        for ending in sorted(present, key=len, reverse=True):
            if not answer.endswith(ending):
                continue
            stem = answer[:-len(ending)]
            has_batchim = False
            if stem:
                code = ord(stem[-1]) - 0xAC00
                has_batchim = 0 <= code <= 11171 and code % 28 != 0
            with_final = {"이": "이", "은": "은", "을": "을", "과": "과", "아": "아"}
            without_final = {"이": "가", "은": "는", "을": "를", "과": "와", "아": "야"}
            valid = with_final if has_batchim else without_final
            return [stem + particle for particle in valid.values() if particle in present]
    return []


def inferred_answer_form(card):
    """Return the checked speech/register instruction for this card."""
    return normalize(card["answer_form"] if "answer_form" in card.keys() else "")


def explain_required_answer_form(card):
    """Compatibility wrapper; the expected surface and blank position are authoritative."""
    return speech_level_from_expected_answer(card)


SPEECH_LEVEL_OVERRIDE_LABELS = {
    "polite": "Polite conversational speech (해요체)",
    "formal": "Formal polite speech (하십시오체/합쇼체)",
    "plain_declarative": "Plain declarative speech (해라체; non-polite -다 form)",
    "casual": "Casual conversational speech (해체; non-polite ending)",
    "non_polite": "Non-polite conversational or plain ending (not 해요체)",
    "none": "No sentence-final speech level is encoded in this blank",
}


def speech_level_from_expected_answer(card):
    """Describe only the speech level encoded by the actual answer surface.

    Seed labels can become stale when an answer is edited. Prefer the visible
    Korean form, and say explicitly when the blank does not contain enough
    sentence-final material to determine a level.
    """
    getter = card.get if hasattr(card, "get") else lambda key, default=None: card[key] if key in card.keys() else default
    override = str(getter("speech_level_override", "") or "").strip()
    if override in SPEECH_LEVEL_OVERRIDE_LABELS:
        return SPEECH_LEVEL_OVERRIDE_LABELS[override]
    answer = normalize(str(getter("answer", "") or ""))
    seeded_form = str(getter("answer_form", "") or "").strip()
    # These forms carry an important literary/discourse instruction even when
    # the blank is embedded before the sentence continues.
    if seeded_form.startswith((
        "Literary/formal connective ~",
        "Formal/literary embedded prediction",
        "Embedded assumption;",
    )):
        return seeded_form
    prompt = str(getter("prompt", "") or "")
    suffix = prompt.split("___", 1)[1] if "___" in prompt else ""
    # Register belongs to the sentence-final ending. If more Korean text comes
    # after the blank, the answer's last syllable may be a connective or modifier.
    if re.sub(r"[\s.!?。！？\"'”’»）)\]]+", "", suffix):
        return "Not specified here; the blank is followed by more sentence text"
    return classify_korean_sentence_ending(answer)


def classify_korean_sentence_ending(answer):
    """Classify an actual Korean sentence ending, avoiding connective -니까."""
    value = normalize(str(answer or ""))
    value = re.sub(r"[.!?。！？\"'”’»）)\]]+$", "", value).strip()
    if not value:
        return "No sentence-final speech level is encoded in this blank"
    # 합니다/됩니다/갑니다 and 합니다?/갑니까? use ㅂ니다/ㅂ니까
    # orthographically as a final ㅂ in the syllable immediately before 니다/니까.
    prior = value[-3] if len(value) >= 3 else ""
    prior_has_b = False
    if prior and 0xAC00 <= ord(prior) <= 0xD7A3:
        prior_has_b = (ord(prior) - 0xAC00) % 28 == 17
    if value.endswith(("습니다", "습니까", "십시오", "으십시오")):
        return "Formal polite speech (하십시오체/합니다체)"
    if value.endswith("니다") and prior_has_b:
        return "Formal polite speech (하십시오체/합니다체)"
    if value.endswith("니까") and prior_has_b:
        return "Formal polite speech (하십시오체/합니다체)"
    if value.endswith("시다") and prior_has_b:
        return "Formal polite suggestion (-(으)ㅂ시다/합쇼체)"
    if value.endswith(("어요", "아요", "여요", "예요", "이에요", "세요", "네요", "군요", "죠", "까요", "요")):
        return "Polite conversational speech (해요체)"
    # A single syllable such as 가 can be a lexical answer (or a kana
    # composition exercise), so it is not enough evidence for speech level.
    if len(value) <= 1:
        return "No sentence-final speech level is encoded in this blank"
    # Connective endings are not sentence-level speech styles, even when a
    # prompt happens to end at that clause boundary.
    if value.endswith(("다니까", "는다니까", "ㄴ다니까")):
        return "Non-polite conversational or plain ending (not 해요체)"
    if value.endswith(("니까", "으니까", "지만", "는데", "은데", "ㄴ데", "고", "아서", "어서", "여서", "면서", "으며", "거나", "려고", "으려고", "면", "으면", "도록", "자마자", "라고", "다고", "는지", "을지", "ㄹ지")):
        return "No sentence-final speech level is encoded in this blank"
    if value.endswith(("는다", "ㄴ다", "다")):
        return "Plain declarative speech (해라체; non-polite -다 form)"
    if value.endswith("자"):
        return "Plain suggestion ending (-자; non-polite)"
    # These forms are non-polite sentence endings, but they do not all belong
    # to the same Korean speech level; keep the label broad instead of equating
    # 해체 with 해라체. A final 지 alone remains ambiguous (e.g. 어쩐지).
    if value.endswith(("냐", "니", "나", "네", "어", "아", "여", "해", "가", "와", "야", "마", "돼", "써", "구나", "거든", "더라", "던가", "던데", "잖아", "말이지", "말이야", "지 뭐", "나 봐", "나봐", "까", "래", "렴", "으렴", "어라", "아라")):
        return "Non-polite conversational or plain ending (not 해요체)"
    if value.endswith("지") and value not in {"어쩐지", "왠지"}:
        return "Non-polite conversational or plain ending (not 해요체)"
    if value.endswith("걸") and len(value) >= 2:
        prior_to_geol = value[-2]
        if 0xAC00 <= ord(prior_to_geol) <= 0xD7A3 and (ord(prior_to_geol) - 0xAC00) % 28 == 8:
            return "Non-polite conversational or plain ending (not 해요체)"
    return "No sentence-final speech level is encoded in this blank"


def grammar_contrast_text(card):
    """Return the editor-authored contrast note without inventing a rule."""
    if hasattr(card, "get"):
        return str(card.get("grammar_contrast", "") or "").strip()
    return str(card["grammar_contrast"] if "grammar_contrast" in card.keys() else "").strip()


# The lesson guide is stored directly on each lesson record in the unit seed
# files.  It is not reconstructed from SRS cards or lesson titles, and the
# guide examples remain separate from the cards array in the same lesson.


@st.cache_data(show_spinner=False)
def load_htsk_guides(_seed_signature):
    """Load and validate HTSK guide fields embedded in the lesson seeds."""
    guides = {}
    for seed_path in [SEED_PATH, *EXTENDED_SEED_PATHS]:
        if not seed_path.exists():
            raise FileNotFoundError(
                f"{seed_path.name} is missing. Deploy all unit lesson files next to korean_bunpro_app.py."
            )
        payload = json.loads(seed_path.read_text(encoding="utf-8"))
        for lesson in payload.get("lessons", []):
            number = str(int(lesson["lesson_number"]))
            if number in guides:
                raise ValueError(f"Lesson {number} appears in more than one seed file.")
            cards = lesson.get("cards", [])
            lesson_number = int(number)
            for card_index, card in enumerate(cards, start=1):
                prompt = str(card.get("prompt", ""))
                answer = str(card.get("answer", ""))
                if prompt.count("___") != 1 or not answer.strip():
                    raise ValueError(
                        f"Lesson {number} card {card_index} must have one blank and a complete answer."
                    )
                if normalize(answer) in INCOMPLETE_GRAMMAR_TAILS:
                    raise ValueError(
                        f"Lesson {number} card {card_index} contains only a grammar tail; "
                        "the answer must include the lexical word or stem too."
                    )
                hint = normalize(card.get("hint", ""))
                if not re.match(r"^Base forms?:\s+\S", hint):
                    raise ValueError(
                        f"Lesson {number} card {card_index} must show a non-empty base-form hint."
                    )
                if hint in {
                    "Base form: The base word is already shown",
                    "Base forms: The base word is already shown",
                    "Base form: TBD",
                    "Base forms: TBD",
                }:
                    raise ValueError(
                        f"Lesson {number} card {card_index} contains a placeholder base-form hint."
                    )
                source_sentence = card.get("source_sentence")
                if (
                    26 <= lesson_number <= 202
                    and lesson.get("source_status") == "published"
                    and not source_sentence
                ):
                    raise ValueError(
                        f"Lesson {number} card {card_index} is missing its published HTSK source sentence."
                    )
                if source_sentence:
                    built = normalize(prompt.replace("___", answer, 1))
                    expected_sentence = normalize(str(source_sentence))
                    built = re.sub(r"[.!?。！？]+$", "", built)
                    expected_sentence = re.sub(r"[.!?。！？]+$", "", expected_sentence)
                    if built != expected_sentence:
                        raise ValueError(
                            f"Lesson {number} card {card_index} does not reconstruct its source sentence."
                        )
            source_sentences = [
                normalize(card.get("source_sentence", ""))
                for card in cards
                if card.get("source_sentence")
            ]
            if len(source_sentences) != len(set(source_sentences)):
                raise ValueError(
                    f"Lesson {number} contains duplicate HTSK source sentences; "
                    "each card must remain a distinct source example."
                )
            if lesson_number in VOCABULARY_LESSON_NUMBERS and not cards:
                raise ValueError(f"Vocabulary lesson {number} must contain target-word cards.")
            guides[number] = {
                "source_status": lesson.get("source_status"),
                "source_title": lesson.get("source_title", lesson.get("title", "")),
                "source_pattern": lesson.get("source_pattern", lesson.get("pattern", "")),
                "source_url": lesson.get("source_url", ""),
                "meaning": lesson.get("meaning", ""),
                "when_to_use": lesson.get("when_to_use", ""),
                "how_to_build": lesson.get("how_to_build", ""),
                "examples": lesson.get("examples", []),
                "examples_source": lesson.get("examples_source", ""),
                "source_note": lesson.get("source_note", ""),
            }
    expected = {str(number) for number in range(0, 209)}
    if set(guides) != expected:
        raise ValueError("The unit lesson seed files must contain exactly lessons 26–208.")
    for number, guide in guides.items():
        if guide.get("source_status") == "published":
            required = ("source_url", "meaning", "when_to_use", "how_to_build", "examples")
            if any(not guide.get(field) for field in required):
                raise ValueError(f"HTSK guide for lesson {number} is incomplete.")
    return guides


def htsk_seed_signature():
    signature = []
    for seed_path in [SEED_PATH, *EXTENDED_SEED_PATHS]:
        try:
            stat = seed_path.stat()
            signature.append((str(seed_path), stat.st_mtime_ns, stat.st_size))
        except FileNotFoundError:
            signature.append((str(seed_path), None, None))
    return tuple(signature)


HTSK_GUIDES = load_htsk_guides(htsk_seed_signature())


def lesson_guide(lesson):
    """Return only the explicit HTSK guide for this lesson."""
    raw = HTSK_GUIDES.get(str(int(lesson["lesson_number"])))
    if not raw or raw.get("source_status") != "published":
        return {
            "available": False,
            "source_url": (raw or {}).get(
                "source_url",
                "https://www.howtostudykorean.com/unit-9/lessons-201-208/",
            ),
            "source_title": (raw or {}).get("source_title", "Not published by HTSK"),
            "source_note": (raw or {}).get(
                "source_note", "HTSK has not published this lesson yet."
            ),
            "examples": [],
        }
    return {
        "available": True,
        "source_url": raw["source_url"],
        "source_title": raw["source_title"],
        "meaning": raw["meaning"],
        "usage": raw["when_to_use"],
        "building": raw["how_to_build"],
        "examples": raw["examples"],
        "examples_source": raw.get("examples_source", "HTSK lesson page"),
        "source_note": raw.get("source_note", ""),
    }

def answer_is_correct(user, answer):
    return normalize(user) == normalize(answer)


def infer_free_word_span(answer, hint="", configured=""):
    """Return a conservative, exact word span for grammar-review retries.

    A grammar form can be attached directly to a Korean stem, so a fuzzy
    morphology matcher cannot safely decide which syllables are the word and
    which are grammar. Use a saved span when it still occurs exactly once;
    otherwise prefill only a literal single-word base-form hint. If neither is
    unambiguous, leave the span empty and grade the answer strictly.
    """
    answer = normalize(answer)
    configured = normalize(configured)
    if configured and re.fullmatch(r"[가-힣]+", configured) and answer.count(configured) == 1:
        return configured
    hint = normalize(hint)
    # Do not silently make an entire one-word answer editable: Korean endings
    # may be attached to that word, so the app could not prove the grammar was
    # unchanged. A whole-answer span is allowed only after the learner marks it
    # explicitly in the editor above.
    if hint and hint != answer and re.fullmatch(r"[가-힣]+", hint) and answer.count(hint) == 1:
        return hint
    return ""


def check_answer(card_id, answer_key):
    """Grade one submitted answer, allowing only a word-only free retry.

    Bunpro's review level is stored on the card, not inferred from how many
    times the learner typed into the same widget.  A correct submission moves
    the level up and an incorrect submission moves it down; both submissions
    finish the card in the current Review queue.
    """
    # A submit callback can be delivered twice by a browser after Enter.  The
    # per-visit set makes grading idempotent before any database work starts.
    graded_ids = {
        int(value)
        for value in st.session_state.get("review_graded_ids", [])
        if str(value).isdigit()
    }
    if int(card_id) in graded_ids:
        return
    # The current card was already loaded for rendering.  Reusing its answer
    # removes one network round-trip on every Enter press against Supabase.
    answer_cache = st.session_state.setdefault("_review_answer_cache", {})
    cached = answer_cache.get(card_id)
    card = cached if isinstance(cached, dict) else one(
        "SELECT answer, free_grammar_variants, noun_ending_rule, flexible_grammar_span, free_word_span FROM cards WHERE id=?", (card_id,)
    )
    user_answer = st.session_state.get(answer_key, "")
    if not card or not normalize(user_answer):
        return
    accepted_answers = card_accepted_answers(card)
    # Korean nouns take different particles/surface endings according to
    # their final consonant. A card editor can allow a suffix family (e.g.
    # 은/는 or 이/가) without treating the noun itself as wrong.
    noun_rule = str(card.get("noun_ending_rule", "") or "").strip()
    if noun_rule:
        variants = [part.strip() for part in re.split(r"[,;|\n]", noun_rule) if part.strip()]
        accepted_answers.extend(noun_particle_answers(card["answer"], variants))
    expected = normalize(card["answer"])
    entered = normalize(user_answer)
    accepted_match = any(entered.casefold() == value.casefold() for value in accepted_answers)
    if not accepted_match:
        context = st.session_state.setdefault("_review_card_context", {}).get(card_id, {})
        # A free retry is allowed only when the grammar and every surrounding
        # character are already correct and the learner changed one lexical
        # word. A wrong ending, particle, speech level, or grammar construction
        # falls through to normal incorrect grading below.
        word_span = context.get("free_word_span") or infer_free_word_span(
            expected, context.get("hint", ""), card.get("free_word_span", "")
        )
        word_retry = detect_grammar_word_retry(entered, expected, word_span)
        if word_retry:
            st.session_state.pop("result_feedback", None)
            st.session_state["near_miss_feedback"] = {
                "card_id": card_id,
                "text": word_retry,
                "user_answer": user_answer,
                "correct_answer": card["answer"],
            }
            activity_conn = db()
            try:
                activity_now = datetime.now(APP_TIMEZONE).isoformat(timespec="seconds")
                record_review_activity_in_connection(activity_conn, activity_now)
                activity_conn.commit()
            finally:
                activity_conn.close()
            return

        # These hints explain an incorrect grammar answer on the result screen;
        # they never create a free grammar-correction attempt.
        feedback = (
            detect_speech_level_nearmiss(entered, expected, context.get("answer_form", ""))
            or detect_grammar_nearmiss(entered, expected, context.get("pattern", ""))
        )
        if feedback and "related grammar form" in feedback.lower():
            contrast = grammar_contrast_text(card) or grammar_contrast_for_pattern(context.get("pattern", ""))
            if contrast:
                feedback += " " + contrast
        if not feedback and card.get("related_grammar"):
            similar = [x for x in str(card["related_grammar"]).split("\n") if x.strip()]
            if similar:
                feedback = "This construction is related, but the card requires a different grammar pattern. Compare: " + ", ".join(similar)
                contrast = str(card.get("grammar_contrast", "") or "").strip()
                if contrast:
                    feedback += " — " + contrast
        if feedback:
            st.session_state["result_feedback"] = feedback
        else:
            st.session_state.pop("result_feedback", None)
    else:
        st.session_state.pop("result_feedback", None)
    st.session_state.pop("near_miss_feedback", None)
    # Rotate the widget key after the card is graded, so a later visit to the
    # same card cannot inherit an old answer.
    st.session_state["review_nonce"] = int(st.session_state.get("review_nonce", 0)) + 1
    result = "correct" if accepted_match else "incorrect"
    st.session_state["result_card_id"] = card_id
    st.session_state["result_user_answer"] = user_answer
    st.session_state["result_correct_answer"] = card["answer"]
    st.session_state["result_grade"] = result
    # grade() performs the single SRS update and advances the queue.  The
    # callback returns normally so Streamlit performs one ordinary rerun.
    grade(card_id, result)


def detect_speech_level_nearmiss(entered, expected, required):
    """Recognize the same Korean stem with a different polite/plain ending."""
    expected_level_text = str(required or "").strip()
    if not expected_level_text.startswith(("Formal polite", "Polite conversational", "Plain declarative", "Plain suggestion", "Casual conversational", "Non-polite conversational", "No sentence-final", "Not specified")):
        expected_level_text = classify_korean_sentence_ending(expected)
    submitted_level_text = classify_korean_sentence_ending(entered)
    if expected_level_text.startswith("No sentence-final") or expected_level_text.startswith("Not specified"):
        return ""
    if submitted_level_text.startswith("No sentence-final") or submitted_level_text.startswith("Not specified"):
        return ""

    def level_name(value):
        if value.startswith(("Formal polite", "Formal polite suggestion")):
            return "formal polite"
        if value.startswith("Polite conversational"):
            return "informal polite"
        if value.startswith(("Plain declarative", "Plain suggestion", "Casual conversational", "Non-polite conversational")):
            return "non-polite"
        return ""

    expected_kind = level_name(expected_level_text)
    submitted_kind = level_name(submitted_level_text)
    if not expected_kind or not submitted_kind or expected_kind == submitted_kind:
        return ""

    def remove_b_final(value):
        if not value: return value
        last = value[-1]
        code = ord(last) - 0xAC00
        if 0 <= code <= 11171 and code % 28 == 17:  # final ㅂ in e.g. 갑니다/합니다
            return value[:-1] + chr(ord(last) - 17)
        return value

    def remove_n_final(value):
        if not value: return value
        last = value[-1]
        code = ord(last) - 0xAC00
        if 0 <= code <= 11171 and code % 28 == 4:  # final ㄴ in e.g. 간다
            return value[:-1] + chr(ord(last) - 4)
        return value

    def stem_level(value):
        value = re.sub(r"[\s.!?]+$", "", value)
        kind = level_name(classify_korean_sentence_ending(value))
        if kind == "formal polite":
            for ending in ("으십시오", "십시오", "십시다", "읍시다", "습니다", "습니까", "니다", "니까", "시다"):
                if value.endswith(ending):
                    stem = value[:-len(ending)]
                    if ending in ("니다", "니까", "시다"):
                        stem = remove_b_final(stem)
                    return stem, kind
        if kind == "informal polite":
            for ending in ("이에요", "예요", "어요", "아요", "여요", "세요", "네요", "군요", "죠", "까요", "요"):
                if value.endswith(ending):
                    return value[:-len(ending)], kind
        if kind == "non-polite":
            if value.endswith(("는다", "ㄴ다")):
                return value[:-2], kind
            for ending in ("말이지", "말이야", "지 뭐", "나 봐", "나봐", "구나", "거든", "더라", "던가", "잖아", "렴", "으렴", "걸", "까", "다", "어", "아", "여", "해", "가", "와", "자", "냐", "니", "지"):
                if value.endswith(ending):
                    stem = value[:-len(ending)]
                    if ending == "다":
                        stem = remove_n_final(stem)
                    return stem, kind
        return value, ""

    submitted_stem, submitted_level = stem_level(entered)
    expected_stem, expected_level = stem_level(expected)

    def contracted_stem_forms(stem):
        forms = {stem}
        if not stem:
            return forms
        code = ord(stem[-1]) - 0xAC00
        if not 0 <= code < 11172 or code % 28:
            return forms
        initial, medial, final = code // 588, (code % 588) // 28, code % 28
        reverse_vowels = {1: (0,), 6: (20,), 9: (8,), 10: (8, 11), 14: (13, 4), 4: (18,)}
        for vowel in reverse_vowels.get(medial, ()):
            forms.add(stem[:-1] + chr(0xAC00 + initial * 588 + vowel * 28 + final))
        return forms

    same_lexical_stem = bool(
        contracted_stem_forms(submitted_stem) & contracted_stem_forms(expected_stem)
    )
    if submitted_stem and expected_stem and same_lexical_stem and submitted_level and submitted_level != expected_level:
        return f"This answer uses the {submitted_level} ending. The correct answer requires {required or expected_level_text}."
    return ""


GRAMMAR_NEARMISS_PAIRS = (
    ("~아/어야 하다", (("~ㄹ/을 필요가 있다", r"필요가\s*있"), ("~아/어야", r"(?:아|어|여)야"))),
    ("~(으)면 안 되다", (("~아/어서는 안 되다", r"(?:아|어|여)서는\s*안"),)),
    ("~아/어서", (("~기 때문에", r"기\s*때문에"), ("~(으)니까", r"(?:으)?니까"))),
    ("~(으)니까", (("~아/어서", r"(?:아|어|여)서"), ("~기 때문에", r"기\s*때문에"))),
    ("~아/어도 되다", (("~아/어도", r"(?:아|어|여)도(?!\s*(?:돼|되))"),)),
    ("~아/어도", (("~아/어도 되다", r"(?:아|어|여)도\s*(?:돼|되)"), ("~더라도", r"더라도"))),
    ("~ㄹ/을 것 같다", (("~나 보다", r"나\s*봐?"), ("~는가 보다", r"는가\s*봐?"))),
    ("~(으)ㄹ 수 있다", (("~ㄹ/을 줄 알다", r"줄\s*알"),)),
    ("~아/어 보다", (("~아/어 보이다", r"(?:아|어|여)\s*보이"), ("~아/어 주다", r"(?:아|어|여)\s*줘?"))),
    ("~(으)면서", (("~는데", r"는데"),)),
    ("~느라고", (("~는 바람에", r"는\s*바람에"), ("~아/어서", r"(?:아|어|여)서"))),
    ("~는 바람에", (("~느라고", r"느라고"), ("~기 때문에", r"기\s*때문에"))),
    ("~아/어서", (("~고", r"고$"), ("~(으)니까", r"(?:으)?니까"))),
    ("~고", (("~아/어서", r"(?:아|어|여)서"), ("~(으)면서", r"(?:으)?면서"))),
    ("~ㄹ/을 텐데", (("~ㄹ/을 것 같다", r"(?:ㄹ|을)\s*것\s*같"), ("~(으)니까", r"(?:으)?니까"))),
    ("~나 보다", (("~ㄹ/을 것 같다", r"(?:ㄹ|을)\s*것\s*같"), ("~는가 보다", r"는가\s*봐?"))),
    ("~같이 보이다", (("~아/어 보이다", r"(?:아|어|여)\s*보이"), ("~처럼 보이다", r"처럼\s*보이"))),
    ("~아/어 보이다", (("~같이 보이다", r"(?:같이|처럼)\s*보이"),)),
    ("~(으)ㄹ 줄 알다", (("~(으)ㄹ 수 있다", r"(?:ㄹ|을)\s*수\s*있"),)),
    ("~(으)ㄹ 수 있다", (("~(으)ㄹ 줄 알다", r"줄\s*알"),)),
    ("~아/어 있다", (("~고 있다", r"고\s*있"),)),
    ("~고 있다", (("~아/어 있다", r"(?:아|어|여)\s*있"),)),
    ("~(으)면 안 되다", (("~아/어도 되다", r"(?:아|어|여)도\s*(?:돼|되)"), ("~아/어서는 안 되다", r"(?:아|어|여)서는\s*안"))),
    ("~아/어도 되다", (("~(으)면 안 되다", r"(?:면|으면)\s*안\s*되"),)),
    ("~고서", (("~고서야", r"고서야"), ("~아/어서", r"(?:아|어|여)서"))),
    ("~고서야", (("~고서", r"고서(?!야)"),)),
    ("~ㄴ/은/는데다가", (("~고", r"고$"), ("~ㄴ/은/는데", r"(?:는데|은데|ㄴ데)"))),
    ("~마저", (("~조차", r"조차"), ("~까지", r"까지"))),
    ("~조차", (("~마저", r"마저"), ("~까지", r"까지"))),
    ("~밖에", (("~뿐", r"뿐"),)),
    ("~뿐", (("~밖에", r"밖에"),)),
    ("~처럼", (("~같이", r"같이"),)),
    ("~같이", (("~처럼", r"처럼"),)),
    ("~아/어야 하다", (("~아/어야 되다", r"(?:아|어|여)야\s*되"),)),
    ("~아/어야 되다", (("~아/어야 하다", r"(?:아|어|여)야\s*하"),)),
)


GRAMMAR_CONTRAST_PAIR_NOTES = {
    ("~아/어야 하다", "~ㄹ/을 필요가 있다"): "Both can express necessity. ~아/어야 하다 presents an obligation; 필요가 있다 frames something as necessary.",
    ("~(으)면 안 되다", "~아/어서는 안 되다"): "Both prohibit an action. Check the sentence context and the exact form being practiced; this card asks for the pattern shown above.",
    ("~아/어서", "~(으)니까"): "Both can give a reason. -아/어서 is natural for a close or expected cause and result; -(으)니까 can introduce a command or suggestion, where -아/어서 is generally awkward.",
    ("~아/어서", "~기 때문에"): "Both can state a reason. -기 때문에 presents the cause explicitly; -아/어서 also links sequences of actions and close cause-and-result clauses.",
    ("~(으)니까", "~아/어서"): "Both can give a reason. -(으)니까 can introduce a command or suggestion; -아/어서 is generally awkward before one.",
    ("~아/어도 되다", "~아/어도"): "-아/어도 되다 grants permission. -아/어도 alone means 'even if/even though' and does not itself grant permission.",
    ("~아/어도", "~아/어도 되다"): "-아/어도 alone means 'even if/even though'. Adding 되다 creates a permission construction.",
    ("~아/어도", "~더라도"): "Both can express concession or 'even if'. Compare whether the sentence presents the condition as hypothetical or acknowledged; the surrounding context determines the natural choice.",
    ("~ㄹ/을 것 같다", "~나 보다"): "Both can express inference. -것 같다 often presents an impression or guess; -나 보다 commonly presents a conclusion drawn from what the speaker notices.",
    ("~ㄹ/을 것 같다", "~는가 보다"): "Both can express inference. -것 같다 often presents an impression or guess; -는가 보다 commonly presents a conclusion drawn from what the speaker notices.",
    ("~(으)ㄹ 수 있다", "~ㄹ/을 줄 알다"): "-(으)ㄹ 수 있다 expresses possibility or ability; -ㄹ/을 줄 알다 specifically expresses knowing how to do something.",
    ("~아/어 보다", "~아/어 보이다"): "-아/어 보다 means trying or experiencing an action; -아/어 보이다 means that something appears a certain way.",
    ("~아/어 보다", "~아/어 주다"): "-아/어 보다 means trying an action; -아/어 주다 means doing an action for someone or as a favor.",
    ("~(으)면서", "~는데"): "-(으)면서 links simultaneous actions or states; -는데 has broader background-setting and contrast uses.",
    ("~느라고", "~는 바람에"): "-느라고 focuses on being occupied with an action, often with an inconvenient result; -는 바람에 presents an often unexpected cause with an unfavorable result.",
    ("~느라고", "~아/어서"): "-느라고 gives a reason tied to being occupied with an action; -아/어서 is a broader cause-and-result or sequence connector.",
    ("~는 바람에", "~느라고"): "-는 바람에 presents an often unexpected cause with an unfavorable result; -느라고 focuses on being occupied with an action.",
    ("~는 바람에", "~기 때문에"): "-는 바람에 often presents an unexpected, unfavorable result; -기 때문에 states a reason more generally.",
    ("~아/어서", "~고"): "-아/어서 commonly marks a close cause/result or a sequence of connected actions; -고 more neutrally links actions or facts and does not by itself mark cause.",
    ("~고", "~아/어서"): "-고 neutrally links actions or facts; -아/어서 more readily marks close cause/result or sequential connection.",
    ("~고", "~(으)면서"): "-고 links clauses; -(으)면서 specifically presents simultaneous actions or states.",
    ("~ㄹ/을 텐데", "~ㄹ/을 것 같다"): "Both can express expectation. -것 같다 presents a guess or impression; -텐데 presents an assumed situation as background, often with a following contrast, concern, or consequence.",
    ("~나 보다", "~ㄹ/을 것 같다"): "Both can express inference. -나 보다 commonly presents a conclusion drawn from observable clues; -것 같다 is a broader impression or guess.",
    ("~같이 보이다", "~아/어 보이다"): "Noun + 같이/처럼 보이다 means ‘look like [a noun]’; adjective stem + -아/어 보이다 means ‘look/seem [adjective]’.",
    ("~아/어 보이다", "~같이 보이다"): "Adjective stem + -아/어 보이다 means ‘look/seem [adjective]’; noun + 같이/처럼 보이다 means ‘look like [a noun]’.",
    ("~(으)ㄹ 줄 알다", "~(으)ㄹ 수 있다"): "-ㄹ/을 줄 알다 means knowing how to do something; -(으)ㄹ 수 있다 can express ability or possibility more broadly.",
    ("~(으)ㄹ 수 있다", "~(으)ㄹ 줄 알다"): "-(으)ㄹ 수 있다 expresses ability or possibility; -ㄹ/을 줄 알다 specifically means knowing how to do something.",
    ("~아/어 있다", "~고 있다"): "-고 있다 usually presents an action in progress; -아/어 있다 usually describes a resulting state after an action, with verb-dependent restrictions.",
    ("~고 있다", "~아/어 있다"): "-고 있다 usually presents an action in progress; -아/어 있다 usually describes a resulting state after an action, with verb-dependent restrictions.",
    ("~(으)면 안 되다", "~아/어도 되다"): "-(으)면 안 되다 prohibits an action; -아/어도 되다 gives permission.",
    ("~아/어도 되다", "~(으)면 안 되다"): "-아/어도 되다 gives permission; -(으)면 안 되다 prohibits an action.",
    ("~고서", "~고서야"): "-고서 links a completed action to what follows; -고서야 emphasizes that the next event becomes possible only after the first action.",
    ("~고서야", "~고서"): "-고서야 emphasizes ‘only after’; -고서 can simply link sequential actions or a causal relation.",
    ("~ㄴ/은/는데다가", "~고"): "-는데다가 accumulates information and gives the second point added weight; -고 is a more neutral connector.",
    ("~마저", "~조차"): "Both can mean ‘even’. Their nuance depends on context: -마저 often marks an additional, sometimes last or unexpected item; -조차 emphasizes inclusion of an extreme or surprising case.",
    ("~조차", "~마저"): "Both can mean ‘even’. -조차 often emphasizes an extreme or surprising inclusion; -마저 often marks an additional, sometimes last or unexpected item.",
    ("~밖에", "~뿐"): "With a negative predicate, -밖에 means ‘only/nothing but’; 뿐 also means ‘only’ and can occur with either positive or negative clauses depending on its construction.",
    ("~뿐", "~밖에"): "뿐 means ‘only’ and can occur with positive or negative clauses; -밖에 normally pairs with a negative predicate.",
    ("~처럼", "~같이"): "Both can mean ‘like/as’. The natural choice depends on construction and idiom; compare the exact example rather than assuming they are always interchangeable.",
    ("~같이", "~처럼"): "Both can mean ‘like/as’. The natural choice depends on construction and idiom; compare the exact example rather than assuming they are always interchangeable.",
    ("~아/어야 하다", "~아/어야 되다"): "Both are common ways to express necessity (‘have to’); they are often interchangeable, with differences mainly in lexical preference and context.",
    ("~아/어야 되다", "~아/어야 하다"): "Both are common ways to express necessity (‘have to’); they are often interchangeable, with differences mainly in lexical preference and context.",
}


def grammar_pattern_is_present(pattern, candidate):
    """Match a full grammar label and avoid treating a longer form as its prefix."""
    compact = re.sub(r"\s+", "", str(pattern or ""))
    target = re.sub(r"\s+", "", str(candidate or ""))
    if not target:
        return False
    start = compact.find(target)
    while start >= 0:
        end = start + len(target)
        following = compact[end:end + 1]
        if not following or not re.match(r"[가-힣ㄱ-ㅎㅏ-ㅣ]", following):
            return True
        start = compact.find(target, start + 1)
    return False


def grammar_contrast_for_pattern(pattern):
    notes = []
    for required, alternatives in GRAMMAR_NEARMISS_PAIRS:
        if not grammar_pattern_is_present(pattern, required):
            continue
        for alternative, _regex in alternatives:
            if grammar_pattern_is_present(pattern, alternative):
                continue
            note = GRAMMAR_CONTRAST_PAIR_NOTES.get((required, alternative))
            if note:
                notes.append(note)
    return " ".join(dict.fromkeys(notes))


def related_patterns_for_pattern(pattern):
    """Use curated near-miss pairs to show contrasts even before card editing."""
    related = []
    for required, alternatives in GRAMMAR_NEARMISS_PAIRS:
        if grammar_pattern_is_present(pattern, required):
            related.extend(
                label for label, _regex in alternatives
                if not grammar_pattern_is_present(pattern, label)
            )
    return list(dict.fromkeys(related))


def detect_grammar_nearmiss(entered, expected, pattern):
    """Flag curated Korean constructions with overlapping meanings before grading."""
    compact_pattern = re.sub(r"\s+", "", str(pattern or ""))
    for required, alternatives in GRAMMAR_NEARMISS_PAIRS:
        if not grammar_pattern_is_present(compact_pattern, required):
            continue
        for alternative, regex in alternatives:
            if re.search(regex, entered) and not re.search(regex, expected):
                return f"This is a related grammar form ({alternative}), but this card requires {required}. The submitted grammar is incorrect."
    return ""


def detect_grammar_word_retry(entered, expected, word_span):
    """Allow a free retry only inside the card's explicitly marked word.

    Korean grammar endings attach to words. A morphology guess can therefore
    swallow a wrong ending into the apparent "different word". Restrict the
    free edit to one exact marked span and require every character around it,
    including particles, endings, and speech level, to match the key exactly.
    """
    entered = normalize(entered)
    expected = normalize(expected)
    word_span = normalize(word_span)
    if not entered or not expected or not word_span:
        return ""
    if not re.fullmatch(r"[가-힣]+", word_span) or expected.count(word_span) != 1:
        return ""
    start = expected.index(word_span)
    end = start + len(word_span)
    prefix, suffix = expected[:start], expected[end:]
    if not entered.startswith(prefix) or (suffix and not entered.endswith(suffix)):
        return ""
    replacement_end = len(entered) - len(suffix) if suffix else len(entered)
    if replacement_end < len(prefix):
        return ""
    replacement = entered[len(prefix):replacement_end]
    if not replacement or replacement == word_span:
        return ""
    if not re.fullmatch(r"[가-힣]+", replacement):
        return ""
    return "Only the marked word is different. Correct it and submit again; this attempt does not count as an error."


def focus_answer_field():
    """Put the cursor in the Review answer box after a card is rendered."""
    components.html("""
    <script>
    (function() {
        const parentWindow = window.parent;
        function focusAnswer() {
            const inputs = Array.from(parentWindow.document.querySelectorAll('input[aria-label^="Answer for card "]'));
            const input = inputs.filter((item) => item.isConnected && item.getClientRects().length).at(-1);
            if (!input) return false;
            input.focus();
            const end = input.value.length;
            try { input.setSelectionRange(end, end); } catch (error) {}
            return true;
        }
        let attempts = 0;
        const timer = parentWindow.setInterval(function() {
            attempts += 1;
            if (focusAnswer() || attempts >= 20) {
                parentWindow.clearInterval(timer);
            }
        }, 100);
        parentWindow.setTimeout(focusAnswer, 0);
    })();
    </script>
    """, height=1)


def mount_inline_answer(slot_id, marker_id, input_label, feedback=None):
    """Visually place the real Streamlit widget over the sentence blank.

    Streamlit must keep ownership of the widget DOM. Reparenting a native
    Streamlit input into an HTML markdown span makes the next rerun unstable,
    especially when a dialog fragment is involved. The bridge therefore
    leaves the widget in its original Streamlit container and positions that
    container over the blank with ``position: fixed``. Enter still goes
    through the normal ``on_change`` callback and typing remains local.
    """
    feedback_json = json.dumps(feedback or {}, ensure_ascii=False)
    components.html(f"""
    <script>
    (function() {{
        const parentWindow = window.parent;
        const slotId = {json.dumps(slot_id)};
        const markerId = {json.dumps(marker_id)};
        const inputLabel = {json.dumps(input_label)};
        const feedbackData = {feedback_json};
        function escapeHtml(value) {{
            return String(value || '').replace(/&/g, '&amp;').replace(/</g, '&lt;')
                .replace(/>/g, '&gt;').replace(/\"/g, '&quot;').replace(/'/g, '&#39;');
        }}
        function compactHangul(value) {{
            const chars = Array.from(String(value || ''));
            const compact = [], positions = [];
            chars.forEach((char, index) => {{
                if (/[가-힣]/.test(char)) {{ compact.push(char); positions.push(index); }}
            }});
            return {{ chars, compact: compact.join(''), positions }};
        }}
        function findHangulForm(value, form) {{
            const data = compactHangul(value);
            const index = data.compact.indexOf(form);
            if (index < 0) return null;
            return {{ data, index }};
        }}
        function lexicalRetryMarkup(raw, expected) {{
            const forms = Array.isArray(feedbackData.lexical_forms) ? feedbackData.lexical_forms : [];
            const inputMatches = [], expectedMatches = [];
            forms.forEach(function(item) {{
                const form = String(item.form || '');
                const inputMatch = findHangulForm(raw, form);
                const expectedMatch = findHangulForm(expected, form);
                const lexicalLength = Math.max(1, Number(item.lexical_length || 1));
                const span = function(match) {{
                    const endAt = Math.min(match.index + lexicalLength, match.data.positions.length) - 1;
                    return {{ start: match.data.positions[match.index], lexicalEnd: match.data.positions[endAt] + 1 }};
                }};
                if (inputMatch) inputMatches.push({{ span: span(inputMatch), score: lexicalLength }});
                if (expectedMatch) expectedMatches.push({{ span: span(expectedMatch), score: lexicalLength }});
            }});
            let best = null;
            inputMatches.forEach(function(inputMatch) {{
                expectedMatches.forEach(function(expectedMatch) {{
                    const score = Math.min(inputMatch.score, expectedMatch.score);
                    if (!best || score > best.score) best = {{ inputSpan: inputMatch.span, expectedSpan: expectedMatch.span, score }};
                }});
            }});
            if (!best) return '';
            const chars = Array.from(raw), expectedChars = Array.from(expected);
            const a = best.inputSpan, b = best.expectedSpan;
            const before = chars.slice(0, a.start).join('');
            const word = chars.slice(a.start, a.lexicalEnd).join('');
            const after = chars.slice(a.lexicalEnd).join('');
            const expectedBefore = expectedChars.slice(0, b.start).join('');
            const expectedAfter = expectedChars.slice(b.lexicalEnd).join('');
            const beforeClass = before === expectedBefore ? 'answer-part-correct' : 'answer-part-wrong';
            const afterClass = after === expectedAfter ? 'answer-part-correct' : 'answer-part-wrong';
            return '<span class="' + beforeClass + '">' + escapeHtml(before) + '</span>' +
                '<span class="answer-part-correct">' + escapeHtml(word) + '</span>' +
                '<span class="' + afterClass + '">' + escapeHtml(after) + '</span>';
        }}
        function feedbackMarkup(rawValue) {{
            const raw = String(rawValue || '');
            const expected = String(feedbackData.correct_answer || '');
            if (!raw) return '';
            const normalize = value => String(value || '').trim().replace(/\\s+/g, ' ').toLocaleLowerCase();
            if (normalize(raw) === normalize(expected))
                return '<span class="answer-part-correct">' + escapeHtml(raw) + '</span>';
            if (feedbackData.grammar_retry) {{
                const lexicalMarkup = lexicalRetryMarkup(raw, expected);
                if (lexicalMarkup) return lexicalMarkup;
                return '<span class="answer-part-wrong">' + escapeHtml(raw) + '</span>';
            }}
            const compact = value => String(value || '').replace(/\\s+/g, '');
            const rawCompact = compact(raw), expectedCompact = compact(expected);
            let split = 0;
            let hint = (String(feedbackData.lexical_hint || '').match(/[가-힣]+/g) || []).join('');
            if (hint.endsWith('다') && hint.length > 1) hint = hint.slice(0, -1);
            if (hint && rawCompact.startsWith(hint) && expectedCompact.startsWith(hint)) {{
                let syllables = 0;
                const chars = Array.from(raw);
                for (let i = 0; i < chars.length; i++) {{
                    if (/[가-힣]/.test(chars[i])) syllables++;
                    if (syllables >= hint.length) {{ split = i + 1; break; }}
                }}
            }}
            if (!split) {{
                const left = Array.from(raw), right = Array.from(expected);
                let common = 0;
                while (common < left.length && common < right.length && left[common] === right[common]) common++;
                if ((left.slice(0, common).join('').match(/[가-힣]/g) || []).length >= 2) split = common;
            }}
            // A grammar retry has already been verified server-side as the same
            // vocabulary lemma in a different inflection. Compare its lexical
            // onset with the base form even when Korean vowel changes make it
            // differ from the expected surface (e.g. 흐린 vs 흐려서).
            if (!split && feedbackData.grammar_retry) {{
                let root = hint;
                if (root.endsWith('다') && root.length > 1) root = root.slice(0, -1);
                const left = Array.from(raw), right = Array.from(root);
                let common = 0;
                while (common < left.length && common < right.length && left[common] === right[common]) common++;
                if (common >= 1) {{
                    let syllables = 0;
                    for (let i = 0; i < left.length; i++) {{
                        if (/[가-힣]/.test(left[i])) syllables++;
                        if (syllables >= common) {{ split = i + 1; break; }}
                    }}
                }}
            }}
            if (split) {{
                const chars = Array.from(raw);
                return '<span class="answer-part-correct">' + escapeHtml(chars.slice(0, split).join('')) + '</span>' +
                    '<span class="answer-part-wrong">' + escapeHtml(chars.slice(split).join('')) + '</span>';
            }}
            return '<span class="answer-part-wrong">' + escapeHtml(raw) + '</span>';
        }}
        function updateFeedback(input, slot, prompt) {{
            const overlay = slot && slot.querySelector('.inline-answer-feedback');
            // Keep the actual input text visible. Rendering a second colored
            // copy over a transparent input was unreliable in Streamlit's
            // fixed-position widget: the overlay could remain empty while the
            // typed answer itself was hidden. Submitted results and saved
            // previous attempts still receive their normal color markup.
            if (overlay) overlay.textContent = '';
            input.classList.remove('inline-answer-has-feedback');
            const color = parentWindow.getComputedStyle(prompt || input).color || '#4f3d64';
            input.style.setProperty('color', color, 'important');
            input.style.setProperty('-webkit-text-fill-color', color, 'important');
            input.style.setProperty('caret-color', color, 'important');
        }}
        function copyPromptFont(node, style) {{
            if (!node) return;
            [
                ['font-family', style.fontFamily],
                ['font-size', style.fontSize],
                ['font-weight', style.fontWeight],
                ['font-style', style.fontStyle],
                ['font-variant', style.fontVariant],
                ['line-height', style.lineHeight],
                ['letter-spacing', style.letterSpacing],
                ['color', style.color],
                ['-webkit-text-fill-color', style.color],
            ].forEach(function(pair) {{
                if (pair[1]) node.style.setProperty(pair[0], pair[1], 'important');
            }});
        }}
        function lineHeightPx(style) {{
            const size = parseFloat(style.fontSize) || 16;
            if (style.lineHeight && style.lineHeight !== 'normal') {{
                const value = parseFloat(style.lineHeight);
                if (Number.isFinite(value)) return value;
            }}
            return size * 1.45;
        }}
        function syncGeometry(input, inputElement, slot, prompt) {{
            if (!input || !inputElement || !slot) return;
            const promptStyle = parentWindow.getComputedStyle(prompt || input);
            copyPromptFont(input, promptStyle);
            copyPromptFont(inputElement, promptStyle);
            const fontSize = parseFloat(promptStyle.fontSize) || 16;
            // Start with just enough room for the visible ellipsis, then grow
            // the inline blank to fit the learner's current answer. Because
            // the slot is part of the sentence, its Korean text reflows around
            // the answer instead of the input floating over later words.
            const canvas = parentWindow.document.createElement('canvas');
            const context = canvas.getContext('2d');
            if (context) {{
                context.font = `${{promptStyle.fontStyle}} ${{promptStyle.fontWeight}} ${{promptStyle.fontSize}} ${{promptStyle.fontFamily}}`;
            }}
            const letterSpacing = parseFloat(promptStyle.letterSpacing) || 0;
            const measure = function(value) {{
                const text = String(value || '');
                if (!context) return Array.from(text).length * fontSize;
                return context.measureText(text).width + Math.max(0, Array.from(text).length - 1) * letterSpacing;
            }};
            const placeholderWidth = measure(input.getAttribute('placeholder') || '...');
            const answerWidth = measure(input.value);
            const width = Math.ceil(Math.max(fontSize, placeholderWidth, answerWidth) + 2);
            const widthText = Math.ceil(width) + 'px';
            const lineHeightText = Math.ceil(lineHeightPx(promptStyle)) + 'px';
            // Updating the real inline box pushes the remaining sentence as
            // the answer grows; the input is then repositioned over that box.
            slot.style.setProperty('display', 'inline-block', 'important');
            slot.style.setProperty('width', widthText, 'important');
            slot.style.setProperty('min-width', widthText, 'important');
            slot.style.setProperty('height', lineHeightText, 'important');
            input.style.setProperty('width', widthText, 'important');
            input.style.setProperty('height', lineHeightText, 'important');
            input.style.setProperty('padding', '0', 'important');
            input.style.setProperty('line-height', lineHeightText, 'important');
            input.style.setProperty('vertical-align', 'baseline', 'important');
            // The whole Streamlit widget is positioned against the inline
            // blank below. Keep the input itself untransformed; the baseline
            // correction is applied to the widget container in position(),
            // otherwise Streamlit can reset it during reconciliation.
            input.style.setProperty('transform', 'none', 'important');
            inputElement.style.setProperty('height', lineHeightText, 'important');
            inputElement.querySelectorAll('div').forEach(function(node) {{
                node.style.setProperty('height', lineHeightText, 'important');
                node.style.setProperty('min-height', '0', 'important');
                node.style.setProperty('line-height', lineHeightText, 'important');
            }});
        }}
        function position(input, inputElement, slot) {{
            const rect = slot.getBoundingClientRect();
            if (!rect.width && !rect.height) return;
            const height = Math.max(24, Math.ceil(rect.height));
            const baselineOffset = 10;
            inputElement.style.setProperty('position', 'fixed', 'important');
            inputElement.style.setProperty('left', Math.round(rect.left) + 'px', 'important');
            inputElement.style.setProperty('top', Math.round(rect.top + Math.max(0, (rect.height - height) / 2) + baselineOffset) + 'px', 'important');
            inputElement.style.setProperty('width', Math.ceil(rect.width) + 'px', 'important');
            inputElement.style.setProperty('min-width', '0', 'important');
            inputElement.style.setProperty('margin', '0', 'important');
            inputElement.style.setProperty('padding', '0', 'important');
            inputElement.style.setProperty('z-index', '2147483645', 'important');
            inputElement.style.setProperty('pointer-events', 'auto', 'important');
            inputElement.style.setProperty('background', 'transparent', 'important');
            inputElement.style.setProperty('height', height + 'px', 'important');
        }}
        function mount() {{
            const slot = parentWindow.document.getElementById(slotId);
            const marker = parentWindow.document.getElementById(markerId);
            const input = Array.from(parentWindow.document.querySelectorAll(
                'input[aria-label="' + inputLabel + '"]'
            )).filter((item) => item.isConnected && item.getClientRects().length).at(-1);
            if (!slot || !marker || !input) return false;
            const prompt = slot.closest('.review-prompt');
            // Position the actual text-input block, not the larger Streamlit
            // element container that also carries vertical spacing. Using
            // the outer container made the answer appear above the sentence.
            const inputElement = input.closest('[data-testid="stTextInput"]') || input.closest('[data-baseweb="base-input"]') || input.closest('[data-testid="stElementContainer"]') || input;
            const markerElement = marker.closest('[data-testid="stElementContainer"]');
            if (markerElement) markerElement.style.display = 'none';
            inputElement.classList.add('inline-answer-element');
            input.classList.add('inline-answer-input');
            function clearAnswerChrome(node) {{
                if (!node) return;
                node.style.setProperty('border', '0', 'important');
                node.style.setProperty('border-width', '0', 'important');
                node.style.setProperty('border-color', 'transparent', 'important');
                node.style.setProperty('border-radius', '0', 'important');
                node.style.setProperty('outline', '0', 'important');
                node.style.setProperty('background', 'transparent', 'important');
                node.style.setProperty('background-color', 'transparent', 'important');
                node.style.setProperty('background-image', 'none', 'important');
                node.style.setProperty('box-shadow', 'none', 'important');
                node.style.setProperty('appearance', 'none', 'important');
                node.style.setProperty('-webkit-appearance', 'none', 'important');
                node.style.setProperty('border-bottom', '0', 'important');
                node.style.setProperty('color', 'inherit', 'important');
                node.style.setProperty('-webkit-text-fill-color', 'inherit', 'important');
                node.style.setProperty('text-decoration', 'none', 'important');
            }}
            [input, inputElement, input.closest('[data-baseweb="input"]'), input.closest('[data-baseweb="base-input"]'), input.closest('[data-testid="stTextInput"]')].forEach(clearAnswerChrome);
            inputElement.querySelectorAll('*').forEach(clearAnswerChrome);
            // Do not move or replace the widget node. Streamlit's frontend
            // reconciler expects this element to remain under its own block.
            inputElement.style.setProperty('display', 'inline-flex', 'important');
            inputElement.style.setProperty('align-items', 'baseline', 'important');
            inputElement.style.setProperty('vertical-align', 'baseline', 'important');
            inputElement.style.setProperty('visibility', 'visible', 'important');
            if (!input.dataset.inlineResizeBound) {{
                input.dataset.inlineResizeBound = '1';
                input.addEventListener('input', function() {{
                    updateFeedback(input, slot, prompt);
                    syncGeometry(input, inputElement, slot, prompt);
                    position(input, inputElement, slot);
                }});
            }}
            updateFeedback(input, slot, prompt);
            syncGeometry(input, inputElement, slot, prompt);
            position(input, inputElement, slot);
            const registry = parentWindow.__mochiInlineAnswerRegistry || (parentWindow.__mochiInlineAnswerRegistry = {{}});
            const oldBinding = registry[slotId];
            if (oldBinding) {{
                parentWindow.removeEventListener('resize', oldBinding);
                parentWindow.removeEventListener('scroll', oldBinding, true);
            }}
            const binding = function() {{
                if (!input.isConnected || !slot.isConnected) return;
                syncGeometry(input, inputElement, slot, prompt);
                position(input, inputElement, slot);
            }};
            registry[slotId] = binding;
            parentWindow.addEventListener('resize', binding, {{passive:true}});
            parentWindow.addEventListener('scroll', binding, {{passive:true, capture:true}});
            return true;
        }}
        let attempts = 0;
        const timer = parentWindow.setInterval(function() {{
            attempts += 1;
            if (mount() || attempts >= 30) parentWindow.clearInterval(timer);
        }}, 80);
        parentWindow.setTimeout(mount, 0);
    }})();
    </script>
    """, height=1)


def enable_review_hotkeys(card_id, nonce):
    """Kept for compatibility with older saved sessions."""
    components.html(f"""
    <script>
    (function() {{
        const win = window.parent;
        const marker = 'korean_srs_review_keys_{card_id}_{nonce}';
        if (win[marker]) return;
        win[marker] = true;
        function reviewRoot() {{
            return win.document.querySelector('[role="dialog"]') || win.document;
        }}
        function findButton(label) {{
            return Array.from(reviewRoot().querySelectorAll('button')).find(function(button) {{
                return (button.innerText || button.textContent || '').trim() === label;
            }});
        }}
        function handler(event) {{
            const key = event.key;
            const label = (key === '1') ? 'Again' : (key === '2') ? 'Hard' : (key === '4') ? 'Easy' : ((key === '3' || key === 'Enter' || key === ' ') ? 'Good' : null);
            if (!label) return;
            const button = findButton(label);
            if (!button) return;
            event.preventDefault();
            event.stopPropagation();
            button.click();
        }}
        win.document.addEventListener('keydown', handler, true);
    }})();
    </script>
    """, height=1)


def activate_lesson(lesson_id):
    lesson = one("SELECT lesson_number FROM lessons WHERE id=?", (lesson_id,))
    if not lesson:
        return False
    source_guide = HTSK_GUIDES.get(str(lesson["lesson_number"]))
    if not source_guide or source_guide.get("source_status") != "published":
        return False
    c = db()
    c.execute("""
        UPDATE reviews SET active=1, level=0, next_review=?, due_at=?,
                           last_review=NULL, last_result=NULL, mistakes=0
        WHERE card_id IN (SELECT id FROM cards WHERE lesson_id=?)
          AND active=0 AND retired=0
    """, (today(), datetime.now(APP_TIMEZONE).isoformat(timespec="seconds"), lesson_id))
    c.execute("UPDATE lessons SET status='studying' WHERE id=?", (lesson_id,))
    c.commit()
    c.close()
    record_activity("lesson")
    # If Review was opened earlier in the same browser session, discard its
    # old denominator so newly added cards appear immediately in the queue.
    for key in ("review_total", "review_completed", "checked", "_daily_bts_message_cache"):
        st.session_state.pop(key, None)
    return True


def ensure_daily_lessons():
    """Assign the first unlocked pair of lessons for today.

    New lessons are released in sequential pairs.  A later pair must never
    appear while an earlier lesson is still only ``available``.  ``studying``
    is the app's durable marker that the learner opened the lesson and added
    its cards to the deck, so it counts as completed for unlocking the next
    pair.  The reconciliation also repairs a stale today's assignment left
    by the old non-gated scheduler.
    """
    day = today()
    start = int(setting("start_unit", "2"))
    limit = int(setting("new_lessons_per_day", "2"))
    if limit != 2:
        # The product rule is two lessons per day, even if an old database
        # contains another value in settings.
        limit = 2

    lessons = rows("""
        SELECT * FROM lessons
        WHERE unit>=?
        ORDER BY unit, lesson_number
    """, (start,))
    if not lessons:
        return

    completed_statuses = {"studying", "completed"}
    # Lesson status was not always preserved by older deployments.  Rebuild
    # the durable "already started" set from the review rows as well, so a
    # migrated SRS database cannot make the new-lesson schedule begin again
    # at lesson 26.  An active card or any recorded review means that lesson
    # has already been opened and belongs before the next pair.
    progressed_rows = rows("""
        SELECT cards.lesson_id,
               MAX(CASE WHEN reviews.active=1 OR reviews.last_review IS NOT NULL
                        OR reviews.retired=1 THEN 1 ELSE 0 END) AS progressed
        FROM cards JOIN reviews ON reviews.card_id=cards.id
        GROUP BY cards.lesson_id
    """)
    progressed_ids = {row["lesson_id"] for row in progressed_rows if int(row["progressed"] or 0) == 1}
    unlocked_pair = None
    # Start at the first unfinished lesson, then take the next lesson too.
    # This keeps the natural sequence intact even when the learner began at
    # an odd lesson number (for example 31–32, then 33–34).
    first_unfinished = next(
        (index for index, lesson in enumerate(lessons)
         if lesson["status"] not in completed_statuses and lesson["id"] not in progressed_ids),
        None,
    )
    if first_unfinished is not None:
        previous_complete = all(
            lesson["status"] in completed_statuses
            for lesson in lessons[:first_unfinished]
        )
        pair = lessons[first_unfinished:first_unfinished + limit]
        if previous_complete and len(pair) == limit:
            unlocked_pair = pair
    if not unlocked_pair:
        return

    current_rows = rows("""
        SELECT lessons.id, lessons.lesson_number, daily_lessons.status AS daily_status
        FROM daily_lessons JOIN lessons ON lessons.id=daily_lessons.lesson_id
        WHERE daily_lessons.day=?
        ORDER BY lessons.lesson_number
    """, (day,))
    current_ids = {row["id"] for row in current_rows}
    target_ids = {lesson["id"] for lesson in unlocked_pair}
    if current_ids == target_ids:
        return

    # Never erase a lesson the learner already completed today.  Otherwise
    # remove only the stale/new assignment and replace it with the gated pair.
    c = db()
    if current_rows and all(row["daily_status"] == "new" for row in current_rows):
        c.execute("DELETE FROM daily_lessons WHERE day=?", (day,))
    elif current_rows:
        c.close()
        return
    for lesson in unlocked_pair:
        c.execute("INSERT OR IGNORE INTO daily_lessons(day,lesson_id,status) VALUES(?,?,?)", (day, lesson["id"], "new"))
    c.commit()
    c.close()


def daily_lessons():
    ensure_daily_lessons()
    return rows("""
        SELECT lessons.*, daily_lessons.status AS daily_status
        FROM daily_lessons JOIN lessons ON lessons.id=daily_lessons.lesson_id
        WHERE daily_lessons.day=? ORDER BY lessons.lesson_number
    """, (today(),))


def grade(card_id, result):
    # Keep the read and the write on one connection.  The previous path first
    # opened/closed a separate helper query and then opened another connection
    # for the write, which was needlessly slow with Supabase after Enter.
    c = db()
    current = c.execute("SELECT * FROM reviews WHERE card_id=?", (card_id,)).fetchone()
    if not current:
        c.close()
        return
    old_level = max(0, int(current["level"] or 0))
    mistakes = int(current["mistakes"] or 0)
    now_dt = datetime.now(APP_TIMEZONE)
    if result == "correct":
        new_level = min(SRS_MAX_LEVEL, old_level + 1)
        interval = BUNPRO_INTERVALS.get(old_level)
        due_at = now_dt + interval if interval else datetime(2999, 1, 1)
        active = 0 if new_level >= SRS_MAX_LEVEL else 1
    elif result == "incorrect":
        new_level = max(0, old_level - 1)
        due_at = now_dt + BUNPRO_INTERVALS[new_level]
        mistakes += 1
        active = 1
    else:
        raise ValueError(f"Unknown SRS result: {result}")
    due_text = due_at.isoformat(timespec="seconds")
    next_date = due_at.date().isoformat()
    now = now_dt.isoformat(timespec="seconds")
    c.execute("""
        UPDATE reviews SET level=?, next_review=?, due_at=?, last_review=?,
                           last_result=?, mistakes=?, active=?
        WHERE card_id=?
    """, (new_level, next_date, due_text, now, result, mistakes, active, card_id))
    c.execute("INSERT INTO answer_history(card_id,result,created_at) VALUES(?,?,?)", (card_id, result, now))
    # Keep the review write and activity counter in one database transaction.
    # Crystal reward writes are disabled; streak activity remains enabled.
    record_review_activity_in_connection(c, now)
    c.commit()
    c.close()
    # Both a correct and an incorrect submission finish this card in the
    # current Review queue. An incorrect card gets a later due_at timestamp;
    # it is not rendered again immediately and is not counted as an extra
    # attempt.
    graded_ids = [
        int(value)
        for value in st.session_state.get("review_graded_ids", [])
        if str(value).isdigit()
    ]
    if int(card_id) not in graded_ids:
        graded_ids.append(int(card_id))
    st.session_state["review_graded_ids"] = graded_ids
    st.session_state["review_completed"] = len(graded_ids)
    st.session_state.pop("checked", None)
    # Remove keys from older deployed versions so a warm browser session
    # cannot resurrect the old retry UI after this build is loaded.
    st.session_state.pop(f"attempts_{card_id}", None)
    st.session_state.pop(f"wrong_graded_{card_id}", None)
    st.session_state.pop("wrong_feedback", None)
    st.session_state.pop(f"revealed_answer_{card_id}", None)
    # A widget key cannot be changed after the widget is created in the
    # current Streamlit run. A nonce gives the next card a fresh input field.
    st.session_state["review_nonce"] = st.session_state.get("review_nonce", 0) + 1


def next_new_lesson():
    start = int(setting("start_unit", "2"))
    return one("""
        SELECT * FROM lessons
        WHERE status IN ('available','studying') AND unit>=?
        AND id NOT IN (
            SELECT lesson_id
            FROM cards
            JOIN reviews ON reviews.card_id=cards.id
            WHERE reviews.active=1 AND reviews.retired=0
        )
        ORDER BY unit, lesson_number LIMIT 1
    """, (start,))


def next_due_card():
    # Once a Review visit has started, use its immutable opening queue.  The
    # SRS write intentionally moves a graded card's due_at into the future;
    # querying only the live due set here made the remaining cards disappear
    # while the progress denominator still referred to the opening queue.
    queue_ids = [
        int(value)
        for value in st.session_state.get("review_queue_ids", [])
        if str(value).isdigit()
    ]
    graded_ids = {
        int(value)
        for value in st.session_state.get("review_graded_ids", [])
        if str(value).isdigit()
    }
    pending_ids = [card_id for card_id in queue_ids if card_id not in graded_ids]
    if queue_ids:
        for card_id in pending_ids:
            # One candidate per query keeps the queue portable across SQLite
            # and PostgreSQL even when all 1,017 cards are due at once; an
            # IN/CASE statement would exceed SQLite's parameter limit.
            candidate = one("""
                SELECT cards.*, lessons.title AS lesson_title, lessons.pattern,
                       reviews.level, reviews.next_review, reviews.due_at, reviews.last_review
                FROM cards
                JOIN lessons ON lessons.id=cards.lesson_id
                JOIN reviews ON reviews.card_id=cards.id
                WHERE cards.id=?
                  AND reviews.retired=0
                  AND lessons.status IN ('available','studying')
            """, (card_id,))
            if candidate:
                return candidate
        return None

    # Compatibility path for a page opened by an older warm session that has
    # no queue snapshot yet. New visits initialize the snapshot below.
    # Rotation rule: cards reviewed today go last; NULL/old last_review go first.
    # A newly added card has no last_review yet, so it belongs in Review even
    # if an older database left its placeholder next_review in the future.
    now_local = datetime.now(APP_TIMEZONE).isoformat(timespec="seconds")
    return one("""
        SELECT cards.*, lessons.title AS lesson_title, lessons.pattern,
               reviews.level, reviews.next_review, reviews.due_at, reviews.last_review
        FROM cards
        JOIN lessons ON lessons.id=cards.lesson_id
        JOIN reviews ON reviews.card_id=cards.id
        WHERE reviews.active=1
          AND reviews.retired=0
          AND (reviews.due_at<=? OR (reviews.due_at IS NULL AND (reviews.next_review<=? OR reviews.last_review IS NULL)))
          AND lessons.status IN ('available','studying')
        ORDER BY
            CASE WHEN substr(reviews.last_review,1,10)=? THEN 1 ELSE 0 END,
            COALESCE(reviews.last_review,'0000-01-01T00:00:00'),
            reviews.next_review, cards.id
        LIMIT 1
    """, (now_local, today(), today()))


def open_review():
    """Start a fresh Review visit from a dashboard or lesson action."""
    for key in (
        "review_total", "review_completed", "review_queue_ids",
        "review_graded_ids", "checked", "result_card_id",
        "result_user_answer", "result_correct_answer", "result_grade", "result_feedback",
    ):
        st.session_state.pop(key, None)
    st.session_state["_review_page_active"] = False
    st.session_state["go_review"] = True
    st.session_state.pop("retry_card_id", None)
    st.rerun()


def start_review_session():
    """Snapshot the due cards for one Review window.

    The old implementation used the live SRS due query for every render.  A
    card that had just been graded moved to a future ``due_at`` immediately,
    while the denominator stayed at the opening snapshot.  After a few
    answers that could produce e.g. ``35 / 41`` together with an empty queue.
    Review must finish the cards that were due when it was opened, so the
    session owns an immutable queue and removes cards only after submission.
    """
    now_local = datetime.now(APP_TIMEZONE).isoformat(timespec="seconds")
    queue_rows = rows("""
        SELECT reviews.card_id
        FROM reviews
        JOIN cards ON cards.id=reviews.card_id
        JOIN lessons ON lessons.id=cards.lesson_id
        WHERE reviews.active=1
          AND reviews.retired=0
          AND (reviews.due_at<=? OR (reviews.due_at IS NULL AND (reviews.next_review<=? OR reviews.last_review IS NULL)))
          AND lessons.status IN ('available','studying')
        ORDER BY
            CASE WHEN substr(reviews.last_review,1,10)=? THEN 1 ELSE 0 END,
            COALESCE(reviews.last_review,'0000-01-01T00:00:00'),
            reviews.next_review, reviews.card_id
    """, (now_local, today(), today()))
    queue_ids = [int(row["card_id"]) for row in queue_rows]
    random.shuffle(queue_ids)
    st.session_state["review_queue_ids"] = queue_ids
    st.session_state["review_graded_ids"] = []
    st.session_state["review_total"] = len(queue_ids)
    st.session_state["review_completed"] = 0
    st.session_state["review_nonce"] = 0
    for key in (
        "result_card_id", "result_user_answer", "result_correct_answer",
        "result_grade", "checked", "retry_card_id", "wrong_feedback",
        "near_miss_feedback", "result_feedback", "grammar_retry_used",
    ):
        st.session_state.pop(key, None)




def meaningful_base_form_hint(card):
    """Show lexical verb as well as the auxiliary in -지 않다 negatives."""
    original = str(card.get("hint") or "").strip()
    answer = str(card.get("answer") or card.get("answer_form") or "").strip()
    prompt = str(card.get("prompt") or "")
    full = prompt.replace("___", answer, 1)
    if not re.search(r"(?:지\s*않|지\s*못)", full) and not re.search(r"(?:지\s*않|지\s*못)", answer):
        return "Base form unavailable" if re.search(r"(?:않다|못하다)", original) else original
    # A lexical stem immediately preceding -지 is the reliable surface cue.
    matches = re.findall(r"([가-힣]+)지\s*(않|못)(?:[가-힣]*)", full)
    if not matches:
        return "Base form unavailable" if re.search(r"(?:않다|못하다)", original) else original
    stem, auxiliary = matches[-1]
    if not stem or stem in {"않", "못"}:
        return "Base form unavailable"
    lemma = stem + "다"
    construction = stem + "지 " + auxiliary + "다"
    return f"Base form: {lemma}"


def render_card_editor(card, explicit_highlight=""):
    """Show the same editable grammar-card form before and after grading."""
    card_id = card["id"]
    state_key = f"card_editor_open_{card_id}"
    _, edit_button_col = st.columns([8, 1])
    with edit_button_col:
        if st.button("✏️ Edit", key=f"toggle_card_edit_{card_id}", help="Edit this card"):
            st.session_state[state_key] = not st.session_state.get(state_key, False)

    if st.session_state.pop(f"card_edit_saved_{card_id}", False):
        st.success("Changes applied. This card now uses your edits.")
    if not st.session_state.get(state_key, False):
        return

    card_get = card.get if hasattr(card, "get") else lambda key, default=None: card[key] if key in card else default
    with st.container(border=True, key=f"card_editor_panel_{card_id}"):
        st.markdown("#### Edit this card")
        st.caption("Fields are prefilled from this card. Changes are saved only when you press Apply changes.")
        with st.form(key=f"grammar_card_editor_{card_id}", clear_on_submit=False):
            apply_top = st.form_submit_button("✅ Применить изменения / Apply changes", key=f"save_card_edit_top_{card_id}", type="primary", use_container_width=True)
            edit_prompt = st.text_area("Korean sentence with one ___ blank", value=str(card["prompt"]), key=f"edit_prompt_{card_id}")
            edit_translation = st.text_area("English sentence / translation", value=str(card["translation"]), key=f"edit_translation_{card_id}")
            edit_answer = st.text_input("Expected answer", value=str(card["answer"]), key=f"edit_answer_{card_id}")
            speech_override_options = {
                "Auto from the expected answer and blank position": "",
                "Polite conversational speech (해요체)": "polite",
                "Formal polite speech (하십시오체/합쇼체)": "formal",
                "Plain declarative speech (해라체; -다 form)": "plain_declarative",
                "Casual conversational speech (해체)": "casual",
                "Other non-polite sentence ending": "non_polite",
                "No sentence-final speech level in this blank": "none",
            }
            saved_speech_override = str(card_get("speech_level_override", "") or "")
            speech_choice = next((label for label, code in speech_override_options.items() if code == saved_speech_override), "Auto from the expected answer and blank position")
            edit_speech_choice = st.selectbox(
                "Speech-level cue for this card",
                list(speech_override_options),
                index=list(speech_override_options).index(speech_choice),
                key=f"edit_speech_level_{card_id}",
                help="Automatic mode reads the expected Korean form and checks whether the blank is sentence-final. Choose a manual label only when the automatic cue is ambiguous or the sentence needs a specific instruction.",
            )
            edit_speech_override = speech_override_options[edit_speech_choice]
            raw_variants = card_get("free_grammar_variants", "[]")
            try:
                parsed_variants = json.loads(str(raw_variants or "[]")) if not isinstance(raw_variants, (list, tuple, set)) else list(raw_variants)
            except (json.JSONDecodeError, TypeError):
                parsed_variants = str(raw_variants or "").splitlines()
            edit_variants = st.text_area(
                "Other acceptable complete answers (one per line)",
                value="\n".join(str(item) for item in parsed_variants if str(item).strip()),
                key=f"edit_grammar_variants_{card_id}",
                help="Add only full Korean answers that are genuinely interchangeable in this sentence, such as a spacing variant. Each listed answer is accepted exactly; grammar and speech-level errors are still marked wrong.",
            )
            edit_highlight = st.text_input("English word(s) to highlight", value=str(explicit_highlight or ""), key=f"edit_highlight_{card_id}", help="Enter one or more English words. Each word will be highlighted wherever it appears, even when the words are not next to each other.")
            edit_hint = st.text_input("Base-form hint", value=str(card_get("hint", "") or ""), key=f"edit_hint_{card_id}")
            edit_free_word_span = st.text_input(
                "Exact word allowed to be corrected for free",
                value=infer_free_word_span(
                    str(card["answer"]), str(card_get("hint", "") or ""),
                    str(card_get("free_word_span", "") or ""),
                ),
                key=f"edit_free_word_span_{card_id}",
                help="Mark only the lexical word, not its grammar ending or particle. A free retry is offered only if every character outside this exact word matches. Leave empty when the word cannot be separated safely from the grammar.",
            )
            lesson_rows = rows("SELECT lesson_number, pattern FROM lessons WHERE pattern IS NOT NULL AND pattern<>'' ORDER BY lesson_number")
            grammar_options = {f"Lesson {int(r['lesson_number'])}: {str(r['pattern']).strip()}": str(r['pattern']).strip() for r in lesson_rows}
            saved_patterns = set(x for x in str(card_get("related_grammar", "") or "").split("\n") if x)
            saved_related = [label for label, pattern in grammar_options.items() if pattern in saved_patterns]
            similar_grammar = st.multiselect("Similar grammar for an incorrect-answer hint", list(grammar_options), default=saved_related, key=f"edit_related_grammar_{card_id}", help="Choose related lesson patterns. If an answer uses one of these forms, the result will explain that this card requires a different grammar form.")
            grammar_contrast = st.text_area("How the similar grammar differs", value=str(card_get("grammar_contrast", "") or ""), key=f"edit_grammar_contrast_{card_id}", help="Write the distinction you want to remember (meaning, context, or usage). This appears beside the similar-grammar hint and after a related-form mistake.")
            show_base = st.checkbox("Show the word in its base form", value=bool(card_get("show_base_form", 1)), key=f"edit_show_base_{card_id}")
            apply_bottom = st.form_submit_button("✅ Применить изменения / Apply changes", key=f"save_card_edit_bottom_{card_id}", type="primary", use_container_width=True)

    if apply_top or apply_bottom:
        normalized_free_word_span = normalize(edit_free_word_span)
        normalized_variants = list(dict.fromkeys(
            normalize(value) for value in edit_variants.splitlines()
            if normalize(value) and normalize(value).casefold() != normalize(edit_answer).casefold()
        ))
        if edit_prompt.count("___") != 1 or not edit_answer.strip():
            st.error("The Korean prompt must contain exactly one ___ and the answer cannot be empty.")
        elif any("\n" in value for value in normalized_variants):
            st.error("Enter one complete Korean answer on each line.")
        elif normalized_free_word_span and (
            not re.fullmatch(r"[가-힣]+", normalized_free_word_span)
            or normalize(edit_answer).count(normalized_free_word_span) != 1
        ):
            st.error("The free-correction field must be one Korean word that appears exactly once in Expected answer.")
        else:
            related_patterns = [grammar_options[label] for label in similar_grammar]
            c = db()
            c.execute("UPDATE cards SET prompt=?, translation=?, answer=?, free_grammar_variants=?, english_highlight=?, hint=?, free_word_span=?, related_grammar=?, grammar_contrast=?, speech_level_override=?, show_base_form=? WHERE id=?", (edit_prompt.strip(), edit_translation.strip(), edit_answer.strip(), json.dumps(normalized_variants, ensure_ascii=False), edit_highlight.strip(), edit_hint.strip(), normalized_free_word_span, "\n".join(related_patterns), grammar_contrast.strip(), edit_speech_override, int(show_base), card_id))
            c.commit()
            c.close()
            for field, value in (("prompt", edit_prompt.strip()), ("translation", edit_translation.strip()),
                                 ("answer", edit_answer.strip()), ("free_grammar_variants", json.dumps(normalized_variants, ensure_ascii=False)), ("english_highlight", edit_highlight.strip()),
                                 ("hint", edit_hint.strip()), ("free_word_span", normalized_free_word_span),
                                 ("related_grammar", "\n".join(related_patterns)),
                                 ("grammar_contrast", grammar_contrast.strip()),
                                 ("speech_level_override", edit_speech_override),
                                 ("show_base_form", int(show_base))):
                try:
                    card[field] = value
                except Exception:
                    pass
            current_context = st.session_state.setdefault("_review_card_context", {}).get(card_id)
            if current_context is not None:
                current_context["hint"] = edit_hint.strip()
                current_context["free_word_span"] = infer_free_word_span(
                    edit_answer.strip(), edit_hint.strip(), normalized_free_word_span
                )
                current_context["pattern"] = card_get("pattern", current_context.get("pattern", ""))
                current_context["answer_form"] = speech_level_from_expected_answer(card)
            if st.session_state.get("result_card_id") == card_id:
                st.session_state["result_correct_answer"] = edit_answer.strip()
            st.session_state.pop("_review_answer_cache", None)
            st.session_state.pop(
                f"grammar_hint_stage_{card_id}_{st.session_state.get('review_nonce', 0)}",
                None,
            )
            st.session_state[state_key] = False
            st.session_state[f"card_edit_saved_{card_id}"] = True
            # The editor lives inside the review dialog (a Streamlit
            # fragment). An app-wide rerun can dismiss that dialog while the
            # answer-result screen is open; redraw only this dialog instead.
            if hasattr(st, "dialog") and st.session_state.get("nav") == "Review":
                st.rerun(scope="fragment")
            else:
                st.rerun()


def render_card(card):
    st.session_state.setdefault("_review_answer_cache", {})[card["id"]] = dict(card)
    st.session_state.setdefault("_review_card_context", {})[card["id"]] = {
        "pattern": card.get("pattern", ""),
        "answer_form": speech_level_from_expected_answer(card),
        "hint": card.get("hint", ""),
        "free_word_span": infer_free_word_span(
            str(card.get("answer", "") or ""), str(card.get("hint", "") or ""),
            str(card.get("free_word_span", "") or ""),
        ),
    }
    nonce = st.session_state.get("review_nonce", 0)
    answer_key = f"answer_{card['id']}_{nonce}"
    slot_id = f"inline_answer_slot_{card['id']}_{nonce}"
    marker_id = f"inline_answer_marker_{card['id']}_{nonce}"
    input_label = f"Answer for card {card['id']}"
    form_key = f"review_answer_form_{card['id']}_{nonce}"
    submit_key = f"submit_answer_{card['id']}_{nonce}"
    notice = st.session_state.get("near_miss_feedback")
    if not notice or int(notice.get("card_id", -1)) != int(card["id"]):
        notice = None
    feedback = {"sizing_answer": str(card["answer"])}
    blank_content = ""
    retry_note = ""
    if notice:
        # Keep the submitted near-miss in this same inline input so the
        # learner can correct it in place without losing the sentence context.
        feedback = {"sizing_answer": str(card["answer"])}
        retry_text = str(notice["text"]).replace(
            "Your answer is kept; revise the grammar and try again.",
            "This correction does not count as an error.",
        )
        retry_note = (
            f'<div class="review-retry-hint">{escape(retry_text)}<br>'
            '<b>Your answer remains in the blank; edit it there and submit again.</b></div>'
        )
    blank_em = 1.0
    blank = f'<span class="inline-answer-slot" id="{slot_id}" data-blank-em="{blank_em}" style="width:{blank_em}em;min-width:{blank_em}em">{blank_content}</span>'
    prompt_html = escape(str(card["prompt"])).replace("___", blank, 1).replace("\n", "<br>")
    card_keys = set(card.keys()) if hasattr(card, "keys") else set(card)
    explicit_highlight = card["english_highlight"] if "english_highlight" in card_keys else ""
    if not explicit_highlight:
        legacy_markup = highlight_grammar_translation(card["translation"], card["pattern"])
        legacy_match = re.search(r'<span class="grammar-target">(.*?)</span>', legacy_markup)
        if legacy_match:
            explicit_highlight = re.sub(r"<[^>]+>", "", legacy_match.group(1))
    flexible_value = card["flexible_grammar_span"] if "flexible_grammar_span" in card_keys else ""
    noun_rule_value = card["noun_ending_rule"] if "noun_ending_rule" in card_keys else ""
    translation_html = (highlight_explicit_english(card["translation"], explicit_highlight) if explicit_highlight else highlight_grammar_translation(card["translation"], card["pattern"])).replace("\n", "<br>")
    render_card_editor(card, explicit_highlight)
    st.markdown(
        f'''{retry_note}<div class="review-question-paper"><div class="review-prompt">{prompt_html}</div></div>''',
        unsafe_allow_html=True,
    )
    hint_stage_key = f"grammar_hint_stage_{card['id']}_{nonce}"
    hint_stage = int(st.session_state.get(hint_stage_key, 0)) % 4
    cue_spans = re.findall(r'<span class="grammar-target">(.*?)</span>', translation_html)
    if hint_stage == 0 and cue_spans:
        cue_html = " · ".join(cue_spans)
        st.markdown(f'<div class="grammar-review-cue"><b>Meaning cue</b><br>{cue_html}</div>', unsafe_allow_html=True)
        hint_button_label, next_hint_stage = "Show full translation", 1
    elif hint_stage == 0:
        st.markdown('<div class="grammar-review-note">No short meaning cue is set for this card; the full translation is shown as your first hint.</div>', unsafe_allow_html=True)
        st.markdown(f'<div class="grammar-review-cue">{translation_html}</div>', unsafe_allow_html=True)
        hint_button_label, next_hint_stage = "Show grammar hint", 2
    elif hint_stage == 1:
        st.markdown(f'<div class="grammar-review-cue">{translation_html}</div>', unsafe_allow_html=True)
        hint_button_label, next_hint_stage = "Show grammar hint", 2
    elif hint_stage == 2:
        st.markdown("**Grammar hint**")
        st.write(card["explanation"] or "No grammar explanation is available for this card.")
        hint_button_label, next_hint_stage = "Show translation + grammar hint", 3
    else:
        st.markdown(f'<div class="grammar-review-cue">{translation_html}</div>', unsafe_allow_html=True)
        st.markdown("**Grammar hint**")
        st.write(card["explanation"] or "No grammar explanation is available for this card.")
        hint_button_label, next_hint_stage = "Restart hints", 0
    if st.button(hint_button_label, key=f"grammar_hint_next_{card['id']}_{nonce}"):
        st.session_state[hint_stage_key] = next_hint_stage
        if hasattr(st, "dialog") and st.session_state.get("nav") == "Review":
            st.rerun(scope="fragment")
        st.rerun()
    speech_level = speech_level_from_expected_answer(card)
    st.markdown(f'<div class="grammar-review-note">Required form / speech level · {escape(str(speech_level))}</div>', unsafe_allow_html=True)
    related_patterns = [
        value.strip() for value in str(card.get("related_grammar", "") or "").split("\n")
        if value.strip()
    ]
    if not related_patterns:
        related_patterns = related_patterns_for_pattern(card.get("pattern", ""))
    contrast = grammar_contrast_text(card) or grammar_contrast_for_pattern(card.get("pattern", ""))
    if related_patterns or contrast:
        with st.expander("Compare similar grammar"):
            if related_patterns:
                st.markdown("**Related patterns**")
                for pattern in related_patterns:
                    st.write(f"• {pattern}")
            if contrast:
                st.markdown("**How they differ**")
                st.write(contrast)
            else:
                st.caption("Add a short contrast note in Edit if you want this card to explain the difference in meaning or usage.")
    if notice:
        with st.expander("Show the correct grammar"):
            st.markdown(
                f'<div class="correct-answer-line">Correct answer: '
                f'<b>{escape(str(notice.get("correct_answer", card["answer"])) )}</b></div>',
                unsafe_allow_html=True,
            )
    if bool(card.get("show_base_form", 1)):
        with st.expander("Show the word in its base form"):
            st.write(meaningful_base_form_hint(card))
    with st.form(key=form_key, clear_on_submit=False):
        st.markdown(f'<span id="{marker_id}" class="answer-widget-marker"></span>', unsafe_allow_html=True)
        st.text_input(
            input_label,
            key=answer_key,
            placeholder="...",
            label_visibility="collapsed",
        )
        # A form batches the widget value. The callback therefore runs only
        # when Enter submits the form, never when a hint expander steals focus.
        st.form_submit_button(
            "Submit",
            key=submit_key,
            on_click=check_answer,
            args=(card["id"], answer_key),
        )
    mount_inline_answer(slot_id, marker_id, input_label, feedback)
    focus_answer_field()


def lesson_preview(lesson_id, daily=False):
    """Render the lesson contents inside the native in-app Study dialog."""
    lesson = one("SELECT * FROM lessons WHERE id=?", (lesson_id,))
    if not lesson:
        return
    guide = lesson_guide(lesson)
    st.markdown(
        f'''<div class="lesson-modal-heading"><h2>📖 Lesson {lesson['lesson_number']}: {escape(lesson['title'])}</h2><p>Study room · read the HTSK guide first, then add this lesson to your SRS deck.</p></div>''',
        unsafe_allow_html=True,
    )
    if lesson["pattern"] and lesson["pattern"] != "—":
        st.markdown(f"### Grammar point: `{lesson['pattern']}`")
    st.markdown(f"[Open the full HTSK lesson ↗]({guide['source_url']})")
    if not guide.get("available"):
        st.warning(guide["source_note"])
        st.caption("The app will not create SRS cards for this lesson until HTSK publishes its content.")
        if st.button("← Back", key=f"close_unpublished_{lesson_id}", use_container_width=True):
            st.rerun()
        return

    def guide_text(value):
        return escape(str(value or "")).replace("\n", "<br>")

    st.markdown(
        f'''<div class="lesson-guide-copy" style="background:#fffaff;border:1px solid #efd8e8;color:#514064"><div class="lesson-section-title">Meaning</div><div>{guide_text(guide['meaning'])}</div></div>''',
        unsafe_allow_html=True,
    )
    st.markdown(
        f'''<div class="lesson-guide-copy" style="background:#fffaff;border:1px solid #efd8e8;color:#514064"><div class="lesson-section-title">When to use it</div><div>{guide_text(guide['usage'])}</div></div>''',
        unsafe_allow_html=True,
    )
    st.markdown(
        f'''<div class="lesson-guide-copy" style="background:#fffaff;border:1px solid #efd8e8;color:#514064"><div class="lesson-section-title">How to build it</div><div>{guide_text(guide['building'])}</div></div>''',
        unsafe_allow_html=True,
    )
    st.markdown('<div class="lesson-section-title">Examples from HTSK</div>', unsafe_allow_html=True)
    guide_examples = guide.get("examples", [])
    if guide_examples:
        for index, (example, translation) in enumerate(guide_examples, 1):
            # A few HTSK examples are short conversational exchanges.  Keep
            # the context and the ~다니 reaction on separate visible lines.
            display_example = guide_text(example)
            display_translation = guide_text(translation)
            st.markdown(
                f'''<div class="lesson-example" style="background:#ffffff;border:1px solid #efd8e8;border-left:5px solid #efb8d6;color:#514064"><div><b>{index}.</b> {display_example}</div><div style="margin-top:7px;color:#7d668d;font-size:14px">Translation: {display_translation}</div></div>''',
                unsafe_allow_html=True,
            )
    st.caption(f"{guide.get('examples_source', 'HTSK lesson page')} · examples are separate from SRS cards")
    with st.container(key=f"lesson_actions_{lesson_id}"):
        st.divider()
        cancel, add = st.columns(2)
        with cancel:
            if st.button("← Back", key=f"close_preview_{lesson_id}", use_container_width=True):
                st.rerun()
        with add:
            if st.button("Add to deck ✨", key=f"add_preview_{lesson_id}", type="primary", use_container_width=True):
                activated = activate_lesson(lesson_id)
                if activated and daily:
                    c = db()
                    c.execute("UPDATE daily_lessons SET status='studied' WHERE day=? AND lesson_id=?", (today(), lesson_id))
                    c.commit()
                    c.close()
                if activated:
                    st.rerun()
                st.error("This lesson cannot be added until HTSK publishes its material.")


def render_lesson_dialog(lesson_id, daily=False):
    """Open a Study lesson as a large internal modal, with an inline fallback."""
    if hasattr(st, "dialog"):
        lesson_dialog(lesson_id, daily)
    else:
        lesson_preview(lesson_id, daily)


def render_review_dialog():
    """Open Review as one dedicated window containing one current card."""
    if review_dialog is not None:
        review_dialog()
        return
    # Compatibility fallback for Streamlit versions without st.dialog.
    review_placeholder = st.empty()
    with review_placeholder.container():
        st.markdown('<div class="review-page-heading">✨ <span>Review</span></div>', unsafe_allow_html=True)
        render_review_contents()


def return_to_dashboard_after_review():
    """Leave the grammar-review dialog on the dashboard after dismissal."""
    st.session_state["nav"] = "Dashboard"
    st.session_state["nav_menu"] = "Dashboard"
    st.session_state["_review_page_active"] = False
    for key in (
        "review_total", "review_completed", "review_queue_ids",
        "review_graded_ids", "checked", "result_card_id",
        "result_user_answer", "result_correct_answer", "result_grade", "result_feedback",
        "retry_card_id", "wrong_feedback",
    ):
        st.session_state.pop(key, None)


def page_dashboard():
    st.title("Mochi Hangul")
    dashboard_now = datetime.now(APP_TIMEZONE).isoformat(timespec="seconds")
    today_key = today()
    daily_vocab_setting = one("SELECT daily_limit FROM v2_vocab_daily_settings WHERE study_date=?", (today_key,))
    daily_vocab_limit = int(daily_vocab_setting["daily_limit"]) if daily_vocab_setting else 20
    summary = one("""
        SELECT
          (SELECT COUNT(*) FROM reviews JOIN cards ON cards.id=reviews.card_id
             JOIN lessons ON lessons.id=cards.lesson_id
             WHERE reviews.active=1 AND reviews.retired=0
               AND (reviews.due_at<=? OR (reviews.due_at IS NULL AND (reviews.next_review<=? OR reviews.last_review IS NULL)))
               AND lessons.status IN ('available','studying')) AS due,
          (SELECT COUNT(*) FROM reviews WHERE active=1 AND retired=0) AS active,
          (SELECT COUNT(*) FROM reviews JOIN cards ON cards.id=reviews.card_id
             JOIN lessons ON lessons.id=cards.lesson_id
             WHERE reviews.active=1 AND reviews.retired=0
               AND (reviews.level>=8 OR EXISTS (
                   SELECT 1 FROM manual_mastery m
                   WHERE m.item_kind='grammar_lesson'
                     AND m.item_id=CAST(lessons.lesson_number AS TEXT)
                     AND m.mastered=1
               ))) AS mastered
    """, (dashboard_now, today_key))
    due = summary["due"]
    active = summary["active"]
    mastered = summary["mastered"]
    vocab_summary = one("""SELECT
        (SELECT COUNT(*) FROM v2_vocab_cards c JOIN v2_vocab_progress v ON v.card_id=c.id
         WHERE COALESCE(v.reviews,0)>0 AND v.next_review<=?
           AND NOT EXISTS (SELECT 1 FROM manual_mastery m WHERE m.item_kind='vocab_pack' AND m.item_id=c.pack_id AND m.mastered=1)
           AND NOT EXISTS (SELECT 1 FROM manual_mastery m WHERE m.item_kind='vocab_word' AND m.item_id=(c.pack_id || ':' || c.target) AND m.mastered=1)) AS due,
        (SELECT COUNT(*) FROM (
            SELECT c.id FROM v2_vocab_daily_selection d
            JOIN v2_vocab_cards c ON c.id=d.card_id JOIN v2_vocab_progress v ON v.card_id=c.id
            WHERE d.study_date<=? AND COALESCE(v.reviews,0)=0
              AND NOT EXISTS (SELECT 1 FROM manual_mastery m WHERE m.item_kind='vocab_pack' AND m.item_id=c.pack_id AND m.mastered=1)
              AND NOT EXISTS (SELECT 1 FROM manual_mastery m WHERE m.item_kind='vocab_word' AND m.item_id=(c.pack_id || ':' || c.target) AND m.mastered=1)
            ORDER BY d.study_date, c.id LIMIT ?
        ) AS selected_today) AS fresh""", (dashboard_now, today_key, daily_vocab_limit))

    vocab_totals = one("""SELECT COUNT(*) AS total,
        SUM(CASE WHEN COALESCE(v.mastered,0)=1
            OR EXISTS (SELECT 1 FROM manual_mastery m
                       WHERE m.item_kind='vocab_pack' AND m.item_id=c.pack_id AND m.mastered=1)
            OR EXISTS (SELECT 1 FROM manual_mastery m
                       WHERE m.item_kind='vocab_word'
                         AND m.item_id=(c.pack_id || ':' || c.target) AND m.mastered=1)
            THEN 1 ELSE 0 END) AS mastered
        FROM v2_vocab_cards c LEFT JOIN v2_vocab_progress v ON v.card_id=c.id""")
    vocabulary_total = int(vocab_totals["total"] or 0)
    vocabulary_mastered = int(vocab_totals["mastered"] or 0)
    overall_total = active + vocabulary_total
    overall_mastered = mastered + vocabulary_mastered
    overall_ratio = overall_mastered / overall_total if overall_total else 0
    total_today = due + int(vocab_summary["due"] or 0) + int(vocab_summary["fresh"] or 0)
    quest_tracker = active_item("tracker")
    quest_icon = quest_tracker["icon"] if quest_tracker else "🍡"
    st.markdown(f'''<div class="quest-card overall-learning-card">
        <div class="quest-title"><span>🍡 Overall learning progress</span><span>{overall_mastered:,} / {overall_total:,} mastered</span></div>
        <div class="quest-track" role="progressbar" aria-label="Overall learning progress" aria-valuemin="0" aria-valuemax="100" aria-valuenow="{overall_ratio * 100:.1f}">
            <div class="quest-fill" style="width:{overall_ratio * 100:.1f}%"></div>
            <div class="progress-mascot" style="left:clamp(0px,calc({overall_ratio * 100:.1f}% - 19px),calc(100% - 38px))">{quest_icon}</div>
        </div>
        <div class="quest-caption">{total_today:,} cards in today's combined review and learning queue</div>
    </div>''', unsafe_allow_html=True)

    # Keep the practice choices together while showing progress as one total.
    st.markdown("#### Start a review")
    with st.container(key="dashboard_review_actions", border=True):
        st.caption("Choose a practice area. Your progress summary above combines both.")
        review_col, vocab_col = st.columns(2, gap="large")
        with review_col:
            st.button("📖 Start grammar review", key="dashboard_review_top", type="primary", use_container_width=True, on_click=open_review)
            st.caption(f"{int(due or 0):,} cards due")
        with vocab_col:
            st.button("🗂️ Start vocabulary review", key="v2_dashboard_vocab_review", type="primary", use_container_width=True, on_click=go_vocab_review)
            vocab_review_count = int(vocab_summary["due"] or 0) + int(vocab_summary["fresh"] or 0)
            st.caption(f"{vocab_review_count:,} cards in today’s deck")
            st.button("Find or add a specific word", key="v2_dashboard_vocab_add", use_container_width=True, on_click=go_vocab_add)

    vocab_add_count = daily_vocab_limit
    scheduled_vocab_today = one("SELECT COUNT(*) AS n FROM v2_vocab_daily_selection WHERE study_date=?", (today(),))["n"]
    with st.container(key="dashboard_add_vocab", border=True):
        st.markdown("#### Add new words to study")
        st.caption(f"{int(scheduled_vocab_today or 0)} new cards are already scheduled for today. Extra cards are placed on later days when today's limit is full.")
        add_count = st.number_input("Number of new words to add", min_value=1, max_value=20,
                                    value=vocab_add_count, step=1, key="dashboard_vocab_add_count")
        add_col, _ = st.columns([1.5, 5])
        with add_col:
            if st.button("Add new words", key="dashboard_add_vocab_button", type="primary", use_container_width=True):
                result = add_new_vocab_cards(add_count)
                st.session_state["v2_dashboard_vocab_flash"] = result
                st.rerun()
        vocab_flash = st.session_state.pop("v2_dashboard_vocab_flash", None)
        if vocab_flash:
            if vocab_flash["added"]:
                st.success(f"Added {vocab_flash['added']} new cards: {vocab_flash['today']} scheduled for today and {vocab_flash['later']} for later days.")
            else:
                st.info("There are no unstudied vocabulary cards left to add.")
    current_streak = streak_info()
    streak_status = "Your flame is lit today — keep it glowing!" if current_streak["active_today"] else "Study today to keep the flame glowing."
    st.markdown(
        f'''<div class="streak-card"><div class="streak-main"><span class="streak-fire">🔥</span><span>{current_streak['current']} day streak</span></div><div class="streak-meta"><b>Best: {current_streak['best']} days</b><br>{streak_status}</div></div>''',
        unsafe_allow_html=True,
    )
    st.header("Today's new lessons")
    todays = daily_lessons()
    lesson_request = None
    completed = sum(lesson["daily_status"] == "studied" for lesson in todays)
    if todays:
        st.caption(f"{completed} of {len(todays)} new lessons completed today")
        quest_tracker = active_item("tracker")
        quest_icon = quest_tracker["icon"] if quest_tracker else "🍡"
        quest_ratio = completed / len(todays)
        st.markdown(f'''<div class="quest-card">
            <div class="quest-title"><span>Today's learning quest</span><span>{completed} / {len(todays)}</span></div>
            <div class="quest-track"><div class="quest-fill" style="width:{quest_ratio * 100:.1f}%"></div><div class="progress-mascot" style="left:clamp(0px,calc({quest_ratio * 100:.1f}% - 19px),calc(100% - 38px))">{quest_icon}</div></div>
            <div class="quest-caption">Complete your tiny lesson quest.</div>
        </div>''', unsafe_allow_html=True)
        for lesson in todays:
            with st.container(border=True):
                left, right = st.columns([4, 1])
                with left:
                    if lesson["daily_status"] == "studied":
                        st.markdown(f"✅ **Lesson {lesson['lesson_number']}: {lesson['title']}**")
                        st.caption("Studied today · cards added to SRS")
                    else:
                        st.markdown(f"**Lesson {lesson['lesson_number']}: {lesson['title']}**")
                        st.caption(lesson["pattern"])
                with right:
                    if lesson["daily_status"] != "studied":
                        if st.button("Study", key=f"daily_study_{lesson['id']}", use_container_width=True):
                            lesson_request = (lesson["id"], True)
                    else:
                        st.success("Done")
    else:
        st.success("No new topics for today.")

    if todays and completed == len(todays):
        st.markdown('<div class="cute-note">૮₍ ˶ᵔ ᵕ ᵔ˶ ₎ა No new topics for today. Great job!</div>', unsafe_allow_html=True)
    elif todays:
        st.markdown('<div class="cute-note">(ง •̀ᴗ•́)ง You can do it! Finish today\'s tiny quest.</div>', unsafe_allow_html=True)
    else:
        st.markdown('<div class="cute-note">(｡•́‿•̀｡) Your lesson shelf is waiting for the next study day.</div>', unsafe_allow_html=True)

    if lesson_request:
        render_lesson_dialog(*lesson_request)


def render_review_contents():
    """Render exactly one Review card inside the dedicated Review window."""
    if "review_queue_ids" not in st.session_state:
        # This also repairs a warm browser session created by a pre-queue
        # build. It deliberately starts a coherent new visit instead of
        # keeping the old denominator with a different live due set.
        start_review_session()
    total = st.session_state.get("review_total", 0)
    completed = min(len(st.session_state.get("review_graded_ids", [])), total) if total else 0
    st.session_state["review_completed"] = completed
    progress = 1.0 if total == 0 else completed / total
    frame = active_item("frame")
    tracker = active_item("tracker")
    frame_icon = escape(frame["icon"] if frame else "🌸")
    tracker_icon = escape(tracker["icon"] if tracker else "🍡")
    frame_style = FRAME_STYLES.get(frame["id"] if frame else "frame_sakura", FRAME_STYLES["frame_sakura"])
    frame_border = frame_style["border"]
    frame_bg = frame_style["background"]
    frame_decor = escape(frame_style["decor"])
    frame_label = escape(frame_style["label"])
    tracker_color = TRACKER_COLORS.get(tracker["id"] if tracker else "tracker_mochi", "#f5a6c8")
    st.markdown(f'''<div class="review-progress" style="border-color:{frame_border};background:linear-gradient(110deg,{frame_bg},#f4efff)">
        <div class="review-progress-title"><span>{frame_icon} Today's progress</span><span>{completed} / {total} cards</span></div>
        <div class="review-progress-track">
            <div class="review-progress-fill" style="width:{progress * 100:.1f}%;background:{tracker_color}"></div>
            <div class="progress-mascot" style="left:clamp(0px,calc({progress * 100:.1f}% - 19px),calc(100% - 38px));border-color:{tracker_color}">{tracker_icon}</div>
        </div>
    </div>''', unsafe_allow_html=True)
    result_card_id = st.session_state.get("result_card_id")
    if result_card_id:
        result_card = one("""
            SELECT cards.*, lessons.title AS lesson_title, lessons.pattern AS pattern, lessons.source_url AS lesson_source_url
            FROM cards JOIN lessons ON lessons.id=cards.lesson_id
            WHERE cards.id=?
        """, (result_card_id,))
        if result_card:
            render_card_editor(result_card, result_card.get("english_highlight", ""))
            user_answer = str(st.session_state.get("result_user_answer", ""))
            correct_answer = str(st.session_state.get("result_correct_answer", result_card["answer"]))
            card_hint = result_card["hint"] if "hint" in result_card.keys() else ""
            answer_markup = answer_diff_markup(user_answer, correct_answer, card_hint)
            answered_prompt = escape(str(result_card["prompt"])).replace(
                "___",
                f'''<span class="answer-result-value">{answer_markup}</span>''',
                1,
            )
            explicit_highlight = str(result_card.get("english_highlight", "") or "").strip()
            result_translation = (highlight_explicit_english(result_card["translation"], explicit_highlight)
                                  if explicit_highlight else highlight_grammar_translation(result_card["translation"], result_card["pattern"]))
            st.markdown(
                f'''<div class="review-question-paper"><div class="review-prompt">{answered_prompt.replace(chr(10), "<br>")}</div><div class="review-translation">{result_translation.replace(chr(10), "<br>")}</div></div>''',
                unsafe_allow_html=True,
            )
            result_grade = st.session_state.get("result_grade")
            result_feedback = st.session_state.get("result_feedback")
            if result_grade != "correct" and result_feedback:
                st.info(result_feedback)
            if result_grade != "correct":
                st.markdown(
                    f'<div class="correct-answer-line">Correct answer: '
                    f'<b>{escape(correct_answer)}</b></div>',
                    unsafe_allow_html=True,
                )
            if st.button("Continue →", key="continue_after_grade", type="primary", use_container_width=True):
                for key in ("result_card_id", "result_user_answer", "result_correct_answer", "result_grade", "result_feedback"):
                    st.session_state.pop(key, None)
                # Do not render the old result and the next card in one
                # Streamlit run. A fragment rerun refreshes the dialog in
                # place, so the window stays open while exactly one current
                # card is rendered.
                if review_dialog is not None:
                    st.rerun(scope="fragment")
                else:
                    st.rerun()
            else:
                components.html("""
                    <script>
                    (function() {
                        const win = window.parent;
                        if (win.__mochiContinueHandler) {
                            win.document.removeEventListener('keydown', win.__mochiContinueHandler, true);
                        }
                        win.__mochiContinueHandler = function(event) {
                            if (event.key !== 'Enter' && event.key !== ' ') return;
                            const buttons = Array.from(win.document.querySelectorAll('button'));
                            const button = buttons.find((item) =>
                                (item.innerText || item.textContent || '').trim().startsWith('Continue')
                            );
                            if (!button) return;
                            event.preventDefault();
                            event.stopImmediatePropagation();
                            button.click();
                        };
                        win.document.addEventListener('keydown', win.__mochiContinueHandler, true);
                    })();
                    </script>
                """, height=1)
                return

    # Older sessions may still contain the retry marker.  It must never
    # override the normal due-card rotation: every submitted answer finishes
    # the current card and the next render selects the next due card.
    st.session_state.pop("retry_card_id", None)
    st.session_state.pop("wrong_feedback", None)
    due = next_due_card()
    if not due:
        st.success("No reviews due today. Your review quest is complete! ✨")
        if st.button("← Close Review", key="close_review_modal_empty", use_container_width=True):
            return_to_dashboard_after_review()
            st.rerun()
        return
    st.markdown(
        f'''<style>
        .st-key-review_card_shell {{border:0 !important; border-radius:32px !important; background:{frame_bg} !important; box-shadow:0 12px 28px rgba(134,101,156,.14) !important; padding:9px 16px 12px !important;}}
        .st-key-review_card_shell [data-testid="stVerticalBlockBorderWrapper"] {{border:3px solid {frame_border} !important; border-radius:25px !important; background:{frame_bg} !important;}}
        </style>''',
        unsafe_allow_html=True,
    )
    with st.container(border=True, key="review_card_shell"):
        st.markdown(
            f'''<div class="review-card-top" style="color:{frame_style['accent']}"><span class="frame-sparkles">{frame_decor} {frame_decor}</span><span>{frame_decor} {frame_label} · today's card {completed + 1}</span><span class="frame-sparkles">{frame_decor} {frame_decor}</span></div>''',
            unsafe_allow_html=True,
        )
        render_card(due)
        st.markdown(
            f'''<div class="review-card-bottom">{frame_decor} Your answer is one tiny step forward {frame_decor}</div>''',
            unsafe_allow_html=True,
        )
    if st.button("← Close Review", key="close_review_modal", use_container_width=True):
        return_to_dashboard_after_review()
        st.rerun()


if hasattr(st, "dialog"):
    @st.dialog("📖 Study lesson", width="large")
    def lesson_dialog(lesson_id, daily=False):
        lesson_preview(lesson_id, daily)

    try:
        _review_dialog_decorator = st.dialog(
            "✨ Review", width="large", on_dismiss=return_to_dashboard_after_review
        )
    except TypeError:
        # Older Streamlit builds lack on_dismiss; the explicit Close Review
        # button above still returns the learner to the dashboard.
        _review_dialog_decorator = st.dialog("✨ Review", width="large")

    @_review_dialog_decorator
    def review_dialog():
        # The dialog contains only the progress bar, result/current card and
        # one Continue action. The old result is cleared with st.rerun()
        # before the next card is selected, so cards never stack vertically.
        render_review_contents()
else:
    lesson_dialog = None
    review_dialog = None


def page_lessons():
    st.title("Lessons")
    start = int(setting("start_unit", "2"))
    # Units 0–1 are completed by default, but remain visible for reference
    # and can be added manually to the SRS deck from their Study dialogs.
    lessons = rows("SELECT * FROM lessons ORDER BY unit, lesson_number")
    # Do not issue two PostgreSQL queries for every lesson.  With 209 lessons
    # that made opening the Lessons page wait for hundreds of network round
    # trips, and the Study dialog could not appear until all of them finished.
    card_stats = rows("""
        SELECT cards.lesson_id,
               SUM(CASE WHEN reviews.retired=0 THEN 1 ELSE 0 END) AS cards,
               SUM(CASE WHEN reviews.active=1 AND reviews.retired=0 THEN 1 ELSE 0 END) AS active
        FROM cards JOIN reviews ON reviews.card_id=cards.id
        GROUP BY cards.lesson_id
    """)
    stats_by_lesson = {row["lesson_id"]: row for row in card_stats}
    lessons_by_unit = {unit: [] for unit in UNIT_INFO}
    for lesson in lessons:
        lessons_by_unit.setdefault(lesson["unit"], []).append(lesson)
    st.caption("Open a unit to see its lessons. Study shows the HTSK explanation and separate examples; cards appear only after Add to deck.")
    lesson_request = None
    for unit, (title, lesson_range, status) in UNIT_INFO.items():
        if status == "completed":
            badge = "✅ Completed"
        elif status == "current":
            badge = "🌸 Current unit"
        else:
            badge = "🔒 Locked"
        with st.expander(
            f"Unit {unit}: {title} · {lesson_range} · {badge}",
            expanded=(unit == start),
        ):
            if unit < start:
                st.success("This unit is marked as completed before your starting point.")
                st.caption("It is not included in the daily queue, but you can open any lesson and add its cards manually.")
            if unit in HTSK_GROUPS:
                links = " · ".join(f"[{name}]({url})" for name, url in HTSK_GROUPS[unit])
                st.markdown(f"Official HTSK lesson pages: {links}")
            unit_lessons = lessons_by_unit.get(unit, [])
            if not unit_lessons:
                st.caption("No lessons are available in this unit yet.")
                continue
            for lesson in unit_lessons:
                stats = stats_by_lesson.get(lesson["id"], {})
                cards = stats.get("cards", 0) or 0
                active = stats.get("active", 0) or 0
                guide = lesson_guide(lesson)
                with st.container(border=True):
                    left, right = st.columns([5, 1.3])
                    with left:
                        st.markdown(f"**Lesson {lesson['lesson_number']}: {lesson['title']}**")
                        if guide.get("available"):
                            st.caption(f"{lesson['pattern']} · {active}/{cards} cards active · HTSK guide inside Study")
                            st.markdown(f"[Open the full HTSK lesson ↗]({guide['source_url']})")
                        else:
                            st.caption("🔒 HTSK has not published this lesson yet")
                            st.markdown(f"[Open the official HTSK page ↗]({guide['source_url']})")
                    with right:
                        if guide.get("available"):
                            if st.button("Study", key=f"study_{lesson['id']}", use_container_width=True):
                                lesson_request = (lesson["id"], False)
    if lesson_request:
        render_lesson_dialog(*lesson_request)


def page_progress():
    st.title("Progress")
    data = rows("""
        SELECT lessons.unit, lessons.lesson_number, lessons.title,
               SUM(CASE WHEN reviews.retired=0 THEN 1 ELSE 0 END) AS cards,
               SUM(CASE WHEN reviews.retired=0 AND reviews.active=1 THEN 1 ELSE 0 END) AS active,
               SUM(CASE WHEN reviews.retired=0 AND reviews.level>=8 THEN 1 ELSE 0 END) AS mastered
        FROM lessons JOIN cards ON cards.lesson_id=lessons.id
        JOIN reviews ON reviews.card_id=cards.id
        GROUP BY lessons.id ORDER BY lessons.unit, lessons.lesson_number
    """)
    headers = ["Unit", "Lesson", "Title", "Cards", "Active", "Mastered"]
    body = []
    for row in data:
        body.append("<tr>" + "".join([
            f"<td>{row['unit']}</td>",
            f"<td>{row['lesson_number']}</td>",
            f"<td>{row['title']}</td>",
            f"<td>{row['cards'] or 0}</td>",
            f"<td>{row['active'] or 0}</td>",
            f"<td>{row['mastered'] or 0}</td>",
        ]) + "</tr>")
    table = "<div class='chibi-table-wrap'><table class='chibi-table'><thead><tr>" + "".join(f"<th>{h}</th>" for h in headers) + "</tr></thead><tbody>" + "".join(body) + "</tbody></table></div>"
    st.markdown(table, unsafe_allow_html=True)




import importlib
import korean_bunpro_v2_features as _v2_features
_feature_path = Path(_v2_features.__file__)
_feature_stamp = (_feature_path.stat().st_mtime_ns, _feature_path.stat().st_size)
_loaded_feature_stamp = getattr(_v2_features, "_mochi_source_stamp", None)
if _loaded_feature_stamp is None:
    _v2_features._mochi_source_stamp = _feature_stamp
elif _loaded_feature_stamp != _feature_stamp:
    _v2_features = importlib.reload(_v2_features)
    _v2_features._mochi_source_stamp = _feature_stamp
_v2_features.install_v2(globals())

# bootstrap_app_data initializes the legacy and V2 schemas itself. It is
# cached once per server process, so calling init_db separately here would
# repeat database setup and vocabulary synchronization on every cold start.
bootstrap_app_data(CONTENT_SYNC_VERSION)
_render_room_theme_v2()
if st.session_state.pop("go_review", False):
    st.session_state["nav"] = "Review"
pending_mobile_page = st.session_state.pop("mobile_nav_target", None)
if pending_mobile_page in NAV_MENU_PAGES:
    st.session_state["nav"] = pending_mobile_page
    st.session_state["nav_menu"] = pending_mobile_page
render_mobile_navigation()
# Temporarily disabled per user request to reduce work on every page render.
# render_bts_motivation()
st.sidebar.markdown('<div class="brand-logo"><div class="brand-mark">🍡</div><div><div class="brand-name">Mochi Hangul</div><div class="brand-subtitle">Grammar & vocabulary</div></div></div>', unsafe_allow_html=True)
if st.session_state.get("nav") not in NAV_PAGES:
    st.session_state["nav"] = "Dashboard"
if st.session_state.get("nav") in {"Review", "Vocabulary Review"}:
    # These queues are launched from dashboard buttons and pack actions, not sidebar items.
    page = st.session_state["nav"]
else:
    current_menu_page = st.session_state.get("nav_menu", "Dashboard")
    if current_menu_page not in NAV_MENU_PAGES:
        current_menu_page = "Dashboard"
    page = st.sidebar.radio("Navigate", list(NAV_MENU_PAGES), key="nav_menu", index=list(NAV_MENU_PAGES).index(current_menu_page))
    st.session_state["nav"] = page
# Crystal balance removed from the sidebar.
if page == "Review":
    # Sidebar navigation enters Review without going through the Dashboard's
    # button callback. Start one queue snapshot for that visit as well.
    if not st.session_state.get("_review_page_active", False):
        start_review_session()
        st.session_state["_review_page_active"] = True
else:
    st.session_state["_review_page_active"] = False
if page == "Dashboard": page_dashboard()
elif page == "Review": render_review_dialog()
elif page == "Lessons": page_lessons()
elif page == "Progress": page_progress()
elif page == "Vocabulary Packs": page_vocabulary_packs()
elif page == "Vocabulary Review": render_vocabulary_review_dialog()
elif page == "Themed Packs": page_themed_packs()
elif page == "Music Packs": page_music_packs()
elif page == "Import Anki Progress": page_anki_import()
else: page_dashboard()
