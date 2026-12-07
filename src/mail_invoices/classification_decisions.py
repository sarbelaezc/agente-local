from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from shared.storage import data_root
from mail_invoices.folders import ConfirmedExample, IncomingMessage, bounded_context


def decisions_path() -> Path:
    return data_root() / "MailInvoiceAgent" / "classification-decisions.sqlite3"


class ClassificationDecisionStore:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> list[ConfirmedExample]:
        if not self.path.exists():
            return []
        with sqlite3.connect(self.path) as connection:
            rows = connection.execute(
                "SELECT context, folder FROM decisions ORDER BY confirmed_at DESC"
            ).fetchall()
        examples = []
        for context, folder in rows:
            raw = json.loads(context)
            message = IncomingMessage(
                raw["sender"], raw["subject"], raw["supplier"], raw["body"],
                tuple(raw["invoices"]),
            )
            examples.append(ConfirmedExample(bounded_context(message), folder))
        return examples

    def save(
        self, decisions: Sequence[ConfirmedExample], approver: str,
        available_folders: Sequence[str], device: str = "",
    ) -> int:
        """Confirm these examples; device is the paired device the approval came from, if any."""
        approver = " ".join(approver.split())[:100]
        if not approver:
            raise ValueError("Indique quien confirma las decisiones")
        if not decisions:
            raise ValueError("Seleccione al menos una decisión para confirmar")
        if any(example.folder not in available_folders for example in decisions):
            raise ValueError("Cada decision seleccionada requiere una carpeta existente")
        rows = []
        for example in decisions:
            context = json.dumps(
                asdict(bounded_context(example.message)), ensure_ascii=False, sort_keys=True,
            )
            rows.append((
                sha256(context.encode("utf-8")).hexdigest(), context, example.folder,
                approver, datetime.now(timezone.utc).isoformat(), device,
            ))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS decisions ("
                "identity TEXT PRIMARY KEY, context TEXT NOT NULL, folder TEXT NOT NULL, "
                "approver TEXT NOT NULL, confirmed_at TEXT NOT NULL, device TEXT NOT NULL DEFAULT '')"
            )
            columns = {row[1] for row in connection.execute("PRAGMA table_info(decisions)")}
            if "device" not in columns:  # a store created before devices were recorded
                connection.execute("ALTER TABLE decisions ADD COLUMN device TEXT NOT NULL DEFAULT ''")
            connection.executemany(
                "INSERT INTO decisions (identity, context, folder, approver, confirmed_at, device) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(identity) DO UPDATE SET folder=excluded.folder, "
                "approver=excluded.approver, confirmed_at=excluded.confirmed_at, device=excluded.device",
                rows,
            )
        return len(rows)
