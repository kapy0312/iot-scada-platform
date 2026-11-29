"""
WebSocket 推播的測試（不需要資料庫）：一個卡住或很慢的連線，不能拖慢其他人與每秒主迴圈
執行（在 backend 資料夾）：python -m pytest tests/test_ws_manager.py -q
"""
import asyncio
import json
import time

from core import ws_manager as wm


class FakeWS:
    """假的 WebSocket：delay=None 表示 send_text 永遠卡住；fail=True 表示送出時出錯"""

    def __init__(self, delay: float | None = 0.0, fail: bool = False):
        self.delay = delay
        self.fail = fail
        self.sent: list[dict] = []
        self.accepted = False
        self.closed = False

    async def accept(self):
        self.accepted = True

    async def send_text(self, text: str):
        if self.fail:
            raise RuntimeError("連線已中斷")
        if self.delay is None:
            await asyncio.Event().wait()          # 永遠等不到，模擬卡住的連線
        if self.delay:
            await asyncio.sleep(self.delay)
        self.sent.append(json.loads(text))

    async def close(self):
        self.closed = True


def run(coro):
    return asyncio.run(coro)


def test_每個連線都收到同一包資料():
    async def body():
        m = wm.ConnectionManager()
        a, b = FakeWS(), FakeWS()
        await m.connect(a)
        await m.connect(b)
        assert a.accepted and b.accepted
        await m.broadcast({"temperature": 70.1})
        await asyncio.sleep(0.05)
        assert a.sent == [{"temperature": 70.1}]
        assert b.sent == [{"temperature": 70.1}]
    run(body())


def test_卡住的連線不會拖慢broadcast與其他連線(monkeypatch):
    monkeypatch.setattr(wm, "SEND_TIMEOUT_S", 0.3)

    async def body():
        m = wm.ConnectionManager()
        stuck, ok = FakeWS(delay=None), FakeWS()
        await m.connect(stuck)
        await m.connect(ok)

        t0 = time.perf_counter()
        for i in range(5):                        # 模擬主迴圈連續 5 秒推播
            await m.broadcast({"seq": i})
            await asyncio.sleep(0.02)
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.3                      # 舊版會卡在第一個 send_text，永遠回不來

        assert [p["seq"] for p in ok.sent] == [0, 1, 2, 3, 4]
        assert stuck.sent == []
    run(body())


def test_卡住超過逾時就斷線(monkeypatch):
    monkeypatch.setattr(wm, "SEND_TIMEOUT_S", 0.2)

    async def body():
        m = wm.ConnectionManager()
        stuck = FakeWS(delay=None)
        await m.connect(stuck)
        await m.broadcast({"seq": 1})
        await asyncio.sleep(0.4)
        assert stuck not in m.active_connections
        assert stuck.closed
    run(body())


def test_慢的連線只收到最新一筆_不會累積舊資料():
    async def body():
        m = wm.ConnectionManager()
        slow = FakeWS(delay=0.2)
        await m.connect(slow)
        for i in range(10):                       # 0.2 秒內連推 10 包
            await m.broadcast({"seq": i})
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.6)
        seqs = [p["seq"] for p in slow.sent]
        assert seqs[0] == 0                       # 第一包在送的途中
        assert seqs[-1] == 9                      # 最後一定收到最新的
        assert len(seqs) <= 3                     # 中間的舊資料被跳過
    run(body())


def test_送出出錯的連線會被移除():
    async def body():
        m = wm.ConnectionManager()
        broken, ok = FakeWS(fail=True), FakeWS()
        await m.connect(broken)
        await m.connect(ok)
        await m.broadcast({"seq": 1})
        await asyncio.sleep(0.05)
        assert broken not in m.active_connections
        assert ok in m.active_connections
        await m.broadcast({"seq": 2})
        await asyncio.sleep(0.05)
        assert [p["seq"] for p in ok.sent] == [1, 2]
    run(body())


def test_disconnect之後不再推播_送出任務也結束():
    async def body():
        m = wm.ConnectionManager()
        a = FakeWS()
        await m.connect(a)
        task = m._clients[a].task
        m.disconnect(a)
        await asyncio.sleep(0)
        assert task.cancelled() or task.done()
        await m.broadcast({"seq": 1})
        await asyncio.sleep(0.05)
        assert a.sent == []
        m.disconnect(a)                           # 重複呼叫不會出錯
    run(body())
