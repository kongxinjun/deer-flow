"""Behind BaseHTTPMiddleware: does a blocking request.receive() watcher see the disconnect?"""
import asyncio, sys, time
import uvicorn
from fastapi import FastAPI, Request
from starlette.middleware.base import BaseHTTPMiddleware

app = FastAPI()
class MW(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        return await call_next(request)
app.add_middleware(MW)

@app.post("/wait")
async def wait(request: Request):
    await request.body()
    t0 = time.time()
    async def watch():
        while True:
            msg = await request.receive()
            if msg["type"] == "http.disconnect":
                return
    w = asyncio.create_task(watch())
    done, _ = await asyncio.wait({w}, timeout=10)
    print("[mw+receive] disconnect seen after %.1fs" % (time.time() - t0) if done else "[mw+receive] NEVER", flush=True)
    return {}

uvicorn.run(app, host="127.0.0.1", port=8193, log_level="warning")
