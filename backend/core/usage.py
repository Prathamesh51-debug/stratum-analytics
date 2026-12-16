import os
import sqlite3
from datetime import date, datetime, timezone

from fastapi import HTTPException


class UsageLedger:
    def __init__(self, root, *, site=False):
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / "usage.sqlite3"
        self.prefix = 'EDA_SITE_DAILY' if site else 'EDA_DAILY'

    def connection(self):
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("CREATE TABLE IF NOT EXISTS daily (day TEXT PRIMARY KEY, requests INTEGER NOT NULL, input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL)")
        return connection

    def snapshot(self):
        day = datetime.now(timezone.utc).date().isoformat()
        connection = self.connection()
        try:
            row = connection.execute("SELECT * FROM daily WHERE day=?", (day,)).fetchone()
        finally:
            connection.close()
        return {**(dict(row) if row else {"day": day, "requests": 0, "input_tokens": 0, "output_tokens": 0}),
                "request_limit": int(os.getenv(self.prefix + "_CHAT_LIMIT", "100")),
                "token_limit": int(os.getenv(self.prefix + "_TOKEN_LIMIT", "1000000"))}

    def reserve(self):
        day = datetime.now(timezone.utc).date().isoformat()
        connection = self.connection()
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute("SELECT * FROM daily WHERE day=?", (day,)).fetchone()
                requests = row["requests"] if row else 0
                tokens = row["input_tokens"] + row["output_tokens"] if row else 0
                if (requests >= int(os.getenv(self.prefix + "_CHAT_LIMIT", "100")) or
                        tokens >= int(os.getenv(self.prefix + "_TOKEN_LIMIT", "1000000"))):
                    message = "The site's shared daily AI allowance is reached. Local analytics and SQL remain available." if self.prefix == 'EDA_SITE_DAILY' else "This workspace reached its daily analyst usage limit."
                    raise HTTPException(429, message)
                connection.execute("INSERT INTO daily VALUES(?,1,0,0) ON CONFLICT(day) DO UPDATE SET requests=requests+1", (day,))
        finally:
            connection.close()

        return day

    def record(self, usage, day=None):
        counts = [usage.get(name, 0) for name in ("input_tokens", "output_tokens")]
        if any(type(value) is not int or not 0 <= value <= 2**63 - 1 for value in counts):
            raise ValueError("Token usage must contain nonnegative integer counts within SQLite's integer range.")
        if day is None:
            day = datetime.now(timezone.utc).date().isoformat()
        elif not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
            raise ValueError("A reservation day must use YYYY-MM-DD format.")
        connection = self.connection()
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute("SELECT input_tokens,output_tokens FROM daily WHERE day=?", (day,)).fetchone()
                if row and any(row[index] + value > 2**63 - 1 for index, value in enumerate(counts)):
                    raise ValueError("Cumulative token usage exceeds SQLite's integer range.")
                connection.execute("UPDATE daily SET input_tokens=input_tokens+?,output_tokens=output_tokens+? WHERE day=?",
                                   (*counts, day))
        finally:
            connection.close()
