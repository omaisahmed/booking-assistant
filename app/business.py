import json
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent / "businesses"


def load(name: str | None = None) -> dict:
    name = name or os.getenv("BUSINESS", "barbershop")
    if name not in {p.stem for p in ROOT.glob("*.json")}:
        raise ValueError(f"Unknown business: {name}")
    return json.loads((ROOT / f"{name}.json").read_text(encoding="utf-8"))


def now(business: dict) -> datetime:
    """Local time of the business, without tzinfo so it compares with stored values."""
    return datetime.now(ZoneInfo(business["timezone"])).replace(tzinfo=None, second=0, microsecond=0)
