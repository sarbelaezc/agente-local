from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

KINDS = {
    "purchase", "pse", "transfer", "own_transfer", "loan", "income",
    "card_payment", "rejected", "promotion", "verification", "unknown", "investment",
}
INCOME_CATEGORIES = ["Nómina", "Transferencia recibida", "Consignación", "Otros ingresos"]
INCOME_KINDS = {"income", "transfer", "unknown"}  # kinds a person may confirm as income
# A loan instalment counts as spending once a person decides it (personal or family).
NON_EXPENSES = {"card_payment", "rejected", "promotion", "verification"}
LOAN_DECISIONS = {"personal", "family", "exclude"}
# Household members: key -> display name, from monthly_close.owners (see configure_owners). Keys
# are titular1..N in the order of the list; records from before owners existed belong to
# the first one, the only member when the list is missing.
PRIMARY_OWNER = "titular1"
OWNERS: dict[str, str] = {PRIMARY_OWNER: "Titular 1"}
MAX_OWNERS = 20
HOUSEHOLD = "hogar"
PREVIOUS_KEY = re.compile(r"[a-z][a-z0-9-]{1,30}")
OWNER_FIELDS = {"name", "previous_key"}
DECISIONS = {
    "personal", "family", "exclude", "investment", "investment_withdrawal", "cash_withdrawal",
    "income", "third_party_payment",
}
# Kinds whose counterpart may be the other household member's account.
COUNTERPART_KINDS = {"transfer", "own_transfer", "income", "unknown", "card_payment", "pse"}
MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
# The payment of a card as its notice names it (see extraction.CARD_PAYMENT).
OTHER_CARD = re.compile(r"tarjeta\s+de\s+cr[eé]dito\s+\*(\d{4})", re.IGNORECASE)


def merchant_words(text: str) -> str:
    """Uppercase words padded with spaces, so rules match whole words only."""
    return " " + " ".join(re.findall(r"[^\W_]+", text.upper())) + " "


def owner_id(value: object, allow_household: bool = False) -> str:
    """Validate a household member (or the whole household when allowed)."""
    if value in OWNERS or (allow_household and value == HOUSEHOLD):
        return value  # type: ignore[return-value]
    raise ValueError("Titular no reconocido.")


@dataclass(frozen=True)
class Household:
    """Members declared in monthly_close.owners and the key each one had before, if any."""

    owners: dict[str, str]
    previous_keys: dict[str, str]  # new key -> previous key, for the one-time migration


def parse_owners(raw: object) -> Household:
    """Validate the monthly_close.owners list; without it the household has one member."""
    if raw is None:
        return Household({PRIMARY_OWNER: "Titular 1"}, {})
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_OWNERS:
        raise ValueError(f"owners debe ser una lista de 1 a {MAX_OWNERS} titulares.")
    owners: dict[str, str] = {}
    previous: dict[str, str] = {}
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict) or "name" not in item or set(item) - OWNER_FIELDS:
            raise ValueError("Cada titular admite solo: name y previous_key.")
        key = f"titular{index}"
        owners[key] = clean_text(item["name"], 40)
        if "previous_key" in item:
            old = item["previous_key"]
            if not isinstance(old, str) or not PREVIOUS_KEY.fullmatch(old) or old == HOUSEHOLD:
                raise ValueError(f"previous_key del titular {index}: minusculas, numeros y guiones.")
            previous[key] = old
    if len(set(owners.values())) != len(owners):
        raise ValueError("Dos titulares tienen el mismo nombre.")
    olds = list(previous.values())
    if len(set(olds)) != len(olds):
        raise ValueError("Dos titulares tienen la misma previous_key.")
    for key, old in previous.items():
        if old in owners and old != key:
            raise ValueError(f"previous_key de {key} es la clave de otro titular.")
    return Household(owners, previous)


def configure_owners(owners: dict[str, str]) -> None:
    """Make the household's members the ones every module validates against."""
    OWNERS.clear()
    OWNERS.update(owners)


EMAIL =re.compile(r"[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+")


def notice_currency(source: str, default: str) -> str:
    """Keep explicitly identified USD separate from the configured currency."""
    usd = re.search(r"\bUSD(?=\b|\d)|\bUS\s*\$", source, re.IGNORECASE)
    if usd and default != "USD":
        if default != "COP" or re.search(r"\bCOP(?=\b|\d)", source, re.IGNORECASE):
            raise ValueError("Aviso con monedas distintas o ambiguas: requiere revision manual.")
        return "USD"
    return default


def clean_text(value: object, limit: int = 300) -> str:
    if not isinstance(value, str):
        raise ValueError("Se esperaba texto.")
    text = "".join(
        char for char in value
        if char in "\n\t" or not unicodedata.category(char).startswith("C")
    ).strip()
    if not text or len(text) > limit:
        raise ValueError(f"Texto vacio o demasiado largo (maximo {limit}).")
    return text


