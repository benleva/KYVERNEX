"""Append-only journal: one hash-chained record per line, flushed to disk before returning."""
from __future__ import annotations

import json
import os
from typing import Iterable

from ..audit_trace import AuditTraceError, AuditTraceRecord, JsonAuditTrace
from ..models import AuditEvent


class KernelJournal(JsonAuditTrace):
    """Same records and hashes as :class:`JsonAuditTrace`, without rewriting the whole file."""

    def append_many(self, events: Iterable[AuditEvent]) -> tuple[AuditTraceRecord, ...]:
        with self._lock:
            previous = self._records[-1].record_hash if self._records else self.GENESIS_HASH
            added = []
            for sequence, event in enumerate(events, start=len(self._records) + 1):
                self._validate_event(event)
                digest = self._calculate_hash(sequence, self._event_payload(event), previous)
                added.append(AuditTraceRecord(sequence, event, previous, digest))
                previous = digest
            if added:
                lines = "".join(
                    json.dumps(self._encode_record(item), ensure_ascii=False, sort_keys=True) + "\n"
                    for item in added
                )
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with self._path.open("ab") as handle:
                    handle.write(lines.encode("utf-8"))
                    handle.flush()
                    os.fsync(handle.fileno())
                self._records.extend(added)
            return tuple(added)

    @property
    def incomplete_tail(self) -> int:
        """Bytes left by a write interrupted before it was confirmed."""
        return self._incomplete_tail

    def discard_incomplete_tail(self) -> int:
        with self._lock:
            size = self._incomplete_tail
            if size:
                with self._path.open("r+b") as handle:
                    handle.truncate(self._path.stat().st_size - size)
                self._incomplete_tail = 0
            return size

    def _load(self) -> None:
        self._incomplete_tail = 0
        if not self._path.exists():
            return
        try:
            complete, newline, tail = self._path.read_bytes().rpartition(b"\n")
            self._incomplete_tail = len(tail)
            if newline:
                self._records = [
                    self._decode_record(json.loads(line)) for line in complete.decode("utf-8").split("\n")
                ]
            self.verify()
        except AuditTraceError:
            raise
        except (OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
            raise AuditTraceError("AUDIT_TRACE_FILE_INVALID") from exc
