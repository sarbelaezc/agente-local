from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from shared.local_model import JsonModel
from shared.prompts import load_prompt

SYSTEM_PROMPT = load_prompt("mail_invoices", "folder_suggestion.md")


@dataclass(frozen=True)
class IncomingMessage:
    sender: str
    subject: str
    supplier: str = ""
    body: str = ""
    invoices: tuple[dict[str, str], ...] = ()


@dataclass(frozen=True)
class ConfirmedExample:
    message: IncomingMessage
    folder: str


@dataclass(frozen=True)
class FolderSuggestion:
    folder: str | None
    source: str
    reason: str


def _address(sender: str) -> str:
    return sender.strip().casefold()


def _domain(sender: str) -> str:
    address = _address(sender)
    return address.rsplit("@", 1)[1] if "@" in address else ""


def _clean(text: str, limit: int) -> str:
    return " ".join("".join(c if ord(c) >= 32 else " " for c in text).split())[:limit]


def bounded_context(message: IncomingMessage) -> IncomingMessage:
    """Retain short content examples, not attachments or complete email bodies."""
    return IncomingMessage(
        _clean(message.sender, 120), _clean(message.subject, 200),
        _clean(message.supplier, 200), _clean(message.body, 1000),
        tuple({
            "supplier": _clean(invoice.get("supplier", ""), 200),
            "descriptions": _clean(invoice.get("descriptions", ""), 500),
            "evidence": _clean(invoice.get("evidence", ""), 500),
        } for invoice in message.invoices[:10]),
    )


def _content_words(message: IncomingMessage) -> set[str]:
    text = " ".join([
        message.subject, message.supplier, message.body,
        *(value for invoice in message.invoices for value in invoice.values()),
    ])
    return {word for word in re.findall(r"\w+", text.casefold()) if len(word) > 3}


def _confirmed_examples(
    message: IncomingMessage, folders: set[str], examples: Sequence[ConfirmedExample],
) -> list[dict]:
    words = _content_words(message)
    ranked = sorted(
        (example for example in examples if example.folder in folders),
        key=lambda example: len(words & _content_words(example.message)),
        reverse=True,
    )
    selected = []
    size = 0
    for example in ranked:
        if not words & _content_words(example.message):
            continue
        payload = {
            "carpeta": example.folder,
            "asunto": example.message.subject,
            "proveedor": example.message.supplier,
            "cuerpo": _clean(example.message.body, 300),
            "facturas": [
                {key: _clean(value, 100) for key, value in invoice.items()}
                for invoice in example.message.invoices
            ],
        }
        length = len(json.dumps(payload, ensure_ascii=False))
        if size + length > 6000:
            continue
        selected.append(payload)
        size += length
        if len(selected) == 6:
            break
    return selected


def _from_rules(
    message: IncomingMessage, folders: set[str], rules: Mapping[str, str]
) -> FolderSuggestion | None:
    normalized = {key.strip().casefold(): value for key, value in rules.items()}
    domain = _domain(message.sender)
    for key in (_address(message.sender), f"@{domain}" if domain else ""):
        if key and key in normalized:
            folder = normalized[key]
            if folder not in folders:
                return FolderSuggestion(
                    None, "none", f"La regla para {key} apunta a '{folder}', que no existe"
                )
            return FolderSuggestion(folder, "rule", f"Regla confirmada para {key}")
    return None


def _supplier_key(name: str) -> str:
    """Supplier name without accents, case or extra spaces, to compare confirmed decisions."""
    decomposed = unicodedata.normalize("NFKD", name)
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(plain.upper().split())


def _suppliers(message: IncomingMessage) -> dict[str, str]:
    """Supplier key -> name as written, for the message and each of its invoices."""
    names = [message.supplier, *(invoice.get("supplier", "") for invoice in message.invoices)]
    return {_supplier_key(name): _clean(name, 80) for name in names if _supplier_key(name)}


def _from_confirmed_suppliers(
    message: IncomingMessage, folders: set[str], examples: Sequence[ConfirmedExample]
) -> FolderSuggestion | None:
    """The folder the person always chose for these suppliers, without asking the model.

    Only confirmed decisions count, and only into folders that still exist. If the
    message has no known supplier, or its suppliers went to different folders, the
    model decides as before.
    """
    suppliers = _suppliers(message)
    chosen = {
        example.folder for example in examples
        if example.folder in folders and suppliers.keys() & _suppliers(example.message).keys()
    }
    if len(chosen) != 1:
        return None
    folder = chosen.pop()
    names = ", ".join(sorted(suppliers.values())[:2])
    return FolderSuggestion(folder, "confirmed", f"tus decisiones anteriores con {names}")


def model_view(message: IncomingMessage) -> IncomingMessage:
    """Exactly what the model reads of a new message: nothing beyond these limits is sent."""
    return IncomingMessage(
        _clean(message.sender, 120), _clean(message.subject, 200),
        _clean(message.supplier, 150), _clean(message.body, 6000),
        tuple({
            "supplier": _clean(invoice.get("supplier", ""), 200),
            "descriptions": _clean(invoice.get("descriptions", ""), 1000),
            "evidence": _clean(invoice.get("evidence", ""), 1000),
        } for invoice in message.invoices[:10]),
    )


def suggest_folder(
    message: IncomingMessage,
    folders: Sequence[str],
    rules: Mapping[str, str] | None = None,
    model: JsonModel | None = None,
    confirmed_examples: Sequence[ConfirmedExample] = (),
) -> FolderSuggestion:
    """Suggest an existing folder. Never creates folders or moves messages.

    With document/body content, use the local model rather than sender shortcuts.
    Metadata-only callers retain rules, then model behavior.
    """
    available = set(folders)
    if not available:
        return FolderSuggestion(None, "none", "No hay carpetas disponibles")
    if len(message.invoices) > 10:
        return FolderSuggestion(None, "none", "Más de 10 facturas: requiere revisión manual")
    content_based = bool(message.body or message.invoices)
    if not content_based:
        ruled = _from_rules(message, available, rules or {})
        if ruled is not None:
            return ruled
    confirmed = _from_confirmed_suppliers(message, available, confirmed_examples)
    if confirmed is not None:
        return confirmed
    if model is None:
        reason = (
            "Clasificación por contenido requiere revisión o modelo local"
            if content_based else "Sin regla suficiente"
        )
        return FolderSuggestion(None, "none", reason)
    seen = model_view(message)
    user = json.dumps(
        {
            "carpetas": sorted(available),
            "decisiones_confirmadas": _confirmed_examples(message, available, confirmed_examples),
            "correo_nuevo": {
                "remitente": seen.sender, "asunto": seen.subject, "proveedor": seen.supplier, "cuerpo": seen.body,
                "facturas": [
                    {"proveedor": invoice["supplier"], "conceptos": invoice["descriptions"], "texto": invoice["evidence"]}
                    for invoice in seen.invoices
                ],
            },
        },
        ensure_ascii=False,
    )
    answer = model.complete_json(SYSTEM_PROMPT, user)
    folder = answer.get("folder")
    reason = answer.get("reason")
    reason_text = _clean(reason, 200) if isinstance(reason, str) else ""
    if not isinstance(folder, str) or folder not in available:
        return FolderSuggestion(None, "none", "El modelo no propuso una carpeta existente")
    return FolderSuggestion(folder, "model", reason_text or "Sugerencia del modelo local")
