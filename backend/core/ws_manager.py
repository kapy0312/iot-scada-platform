"""
WebSocket 推播：每個連線一個「信箱」和自己的送出任務

舊版在每秒主迴圈裡依序 await 每個連線的 send_text：
只要有一個連線卡住（網路很慢、電腦休眠沒斷線），整輪推播都會等它，
連帶延遲下一秒的 PLC 讀值與資料庫寫入。

現在的做法（像 WinCC 的 Server／Client：PLC 只跟伺服器溝通，Client 再多也不影響 PLC）：
- broadcast() 只把資料放進每個連線的信箱就返回，不等任何人送完
- 信箱只放最新一筆；慢的連線會跳過舊資料，不會越積越多
- 每個連線一次最多等 SEND_TIMEOUT_S 秒，送不出去就斷線，讓瀏覽器自己重連
"""
import asyncio
import json

from fastapi import WebSocket

SEND_TIMEOUT_S = 2.0      # 單一連線送一包最多等幾秒，超過就斷線
CLOSE_TIMEOUT_S = 1.0     # 斷線時關閉連線最多等幾秒（卡住的連線可能連關閉都送不出去）


class _Client:
    def __init__(self, websocket: WebSocket):
        self.ws = websocket
        self.inbox: asyncio.Queue[str] = asyncio.Queue(maxsize=1)
        self.task: asyncio.Task | None = None


class ConnectionManager:
    def __init__(self):
        self._clients: dict[WebSocket, _Client] = {}

    @property
    def active_connections(self) -> list[WebSocket]:
        return list(self._clients)

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        client = _Client(websocket)
        self._clients[websocket] = client
        client.task = asyncio.create_task(self._sender(client))

    def disconnect(self, websocket: WebSocket):
        client = self._clients.pop(websocket, None)
        if client and client.task and not client.task.done():
            client.task.cancel()

    async def broadcast(self, data: dict):
        message = json.dumps(data)
        for client in list(self._clients.values()):
            if client.inbox.full():
                client.inbox.get_nowait()        # 還沒送出的舊資料丟掉，只留最新一筆
            client.inbox.put_nowait(message)

    async def _sender(self, client: _Client):
        try:
            while True:
                message = await client.inbox.get()
                await asyncio.wait_for(client.ws.send_text(message), SEND_TIMEOUT_S)
        except asyncio.CancelledError:
            raise                                # disconnect() 呼叫的取消，正常結束
        except Exception as e:
            reason = "逾時" if isinstance(e, asyncio.TimeoutError) else type(e).__name__
            if self._clients.pop(client.ws, None) is not None:
                print(f"[WS] 連線送不出去（{reason}），已斷線，目前 {len(self._clients)} 個連線")
            try:
                await asyncio.wait_for(client.ws.close(), CLOSE_TIMEOUT_S)
            except Exception:
                pass


manager = ConnectionManager()
