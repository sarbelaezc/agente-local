"""Credits in the monthly close store: payment registers and payroll-deducted instalments."""
from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime, timezone

from monthly_close.domain import DUPLICATE_NOTE, INCOME_CATEGORIES, owner_id

# A corrected payment of a credit register is looked for this many days around the old one,
# less than a fortnight so it never reaches the next instalment.
CORRECTION_DAYS = 10
# Identity prefix of the zero balance the register gives a paid-off credit: the bank sends
# no more statements of it, so its last balance would count as debt forever.
SETTLED_CREDIT = "ledger-settled:"


class CreditLedgerMixin:
    """Credit methods of Store; they use its connect, _audit, _decide and apply_rules."""

    def register_ends(self) -> dict[tuple[str, str, str], str]:
        """Last payment day each credit's register imported, by (owner, product, suffix).

        It stays after the register is removed from the configuration, so the credit's
        statements never bring back the instalments the register already gave.
        """
        ends: dict[tuple[str, str, str], str] = {}
        with self.connect() as db:
            for row in db.execute(
                "SELECT owner,message_id,MAX(day) AS last FROM transactions "
                "WHERE message_id LIKE 'ledger:%' GROUP BY owner,message_id",
            ):
                _, product, suffix, _ = row["message_id"].split(":")
                key = (row["owner"], product, suffix)
                ends[key] = max(ends.get(key, ""), row["last"])
        return ends

    def set_credit_settled(self, owner: str, product: str, suffix: str, day: date | None) -> None:
        """Keep the zero balance of a credit its register paid off on day; None removes it."""
        owner = owner_id(owner)
        identity = f"{SETTLED_CREDIT}{owner}:{product}:{suffix}"
        wanted = day.isoformat() if day else None
        with self.connect() as db:
            known = db.execute("SELECT period_end FROM statement_checks WHERE identity=?", (identity,)).fetchone()
            if (known["period_end"] if known else None) == wanted:
                return
            db.execute("DELETE FROM statement_checks WHERE identity=?", (identity,))
            if wanted:
                db.execute(
                    """INSERT INTO statement_checks (identity,owner,product,suffix,period_start,period_end,
                    movements,matched,missing,balance_minor,checked_at) VALUES (?,?,?,?,?,?,0,0,0,0,?)""",
                    (identity, owner, product, suffix, wanted, wanted, datetime.now(timezone.utc).isoformat()),
                )
            self._audit(db, "credit-settled", identity, wanted or "removed")

    def set_payroll_deduction(self, owner: str, suffix: str) -> int:
        """Register a credit whose instalments are deducted from the member's payroll.

        The payroll notice then shows the net salary, so each counted instalment also
        gets a matching payroll income; otherwise the deduction would count twice.
        """
        owner = owner_id(owner)
        if not isinstance(suffix, str) or not re.fullmatch(r"\d{4}", suffix):
            raise ValueError("Indica solo los ultimos cuatro digitos del credito.")
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO payroll_deductions VALUES (?,?)", (owner, suffix))
            self._audit(db, "payroll-deduction-local-user", "*" + suffix, owner)
            return self._sync_payroll_income(db)

    @staticmethod
    def _ordinary_instalment(
        db: sqlite3.Connection, owner: str, suffix: str, period_end: str, paid: int,
    ) -> int:
        """The instalment due for a payment: the previous statement's "cuota a pagar".

        Without a previous statement it falls back to this statement's own due amount,
        and without any it is the payment itself.
        """
        row = db.execute(
            """SELECT due_minor FROM statement_checks WHERE owner=? AND product='CREDITO' AND suffix=?
            AND due_minor IS NOT NULL AND period_end < ? ORDER BY period_end DESC LIMIT 1""",
            (owner, suffix, period_end),
        ).fetchone() or db.execute(
            """SELECT due_minor FROM statement_checks WHERE owner=? AND product='CREDITO' AND suffix=?
            AND due_minor IS NOT NULL AND period_end = ?""",
            (owner, suffix, period_end),
        ).fetchone()
        return row["due_minor"] if row else paid

    def import_credit_ledger(
        self, owner: str, suffix: str, events: list[dict], product: str = "CREDITO",
        since: str | None = None,
    ) -> dict[str, int]:
        """Import a credit's payments from the person's register, in one transaction.

        The register replaces the instalments read from the credit statement, which only
        show the last payment of each period. Payments enter pending; account movements
        with the same amount within three days get a note, so a person can mark the
        duplicate as «No cuenta». Repeating the import changes nothing.
        A historical id is kept only for the same owner, product, date and total.

        The register is the source of its payments from since on: a payment no longer in
        it (its date or total was corrected, or the row was removed) is removed from the
        panel, and the corrected payment takes its decision and category (see
        _replace_corrected_payments). A payment whose date and total did not change keeps
        its decision and takes the register's current split and wording.
        """
        owner = owner_id(owner)
        with self.connect() as db:
            inserted = []
            current: set[str] = set()
            for event in events:
                if event["decision"] is not None or not event["id"].startswith("ledger:"):
                    raise ValueError("Un pago del registro solo entra pendiente.")
                legacy = db.execute(
                    """SELECT id FROM transactions WHERE id=? AND owner=? AND message_id LIKE ?
                    AND day=? AND amount_minor=?""",
                    (event.get("legacy_id"), owner, f"ledger:{product}:{suffix}:%",
                     event["day"], event["amount_minor"]),
                ).fetchone()
                if legacy is not None:
                    if legacy["id"] != event["id"] and db.execute(
                        "SELECT 1 FROM transactions WHERE id=?", (event["id"],),
                    ).fetchone():
                        raise ValueError(
                            "Hay dos identificadores guardados para un mismo pago del registro; "
                            "revisa ese crédito antes de importar. No se guarda ningún cambio del crédito."
                        )
                    event = {**event, "id": legacy["id"]}
                current.add(event["id"])
                if db.execute(
                    """INSERT OR IGNORE INTO transactions (id,message_id,day,merchant,account,
                    amount_minor,currency,category,kind,decision,reason,group_key,note,owner)
                    VALUES (:id,:message_id,:day,:merchant,:account,:amount_minor,:currency,
                    :category,:kind,NULL,:reason,:group_key,:note,:owner)""", {**event, "owner": owner},
                ).rowcount:
                    inserted.append(event)
                    self._audit(db, "ledger-import", event["id"], event["message_id"])
                    self._reopen_month(db, event["day"])
                elif db.execute(
                    """UPDATE transactions SET message_id=:message_id, merchant=:merchant, note=:note,
                    reason=:reason WHERE id=:id AND owner=:owner AND (message_id IS NOT :message_id
                    OR merchant IS NOT :merchant OR note IS NOT :note OR reason IS NOT :reason)""",
                    {**event, "owner": owner},
                ).rowcount:
                    self._audit(db, "ledger-update", event["id"], event["note"])
            corrected = self._replace_corrected_payments(
                db, owner, product, suffix, current, since,
            )
            replaced = 0
            for loan in db.execute(
                "SELECT id FROM transactions WHERE owner=? AND message_id LIKE ?",
                (owner, f"statement:{product}:{suffix}:%"),
            ).fetchall():
                for twin in ("payroll:" + loan["id"], "payroll-extra:" + loan["id"], loan["id"]):
                    if db.execute("DELETE FROM transactions WHERE id=?", (twin,)).rowcount:
                        self._audit(db, "ledger-supersedes-statement", twin, suffix)
                replaced += 1
            linked = 0
            for event in inserted:
                for other in db.execute(
                    """SELECT id,note FROM transactions WHERE owner=? AND decision IS NULL AND amount_minor=?
                    AND id NOT LIKE 'ledger:%' AND id NOT LIKE 'payroll%'
                    AND abs(julianday(day) - julianday(?)) <= 3""",
                    (owner, event["amount_minor"], event["day"]),
                ).fetchall():
                    # The earlier note stays (an unverified sender, for one); the prefix keeps rules away.
                    note = (f"{DUPLICATE_NOTE}: mismo valor que el pago del {event['day']} a tu crédito *{suffix} "
                            "(registro de pagos); si es el mismo dinero, elige No cuenta")
                    db.execute(
                        "UPDATE transactions SET note=? WHERE id=?",
                        (" · ".join(filter(None, [note, other["note"]])), other["id"]),
                    )
                    self._audit(db, "ledger-possible-duplicate", other["id"], event["id"])
                    linked += 1
            self._sync_payroll_income(db)
        self.apply_rules()
        return {
            "imported": len(inserted), "replaced": replaced, "possible_duplicates": linked,
            "corrected": corrected,
        }

    def _replace_corrected_payments(
        self, db: sqlite3.Connection, owner: str, product: str, suffix: str, current: set[str],
        since: str | None,
    ) -> int:
        """Remove the register's payments it no longer lists; the corrected one inherits its decision.

        A payment's id comes from its date and total, so correcting either one in the
        workbook gives a new id. The old payment (and the payroll income mirroring it) is
        removed with an audit record. If it counted as personal or family spending, the
        pending payment of the same credit closest in date (up to CORRECTION_DAYS away)
        takes that decision and category, audited as a correction. A payment the person
        had marked «No cuenta» is just removed. Returns the number of removed payments.
        """
        stale = [
            row for row in db.execute(
                "SELECT * FROM transactions WHERE owner=? AND message_id LIKE ? AND day>=? ORDER BY day",
                (owner, f"ledger:{product}:{suffix}:%", since or ""),
            ).fetchall()
            if row["id"] not in current
        ]
        for old in stale:
            for twin in ("payroll:" + old["id"], "payroll-extra:" + old["id"], old["id"]):
                if db.execute("DELETE FROM transactions WHERE id=?", (twin,)).rowcount:
                    self._audit(db, "ledger-row-removed", twin, f"{old['day']} {old['amount_minor']}")
            if old["decision"] not in {"personal", "family"}:
                continue
            heir = db.execute(
                """SELECT id FROM transactions WHERE owner=? AND message_id LIKE ? AND decision IS NULL
                AND abs(julianday(day) - julianday(?)) <= ? ORDER BY abs(julianday(day) - julianday(?)), day LIMIT 1""",
                (owner, f"ledger:{product}:{suffix}:%", old["day"], CORRECTION_DAYS, old["day"]),
            ).fetchone()
            if heir is not None:
                self._decide(db, heir["id"], old["decision"], old["category"], audit=("ledger-correction", old["id"]))
        return len(stale)

    def _sync_ledger_payroll(self, db: sqlite3.Connection, owner: str, suffix: str) -> int:
        """Payroll income for payments read from a register: one per fortnight, pending for bonus extras."""
        changes = 0
        for loan in db.execute(
            "SELECT * FROM transactions WHERE owner=? AND kind='loan' AND message_id LIKE ?",
            (owner, f"ledger:CREDITO:{suffix}:%"),
        ).fetchall():
            source = loan["message_id"].rsplit(":", 1)[1]
            counted = loan["decision"] in {"personal", "family"}
            twins = {
                "payroll:" + loan["id"]: (source == "payroll", "income", "Descuento de nómina: cuota quincenal",
                                          f"Tu nómina llega neta: se descontó esta cuota del crédito *{suffix}."),
                "payroll-extra:" + loan["id"]: (source == "bonus", None, f"Abono de prima al crédito *{suffix}: ¿descontado de la prima?",
                                                "Tu registro muestra un abono a capital en mes de prima. Si se descontó de la prima, "
                                                "elige Ingreso; si lo pagaste desde tu cuenta, No cuenta."),
            }
            for twin, (applies, decision, merchant, reason) in twins.items():
                exists = db.execute("SELECT 1 FROM transactions WHERE id=?", (twin,)).fetchone()
                if counted and applies and not exists:
                    db.execute(
                        """INSERT INTO transactions (id,message_id,day,merchant,account,amount_minor,
                        currency,category,kind,decision,reason,owner) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (twin, "payroll:" + loan["message_id"], loan["day"], merchant, "Nómina",
                         loan["amount_minor"], loan["currency"], INCOME_CATEGORIES[0], "income", decision,
                         reason, owner),
                    )
                    self._audit(db, "payroll-deduction-income", twin, "added")
                    changes += 1
                elif not (counted and applies) and exists:
                    db.execute("DELETE FROM transactions WHERE id=?", (twin,))
                    self._audit(db, "payroll-deduction-income", twin, "removed")
                    changes += 1
        return changes

    def _sync_payroll_income(self, db: sqlite3.Connection) -> int:
        """Keep the payroll income that mirrors each counted instalment of a deducted credit.

        Only the ordinary instalment is mirrored as decided payroll income. Anything paid
        above it (a bonus-month payment, or a capital payment made from an account) gets
        a pending income for a person to confirm. Both disappear when the instalment
        stops counting. Returns the number of changes.
        """
        changes = 0
        for credit in db.execute("SELECT * FROM payroll_deductions").fetchall():
            suffix = credit["suffix"]
            if db.execute(
                "SELECT 1 FROM transactions WHERE owner=? AND message_id LIKE ? LIMIT 1",
                (credit["owner"], f"ledger:CREDITO:{suffix}:%"),
            ).fetchone():
                # A payment register replaces the statement's partial view of this credit.
                changes += self._sync_ledger_payroll(db, credit["owner"], suffix)
                continue
            loans = db.execute(
                "SELECT * FROM transactions WHERE owner=? AND kind='loan' AND message_id LIKE ?",
                (credit["owner"], f"statement:CREDITO:{suffix}:%"),
            ).fetchall()
            for loan in loans:
                counted = loan["decision"] in {"personal", "family"}
                period_end = loan["message_id"].split(":")[3]
                ordinary = min(
                    loan["amount_minor"],
                    self._ordinary_instalment(db, credit["owner"], suffix, period_end, loan["amount_minor"]),
                )
                parts = {
                    "payroll:" + loan["id"]: (ordinary, "income", (
                        f"Tu nómina llega neta: se descontó la cuota ordinaria del crédito *{suffix}. "
                        "Se suma al ingreso para que la cuota no se cuente dos veces."
                    ), f"Descuento de nómina: cuota del crédito *{suffix}"),
                    "payroll-extra:" + loan["id"]: (loan["amount_minor"] - ordinary, None, (
                        f"Pagaste al crédito *{suffix} más que la cuota ordinaria. Si el extra se descontó "
                        "de la nómina o de la prima, elige Ingreso; si lo pagaste desde tu cuenta, No cuenta."
                    ), f"Abono extra al crédito *{suffix}: ¿descontado de la nómina?"),
                }
                for twin, (amount, decision, reason, merchant) in parts.items():
                    existing = db.execute("SELECT * FROM transactions WHERE id=?", (twin,)).fetchone()
                    wanted = counted and amount > 0
                    if wanted and existing is None:
                        db.execute(
                            """INSERT INTO transactions (id,message_id,day,merchant,account,amount_minor,
                            currency,category,kind,decision,reason,owner) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (twin, "payroll:" + loan["message_id"], loan["day"], merchant, "Nómina", amount,
                             loan["currency"], INCOME_CATEGORIES[0], "income", decision, reason, loan["owner"]),
                        )
                        self._audit(db, "payroll-deduction-income", twin, "added")
                        changes += 1
                    elif wanted and existing["amount_minor"] != amount and (
                        twin.startswith("payroll:") or existing["decision"] is None
                    ):
                        db.execute(
                            "UPDATE transactions SET amount_minor=?, merchant=?, reason=? WHERE id=?",
                            (amount, merchant, reason, twin),
                        )
                        self._audit(db, "payroll-deduction-income", twin, f"amount {existing['amount_minor']} -> {amount}")
                        changes += 1
                    elif not wanted and existing is not None:
                        db.execute("DELETE FROM transactions WHERE id=?", (twin,))
                        self._audit(db, "payroll-deduction-income", twin, "removed")
                        changes += 1
        return changes
