"""The model understands the customer; this code decides what is allowed and what gets saved."""
import json
import logging
import re
from datetime import datetime, timedelta

from .business import now

log = logging.getLogger("assistant")

YES = {"yes", "y", "confirm", "confirmed", "ok", "okay", "haan", "han", "haan ji", "ji", "ji haan", "theek hai", "yes please"}
NO = {"no", "n", "cancel", "nahi", "nahin", "no thanks"}


def _tool(name, description, properties):
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": list(properties)}}}


TEXT = {"type": "string"}
HANDOFF = "I've passed this to our team. Their reply will appear in this chat."


def tools(business):
    handoff = _tool("handoff", "Pass the chat to a human: complaints, changes to saved records, anything you are unsure of.",
                    {"reason": TEXT})
    if business["mode"] == "order":
        items = {"type": "array", "items": {"type": "object", "properties": {
            "name": TEXT, "quantity": {"type": "integer"}}, "required": ["name", "quantity"]}}
        return [_tool("propose_order", "Prepare an order for the customer to confirm.",
                      {"customer": TEXT, "items": items,
                       "delivery": {"type": "string", "description": "Delivery address, or 'takeaway'"}}), handoff]
    return [_tool("propose_booking", "Prepare a booking for the customer to confirm.",
                  {"customer": TEXT, "service": TEXT,
                   "date": {"type": "string", "description": "YYYY-MM-DD"},
                   "time": {"type": "string", "description": "24-hour HH:MM"}}), handoff]


def _item(business, name):
    for item in business["items"]:
        if item["name"].lower() == str(name).strip().lower():
            return item
    raise ValueError(f"'{name}' is not on the list")


def _customer(args):
    name = str(args["customer"]).strip()
    if not name or len(name) > 60:
        raise ValueError("Ask for the customer's name")
    return name


PLACEHOLDERS = {"guest", "customer", "user", "unknown", "anonymous", "client", "name", "na", "n a", "sir", "madam"}


def check_name(business, name, said):
    """The model must not invent a name: every word of it has to come from the customer."""
    words = re.findall(r"\w+", str(name).lower())
    typed = set(re.findall(r"\w+", " ".join(said).lower()))
    items = {i["name"].lower() for i in business["items"]}
    if (not words or " ".join(words) in PLACEHOLDERS | items or not set(words) <= typed):
        raise ValueError("The customer has not given this name. Ask for their name and use it exactly as typed")


def _check_open(business, start, end):
    if start.strftime("%A") in business["closed_days"]:
        raise ValueError(f"Closed on {start.strftime('%A')}")
    opens, closes = (datetime.combine(start.date(), datetime.strptime(business[k], "%H:%M").time())
                     for k in ("open", "close"))
    if start < opens or end > closes:
        raise ValueError(f"Hours are {business['open']} to {business['close']}")


def propose_booking(business, store, args):
    item, customer = _item(business, args["service"]), _customer(args)
    start = datetime.strptime(f"{args['date']} {args['time']}", "%Y-%m-%d %H:%M")
    end = start + timedelta(minutes=item["minutes"])
    current = now(business)
    if start <= current or start > current + timedelta(days=30):
        raise ValueError("Choose a future time within 30 days")
    _check_open(business, start, end)
    starts, ends = start.isoformat(timespec="minutes"), end.isoformat(timespec="minutes")
    if store.busy(starts, ends) >= business["capacity"]:
        raise ValueError("That time is full. Suggest another time")
    return {"customer": customer, "starts": starts, "ends": ends, "total": item["price"],
            "summary": f"{item['name']} on {start.strftime('%a %d %b at %I:%M %p')}"}


def propose_order(business, store, args):
    customer = _customer(args)
    current = now(business)
    _check_open(business, current, current)
    lines, total = [], 0
    for line in args["items"]:
        item, quantity = _item(business, line["name"]), line["quantity"]
        if type(quantity) is not int or not 1 <= quantity <= 20:
            raise ValueError("Quantity must be 1 to 20")
        lines.append(f"{quantity} x {item['name']}")
        total += quantity * item["price"]
    delivery = str(args["delivery"]).strip()
    if not lines or not delivery:
        raise ValueError("Ask what they want and whether it is delivery or takeaway")
    return {"customer": customer, "starts": None, "ends": None, "total": total,
            "summary": f"{', '.join(lines)} ({delivery[:200]})"}


