"""Durable state under /data: transaction journal, append-only audit, ledger."""
from __future__ import annotations

import calendar
import json
import logging
import os
import time
from typing import Any

from . import net

LOG = logging.getLogger("hbm")


def _atomic_write(path: str, obj: Any) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, sort_keys=True)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    fd = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _read(path: str, default: Any) -> Any:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default


class Journal:
    def __init__(self, data_dir: str) -> None:
        self.dir = data_dir
        os.makedirs(data_dir, exist_ok=True)
        self.txn_path = os.path.join(data_dir, "txn.json")
        self.audit_path = os.path.join(data_dir, "audit.jsonl")
        self.ledger_path = os.path.join(data_dir, "ledger.json")
        self.freeze_path = os.path.join(data_dir, "FROZEN.json")

    # -- audit ---------------------------------------------------------------
    def audit(self, request_id: str, event: str, **detail: Any) -> None:
        record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                  "request_id": request_id, "event": event}
        record.update(detail)
        line = net.redact(json.dumps(record, sort_keys=True, default=str))
        # Same redacted content as the audit file, so the owner can follow each step on the Log tab.
        LOG.info("%s %s %s", event, request_id,
                 net.redact(json.dumps(detail, sort_keys=True, default=str))[:300] if detail else "")
        with open(self.audit_path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def audit_events(self, request_id: str | None = None) -> list[dict]:
        out = []
        try:
            with open(self.audit_path, encoding="utf-8") as fh:
                for line in fh:
                    rec = json.loads(line)
                    if request_id is None or rec.get("request_id") == request_id:
                        out.append(rec)
        except FileNotFoundError:
            pass
        return out

    # -- transaction -----------------------------------------------------------
    def load_txn(self) -> dict | None:
        return _read(self.txn_path, None)

    def save_txn(self, txn: dict) -> None:
        _atomic_write(self.txn_path, txn)

    def clear_txn(self) -> None:
        try:
            os.unlink(self.txn_path)
        except FileNotFoundError:
            pass

    # -- ledger ----------------------------------------------------------------
    def ledger(self) -> dict:
        return _read(self.ledger_path, {})

    def record(self, request_id: str, digest: str, outcome: str, **extra: Any) -> None:
        """0.9.61: ``extra`` keeps a few more fields in the same row and the same atomic write (``answer``)."""
        ledger = self.ledger()
        ledger[request_id] = {**{k: v for k, v in extra.items() if v is not None},
                              "digest": digest, "outcome": outcome,
                              "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        _atomic_write(self.ledger_path, ledger)

    def note(self, request_id: str, **fields: Any) -> None:
        """0.9.61: add fields to an existing ledger row (``post``: the result's address on GitHub, or "owed")."""
        ledger = self.ledger()
        if request_id in ledger and isinstance(ledger[request_id], dict):
            ledger[request_id].update(fields)
            _atomic_write(self.ledger_path, ledger)

    def mark_reuse(self, request_id: str, digest: str) -> None:
        ledger = self.ledger()
        if request_id in ledger:
            ledger[request_id]["reuse_digest"] = digest
            _atomic_write(self.ledger_path, ledger)

    # -- small named documents (update memory: quarantine, declined, history) -----
    def load_doc(self, name: str, default: Any) -> Any:
        return _read(os.path.join(self.dir, f"{name}.json"), default)

    def save_doc(self, name: str, obj: Any) -> None:
        _atomic_write(os.path.join(self.dir, f"{name}.json"), obj)

    # -- freeze ------------------------------------------------------------------
    def freeze(self, request_id: str) -> None:
        _atomic_write(self.freeze_path, {"request_id": request_id})

    def frozen_by(self) -> str | None:
        data = _read(self.freeze_path, None)
        return data.get("request_id") if isinstance(data, dict) else None

    def clear_freeze(self) -> None:
        try:
            os.unlink(self.freeze_path)
        except FileNotFoundError:
            pass

    def approvals_requested_since(self, seconds: float) -> int:
        cutoff = time.time() - seconds
        count = 0
        for rec in self.audit_events():
            # 0.9.0: an ask answered from the owner's page decision sent no push; it does not count.
            # 0.9.64: nor does an ask listed on the page without a push (page first).
            if str(rec.get("event", "")).startswith("APPROVAL_") and rec.get("channel") in ("inbox", "page"):
                try:
                    ts = calendar.timegm(time.strptime(rec["ts"], "%Y-%m-%dT%H:%M:%SZ"))
                except (KeyError, ValueError):
                    continue
                if ts >= cutoff:
                    count -= 1
                continue
            if rec.get("event") == "APPROVAL_REQUESTED":
                try:
                    ts = calendar.timegm(time.strptime(rec["ts"], "%Y-%m-%dT%H:%M:%SZ"))
                except (KeyError, ValueError):
                    continue
                if ts >= cutoff:
                    count += 1
        return max(0, count)
