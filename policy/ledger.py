"""Reserve a logical operation before device I/O. A crash leaves it pending."""
from hashlib import sha256
import sqlite3

from device.contract import AdapterError, ErrorCode


class Ledger:
    def __init__(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("""CREATE TABLE IF NOT EXISTS dispatch (
            run TEXT, platform TEXT, device TEXT, app TEXT, case_id TEXT,
            object_key TEXT, intent TEXT, occurrence INTEGER, attempt TEXT,
            state TEXT, receipt TEXT,
            PRIMARY KEY(run,platform,device,app,case_id,object_key,intent,occurrence))""")

    def reserve(self, ticket, case_id, intent, object_key, occurrence):
        ctx = ticket.context
        digest = sha256(object_key.encode()).hexdigest()
        key = (ticket.run_id, ctx.platform, ctx.device_key, ctx.app_id, case_id, digest, intent, occurrence)
        with self.db:
            cursor = self.db.execute("""INSERT INTO dispatch VALUES (?,?,?,?,?,?,?,?,?,'pending',NULL)
                ON CONFLICT DO UPDATE SET state='pending', attempt=excluded.attempt, receipt=NULL
                WHERE state='not_sent'""", (*key, ticket.attempt_id))
            if not cursor.rowcount:
                raise AdapterError(ErrorCode.DENIED, "动作已发送或结果未决，禁止重发")
        return key

    def finish(self, key, state, receipt):
        with self.db:
            self.db.execute("""UPDATE dispatch SET state=?,receipt=?
                WHERE run=? AND platform=? AND device=? AND app=? AND case_id=?
                AND object_key=? AND intent=? AND occurrence=? AND state='pending'""",
                            (state, receipt.action_id if receipt else None, *key))

    def close(self):
        self.db.close()