def _confirm(business, store, chat, pending):
    # Re-check time: the customer may reply hours later.
    if pending["starts"] and datetime.fromisoformat(pending["starts"]) <= now(business):
        return "That time has passed. Please choose another time."
    if not pending["starts"]:
        try:
            _check_open(business, now(business), now(business))
        except ValueError as error:
            return f"Sorry, we can't take the order now. {error}."
    if pending["starts"] and store.has_booking(chat, pending):
        return "You already have a booking at that time. Nothing new was saved."
    record = store.save(chat, pending, business["capacity"])
    if record is None:
        return "Sorry, that time just filled up. Please choose another time."
    return f"Confirmed. Reference #{record}: {pending['summary']}. Total {business['currency']} {pending['total']}."


def _system(business):
    items = "\n".join(f"- {i['name']}: {business['currency']} {i['price']}"
                      + (f", {i['minutes']} minutes" if "minutes" in i else "") for i in business["items"])
    return (f"You are the chat assistant for {business['name']}. Reply briefly in the customer's language "
            "(English, Urdu or Roman Urdu). Use only the facts below; if you don't know, call handoff. "
            "Never say something is booked or ordered: only the system confirms. "
            "Ask for missing details one at a time; never guess a name, date, time or address. Pass the customer's name exactly as they typed it.\n"
            f"Now: {now(business).strftime('%A %Y-%m-%d %H:%M')}\n"
            f"Hours: {business['open']}-{business['close']}. Closed days: {', '.join(business['closed_days']) or 'none'}\n"
            f"{business['info']}\nList:\n{items}")


def _respond(client, model, business, store, chat):
    messages = [{"role": "system", "content": _system(business)}, *({**m, "role": "assistant"} if m["role"] == "staff" else m for m in store.history(chat))]
    for _ in range(4):
        message = client.chat.completions.create(model=model, messages=messages, tools=tools(business)
                                                 ).choices[0].message
        if not message.tool_calls:
            return message.content or "Sorry, could you say that again?"
        messages.append(message.model_dump(exclude_none=True))
        for call in message.tool_calls:
            name = call.function.name
            try:
                args = json.loads(call.function.arguments)
                if name == "handoff":
                    store.set_handoff(chat, str(args["reason"])[:200])
                    return HANDOFF
                allowed = "propose_order" if business["mode"] == "order" else "propose_booking"
                if name != allowed:
                    raise ValueError("Unknown tool")
                build = propose_order if name == "propose_order" else propose_booking
                check_name(business, args["customer"], store.said(chat))
                pending = build(business, store, args)
                store.set_pending(chat, pending)
                # Written by code, so the customer sees exactly what will be saved.
                return (f"Please check:\n{pending['summary']}\nName: {pending['customer']}\n"
                        f"Total: {business['currency']} {pending['total']}\nReply YES to confirm or NO to cancel.")
            except (ValueError, KeyError, TypeError) as error:
                log.info("tool %s rejected: %s", name, error)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": f"Error: {error}"})
    store.set_handoff(chat, "Assistant could not complete the request")
    return HANDOFF


def handle(client_factory, business, store, chat, text) -> str | None:
    """Returns the reply, or None while a human is handling the chat."""
    pending, handoff = store.state(chat)
    store.add_message(chat, "user", text)
    if handoff:
        return None
    word = " ".join(text.lower().strip(" .!").split())
    if pending and word in YES:
        reply = _confirm(business, store, chat, pending)
        store.set_pending(chat, None)
    elif pending and word in NO:
        reply = "Cancelled. Nothing was saved."
        store.set_pending(chat, None)
    else:
        store.set_pending(chat, None)  # any other message means the old proposal is no longer agreed
        client, model = client_factory()
        reply = _respond(client, model, business, store, chat)
    store.add_message(chat, "assistant", reply)
    return reply
