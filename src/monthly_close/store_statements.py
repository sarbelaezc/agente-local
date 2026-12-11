"""Statements in the monthly close store: reconciliation, Invesbot, card series and coverage."""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Set
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Callable

from monthly_close import invesbot
from monthly_close.statements import CARD_PRODUCTS, PRODUCTS, TWIN_DAYS
from monthly_close.domain import (
    MONTH, NON_EXPENSES, OTHER_CARD, OWNERS, PRIMARY_OWNER, UNVERIFIED_NOTE, Preferences, clean_text, merchant_words,
    owner_id,
)

# Statements that list every movement of a product. Credits only bring balances (their
# payments leave the savings account) and Protección only figures, so they do not count.
COVERAGE_PRODUCTS = {"CTA_AHORROS", "FIDUCUENTA", *CARD_PRODUCTS}
INVESTMENT_FIGURES = ("opening_minor", "contributions_minor", "withdrawals_minor", "returns_minor")
# Invesbot only: contributions the report implies against those recorded as movements.
CONTRIBUTION_CHECKS = ("expected_contributions_minor", "recorded_contributions_minor")


def investment_allowed(kind: str, account: str, preferences: Preferences | None) -> bool:
    """Whether Store._decide accepts the decision investment for a movement in pesos."""
    return (
        kind not in NON_EXPENSES and kind not in {"loan", "income"}
        and not (preferences and account in preferences.excluded_accounts)
    )


@dataclass(frozen=True)
class FixedStatementLine:
    """A statement wording that both owners confirmed always means the same decision."""

    wording: str  # regular expression over the line's words (see merchant_words)
    account: str  # SQL LIKE pattern for the account it appears in
    kind: str
    decision: str
    category: str | None
    reason: str


CARD_ABONO_LINE = r"ABONO SUCURSAL VIRTUAL"
# Any plausible rate: it only keeps an unrelated payment of the same day from being taken.
PESOS_PER_DOLLAR = (Decimal(2000), Decimal(6000))
FIXED_STATEMENT_LINES = (
    FixedStatementLine(
        CARD_ABONO_LINE, "Tarjeta de cr%", "card_payment", "exclude", None,
        "en el extracto de la tarjeta es un pago propio desde la cuenta de ahorros: no cuenta.",
    ),
    FixedStatementLine(
        r"PAGO SUC VIRT TC (?:MASTER|AMEX|VISA)(?: DOLAR)?", "Cuenta de ahorros", "card_payment",
        "exclude", None,
        "es la salida de ahorros con la que pagaste tu propia tarjeta: no cuenta, el gasto son las compras.",
    ),
    FixedStatementLine(
        r"ABONO INTERESES AHORROS", "Cuenta de ahorros", "income", "income", "Otros ingresos",
        "son intereses de la cuenta de ahorros: ingreso.",
    ),
)


