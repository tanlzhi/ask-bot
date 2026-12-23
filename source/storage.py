"""Single-host SQLite storage and validated, atomic catalog replacement."""
from contextlib import contextmanager, nullcontext
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import unicodedata

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter
from typing import Annotated, Literal

ROOT = Path(__file__).resolve().parent
CST = timezone(timedelta(hours=8))
SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, revision INTEGER, demo INTEGER);
CREATE TABLE IF NOT EXISTS kb (id TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS aliases (digest TEXT PRIMARY KEY, size INTEGER, intent TEXT);
CREATE TABLE IF NOT EXISTS owners (digest TEXT PRIMARY KEY, expires REAL);
CREATE TABLE IF NOT EXISTS chats (
    id TEXT PRIMARY KEY, owner TEXT REFERENCES owners, updated REAL, state TEXT DEFAULT 'BOT',
    intent TEXT, attempts INTEGER DEFAULT 0, seq INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS by_owner ON chats(owner,updated);
CREATE TABLE IF NOT EXISTS messages (
    chat TEXT REFERENCES chats, seq INTEGER, role TEXT, text TEXT, created REAL,
    action TEXT, evidence TEXT, rating TEXT, PRIMARY KEY(chat,seq)
);
CREATE TABLE IF NOT EXISTS requests (
    chat TEXT REFERENCES chats, client_id TEXT, digest TEXT, seq INTEGER,
    PRIMARY KEY(chat,client_id)
);
CREATE TABLE IF NOT EXISTS tickets (
    id TEXT PRIMARY KEY, chat TEXT UNIQUE REFERENCES chats, reason TEXT, created REAL
);
"""


@contextmanager
def database(write=False):
    folder = Path(os.environ.get("DATA_DIR", ROOT / "data"))
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(folder / "ask.sqlite3", timeout=5)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db
        db.commit()
    finally:
        db.close()


def initialize():
    with database(write=True) as db:
        for statement in SCHEMA.split(";"):
            if statement.strip():
                db.execute(statement)
        if not db.execute("SELECT 1 FROM settings").fetchone():
            demo = os.getenv("SEED_DEMO", "1") == "1"
            db.execute("INSERT INTO settings VALUES(1,0,?)", (demo,))
            if demo:
                replace(db, "kb", ROOT / "examples/knowledge.jsonl", demo=True)
                replace(db, "history", ROOT / "examples/history.jsonl", demo=True)


def digest(text):
    return sha256(text.encode()).hexdigest()


def normalized(text):
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", text).casefold())


def clean(text):
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in text if c == "\n" or not unicodedata.category(c).startswith("C"))
    text = re.sub(r"[\w.+-]+@[\w.-]+", "[邮箱]", text)
    text = re.sub(r"(?:密码|验证码|口令|密钥|token|api[_ -]?key)(?:\s*[:=是为]\s*|\s+)\S+",
                  "[敏感信息]", text, flags=re.I)
    return re.sub(r"(?:\d[ -]?){6,}[Xx]?", "[号码]", text)


Identifier = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_.-]{1,64}$")]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class Article(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Identifier
    intent: Identifier
    title: Short
    version: Short
    section: Short
    channel: Literal["all", "web", "mobile"]
    keywords: list[Short] = Field(min_length=1, max_length=30)
    answer: str = Field(min_length=2, max_length=2000)
    visibility: Literal["public"]
    status: Literal["published"]
    valid_from: date
    valid_to: date | None

    def active(self):
        today = datetime.now(CST).date()
        return self.valid_from <= today and (not self.valid_to or today < self.valid_to)


class History(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: Short
    intent: Identifier
    authorized: bool = Field(strict=True)
    resolved: bool = Field(strict=True)
    approved: bool = Field(strict=True)
    # Accept an optional export column, never use or persist it.
    agent_reply: str | None = None


def read_records(path, model):
    adapter = TypeAdapter(model)
    stream = nullcontext(sys.stdin) if str(path) == "-" else Path(path).open(encoding="utf-8-sig")
    with stream as source:
        for line_no, line in enumerate(source, 1):
            if line_no == 1:
                line = line.removeprefix("\ufeff")
            if not line.strip():
                continue
            try:
                yield adapter.validate_json(line)
            except ValueError:
                raise ValueError(f"第 {line_no} 行格式或字段不符合模板") from None


def replace(db, kind, path, demo=False):
    """Full replacements prevent orphaned aliases and stale permissions."""
    if kind == "kb":
        articles = list(read_records(path, Article))
        if not articles:
            raise ValueError("知识库不可为空")
        seen, scopes = set(), {}
        for item in articles:
            channels = scopes.setdefault(item.intent, set())
            if item.id in seen or item.channel in channels or (channels and "all" in channels | {item.channel}):
                raise ValueError("重复 ID 或同一意图存在重叠渠道；请先裁决冲突")
            if item.valid_to and item.valid_from >= item.valid_to:
                raise ValueError("生效区间无效")
            if not item.answer.strip() or any(len(normalized(k)) < 2 for k in item.keywords):
                raise ValueError("正文不能为空，关键词至少两个有效字符")
            channels.add(item.channel)
            seen.add(item.id)
        db.execute("DELETE FROM kb")
        db.execute("DELETE FROM aliases")
        db.executemany("INSERT INTO kb VALUES(?,?)", [(a.id, a.model_dump_json()) for a in articles])
        db.execute("UPDATE settings SET demo=?", (demo,))
        count = len(articles)
    else:
        intents = {a.intent for a in catalog(db)}
        mappings = {}
        for item in read_records(path, History):
            if not (item.approved and item.authorized and item.resolved):
                raise ValueError("历史问法须经授权、已解决并审核通过")
            phrase = normalized(item.question)
            if (not 3 <= len(phrase) <= 60 or re.search(r"\d{4}|密码|验证码|密钥", phrase)
                    or "@" in unicodedata.normalize("NFKC", item.question)):
                raise ValueError("请提供 3–60 字的脱敏、非敏感问法")
            key = digest(phrase)
            if item.intent not in intents or (key in mappings and mappings[key][1] != item.intent):
                raise ValueError("历史意图不存在或同一问法映射冲突")
            mappings[key] = (len(phrase), item.intent)
        db.execute("DELETE FROM aliases")
        db.executemany("INSERT INTO aliases VALUES(?,?,?)", [(k, *v) for k, v in mappings.items()])
        count = len(mappings)
    db.execute("UPDATE settings SET revision=revision+1")
    return count


def catalog(db):
    return [Article.model_validate_json(row[0]) for row in db.execute("SELECT body FROM kb")]


def evidence(item):
    return json.dumps({"id": item.id, "hash": digest(item.model_dump_json())})


def current_article(db, ref):
    record = db.execute("SELECT body FROM kb WHERE id=?", (json.loads(ref)["id"],)).fetchone()
    if record:
        item = Article.model_validate_json(record[0])
        if item.active() and evidence(item) == ref:
            return item


def append(db, chat, role, text, action, ref=None):
    now = datetime.now().timestamp()
    seq = db.execute("UPDATE chats SET updated=?,seq=seq+1 WHERE id=? RETURNING seq",
                     (now, chat)).fetchone()[0]
    db.execute("INSERT INTO messages(chat,seq,role,text,created,action,evidence) VALUES(?,?,?,?,?,?,?)",
               (chat, seq, role, text, now, action, ref))
    return seq
