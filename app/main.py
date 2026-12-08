import hmac
import json
import logging
import os
import threading
import time
from collections import deque
from functools import lru_cache
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from openai import APIError, OpenAI
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from . import agent, business as businesses, whatsapp
from .store import Store

logging.basicConfig(level=logging.INFO)
STATIC = Path(__file__).parent / "static"
app = FastAPI(title="Booking and Ordering Assistant")
app.mount("/static", StaticFiles(directory=STATIC), name="static")
lock = threading.Lock()  # one message at a time: simple, and enough for a pilot on one server
recent: deque = deque()
CHATS_PER_MINUTE = 20


@lru_cache
def get_store() -> Store:
    # Vercel only allows writing under /tmp, and anything there is temporary
    default = "/tmp/assistant.db" if os.getenv("VERCEL") else "data/assistant.db"
    return Store(os.getenv("DB_PATH") or default)


def get_business() -> dict:
    return businesses.load()


def llm():
    key, model = os.getenv("LLM_API_KEY"), os.getenv("CHAT_MODEL")
    if not (key and model):
        raise HTTPException(500, "Set LLM_API_KEY and CHAT_MODEL")
    return OpenAI(api_key=key, base_url=os.getenv("LLM_BASE_URL") or None, timeout=30), model


def get_llm_factory():
    return llm


@app.exception_handler(APIError)
def provider_error(request, error):
    return JSONResponse({"detail": "The AI service is unavailable or at its limit. Try again shortly."}, 502)


class Chat(BaseModel):
    session: str = Field(pattern=r"^[A-Za-z0-9-]{16,64}$")
    message: str = Field(min_length=1, max_length=500)


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(STATIC / "index.html")


@app.get("/dashboard", include_in_schema=False)
def dashboard_page():
    return FileResponse(STATIC / "dashboard.html")


@app.get("/api/business")
def info(shop=Depends(get_business)):
    return {k: shop[k] for k in ("name", "mode", "currency", "open", "close", "closed_days", "items")}


@app.post("/api/chat")
def chat(body: Chat, store=Depends(get_store), shop=Depends(get_business), factory=Depends(get_llm_factory)):
    with lock:
        moment = time.monotonic()
        while recent and moment - recent[0] > 60:
            recent.popleft()
        if len(recent) >= CHATS_PER_MINUTE:
            raise HTTPException(429, "The demo is busy. Wait a minute and try again.")
        recent.append(moment)
        return {"reply": agent.handle(factory, shop, store, "web:" + body.session, body.message)}


def admin(x_admin_password: str = Header("")):
    expected = os.getenv("ADMIN_PASSWORD", "")
    if not expected or not hmac.compare_digest(x_admin_password.encode(), expected.encode()):
        raise HTTPException(401, "Wrong password, or ADMIN_PASSWORD is not set")


@app.get("/api/admin", dependencies=[Depends(admin)])
def admin_data(store=Depends(get_store)):
    return store.dashboard()


@app.post("/api/admin/cancel/{record_id}", dependencies=[Depends(admin)])
def cancel(record_id: int, store=Depends(get_store)):
    if not store.cancel(record_id):
        raise HTTPException(404, "Not found")
    return {"ok": True}


class Resume(BaseModel):
    chat: str


@app.post("/api/admin/resume", dependencies=[Depends(admin)])
def resume(body: Resume, store=Depends(get_store)):
    store.set_handoff(body.chat, None)
    return {"ok": True}


class Reply(BaseModel):
    chat: str = Field(max_length=100)
    message: str = Field(min_length=1, max_length=500)


@app.post("/api/admin/reply", dependencies=[Depends(admin)])
def staff_reply(body: Reply, store=Depends(get_store)):
    if not store.state(body.chat)[1]:
        raise HTTPException(409, "This chat is not waiting for a person. Refresh the dashboard.")
    if body.chat.startswith("wa:"):
        try:
            whatsapp.send(body.chat[3:], body.message)
        except Exception:
            logging.exception("Could not send the staff reply")
            raise HTTPException(502, "WhatsApp did not accept the message. Check the server logs.")
    store.add_message(body.chat, "staff", body.message)
    return {"ok": True}


@app.get("/api/updates")
def updates(after: int = 0, x_session: str = Header("", pattern=r"^[A-Za-z0-9-]{16,64}$"),
            store=Depends(get_store)):
    return store.staff_messages("web:" + x_session, after)


@app.get("/webhook")
def verify(request: Request):
    q, token = request.query_params, os.getenv("WHATSAPP_VERIFY_TOKEN", "")
    if token and q.get("hub.mode") == "subscribe" and q.get("hub.verify_token") == token:
        return PlainTextResponse(q.get("hub.challenge", ""))
    raise HTTPException(403, "Verification failed")


def process(payload, store, shop, factory):
    with lock:
        for message_id, sender, text in whatsapp.incoming(payload):
            if not store.first_time(message_id):
                continue  # WhatsApp can deliver the same message more than once
            try:
                if text is None:
                    reply = "Sorry, I can only read text messages for now."
                else:
                    reply = agent.handle(factory, shop, store, "wa:" + sender, text[:500])
            except Exception:
                store.forget(message_id)  # let WhatsApp retry
                raise
            if reply:
                try:
                    whatsapp.send(sender, reply)
                except Exception:
                    # Do not retry: the booking may already be saved.
                    logging.exception("Could not send the WhatsApp reply")


@app.post("/webhook")
async def webhook(request: Request, store=Depends(get_store), shop=Depends(get_business),
                  factory=Depends(get_llm_factory)):
    body = await request.body()
    if not whatsapp.valid_signature(body, request.headers.get("x-hub-signature-256", "")):
        raise HTTPException(403, "Bad signature")
    await run_in_threadpool(process, json.loads(body), store, shop, factory)
    return {"ok": True}