class StatementsMixin:
    """Statement methods of Store; they use its connect, _audit, _decide, apply_rules and _flag_between_owners."""

    def card_statement_suffixes(self, owner: str) -> list[tuple[str, str]]:
        """(product, last four digits) of every credit card a member's statements showed."""
        with self.connect() as db:
            return [(row["product"], row["suffix"]) for row in db.execute(
                """SELECT DISTINCT product, suffix FROM statement_checks
                WHERE owner=? AND product LIKE 'TARJETA%' AND suffix IS NOT NULL AND suffix <> ''""",
                (owner_id(owner),),
            )]

    def own_cards(self, owner: str) -> frozenset[str]:
        """Last four digits of the credit cards that the member's own statements showed."""
        return frozenset(suffix for _product, suffix in self.card_statement_suffixes(owner))

    def other_member_cards(self, owner: str) -> frozenset[str]:
        """Last four digits of the credit cards that only the other member's statements showed."""
        others = frozenset().union(*(self.own_cards(other) for other in OWNERS if other != owner))
        return others - self.own_cards(owner)

    def record_statements(
        self, checks: list[dict], events: list[dict], twins: list[tuple[str, str]] | None = None,
        cards: list[tuple[str, str, str]] | None = None,
    ) -> int:
        """Store each statement's reconciliation and import the movements it alone shows.

        Imported movements stay pending unless a fixed wording the owners confirmed or one
        of the person's own rules decides them (never possible duplicates). Repeating the
        reconciliation imports nothing twice, because every imported id is derived from the
        statement line and existing ids are skipped. twins pairs a statement line's id with
        another movement that duplicates it: the statement prevails (see _settle_twin).
        cards holds (movement id, product, suffix) read from statements; see _set_statement_cards.
        """
        inserted: list[str] = []
        with self.connect() as db:
            self._record_checks(db, checks)
            for event in events:
                if event["decision"] is not None or not event["id"].startswith("stmt:"):
                    raise ValueError("Un movimiento de extracto solo entra pendiente.")
                if db.execute(
                    """INSERT OR IGNORE INTO transactions (
                    id,message_id,day,merchant,account,amount_minor,currency,category,kind,
                    decision,reason,owner,card_product,card_suffix,note) VALUES (:id,:message_id,:day,:merchant,
                    :account,:amount_minor,:currency,:category,:kind,NULL,:reason,:owner,
                    :card_product,:card_suffix,:note)""",
                    {"owner": PRIMARY_OWNER, "card_product": None, "card_suffix": None, "note": None, **event},
                ).rowcount:
                    inserted.append(event["id"])
                    self._audit(db, "statement-import", event["id"], event["message_id"])
            self._flag_between_owners(db, inserted)
            for line_id, twin_id in twins or []:
                self._settle_twin(db, line_id, twin_id)
            self._set_statement_cards(db, cards or [])
            # Fixed wordings the owners confirmed first; then the person's own rules, with the
            # same safeguards as for notices. Ollama never decides.
            self._decide_fixed_statement_lines(db)
        self.apply_rules()
        return len(inserted)

    @classmethod
    def _set_statement_cards(cls, db: sqlite3.Connection, cards: list[tuple[str, str, str]]) -> None:
        """Fill the card a statement shows; it never replaces a number the notice gave.

        A statement line is matched by owner, amount and date only, so it may pair with an
        income or a movement of a non-card product or an excluded account: those keep no card.
        """
        settings = db.execute("SELECT value FROM settings WHERE id=1").fetchone()
        excluded = Preferences.parse(json.loads(settings["value"])).excluded_accounts if settings else []
        not_cards = {label for key, label in PRODUCTS.items() if key not in CARD_PRODUCTS} | set(excluded)
        for row_id, product, suffix in cards:
            row = db.execute(
                "SELECT card_product, card_suffix, kind, account FROM transactions WHERE id=?", (row_id,),
            ).fetchone()
            if row is None or row["kind"] == "income" or row["account"] in not_cards:
                continue
            if row["card_suffix"] is None:
                db.execute(
                    "UPDATE transactions SET card_product=?, card_suffix=? WHERE id=?", (product, suffix, row_id),
                )
            elif row["card_suffix"] == suffix and row["card_product"] is None:
                db.execute("UPDATE transactions SET card_product=? WHERE id=?", (product, row_id))
            else:
                continue
            cls._audit(db, "card-from-statement", row_id, f"{product}:*{suffix}")

    def _record_checks(self, db: sqlite3.Connection, checks: list[dict]) -> None:
        """Upsert each statement's reconciliation figures, audited; an owner never changes."""
        now = datetime.now(timezone.utc).isoformat()
        for check in checks:
            check = {"owner": PRIMARY_OWNER, **check}
            known = db.execute(
                "SELECT owner FROM statement_checks WHERE identity=?", (check["identity"],),
            ).fetchone()
            if known is not None and known["owner"] != check["owner"]:
                raise ValueError("Un extracto ya registrado de otro titular no cambia de titular.")
            db.execute(
                """INSERT INTO statement_checks (identity,owner,product,suffix,period_start,period_end,
                movements,matched,missing,balance_minor,checked_at,due_minor,paid_minor,
                opening_minor,contributions_minor,withdrawals_minor,returns_minor,
                expected_contributions_minor,recorded_contributions_minor) VALUES (
                :identity,:owner,:product,:suffix,:period_start,:period_end,:movements,:matched,
                :missing,:balance_minor,:checked_at,:due_minor,:paid_minor,
                :opening_minor,:contributions_minor,:withdrawals_minor,:returns_minor,
                :expected_contributions_minor,:recorded_contributions_minor) ON CONFLICT(identity) DO UPDATE SET
                movements=excluded.movements,matched=excluded.matched,missing=excluded.missing,
                balance_minor=excluded.balance_minor,checked_at=excluded.checked_at,
                due_minor=excluded.due_minor,
                paid_minor=COALESCE(excluded.paid_minor, statement_checks.paid_minor),
                opening_minor=excluded.opening_minor,contributions_minor=excluded.contributions_minor,
                withdrawals_minor=excluded.withdrawals_minor,returns_minor=excluded.returns_minor,
                expected_contributions_minor=excluded.expected_contributions_minor,
                recorded_contributions_minor=excluded.recorded_contributions_minor""",
                {
                    "due_minor": None, "paid_minor": None, **dict.fromkeys((*INVESTMENT_FIGURES, *CONTRIBUTION_CHECKS)),
                    **check, "checked_at": now,
                },
            )
            self._audit(db, "statement-check", check["identity"], f"{check['matched']}/{check['movements']}")

    def invesbot_movements(self, owner: str) -> list[dict]:
        """An owner's movements in pesos that may be Invesbot contributions or savings transfers.

        restorable says whether _decide would accept the movement as investment.
        """
        with self.connect() as db:
            settings = db.execute("SELECT value FROM settings WHERE id=1").fetchone()
            preferences = Preferences.parse(json.loads(settings["value"])) if settings else None
            rows = db.execute(
                """SELECT id,day,merchant,amount_minor,kind,decision,owner,account FROM transactions
                WHERE owner=? AND currency='COP'
                AND (merchant='Invesbot' OR merchant LIKE 'Invesbot %' OR merchant=?) ORDER BY day,id""",
                (owner, invesbot.SAVINGS_TRANSFER),
            ).fetchall()
        return [
            {**{key: row[key] for key in row.keys() if key != "account"},
             "restorable": investment_allowed(row["kind"], row["account"], preferences)}
            for row in rows
        ]

    def restored_invesbot_ids(self) -> set[str]:
        """Movements ever counted as contributions because of a report; never touched again."""
        with self.connect() as db:
            rows = db.execute("SELECT target FROM audit WHERE action='invesbot-restore'").fetchall()
        return {row["target"] for row in rows}

    def apply_invesbot(self, checks: list[dict], outcome: invesbot.Outcome) -> int:
        """Store the report checks with their contribution comparison and apply the restores.

        All in one transaction: a failure stores nothing. Each restored movement becomes
        investment, audited with the report that justified it, and gets a note saying so.
        Returns how many movements were restored.
        """
        filled = []
        for check in checks:
            if check["product"] == invesbot.INVESBOT_PRODUCT:
                if check["identity"] not in outcome.differences:
                    raise ValueError("Falta la comparación de aportes de un informe de Invesbot.")
                expected, recorded = outcome.differences[check["identity"]]
                check = {**check, "expected_contributions_minor": expected,
                         "recorded_contributions_minor": recorded}
            filled.append(check)
        with self.connect() as db:
            self._record_checks(db, filled)
            for event_id in outcome.restore:
                identity = outcome.justified_by[event_id]
                row = db.execute("SELECT decision FROM transactions WHERE id=?", (event_id,)).fetchone()
                if row is None or row["decision"] != "exclude" or db.execute(
                    "SELECT 1 FROM audit WHERE action='invesbot-restore' AND target=?", (event_id,),
                ).fetchone():
                    raise ValueError("Un aporte de Invesbot por corregir cambió antes de corregirlo.")
                self._decide(db, event_id, "investment", audit=("invesbot-restore", identity))
                # A person's note or a «Posible duplicado» note is kept; the restore note follows it.
                db.execute(
                    """UPDATE transactions SET note=CASE WHEN note IS NULL OR note='' THEN :note
                    ELSE note || ' · ' || :note END WHERE id=:id""",
                    {"note": invesbot.restore_note(identity), "id": event_id},
                )
        return len(outcome.restore)

    def _settle_twin(self, db: sqlite3.Connection, line_id: str, twin_id: str) -> None:
        """The statement shows a purchase once and the panel has it twice: the statement prevails.

        The other movement (a notice or an imported record, often in another currency)
        becomes «No cuenta» with a note naming the statement line. A pending statement line
        takes the decision and category already given to its twin; a decided one keeps its
        own. A line in dollars recorded in pesos takes the rate those pesos imply, so the
        spending in pesos stays what was recorded. Both changes are audited and a person
        can change either.
        """
        line = db.execute("SELECT * FROM transactions WHERE id=?", (line_id,)).fetchone()
        twin = db.execute("SELECT * FROM transactions WHERE id=?", (twin_id,)).fetchone()
        if line is None or twin is None or twin["decision"] == "exclude" or line["owner"] != twin["owner"]:
            return
        rate = None
        if line["currency"] == "USD":
            if twin["currency"] == "COP" and line["amount_minor"] > 0:
                implied = Decimal(twin["amount_minor"]) / Decimal(line["amount_minor"])
                rate = format(implied.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP), "f")
            else:
                rate = twin["exchange_rate"] or line["exchange_rate"]
        if line["decision"] is None and twin["decision"] in {"personal", "family"} and (
            line["currency"] != "USD" or rate
        ):
            self._decide(
                db, line_id, twin["decision"], twin["category"], exchange_rate=rate,
                audit=("decision-statement-twin", twin_id),
            )
        self._decide(db, twin_id, "exclude", audit=("statement-duplicate", line_id))
        amount = f"{line['amount_minor'] / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        db.execute(
            "UPDATE transactions SET note=? WHERE id=?",
            (f"Duplicado: el extracto muestra esta compra una vez, {amount} {line['currency']} el "
             f"{line['day']}; prima el extracto", twin_id),
        )

    def _decide_fixed_statement_lines(self, db: sqlite3.Connection) -> int:
        """Decide pending statement lines whose exact wording has one meaning for both owners.

        Only the wordings in FIXED_STATEMENT_LINES, in their account and kind, are decided;
        a decision already taken is never changed. Each one is audited and can be corrected.
        """
        decided = 0
        for line in FIXED_STATEMENT_LINES:
            rows = db.execute(
                """SELECT id,merchant FROM transactions WHERE decision IS NULL AND id LIKE 'stmt:%'
                AND kind=? AND account LIKE ? AND coalesce(note,'') NOT LIKE ?""",
                (line.kind, line.account, f"%{UNVERIFIED_NOTE}%"),
            ).fetchall()
            for row in rows:
                words = merchant_words(row["merchant"]).strip()
                if not re.fullmatch(line.wording, words):
                    continue
                if line.wording == CARD_ABONO_LINE and (paid := self._member_abono(db, row["id"])) is not None:
                    decided += paid
                    continue
                self._decide(
                    db, row["id"], line.decision, line.category,
                    audit=("decision-statement-phrase", f"{line.decision}: {words}"),
                )
                db.execute(
                    "UPDATE transactions SET reason=? WHERE id=?",
                    (f"«{words}» {line.reason} Puedes cambiarlo aqui.", row["id"]),
                )
                decided += 1
        return decided

    def _member_abono(self, db: sqlite3.Connection, line_id: str) -> int | None:
        """Settle a statement's card payment that the other member made, in pesos or dollars.

        The other member's movement names the card («tarjeta de credito *NNNN»), the same
        day. A payment already shown by another third-party payment is not taken again. None
        when nobody else paid; with several payments it stays pending for a person (0).
        """
        line = db.execute("SELECT * FROM transactions WHERE id=?", (line_id,)).fetchone()
        source = line["message_id"].split(":")  # statement:PRODUCT:SUFFIX:PERIOD_END[:OWNER]
        suffix = source[2] if len(source) > 3 else ""
        taken = {
            row["cop_amount_minor"] if row["currency"] == "USD" else row["amount_minor"]
            for row in db.execute(
                """SELECT currency,amount_minor,cop_amount_minor FROM transactions WHERE owner=?
                AND decision='third_party_payment' AND abs(julianday(day)-julianday(?))<=?""",
                (line["owner"], line["day"], TWIN_DAYS),
            )
        }
        options = []
        for row in db.execute(
            "SELECT * FROM transactions WHERE owner<>? AND kind='transfer' AND currency='COP' AND day=?",
            (line["owner"], line["day"]),
        ):
            card = OTHER_CARD.fullmatch(row["merchant"])
            if card is None or card[1] != suffix or row["amount_minor"] in taken:
                continue
            rate = Decimal(row["amount_minor"]) / Decimal(line["amount_minor"])
            low, high = (1, 1) if line["currency"] == "COP" else PESOS_PER_DOLLAR
            if low <= rate <= high:
                options.append((row["id"], rate))
        if len(options) != 1:
            return 0 if options else None
        payment, rate = options[0]
        self._decide(
            db, line_id, "third_party_payment", audit=("decision-statement-member-abono", payment),
            exchange_rate=(
                format(rate.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP), "f")
                if line["currency"] == "USD" else None
            ),
        )
        db.execute(
            "UPDATE transactions SET between_owners=1, reason=? WHERE id=?",
            ("Lo pago el otro titular el mismo dia: abono de tercero. Puedes cambiarlo aqui.", line_id),
        )
        return 1

    def reclassify_statement_movements(self, kinds: dict[str, str]) -> int:
        """Correct the kind of statement movements still pending, after the reader improved.

        Decided movements are never touched: a person's decision stands. Each change is
        audited with its previous kind.
        """
        changed = 0
        with self.connect() as db:
            for event_id, kind in kinds.items():
                row = db.execute(
                    "SELECT kind FROM transactions WHERE id=? AND id LIKE 'stmt:%' AND decision IS NULL",
                    (event_id,),
                ).fetchone()
                if row is None or row["kind"] == kind:
                    continue
                db.execute("UPDATE transactions SET kind=? WHERE id=?", (kind, event_id))
                self._audit(db, "statement-reclassify", event_id, f"{row['kind']} -> {kind}")
                changed += 1
        return changed

    def update_reconciled_coverage(self, today: date) -> dict[str, list[str]]:
        """Mark each closed month that the statements fully reconcile; undo it when that stops.

        A month is reconciled when every product with movements (savings, cards and
        Fiducuenta) of any owner that had started by then has statements covering each of its days,
        none of them left a movement unmatched, and the month has neither pending
        decisions nor notices in the review queue, for any owner. A person's review is
        never replaced. Only closed months (before today's) are considered.
        """
        current = today.strftime("%Y-%m")
        with self.connect() as db:
            self._register_card_series(db)
            periods: dict[tuple[str, str, str], list[tuple[date, date, int]]] = {}
            for row in db.execute(
                "SELECT owner,product,suffix,period_start,period_end,missing FROM statement_checks",
            ):
                if row["product"] in COVERAGE_PRODUCTS:
                    periods.setdefault((row["owner"], row["product"], row["suffix"]), []).append((
                        date.fromisoformat(row["period_start"]), date.fromisoformat(row["period_end"]),
                        row["missing"],
                    ))
            periods, names, unanswered = self._join_card_series(db, periods)
            status = {row["month"]: row["status"] for row in db.execute("SELECT month,status FROM coverage")}
            months = set(status) | {
                row[0] for row in db.execute("SELECT DISTINCT substr(day,1,7) FROM transactions")
            }
            # A month the statements cover may have no movement at all and still be complete.
            for rows in periods.values():
                for start, end, _ in rows:
                    day = start.replace(day=1)
                    while day <= end:
                        months.add(day.strftime("%Y-%m"))
                        day = (day + timedelta(days=32)).replace(day=1)
            changed: dict[str, list[str]] = {"reconciled": [], "revoked": []}
            for month in sorted(m for m in months if MONTH.fullmatch(m) and m < current):
                reason, used, owners = self._reconcile_month(db, month, periods, names, unanswered)
                if reason is None and status.get(month) not in {"reviewed", "reconciled"}:
                    note = (
                        f"Conciliado automáticamente con {used} extractos de {owners}: todos sus "
                        "movimientos coinciden, sin pendientes ni avisos en cola de ningún titular."
                    )
                    db.execute(
                        """INSERT INTO coverage VALUES (?,'reconciled',?) ON CONFLICT(month)
                        DO UPDATE SET status='reconciled',note=excluded.note""", (month, note),
                    )
                    self._audit(db, "coverage-reconciled", month, f"{used} extractos")
                    changed["reconciled"].append(month)
                elif reason is not None and status.get(month) in {"partial", "unverified"}:
                    # The note tells why the month is not reconciled yet; the status stays.
                    db.execute(
                        "UPDATE coverage SET note=? WHERE month=?",
                        (f"Sin conciliar con los extractos: {reason}.", month),
                    )
                elif reason is not None and status.get(month) == "reconciled":
                    db.execute(
                        "UPDATE coverage SET status='partial',note=? WHERE month=?",
                        (f"La conciliacion automatica dejo de cumplirse: {reason}.", month),
                    )
                    self._audit(db, "coverage-reconcile-revoked", month, reason)
                    changed["revoked"].append(month)
        return changed

    @staticmethod
    def _card_firsts(db: sqlite3.Connection) -> dict[tuple[str, str, str], str]:
        """First statement start of each card number, per owner."""
        return {
            (row["owner"], row["product"], row["suffix"]): row["first"] for row in db.execute(
                f"""SELECT owner,product,suffix,MIN(period_start) AS first FROM statement_checks
                WHERE product IN ({",".join("?" * len(CARD_PRODUCTS))}) GROUP BY owner,product,suffix""",
                sorted(CARD_PRODUCTS),
            )
        }

    def _register_card_series(self, db: sqlite3.Connection) -> None:
        """Ask about a card number whose statements start after another card of the same owner.

        It may be that card reissued with a new number, or a new card: only a person
        knows. Cards seen from the first statements are recorded as cards of their own.
        """
        known = {
            (row["owner"], row["product"], row["suffix"])
            for row in db.execute("SELECT owner,product,suffix FROM card_series")
        }
        firsts = self._card_firsts(db)
        for key, first in sorted(firsts.items(), key=lambda item: item[1]):
            if key in known:
                continue
            later = any(other[0] == key[0] and other != key and start < first for other, start in firsts.items())
            db.execute(
                "INSERT INTO card_series VALUES (?,?,?,?,?)",
                (*key, None, None) if later else (*key, "", datetime.now(timezone.utc).isoformat()),
            )
            if later:
                self._audit(db, "card-series-question", f"{key[0]}:{key[1]}:*{key[2]}", first)

    def _card_options(self, db: sqlite3.Connection, owner: str, product: str, suffix: str) -> list[dict]:
        """Earlier cards of the owner that a new card number may continue."""
        firsts = self._card_firsts(db)
        first = firsts.get((owner, product, suffix))
        taken = {
            row["replaces"] for row in db.execute(
                "SELECT replaces FROM card_series WHERE owner=? AND replaces<>''", (owner,),
            )
        }
        options = [
            {"product": key[1], "suffix": key[2], "first": start, "last": db.execute(
                "SELECT MAX(period_start) FROM statement_checks WHERE owner=? AND product=? AND suffix=?", key,
            ).fetchone()[0]}
            for key, start in firsts.items()
            if key[0] == owner and first is not None and start < first and f"{key[1]}:{key[2]}" not in taken
        ]
        # Most likely first: the same brand, then the card whose statements stopped last.
        options.sort(key=lambda option: option["last"], reverse=True)
        options.sort(key=lambda option: option["product"] != product)
        return options

    def card_questions(self) -> list[dict]:
        """Card numbers waiting for a person to say whether they replace an earlier card."""
        with self.connect() as db:
            firsts = self._card_firsts(db)
            return [
                {
                    "owner": row["owner"], "product": row["product"], "suffix": row["suffix"],
                    "first": firsts.get((row["owner"], row["product"], row["suffix"])),
                    "options": self._card_options(db, row["owner"], row["product"], row["suffix"]),
                }
                for row in db.execute(
                    "SELECT * FROM card_series WHERE decided_at IS NULL ORDER BY owner,product,suffix",
                )
            ]

    def decide_card_series(self, owner: str, product: str, suffix: str, replaces: str | None) -> None:
        """Record a person's answer: the card replaces an earlier one ('PRODUCT:SUFFIX') or is new (None)."""
        owner = owner_id(owner)
        with self.connect() as db:
            row = db.execute(
                "SELECT decided_at FROM card_series WHERE owner=? AND product=? AND suffix=?",
                (owner, product, suffix),
            ).fetchone()
            if row is None or row["decided_at"] is not None:
                raise ValueError("No hay una pregunta pendiente para esa tarjeta.")
            options = {f"{option['product']}:{option['suffix']}" for option in self._card_options(db, owner, product, suffix)}
            if replaces is not None and replaces not in options:
                raise ValueError("La tarjeta elegida no es una tarjeta anterior de ese titular.")
            db.execute(
                "UPDATE card_series SET replaces=?,decided_at=? WHERE owner=? AND product=? AND suffix=?",
                (replaces or "", datetime.now(timezone.utc).isoformat(), owner, product, suffix),
            )
            self._audit(
                db, "card-series-local-user", f"{owner}:{product}:*{suffix}",
                f"reemplaza {replaces}" if replaces else "tarjeta nueva",
            )

    @staticmethod
    def _series_root(db: sqlite3.Connection) -> Callable[[tuple[str, str, str]], tuple[str, str, str]]:
        """The first number of the card a (owner, product, suffix) continues, by the person's answers."""
        links = {
            (row["owner"], row["product"], row["suffix"]): (row["owner"], *row["replaces"].split(":", 1))
            for row in db.execute("SELECT * FROM card_series WHERE decided_at IS NOT NULL AND replaces<>''")
        }

        def root(key: tuple[str, str, str]) -> tuple[str, str, str]:
            seen = {key}
            while key in links and links[key] not in seen:
                key = links[key]
                seen.add(key)
            return key

        return root

    @classmethod
    def _join_card_series(
        cls, db: sqlite3.Connection, periods: dict[tuple[str, str, str], list[tuple[date, date, int]]],
    ) -> tuple[dict, dict[tuple[str, str, str], str], set[tuple[str, str, str]]]:
        """One series per card across its number changes, its display name, and unanswered numbers."""
        unanswered = {
            (row["owner"], row["product"], row["suffix"])
            for row in db.execute("SELECT owner,product,suffix FROM card_series WHERE decided_at IS NULL")
        }
        root = cls._series_root(db)
        joined: dict[tuple[str, str, str], list[tuple[date, date, int]]] = {}
        members: dict[tuple[str, str, str], list[tuple[str, str, str]]] = {}
        for key in sorted(periods, key=lambda k: min(start for start, _, _ in periods[k])):
            joined.setdefault(root(key), []).extend(periods[key])
            members.setdefault(root(key), []).append(key)
        names = {
            key: " / ".join(f"{product} *{suffix}" for _, product, suffix in parts)
            + f" de {OWNERS.get(key[0], key[0])}"
            for key, parts in members.items()
        }
        return joined, names, unanswered

    @staticmethod
    def _reconcile_month(
        db: sqlite3.Connection, month: str, periods: dict[tuple[str, str, str], list[tuple[date, date, int]]],
        names: dict[tuple[str, str, str], str] | None = None, unanswered: Set[tuple[str, str, str]] = frozenset(),
    ) -> tuple[str | None, int, str]:
        """Why the month is not reconciled (None when it is), how many statements back it and whose."""
        first = date.fromisoformat(month + "-01")
        last = date(first.year + first.month // 12, first.month % 12 + 1, 1) - timedelta(days=1)
        required = {key: rows for key, rows in periods.items() if min(start for start, _, _ in rows) <= last}
        if not required:
            return "no hay extractos para el mes", 0, ""
        used = 0
        next_first = last + timedelta(days=1)
        asked = sorted(unanswered & set(required))
        if asked:
            owner, product, suffix = asked[0]
            return (
                f"falta decidir en Decisiones si la tarjeta {product} *{suffix} de "
                f"{OWNERS.get(owner, owner)} es nueva o reemplaza a otra"
            ), 0, ""
        for (owner, product, suffix), rows in required.items():
            name = (names or {}).get((owner, product, suffix)) or f"{product} *{suffix} de {OWNERS.get(owner, owner)}"
            if product in CARD_PRODUCTS:
                # A card statement carries the month of its cut-off date but lists the
                # movements since the previous cut-off, in the middle of the month before.
                # The statements of this month and the next one hold every day of it.
                overlapping = [row for row in rows if row[0] in (first, next_first)]
                for needed in (first, next_first):
                    if not any(row[0] == needed for row in overlapping):
                        return f"falta el extracto {needed:%Y-%m} de {name}", 0, ""
            else:
                overlapping = [row for row in rows if row[0] <= last and row[1] >= first]
                day = first
                while day <= last:
                    if not any(start <= day <= end for start, end, _ in overlapping):
                        return f"falta el extracto de {name} que cubre el {day.isoformat()}", 0, ""
                    day += timedelta(days=1)
            if any(missing for _, _, missing in overlapping):
                return f"el extracto de {name} tiene movimientos sin coincidir", 0, ""
            used += len(overlapping)
        if db.execute(
            "SELECT 1 FROM transactions WHERE day LIKE ? AND decision IS NULL LIMIT 1", (month + "-%",),
        ).fetchone():
            return "hay movimientos pendientes de decision", 0, ""
        if db.execute(
            "SELECT 1 FROM extraction_failures WHERE day LIKE ? LIMIT 1", (month + "-%",),
        ).fetchone():
            return "hay avisos en la cola de revisión", 0, ""
        owners = sorted({OWNERS.get(owner, owner) for owner, _, _ in required})
        return None, used, " y ".join(owners)

    def coverage(self, month: str, status: str, note: str) -> None:
        if not MONTH.fullmatch(month):
            raise ValueError("Mes inválido.")
        if status not in {"partial", "unverified", "reviewed"}:
            raise ValueError("Estado de cobertura inválido.")
        note = clean_text(note, 1000)
        with self.connect() as db:
            if status == "reviewed" and db.execute(
                "SELECT 1 FROM extraction_failures WHERE day LIKE ? LIMIT 1", (month + "-%",),
            ).fetchone():
                raise ValueError("Hay avisos pendientes de extracción en este mes; reintenta su importación.")
            # Repeated scans must not erase a person's reconciliation or warning.
            if status != "reviewed":
                db.execute("INSERT OR IGNORE INTO coverage VALUES (?,?,?)", (month, status, note))
            else:
                db.execute(
                    """INSERT INTO coverage VALUES (?,?,?) ON CONFLICT(month)
                    DO UPDATE SET status=excluded.status,note=excluded.note""", (month, status, note),
                )
            self._audit(db, "coverage", month, status)
