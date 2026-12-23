"""Local operations only. No admin credentials or admin routes on the web."""
import argparse
from datetime import datetime
import sqlite3
import sys

from storage import CST, append, clean, database, initialize, replace


def operate(db, command, ticket=None, text=None):
    sql = """SELECT t.*, c.state, c.updated FROM tickets t JOIN chats c ON c.id=t.chat"""
    if command == "tickets":
        for row in db.execute(sql + " ORDER BY c.updated DESC"):
            stamp = datetime.fromtimestamp(row["updated"], CST).isoformat(timespec="seconds")
            print(row["id"], row["state"], row["reason"], stamp)
        return
    row = db.execute(sql + " WHERE t.id=?", (ticket,)).fetchone()
    if not row:
        raise ValueError("工单不存在")
    cid = row["chat"]
    if command == "show":
        print(row["id"], row["state"], row["reason"])
        for msg in db.execute("SELECT * FROM messages WHERE chat=? ORDER BY seq", (cid,)):
            print(msg["seq"], msg["role"], repr(msg["text"]), msg["rating"] or "")
        return
    if row["state"] == "CLOSED":
        raise ValueError("工单已关闭")
    if command == "reply":
        message = clean(text).strip()
        if not 1 <= len(message) <= 2000:
            raise ValueError("请输入 1–2000 字的回复")
        append(db, cid, "human", message, "reply")
        state = "HUMAN"
    elif command == "close":
        append(db, cid, "bot", "人工工单已结束。如有新问题，请新建对话。", "closed")
        state = "CLOSED"
    else:
        raise ValueError("未知操作")
    db.execute("UPDATE chats SET state=? WHERE id=?", (state, cid))
    print(row["id"], state)


def main():
    parser = argparse.ArgumentParser(description="Ask Bot 本地管理")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("kb", "history"):
        sub.add_parser(name, help=f"整批替换 {name}").add_argument("path")
    sub.add_parser("tickets", help="列出本地工单")
    for name in ("show", "reply", "close"):
        sub.add_parser(name).add_argument("ticket")
    args = parser.parse_args()
    try:
        initialize()
        if args.command in ("kb", "history"):
            with database(write=True) as db:
                count = replace(db, args.command, args.path)
            print(f"已更新 {count} 条" + ("；问法映射已清空，请重新导入" if args.command == "kb" else ""))
        else:
            text = input("回复正文：") if args.command == "reply" else None
            with database(write=True) as db:
                operate(db, args.command, getattr(args, "ticket", None), text)
    except (ValueError, OSError, sqlite3.Error, EOFError) as err:
        sys.exit(f"操作失败：{err}")


if __name__ == "__main__":
    main()
