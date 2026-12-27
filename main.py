import asyncio
import json
import secrets
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

from datetime import datetime, timedelta, timezone
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import httpx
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
weather_cache: dict[str, tuple[float, dict]] = {}


def weather_label(code):
    if code == 0:
        return "Clear"
    if code in (1, 2, 3):
        return "Cloudy"
    if code in (45, 48):
        return "Misty"
    if code in (51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82):
        return "Rainy"
    if code in (95, 96, 99):
        return "Stormy"
    return None


def fetch_weather(city):
    now = time.monotonic()
    cached = weather_cache.get(city)
    if cached and cached[0] > now:
        return cached[1]
    lat, lng = cat.centres[city]
    info = {"temp_c": None, "condition": None, "weather_source": "time-of-day"}
    try:
        res = httpx.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lng,
                "current": "temperature_2m,weather_code",
            },
            timeout=2.0,
        )
        res.raise_for_status()
        current = res.json().get("current") or {}
        temp = current.get("temperature_2m")
        label = weather_label(current.get("weather_code"))
        if isinstance(temp, (int, float)) and label:
            info = {
                "temp_c": round(temp),
                "condition": label,
                "weather_source": "open-meteo",
            }
    except (httpx.HTTPError, ValueError, TypeError):
        pass
    weather_cache[city] = (now + (600 if info["temp_c"] is not None else 60), info)
    return info


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    import math

    def clean(value):
        if isinstance(value, float) and not math.isfinite(value):
            return str(value)
        if isinstance(value, Exception):
            return str(value)
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [clean(v) for v in value]
        return value

    return JSONResponse({"detail": clean(exc.errors())}, 422)


class BodyLimitMiddleware:
    """Enforce a 64 KiB body cap for Content-Length and chunked requests."""

    def __init__(self, asgi_app, limit=65536):
        self.app = asgi_app
        self.limit = limit

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and (
            scope["path"].startswith("/api/") or scope["path"].startswith("/mcp")
        ):
            headers = dict(scope.get("headers", ()))
            if b"transfer-encoding" in headers:
                chunks = []
                total = 0
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    chunk = message.get("body", b"")
                    total += len(chunk)
                    if total > self.limit:
                        response = JSONResponse({"detail": "Request too large"}, 413)
                        await response(scope, receive, send)
                        return
                    chunks.append(chunk)
                    if not message.get("more_body", False):
                        break
                body = b"".join(chunks)
                sent = False

                async def replay():
                    nonlocal sent
                    if not sent:
                        sent = True
                        return {
                            "type": "http.request",
                            "body": body,
                            "more_body": False,
                        }
                    return {"type": "http.request", "body": b"", "more_body": False}

                await self.app(scope, replay, send)
                return
            raw_len = headers.get(b"content-length", b"0").decode("latin1")
            if not raw_len.isdecimal() or len(raw_len) > 8 or int(raw_len) > self.limit:
                response = JSONResponse({"detail": "Request too large"}, 413)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


@app.middleware("http")
async def boundary(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") or path.startswith("/mcp"):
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
    revision: str | None = Field(default=None, max_length=64)


def begin_turn(user, data):
    """Consume the displayed chat revision once under the shopper lock."""
    with storage.shopper(user, True) as (s, _):
        pending = s["conversation"]
        if genie.affirmative(data.message) and (
            pending.get("key") or pending.get("overage")
        ):
            if not data.revision or data.revision != s.get("revision"):
                return None
        s["revision"] = secrets.token_urlsafe(18)
        return s["revision"]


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


@app.get("/api/context")
async def context(request: Request):
    p = await run_in_threadpool(gateway.profile, request.state.uid)
    city, budget = p["city"], p["budget"]
    hour = datetime.now(timezone(timedelta(hours=5, minutes=30))).hour
    if hour < 11:
        period, meal, msg = "Morning", "A light breakfast", f"Mild breakfast under ₹{budget}"
    elif hour < 16:
        period, meal, msg = "Afternoon", "A light lunch", f"Mild lunch under ₹{budget}"
    elif hour < 19:
        period, meal, msg = "Evening", "A light snack", f"Mild snack under ₹{budget}"
    else:
        period, meal, msg = "Night", "A mild dinner", f"Mild dinner under ₹{budget}"
    w = await run_in_threadpool(fetch_weather, city)
    if w["condition"] in ("Rainy", "Stormy"):
        meal = "Cozy rainy-day spice"
        msg = f"Something spicy under ₹{min(budget, 350)}"
    elif w["temp_c"] is not None and w["temp_c"] >= 32:
        meal = "Light & cool picks"
        msg = f"Find mild food under ₹{budget}"
    return dict(
        city=city,
        period=period,
        **w,
        suggestion={"label": meal, "prompt": msg},
    )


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
            if not await run_in_threadpool(storage.active, request.state.digest):
                yield event("error", "Session expired")
                break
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
                    revision = await run_in_threadpool(begin_turn, user, data)
                    if revision:
                        result = await genie.turn(user, data.message, queue)
                        result["revision"] = revision
                    else:
                        result = genie.reply(
                            "clarify",
                            "That approval is stale. Please review the cart again.",
                        )
                for chunk in result["text"].split(" "):
                    await queue.put(("delta", chunk + " "))
                    await asyncio.sleep(0.006)
                await queue.put(("done", result))
            except Exception:
                import logging

                logging.error("Chat turn failed")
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
app.add_middleware(BodyLimitMiddleware)
