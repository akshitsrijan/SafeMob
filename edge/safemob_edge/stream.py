"""Live stream from the car, straight to the app. It needs no internet, backend or database.

/v1/stream    JSON messages: telemetry, hazard, health (see contracts/openapi.yaml)
/v1/preview   JPEG camera pictures with boxes, a few per second. Never stored
"""
import asyncio
import hmac
import json
import threading
from datetime import datetime, timezone
from urllib.parse import urlsplit

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class Stream(threading.Thread):
    PATHS = ("/v1/stream", "/v1/preview")
    QUEUE = 50                  # a phone that cannot keep up loses old telemetry, not the connection

    def __init__(self, host, port, token):
        super().__init__(name="stream", daemon=True)
        self._host, self._port, self._token = host, port, token
        self._loop = asyncio.new_event_loop()
        self._clients = {path: set() for path in self.PATHS}
        self.ready = threading.Event()
        self.error = None

    # ----- called from other threads -----

    def send(self, kind, data, alert=None):
        message = {"type": kind, "sent_at": now_iso(), "data": data}
        if alert:
            message["alert"] = alert
        self._post("/v1/stream", json.dumps(message), kind == "hazard")

    def send_preview(self, jpeg):
        self._post("/v1/preview", jpeg, False)

    def has_viewers(self):
        return bool(self._clients["/v1/preview"])

    def _post(self, path, payload, keep):
        if self._clients[path] and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._spread, path, payload, keep)

    # ----- event loop -----

    def _spread(self, path, payload, keep):
        for queue in self._clients[path]:
            if path == "/v1/preview":
                while not queue.empty():
                    queue.get_nowait()
            if queue.full():
                if not keep:
                    continue
                queue.get_nowait()
            queue.put_nowait(payload)

    def _given_token(self, headers):
        scheme, _, token = headers.get("Authorization", "").partition(" ")
        if scheme.lower() == "bearer":
            return token.strip()
        # Browsers cannot set headers here, so they offer the subprotocols "bearer" and the token.
        offered = [p.strip() for p in headers.get("Sec-WebSocket-Protocol", "").split(",")]
        return offered[1] if len(offered) == 2 and offered[0] == "bearer" else ""

    def _check(self, connection, request):
        if urlsplit(request.path).path not in self.PATHS:
            return connection.respond(404, "Not found\n")
        if not hmac.compare_digest(self._given_token(request.headers).encode(), self._token.encode()):
            return connection.respond(401, "Missing or unknown token\n")
        return None

    async def _serve_client(self, ws):
        path = urlsplit(ws.request.path).path
        queue = asyncio.Queue(self.QUEUE)
        self._clients[path].add(queue)

        async def drain():
            async for _ in ws:          # nothing is accepted from clients, only noticed when they leave
                pass
        reader = asyncio.ensure_future(drain())
        try:
            while not reader.done():
                item = asyncio.ensure_future(queue.get())
                await asyncio.wait({item, reader}, return_when=asyncio.FIRST_COMPLETED)
                if not item.done():
                    item.cancel()
                    break
                await ws.send(item.result())
        except ConnectionClosed:
            pass
        finally:
            self._clients[path].discard(queue)
            reader.cancel()

    def run(self):
        asyncio.set_event_loop(self._loop)
        self._finish = asyncio.Event()

        async def main():
            async with serve(self._serve_client, self._host, self._port, process_request=self._check,
                             select_subprotocol=lambda c, offered: "bearer" if "bearer" in offered else None,
                             max_size=4096, ping_interval=10, ping_timeout=10, compression=None):
                self.ready.set()
                await self._finish.wait()
        try:
            self._loop.run_until_complete(main())
        except OSError as e:
            self.error = e
            self.ready.set()
        finally:
            self._loop.run_until_complete(self._loop.shutdown_asyncgens())
            self._loop.close()

    def stop(self):
        if self.is_alive() and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._finish.set)
            self.join(5)
