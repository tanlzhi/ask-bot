from contextlib import asynccontextmanager
import os
import secrets
import sqlite3
import time
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

import engine
from storage import ROOT, append, clean, current_article, database, digest, evidence, initialize

COOKIE = "ask_session"
TTL = 7 * 86400


@asynccontextmanager
async def lifespan(_):
    initialize()
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.middleware("http")
async def headers(request: Request, call_next):
    if request.method == "POST" and request.headers.get("x-ask-client") != "web":
        return JSONResponse({"detail": "请求来源无效"}, 403)
    response = await call_next(request)
    response.headers.update({
        "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'",
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
    })
    return response


@app.exception_handler(sqlite3.Error)
async def unavailable(request, exc):
    return JSONResponse({"detail": "存储暂不可用，请稍后重试"}, 503)


@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    return JSONResponse({"detail": "请求格式有误，请检查输入"}, 422)


@app.get("/")
def home():
    return FileResponse(ROOT / "static/index.html")


@app.get("/health")
def health():
    with database() as db:
        db.execute("SELECT revision FROM settings").fetchone()
    return {"status": "ok"}


def owner(db, request, response=None):
    token = request.cookies.get(COOKIE, "")
    if token and db.execute("SELECT 1 FROM owners WHERE digest=? AND expires>?",
                            (digest(token), time.time())).fetchone():
        return digest(token)
    if response is None:
        raise HTTPException(401, "会话已过期，请刷新页面")
    token = secrets.token_urlsafe(32)
    db.execute("INSERT INTO owners VALUES(?,?)", (digest(token), time.time() + TTL))
    response.set_cookie(COOKIE, token, max_age=TTL, httponly=True, samesite="strict",
                        secure=os.getenv("COOKIE_SECURE") == "1")
    return digest(token)


def owned(db, request, cid):
    chat = db.execute("""SELECT c.*, t.id AS ticket_id FROM chats c
        LEFT JOIN tickets t ON t.chat=c.id WHERE c.id=? AND c.owner=?""",
                      (cid, owner(db, request))).fetchone()
    if not chat:
        raise HTTPException(404, "会话不存在")
    return chat


@app.get("/v1/conversations")
def conversations(request: Request, response: Response):
    with database(write=True) as db:
        visitor = owner(db, request, response)
        rows = db.execute("""SELECT c.id, c.state, c.updated, substr(m.text,1,28) AS title
           FROM chats c LEFT JOIN messages m ON m.chat=c.id AND m.seq=1
           WHERE owner=? ORDER BY updated DESC""", (visitor,)).fetchall()
        demo = db.execute("SELECT demo FROM settings").fetchone()[0]
        return {"conversations": [dict(r) for r in rows], "demo": bool(demo), "model": engine.model_enabled()}


@app.post("/v1/conversations")
def create(request: Request, response: Response):
    with database(write=True) as db:
        visitor = owner(db, request, response)
        cid = secrets.token_hex(16)
        db.execute("INSERT INTO chats(id, owner, updated) VALUES(?,?,?)", (cid, visitor, time.time()))
        return {"id": cid, "state": "BOT"}


def render(db, row):
    msg = dict(row)
    ref = msg.pop("evidence")
    msg["citations"] = []
    if ref:
        item = current_article(db, ref)
        if item:
            msg["citations"].append({"id": item.id, "title": item.title, "section": item.section,
                                    "version": item.version})
        else:
            msg.update(text="此条说明已更新或失效，请重新咨询。", action="expired")
    return msg


@app.get("/v1/conversations/{cid}/messages")
def history(cid: str, request: Request, after_seq: int = 0):
    with database() as db:
        chat = owned(db, request, cid)
        rows = db.execute("SELECT * FROM messages WHERE chat=? AND seq>? ORDER BY seq", (cid, after_seq))
        return {"id": cid, "state": chat["state"], "ticket_id": chat["ticket_id"],
                "messages": [render(db, row) for row in rows]}


