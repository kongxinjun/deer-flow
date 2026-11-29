"""Minimal: does request.is_disconnected() see a client disconnect behind BaseHTTPMiddleware?"""
import asyncio, sys, time
import uvicorn
from fastapi import FastAPI, Request
from starlette.middleware.base import BaseHTTPMiddleware

app = FastAPI()
SEEN = {}
if sys.argv[1] == "mw":
    class MW(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            return await call_next(request)
    app.add_middleware(MW)

@app.post("/wait")
async def wait(request: Request):
    await request.body()
    t0 = time.time()
    try:
        for _ in range(20):
            await asyncio.sleep(0.5)
            if await request.is_disconnected():
                print(f"[{sys.argv[1]}] disconnect seen after {time.time()-t0:.1f}s", flush=True)
                return {}
        print(f"[{sys.argv[1]}] NEVER saw disconnect (10s)", flush=True)
    except asyncio.CancelledError:
        print(f"[{sys.argv[1]}] handler cancelled after {time.time()-t0:.1f}s", flush=True)
        raise
    return {}

uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]), log_level="warning")
