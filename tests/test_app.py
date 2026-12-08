import hashlib
import hmac
import json
from datetime import datetime
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient

from app import agent, business, main, whatsapp
from app.store import Store

NOW = datetime(2026, 12, 9, 12, 0)  # a Wednesday


class Message(NS):
    def model_dump(self, **_):
        return {"role": "assistant"}


def call(name, **args):
    return Message(content=None, tool_calls=[NS(id="1", function=NS(name=name, arguments=json.dumps(args)))])


def say(text):
    return Message(content=text, tool_calls=None)


def factory(*replies):
    queue = iter(replies)
    create = lambda **_: NS(choices=[NS(message=next(queue))])
    return lambda: (NS(chat=NS(completions=NS(create=create))), "m")


BOOK = dict(customer="Ali", service="Haircut", date="2026-12-10", time="15:00")


@pytest.fixture(autouse=True)
def frozen(monkeypatch):
    monkeypatch.setattr(agent, "now", lambda _: NOW)
    main.recent.clear()


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "t.db"))


@pytest.fixture
def shop():
    return business.load("barbershop")


def records(store):
    return store.dashboard()["records"]


def test_nothing_saved_until_yes(store, shop):
    reply = agent.handle(factory(call("propose_booking", **BOOK)), shop, store, "c", "book, I am Ali")
    assert "Reply YES" in reply and records(store) == []
    assert "Confirmed" in agent.handle(factory(), shop, store, "c", "Haan ji!")  # no model call needed
    assert records(store)[0]["total"] == 600


def test_no_and_other_messages_drop_proposal(store, shop):
    for second, extra in (("no", ()), ("actually, wait", (say("Sure"),))):
        agent.handle(factory(call("propose_booking", **BOOK)), shop, store, "c", "book for Ali")
        agent.handle(factory(*extra), shop, store, "c", second)
    agent.handle(factory(say("Hello")), shop, store, "c", "yes")
    assert records(store) == []


@pytest.mark.parametrize("change", [
    {"time": "09:00"}, {"time": "21:50"}, {"date": "2026-12-01"}, {"date": "2027-03-01"},
    {"service": "Massage"}, {"customer": " "}, {"date": "tomorrow"},
])
def test_invalid_booking_rejected(store, shop, change):
    with pytest.raises(ValueError):
        agent.propose_booking(shop, store, {**BOOK, **change})


def test_closed_day(store):
    with pytest.raises(ValueError, match="Closed"):
        agent.propose_booking(business.load("clinic"), store,
                              {**BOOK, "service": "Follow-up visit", "date": "2026-12-13", "time": "18:00"})


def test_capacity_rechecked_at_confirmation(store, shop):
    for chat in ("a", "b", "c"):
        agent.handle(factory(call("propose_booking", **BOOK)), shop, store, chat, "book for Ali")
    replies = [agent.handle(factory(), shop, store, chat, "yes") for chat in ("a", "b", "c")]
    assert "filled up" in replies[2] and len(records(store)) == 2


def test_order_total_comes_from_menu(store):
    shop = business.load("restaurant")
    order = agent.propose_order(shop, store, {"customer": "Sara", "delivery": "takeaway",
                                              "items": [{"name": "naan", "quantity": 4}]})
    assert order["total"] == 160
    with pytest.raises(ValueError):
        agent.propose_order(shop, store, {"customer": "S", "delivery": "takeaway",
                                          "items": [{"name": "Naan", "quantity": -1}]})


def test_handoff_silences_bot(store, shop):
    agent.handle(factory(call("handoff", reason="complaint")), shop, store, "c", "bad service")
    assert agent.handle(factory(), shop, store, "c", "hello?") is None
    store.set_handoff("c", None)
    assert agent.handle(factory(say("Hi")), shop, store, "c", "hi") == "Hi"


@pytest.fixture
def client(store, shop):
    main.app.dependency_overrides[main.get_store] = lambda: store
    main.app.dependency_overrides[main.get_business] = lambda: shop
    main.app.dependency_overrides[main.get_llm_factory] = lambda: factory(say("Hello!"))
    yield TestClient(main.app)
    main.app.dependency_overrides.clear()