@app.get("/v1/conversations/{cid}/citations/{seq}")
def citation(cid: str, seq: int, request: Request):
    with database() as db:
        owned(db, request, cid)
        msg = db.execute("SELECT evidence FROM messages WHERE chat=? AND seq=?", (cid, seq)).fetchone()
        if not msg or not msg[0]:
            raise HTTPException(404, "引用不存在")
        item = current_article(db, msg[0])
        if not item:
            raise HTTPException(410, "该说明已失效，请重新咨询")
        return item.model_dump(include={"id", "title", "section", "version", "answer", "valid_from"})


class ClientRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_message_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")


class Question(ClientRequest):
    text: str = Field(min_length=1, max_length=500)


def result(db, chat, seq):
    msg = db.execute("SELECT * FROM messages WHERE chat=? AND seq=?", (chat["id"], seq)).fetchone()
    return {**render(db, msg), "state": chat["state"], "ticket_id": chat["ticket_id"]}


def replay(db, chat, body):
    row = db.execute("SELECT * FROM requests WHERE chat=? AND client_id=?",
                     (chat["id"], body.client_message_id)).fetchone()
    if row:
        if row["digest"] != digest(body.text):
            raise HTTPException(409, "同一消息编号不能用于不同内容")
        return result(db, chat, row["seq"])
    if chat["state"] == "CLOSED":
        raise HTTPException(409, "工单已结束，请新建对话")


@app.post("/v1/conversations/{cid}/handoffs")
async def handoff(cid: str, request: Request, body: ClientRequest):
    return await submit(cid, request, Question(text="转人工", client_message_id=body.client_message_id))


@app.post("/v1/conversations/{cid}/messages")
async def submit(cid: str, request: Request, body: Question):
    text = clean(body.text).strip()
    if not text:
        raise HTTPException(422, "消息不能为空")
    with database() as db:
        before = owned(db, request, cid)
        if saved := replay(db, before, body):
            return saved
        revision = db.execute("SELECT revision FROM settings").fetchone()[0]
        decision = engine.route(db, before, text)

    # No SQLite transaction across model I/O. A handoff can preempt this request.
    decision = await engine.verify(decision, text)
    with database(write=True) as db:
        chat = owned(db, request, cid)
        if saved := replay(db, chat, body):
            return saved
        if chat["state"] in ("QUEUED", "HUMAN"):
            decision = engine.route(db, chat, text)
        elif decision.action != "handoff":
            if (chat["seq"] != before["seq"] or revision != db.execute("SELECT revision FROM settings").fetchone()[0]
                    or (decision.article and not decision.article.active())):
                raise HTTPException(409, "对话或知识已变更，请重试")

        append(db, cid, "user", text, "question")
        state, attempts, reply = "BOT", 0, decision.text
        if decision.action == "handoff":
            ticket = "T-" + secrets.token_hex(6).upper()
            db.execute("INSERT INTO tickets VALUES(?,?,?,?)", (ticket, cid, decision.reason, time.time()))
            state = "QUEUED"
            reply = f"已创建本地工单 {ticket}，等待人工处理。你可以继续补充信息，并在此查看回复。"
        elif decision.action == "status":
            state = chat["state"]
        elif decision.action == "clarify":
            state = "CLARIFYING"
            attempts = 1 + (chat["attempts"] if chat["intent"] == decision.intent else 0)
        db.execute("UPDATE chats SET state=?,intent=?,attempts=? WHERE id=?",
                   (state, decision.intent, attempts, cid))
        ref = evidence(decision.article) if decision.article else None
        seq = append(db, cid, "bot", reply, decision.action, ref)
        db.execute("INSERT INTO requests VALUES(?,?,?,?)",
                   (cid, body.client_message_id, digest(body.text), seq))
        return result(db, owned(db, request, cid), seq)


class Feedback(BaseModel):
    rating: Literal["helpful", "unresolved"]


@app.post("/v1/conversations/{cid}/messages/{seq}/feedback")
def feedback(cid: str, seq: int, request: Request, body: Feedback):
    with database(write=True) as db:
        owned(db, request, cid)
        if not db.execute("UPDATE messages SET rating=? WHERE chat=? AND seq=? AND action='answer'",
                          (body.rating, cid, seq)).rowcount:
            raise HTTPException(404, "回答不存在")
    return {"rating": body.rating}
