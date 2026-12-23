"""Isolated real HTTP server, operator CLI and optional Chromium walkthrough."""
import os
import socket
import subprocess
import sys
import threading
import time

import httpx
import pytest
import uvicorn

from storage import ROOT


@pytest.fixture()
def live(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SEED_DEMO", "1")
    for key in ("MODEL_BASE_URL", "MODEL_NAME", "MODEL_API_KEY", "COOKIE_SECURE"):
        monkeypatch.delenv(key, raising=False)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config("app:app", log_level="error", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join(timeout=5)


def cli(*args, text=None):
    return subprocess.run([sys.executable, "manage.py", *args], input=text, text=True,
                          cwd=ROOT, check=True, capture_output=True, timeout=8).stdout


def test_http(live):
    with httpx.Client(base_url=live, trust_env=False, headers={"X-Ask-Client": "web"}) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert "小问" in client.get("/").text
        assert "5" in cli("kb", "examples/knowledge.jsonl")
        history = (ROOT / "examples/history.jsonl").read_text(encoding="utf-8")
        assert "4" in cli("history", "-", text=history)
        url = "/v1/conversations"
        created = client.post(url)
        assert "httponly" in created.headers["set-cookie"].lower()
        url += "/" + created.json()["id"]
        question = {"text": "票去哪了", "client_message_id": "n1"}
        assert client.post(url + "/messages", json=question).json()["action"] == "clarify"
        msg = client.post(url + "/messages", json={"text":"电脑", "client_message_id":"n2"}).json()
        assert "发票管理" in msg["text"]
        assert client.get(url + "/citations/4").json()["answer"] == msg["text"]
        ticket = client.post(url + "/handoffs", json={"client_message_id":"n3"}).json()["ticket_id"]
        assert ticket in cli("tickets")
        assert "票去哪了" in cli("show", ticket)
        cli("reply", ticket, text="这是客服回复\n")
        assert client.get(url + "/messages?after_seq=6").json()["messages"][0]["text"] == "这是客服回复"
        cli("close", ticket)
        assert client.get(url + "/messages").json()["state"] == "CLOSED"


@pytest.mark.skipif(os.getenv("BROWSER_TEST") != "1", reason="设置 BROWSER_TEST=1 并安装 Chromium")
def test_browser(live):
    from playwright.sync_api import sync_playwright, expect
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv("CHROME_BIN") or None)
        tab = browser.new_page(viewport={"width": 1340, "height": 820})
        tab.set_default_timeout(8000)
        errors = []
        tab.on("pageerror", lambda err: errors.append(str(err)))
        tab.goto(live)
        tab.locator("#shortcuts .doc").click()
        tab.get_by_text("网页端", exact=True).click()
        tab.locator(".reference").click()
        expect(tab.locator("dialog")).to_contain_text("账户中心")
        tab.locator("#dismiss").click()
        tab.get_by_text("有用", exact=True).click()
        expect(tab.locator(".chosen")).to_have_text("有用")
        tab.reload()
        expect(tab.locator(".chosen")).to_have_text("有用")
        tab.locator("#handoff").click()
        expect(tab.locator("#state")).to_have_text("等待人工处理")
        ticket = cli("tickets").split()[0]
        field = tab.locator("textarea")
        field.fill("请查看 <script>test()</script>")
        field.press("Enter")
        expect(tab.locator("#messages")).to_contain_text("补充消息")
        expect(tab.locator("#messages script")).to_have_count(0)
        cli("reply", ticket, text="已收到你的留言\n")
        expect(tab.locator(".human")).to_contain_text("已收到你的留言", timeout=10000)
        cli("close", ticket)
        expect(field).to_be_disabled(timeout=10000)
        tab.set_viewport_size({"width": 390, "height": 790})
        tab.locator("#menu").click()
        tab.locator("#new").click()
        tab.locator(".truck").click()
        expect(tab.locator("#messages")).to_contain_text("48 小时")
        assert tab.evaluate("document.documentElement.scrollWidth <= innerWidth")
        tab.locator("#menu").click()
        tab.locator("nav button").filter(has_text="发票").click()
        expect(tab.locator("#messages")).to_contain_text("工单已结束")
        assert not errors
        browser.close()
