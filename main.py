import asyncio
import json
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import Field
from starlette.concurrency import run_in_threadpool

import catalog as cat
import commerce
import gateway
import genie
import storage

WEB = Path(__file__).parent / "web"
remote = gateway.mcp.streamable_http_app()


@asynccontextmanager
async def lifespan(app):
    await run_in_threadpool(storage.start)
    try:
        async with gateway.mcp.session_manager.run():
            yield
    finally:
        storage.stop()


app = FastAPI(title="Twiggy Genie", lifespan=lifespan)
public = {"/api/eval/token", "/api/signup", "/api/login"}
attempts = defaultdict(deque)
locks = [asyncio.Lock() for _ in range(256)]


@app.middleware("http")
async def boundary(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") or path.startswith("/mcp"):
        if (
            request.headers.get("content-length", "0").isdigit()
            and int(request.headers.get("content-length", "0")) > 65536
        ):
            return JSONResponse({"detail": "Request too large"}, 413)
        if path in public:
            key = (request.client.host if request.client else "-", path)
            recent = attempts[key]
            now = time.monotonic()
            while recent and recent[0] < now - 60:
                recent.popleft()
            if len(recent) >= (160 if path.endswith("/token") else 12):
                return JSONResponse({"detail": "Please wait a minute and retry"}, 429)
            recent.append(now)
        else:
            kind, _, raw = request.headers.get("authorization", "").partition(" ")
            user = (
                await run_in_threadpool(storage.authenticate, raw)
                if kind.lower() == "bearer" and raw
                else None
            )
            if not user:
                return JSONResponse(
                    {"detail": "Bearer token required"},
                    401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
            request.state.uid = user
            request.state.digest = storage.digest(raw)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    if path == "/":
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'"
        )
    return response


class Credentials(cat.Strict):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=180)
    password: str = Field(min_length=10, max_length=128)


class Signup(Credentials):
    profile: cat.Profile = Field(default_factory=cat.Profile)


class Message(cat.Strict):
    message: str = Field(min_length=1, max_length=600)


@app.get("/")
def home():
    return FileResponse(WEB / "index.html")


@app.get("/healthz")
def health():
    with storage.db() as sql:
        sql("SELECT 1").fetchone()
    return dict(
        ok=True,
        restaurants=len(cat.restaurants),
        dishes=len(cat.dishes),
        storage="postgres" if storage.pool else "sqlite",
    )


@app.post("/api/eval/token")
def token(profile: cat.Profile):
    return {"token": storage.register(profile.model_dump())}


@app.post("/api/signup")
def signup(data: Signup):
    raw = storage.register(data.profile.model_dump(), data.email.lower(), data.password)
    if not raw:
        raise HTTPException(409, "Email already registered")
    return {"token": raw}


@app.post("/api/login")
def login(data: Credentials):
    raw = storage.login(data.email.lower(), data.password)
    if not raw:
        raise HTTPException(401, "Incorrect credentials")
    return {"token": raw}


@app.post("/api/logout")
def logout(request: Request):
    with storage.db(True) as sql:
        sql("DELETE FROM sessions WHERE digest=?", (request.state.digest,))
    return {"ok": True}


@app.get("/api/profile")
def me(request: Request):
    return gateway.profile(request.state.uid)


@app.put("/api/profile")
def settings(request: Request, profile: cat.Profile):
    with storage.shopper(request.state.uid, True) as (s, _):
        s["profile"] = profile.model_dump()
        s["cart"] = {}
        commerce.invalidate(s)
    return profile


@app.post("/api/tools/{name}")
async def tool(request: Request, name: str, args: dict):
    if "user" in args or "name" in args:
        raise HTTPException(400, "Invalid tool arguments")
    try:
        return await gateway.invoke(request.state.uid, name, **args)
    except ToolError as err:
        raise HTTPException(400, str(err)) from err


@app.get("/api/orders")
def history(request: Request):
    with storage.db() as sql:
        return [
            commerce.from_row(row)
            for row in sql(
                "SELECT id,placed,snapshot,cancelled FROM orders WHERE uid=? ORDER BY placed DESC LIMIT 20",
                (request.state.uid,),
            ).fetchall()
        ]


def event(name, payload):
    return f"event: {name}\ndata: {json.dumps(payload)}\n\n"


def stream(gen):
    return StreamingResponse(
        gen, media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
    )


@app.get("/api/orders/{oid}/events")
async def events(request: Request, oid: str):
    user = request.state.uid

    async def watch():
        previous = None
        while not await request.is_disconnected():
            try:
                result = await gateway.invoke(user, "track_order", order_id=oid)
            except ToolError:
                yield event("error", "Order unavailable")
                break
            if result["status"] != previous:
                yield event("status", result)
                previous = result["status"]
            if previous in ("DELIVERED", "CANCELLED"):
                break
            await asyncio.sleep(2)

    return stream(watch())


@app.post("/api/chat/reset")
async def reset(request: Request):
    user = request.state.uid
    async with locks[int(user[:2], 16)]:
        await run_in_threadpool(genie.memory, user)
    return {"ok": True}


@app.post("/api/chat")
async def chat(request: Request, data: Message):
    user = request.state.uid

    async def respond():
        queue = asyncio.Queue()

        async def run():
            try:
                async with locks[int(user[:2], 16)]:
                    result = await genie.turn(user, data.message, queue)
                    for chunk in result["text"].split(" "):
                        await queue.put(("delta", chunk + " "))
                        await asyncio.sleep(0.012)
                    await queue.put(("done", result))
            except Exception:
                import logging

                logging.exception("Turn failed")
                await queue.put(
                    (
                        "error",
                        "I couldn't finish that request. Check your cart and orders before retrying.",
                    )
                )
            finally:
                await queue.put(None)

        task = asyncio.create_task(run())
        try:
            while packet := await queue.get():
                yield event(*packet)
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    return stream(respond())


app.mount("/static", StaticFiles(directory=WEB))
app.mount("/", remote)
