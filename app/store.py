import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path


class Store:
    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self.db() as con:
            con.executescript("""
                CREATE TABLE IF NOT EXISTS records(id INTEGER PRIMARY KEY, chat TEXT, customer TEXT,
                    summary TEXT, starts TEXT, ends TEXT, total INTEGER, status TEXT DEFAULT 'confirmed');
                CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, chat TEXT, role TEXT, text TEXT);
                CREATE TABLE IF NOT EXISTS chats(chat TEXT PRIMARY KEY, pending TEXT, handoff TEXT);
                CREATE TABLE IF NOT EXISTS seen(message_id TEXT PRIMARY KEY);
            """)

    @contextmanager
    def db(self):
        con = sqlite3.connect(self.path, timeout=10)
        con.row_factory = sqlite3.Row
        try:
            with con:
                yield con
        finally:
            con.close()

    def add_message(self, chat, role, text):
        with self.db() as con:
            con.execute("INSERT INTO messages(chat, role, text) VALUES (?,?,?)", (chat, role, text))

    def history(self, chat, limit=12):
        with self.db() as con:
            rows = con.execute("SELECT role, text FROM messages WHERE chat=? ORDER BY id DESC LIMIT ?",
                               (chat, limit)).fetchall()
        return [{"role": r["role"], "content": r["text"]} for r in reversed(rows)]

    def said(self, chat):
        with self.db() as con:
            return [r["text"] for r in con.execute(
                "SELECT text FROM messages WHERE chat=? AND role='user' ORDER BY id DESC LIMIT 50", (chat,))]

    def staff_messages(self, chat, after):
        with self.db() as con:
            return [dict(r) for r in con.execute(
                "SELECT id, text FROM messages WHERE chat=? AND role='staff' AND id>? ORDER BY id", (chat, after))]

    def state(self, chat):
        with self.db() as con:
            row = con.execute("SELECT pending, handoff FROM chats WHERE chat=?", (chat,)).fetchone()
        if not row:
            return None, None
        return (json.loads(row["pending"]) if row["pending"] else None), row["handoff"]

    def set_pending(self, chat, pending):
        with self.db() as con:
            con.execute("INSERT INTO chats(chat, pending) VALUES (?,?) "
                        "ON CONFLICT(chat) DO UPDATE SET pending=excluded.pending",
                        (chat, json.dumps(pending) if pending else None))

    def set_handoff(self, chat, reason):
        with self.db() as con:
            con.execute("INSERT INTO chats(chat, handoff) VALUES (?,?) "
                        "ON CONFLICT(chat) DO UPDATE SET handoff=excluded.handoff, pending=NULL",
                        (chat, reason))

    @staticmethod
    def _overlaps(con, starts, ends):
        """Highest number of bookings running at the same moment within the slot."""
        rows = con.execute("SELECT starts, ends FROM records WHERE status='confirmed' AND starts < ? AND ends > ?",
                           (ends, starts)).fetchall()
        moments = [starts] + [r["starts"] for r in rows if r["starts"] > starts]
        return max(sum(r["starts"] <= m < r["ends"] for r in rows) for m in moments)

    def busy(self, starts, ends):
        with self.db() as con:
            return self._overlaps(con, starts, ends)

    def has_booking(self, chat, pending):
        with self.db() as con:
            return con.execute("SELECT 1 FROM records WHERE status='confirmed' AND chat=? AND lower(customer)=lower(?) "
                               "AND starts < ? AND ends > ?",
                               (chat, pending["customer"], pending["ends"], pending["starts"])).fetchone() is not None

    def save(self, chat, pending, capacity):
        """Returns the new record id, or None if the slot filled up meanwhile."""
        with self.db() as con:
            con.execute("BEGIN IMMEDIATE")  # check and insert as one step
            if pending["starts"] and self._overlaps(con, pending["starts"], pending["ends"]) >= capacity:
                return None
            return con.execute(
                "INSERT INTO records(chat, customer, summary, starts, ends, total) VALUES (?,?,?,?,?,?)",
                (chat, pending["customer"], pending["summary"], pending["starts"], pending["ends"],
                 pending["total"])).lastrowid

    def first_time(self, message_id):
        with self.db() as con:
            return con.execute("INSERT OR IGNORE INTO seen VALUES (?)", (message_id,)).rowcount == 1

    def forget(self, message_id):
        with self.db() as con:
            con.execute("DELETE FROM seen WHERE message_id=?", (message_id,))

    def cancel(self, record_id):
        with self.db() as con:
            return con.execute("UPDATE records SET status='cancelled' WHERE id=?", (record_id,)).rowcount == 1

    def dashboard(self):
        with self.db() as con:
            records = [dict(r) for r in con.execute("SELECT * FROM records ORDER BY id DESC LIMIT 100")]
            waiting = [dict(r) for r in con.execute("SELECT chat, handoff FROM chats WHERE handoff IS NOT NULL")]
        for item in waiting:
            item["messages"] = self.history(item["chat"], 8)
        return {"records": records, "waiting": waiting}
