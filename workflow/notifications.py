"""Thread-safe notification log with sequence cursors, cooldown dedupe, SQLite & SSE hooks."""

from __future__ import annotations

import json
import threading
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from .models import Category, IndexSymbol, NotificationEvent, SessionPhase, Severity

Subscriber = Callable[[NotificationEvent], None]
IST_TZ = timezone(timedelta(hours=5, minutes=30))


def to_ist_naive(ts: datetime) -> datetime:
    """Normalize any naive or tz-aware datetime into naive IST wall-clock."""
    if ts.tzinfo is None:
        return ts
    return ts.astimezone(IST_TZ).replace(tzinfo=None)


class NotificationLog:
    """Stores, deduplicates, persists, and fans out workflow notifications."""

    def __init__(
        self,
        max_events: int = 500,
        default_cooldown_seconds: int = 180,
        jsonl_path: Optional[Path] = None,
        on_persist: Optional[Callable[[NotificationEvent], None]] = None,
    ) -> None:
        self._events: Deque[NotificationEvent] = deque(maxlen=max_events)
        self._default_cooldown = default_cooldown_seconds
        self._jsonl_path = jsonl_path
        self._on_persist = on_persist
        self._last_emitted: Dict[Tuple[IndexSymbol, str], datetime] = {}
        self._subscribers: List[Subscriber] = []
        self._seq: int = 0
        self._lock = threading.RLock()

        if self._jsonl_path is not None:
            self._jsonl_path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def current_seq(self) -> int:
        with self._lock:
            return self._seq

    def subscribe(self, callback: Subscriber) -> None:
        with self._lock:
            if callback not in self._subscribers:
                self._subscribers.append(callback)

    def unsubscribe(self, callback: Subscriber) -> None:
        with self._lock:
            self._subscribers = [cb for cb in self._subscribers if cb is not callback]

    def set_persist_hook(self, hook: Optional[Callable[[NotificationEvent], None]]) -> None:
        with self._lock:
            self._on_persist = hook

    def seed_seq(self, seq: int) -> None:
        with self._lock:
            if seq > self._seq:
                self._seq = int(seq)

    def seed_cooldowns(self, entries: List[Tuple[IndexSymbol, str, datetime]]) -> None:
        """Restore recent ``(symbol, dedupe_key) -> last_ts`` cooldowns after restart."""
        with self._lock:
            for sym, dkey, ts in entries:
                norm = to_ist_naive(ts)
                k = (sym, dkey)
                prev = self._last_emitted.get(k)
                if prev is None or norm > prev:
                    self._last_emitted[k] = norm

    def emit(
        self,
        *,
        timestamp: datetime,
        symbol: IndexSymbol,
        phase: SessionPhase,
        severity: Severity,
        category: Category,
        title: str,
        message: str,
        dedupe_key: str,
        cooldown_seconds: Optional[int] = None,
        evidence: Optional[Dict[str, Any]] = None,
        action_guidance: Optional[str] = None,
        invalidation: Optional[str] = None,
        flight_plan_ref: Optional[str] = None,
        kb_source: Optional[str] = None,
    ) -> Optional[NotificationEvent]:
        norm_ts = to_ist_naive(timestamp)
        cd = self._default_cooldown if cooldown_seconds is None else cooldown_seconds
        key = (symbol, dedupe_key)

        with self._lock:
            prev_ts = self._last_emitted.get(key)
            if prev_ts is not None and cd > 0:
                elapsed = (norm_ts - prev_ts).total_seconds()
                if 0 <= elapsed < cd:
                    return None

            self._seq += 1
            event = NotificationEvent(
                event_id=uuid.uuid4().hex[:12],
                seq=self._seq,
                timestamp=norm_ts,
                symbol=symbol,
                phase=phase,
                severity=severity,
                category=category,
                title=title,
                message=message,
                dedupe_key=dedupe_key,
                evidence=evidence or {},
                action_guidance=action_guidance,
                invalidation=invalidation,
                flight_plan_ref=flight_plan_ref,
                kb_source=kb_source,
            )
            self._last_emitted[key] = norm_ts
            self._events.append(event)
            jsonl_path = self._jsonl_path
            persist_hook = self._on_persist
            subscribers = list(self._subscribers)

        if jsonl_path is not None:
            try:
                with open(jsonl_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(event.to_dict()) + "\n")
            except OSError:
                pass

        if persist_hook is not None:
            try:
                persist_hook(event)
            except Exception:
                pass

        for cb in subscribers:
            try:
                cb(event)
            except Exception:
                pass

        return event

    def list_since(self, seq_exclusive: int, symbol: Optional[IndexSymbol] = None) -> List[NotificationEvent]:
        with self._lock:
            items = [e for e in self._events if e.seq > seq_exclusive]
        if symbol is not None:
            items = [e for e in items if e.symbol == symbol]
        return items

    def list_events(
        self,
        *,
        symbol: Optional[IndexSymbol] = None,
        severity: Optional[Severity] = None,
        category: Optional[Category] = None,
        limit: int = 100,
    ) -> List[NotificationEvent]:
        with self._lock:
            items = list(self._events)

        if symbol is not None:
            items = [e for e in items if e.symbol == symbol]
        if severity is not None:
            items = [e for e in items if e.severity == severity]
        if category is not None:
            items = [e for e in items if e.category == category]

        safe_limit = max(1, min(int(limit), 500))
        return list(reversed(items))[:safe_limit]

    def clear(self) -> None:
        with self._lock:
            self._events.clear()
            self._last_emitted.clear()
            self._seq = 0