def string_list(value: object, label: str, allow_empty: bool = False) -> list[str]:
    if not isinstance(value, list) or len(value) > 100:
        raise ValueError(f"{label} debe ser una lista de hasta 100 elementos.")
    result = list(dict.fromkeys(clean_text(item, 150) for item in value))
    if not result and not allow_empty:
        raise ValueError(f"Completa {label}.")
    return result


@dataclass(frozen=True)
class Preferences:
    location: str
    timezone: str
    currency: str
    accounts: list[str]
    excluded_accounts: list[str]
    transfer_label: str
    ask_savings: bool
    ask_people: bool
    approved_senders: list[str]
    categories: list[str]
    confidential_confirmed: bool

    @classmethod
    def parse(cls, raw: dict) -> Preferences:
        """Validate all step-zero answers before authorizing mail access."""
        for field in ("ask_savings", "ask_people", "confidential_confirmed"):
            if type(raw.get(field)) is not bool:
                raise ValueError(f"Responde {field}.")
        if raw["confidential_confirmed"] is not True:
            raise ValueError("Debes autorizar el procesamiento local de contenido confidencial.")
        timezone = clean_text(raw.get("timezone"), 100)
        ZoneInfo(timezone)
        currency = clean_text(raw.get("currency"), 3).upper()
        if not re.fullmatch(r"[A-Z]{3}", currency):
            raise ValueError("La moneda debe ser un codigo de tres letras.")
        senders = [
            item.lower() for item in string_list(
                raw.get("approved_senders"), "remitentes", allow_empty=True,
            )
        ]
        if any(not EMAIL.fullmatch(sender) or "*" in sender for sender in senders):
            raise ValueError("Usa direcciones exactas de remitentes, sin comodines.")
        return cls(
            clean_text(raw.get("location")), timezone, currency,
            string_list(raw.get("accounts"), "cuentas"),
            string_list(raw.get("excluded_accounts"), "cuentas excluidas", allow_empty=True),
            clean_text(raw.get("transfer_label"), 100),
            raw["ask_savings"], raw["ask_people"], senders,
            string_list(raw.get("categories"), "categorias"),
            True,
        )

    def to_dict(self) -> dict:
        return asdict(self)


def amount_minor(text: str) -> int:
    """Parse a source amount, never binary floating point or model arithmetic."""
    text = clean_text(text, 80)
    if not re.fullmatch(r"(?:(?:[A-Z]{3}\s*)?[$€£]?|US\s*\$)\s*\d[\d., ]*", text):
        raise ValueError("Monto no reconocido; requiere revision del correo.")
    number = re.sub(r"[^\d.,]", "", text)
    separators = [index for index, char in enumerate(number) if char in ",."]
    if separators:
        last = separators[-1]
        decimals = len(number) - last - 1
        if decimals in (1, 2):
            whole = number[:last]
            fraction = number[last + 1:]
            groups = re.split(r"[.,]", whole)
            if len(groups) > 1 and (
                not 1 <= len(groups[0]) <= 3 or any(len(g) != 3 for g in groups[1:])
            ):
                raise ValueError("Separadores de monto invalidos.")
            if len(groups) > 1 and number[last] in whole:
                raise ValueError("Separador decimal ambiguo.")
            number = "".join(groups) + "." + fraction
        elif decimals == 3:
            groups = re.split(r"[.,]", number)
            if len(set(number[i] for i in separators)) != 1 or (
                not 1 <= len(groups[0]) <= 3 or any(len(g) != 3 for g in groups[1:])
            ):
                raise ValueError("Separadores de miles invalidos.")
            number = "".join(groups)
        else:
            raise ValueError("Precision monetaria no soportada.")
    result = int(Decimal(number) * 100)
    if not 0 < result <= 10**14:
        raise ValueError("Monto fuera del rango permitido.")
    return result


def received_local(value: str, timezone: str) -> datetime:
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("Outlook no expuso una fecha con zona horaria; no se supone UTC.")
    return stamp.astimezone(ZoneInfo(timezone))


def decision_reason(kind: str, account: str, savings: bool, preferences: Preferences) -> str:
    if kind in NON_EXPENSES:
        return "No es gasto: " + kind
    if kind == "loan":
        return "Cuota de credito: confirma si es gasto personal o familiar."
    if kind == "income":
        return "Dinero recibido: confirma si cuenta como ingreso o es un traslado propio."
    if account in preferences.excluded_accounts or kind == "own_transfer":
        return "Revisar como " + preferences.transfer_label
    if kind == "investment":
        return "Confirmar aporte de inversion; no se suma al gasto de consumo."
    if savings and preferences.ask_savings:
        return "Confirmar si se paga con ahorros."
    if kind == "transfer" and preferences.ask_people:
        return "Confirmar transferencia a una persona."
    return "Propuesta de Ollama: confirma datos, categoria y si es gasto personal."
