"""WhatsApp Business Platform (Cloud API): signature check, parsing and sending."""
import hashlib
import hmac
import os

import httpx


def valid_signature(body: bytes, header: str) -> bool:
    secret = os.getenv("WHATSAPP_APP_SECRET", "")
    if not secret:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), header.encode())


def incoming(payload: dict) -> list[tuple[str, str, str | None]]:
    """(message id, sender, text); text is None for voice notes, images and so on."""
    found = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            for m in change.get("value", {}).get("messages", []):
                text = m.get("text", {}).get("body") if m.get("type") == "text" else None
                found.append((m["id"], m["from"], text))
    return found


def send(to: str, text: str) -> None:
    version, phone_id = os.environ["WHATSAPP_API_VERSION"], os.environ["WHATSAPP_PHONE_ID"]
    httpx.post(f"https://graph.facebook.com/{version}/{phone_id}/messages",
               headers={"Authorization": f"Bearer {os.environ['WHATSAPP_TOKEN']}"},
               json={"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": text[:4000]}},
               timeout=20).raise_for_status()
