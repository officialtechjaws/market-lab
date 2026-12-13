"""Hash-chained audit trail. Every order, approval, risk decision, agent decision, setting change and kill-switch
action is appended here. hash = sha256(prev_hash | ts | actor | action | entity | entity_id | canonical-json(data))."""
from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from firm.db.models import AuditLog

GENESIS = "0" * 64
_lock = threading.RLock()


@contextmanager
def tx(sf) -> Iterator[Session]:
    """One audited transaction. The lock is held until COMMIT so two writers can never chain onto the same previous
    hash. (The API runs as a single process; the firm's writes all go through here.) Callbacks put in
    `s.info["after_commit"]` run after a successful commit."""
    after: list = []
    with _lock, sf.begin() as s:
        s.info["after_commit"] = after
        yield s
    for fn in after:                    # e.g. bus events: listeners only hear about rows that are committed
        fn()


def _digest(prev: str, ts: datetime, actor: str, action: str, entity: str, entity_id: str, data: Any) -> str:
    stamp = ts.astimezone(UTC).replace(tzinfo=None).isoformat(timespec="microseconds")
    body = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256("|".join([prev, stamp, actor, action, entity, entity_id, body]).encode()).hexdigest()


def append(s: Session, actor: str, action: str, entity: str = "", entity_id: Any = "", data: Any = None) -> AuditLog:
    """Append within the caller's transaction (the row commits or rolls back with the change it describes).
    Call inside `tx(...)`."""
    with _lock:
        last = s.scalar(select(AuditLog).order_by(AuditLog.id.desc()).limit(1))
        prev = last.hash if last else GENESIS
        ts = datetime.now(UTC)
        data = json.loads(json.dumps(data or {}, default=str))
        row = AuditLog(ts=ts, actor=actor[:40], action=action[:40], entity=entity[:30], entity_id=str(entity_id)[:40],
                       data=data, prev_hash=prev, hash="")
        row.hash = _digest(prev, ts, row.actor, row.action, row.entity, row.entity_id, data)
        s.add(row)
        s.flush()
        return row


def verify(s: Session) -> dict[str, Any]:
    prev = GENESIS
    n = 0
    for row in s.scalars(select(AuditLog).order_by(AuditLog.id)):
        ts = row.ts if row.ts.tzinfo else row.ts.replace(tzinfo=UTC)
        if row.prev_hash != prev or row.hash != _digest(prev, ts, row.actor, row.action, row.entity, row.entity_id, row.data):
            return {"ok": False, "rows": n, "broken_at": row.id}
        prev, n = row.hash, n + 1
    return {"ok": True, "rows": n, "head": prev}