def test_pages_chat_and_admin(client, monkeypatch):
    for url in ("/", "/dashboard", "/static/style.css", "/api/business"):
        assert client.get(url).status_code == 200
    assert client.post("/api/chat", json={"session": "a" * 20, "message": "hi"}).json() == {"reply": "Hello!"}
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    assert client.get("/api/admin").status_code == 401  # closed when no password is configured
    monkeypatch.setenv("ADMIN_PASSWORD", "secret")
    assert client.get("/api/admin", headers={"X-Admin-Password": "no"}).status_code == 401
    assert client.get("/api/admin", headers={"X-Admin-Password": "secret"}).status_code == 200


def test_webhook_signature_and_duplicates(client, monkeypatch):
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "s")
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "v")
    sent = []
    monkeypatch.setattr(whatsapp, "send", lambda to, text: sent.append((to, text)))
    assert client.get("/webhook?hub.mode=subscribe&hub.verify_token=v&hub.challenge=42").text == "42"
    body = json.dumps({"entry": [{"changes": [{"value": {"messages": [
        {"id": "m1", "from": "923000000000", "type": "text", "text": {"body": "hi"}}]}}]}]}).encode()
    assert client.post("/webhook", content=body).status_code == 403
    signed = {"X-Hub-Signature-256": "sha256=" + hmac.new(b"s", body, hashlib.sha256).hexdigest()}
    for _ in range(2):
        assert client.post("/webhook", content=body, headers=signed).status_code == 200
    assert sent == [("923000000000", "Hello!")]


@pytest.mark.parametrize("vercel,expected", [("1", "/tmp/assistant.db"), ("", "data/assistant.db")])
def test_database_location(monkeypatch, vercel, expected):
    monkeypatch.setenv("VERCEL", vercel)
    monkeypatch.delenv("DB_PATH", raising=False)
    monkeypatch.setattr(main, "Store", lambda path: path)
    main.get_store.cache_clear()
    assert main.get_store() == expected
    main.get_store.cache_clear()


@pytest.mark.parametrize("name", ["Guest", "Ahmed", "Haircut", " "])
def test_invented_name_is_not_proposed(store, shop, name):
    reply = agent.handle(factory(call("propose_booking", **{**BOOK, "customer": name}), say("Your name?")),
                         shop, store, "c", "haircut tomorrow at 3, guest")
    assert reply == "Your name?" and store.state("c")[0] is None


def test_capacity_counts_simultaneous_bookings_only(store, shop):
    for start, end in (("15:00", "15:20"), ("15:20", "15:40")):
        slot = {"customer": "x", "summary": "s", "total": 1,
                "starts": f"2026-12-10T{start}", "ends": f"2026-12-10T{end}"}
        assert store.save("c", slot, 2)
    assert store.busy("2026-12-10T15:00", "2026-12-10T15:45") == 1


def test_same_person_cannot_book_twice(store, shop):
    for _ in range(2):
        agent.handle(factory(call("propose_booking", **BOOK)), shop, store, "c", "book for Ali")
        reply = agent.handle(factory(), shop, store, "c", "yes")
    assert "already have a booking" in reply and len(records(store)) == 1


def test_staff_reply_reaches_only_that_visitor(client, store, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "secret")
    auth, session = {"X-Admin-Password": "secret"}, "a" * 20
    body = {"chat": "web:" + session, "message": "Hello from staff"}
    assert client.post("/api/admin/reply", json=body).status_code == 401
    assert client.post("/api/admin/reply", json=body, headers=auth).status_code == 409
    store.set_handoff("web:" + session, "help")
    assert client.post("/api/admin/reply", json=body, headers=auth).status_code == 200
    assert client.get("/api/updates", headers={"X-Session": session}).json()[0]["text"] == "Hello from staff"
    assert client.get("/api/updates", headers={"X-Session": "b" * 20}).json() == []
