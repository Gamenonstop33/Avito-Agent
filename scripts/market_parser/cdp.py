"""Минимальное управление браузером по CDP (Chrome на виртуальном экране).
Парсер работает в своей вкладке (Tab.open создаёт новую) — не мешает человеку, который зашёл через удалённый экран."""
import asyncio, json, urllib.request
import websockets

PORT = 9222
BASE = f"http://127.0.0.1:{PORT}"


class Tab:
    def __init__(self, ws, tid):
        self.ws, self.id, self.n = ws, tid, 0

    @classmethod
    async def open(cls):
        req = urllib.request.Request(f"{BASE}/json/new?about:blank", method="PUT")
        t = json.load(urllib.request.urlopen(req))
        return cls(await websockets.connect(t["webSocketDebuggerUrl"], max_size=50_000_000), t["id"])

    async def close(self):
        try:
            await self.ws.close()
            urllib.request.urlopen(f"{BASE}/json/close/{self.id}").read()
        except Exception:
            pass

    async def call(self, method, **params):
        self.n += 1
        my = self.n
        await self.ws.send(json.dumps({"id": my, "method": method, "params": params}))
        while True:
            m = json.loads(await self.ws.recv())
            if m.get("id") == my:
                if "error" in m:
                    raise RuntimeError(m["error"])
                return m.get("result", {})

    async def js(self, expr):
        r = await self.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        return r.get("result", {}).get("value")

    async def goto(self, url, wait=12):
        await self.call("Page.navigate", url=url)
        await asyncio.sleep(wait)

    async def load(self, url, ready="document.readyState === 'complete'", timeout=25):
        """Открыть и дождаться загрузки (а не фиксированные секунды): готово — когда ready вернёт true."""
        await self.call("Page.navigate", url=url)
        await asyncio.sleep(1.5)
        for _ in range(int(timeout / 0.5)):
            try:
                if await self.js(ready):
                    return True
            except RuntimeError:   # страница ещё переходит (редирект)
                pass
            await asyncio.sleep(0.5)
        return False
