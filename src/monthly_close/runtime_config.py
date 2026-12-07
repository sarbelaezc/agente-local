"""What the monthly close reads before anything runs: runtime.json, the household and its database."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlparse

from shared.diagnosis import PLACEHOLDER_CLIENT_ID
from shared.local_model import validate_local_url
from monthly_close.domain import Household, configure_owners, parse_owners
from monthly_close.graph_client import AUTHORITIES, CLIENT_ID
from monthly_close.mailboxes import has_graph, load_mailboxes, primary_mailbox
from monthly_close.store import Store


def has_azure_client_id(value: object) -> bool:
    """Whether runtime.json holds a real Application (client) ID, not the template placeholder."""
    return isinstance(value, str) and value != PLACEHOLDER_CLIENT_ID and CLIENT_ID.fullmatch(value) is not None


def load_household(data_dir: Path) -> Household:
    """Household members from runtime.json; one generic member when it does not exist yet.

    Read before anything else, even by the panel, because the database is migrated to
    these keys when it opens. An invalid list stops everything.
    """
    path = data_dir / "runtime.json"
    if not path.is_file():
        return parse_owners(None)
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Configuración de ejecución inválida.")
    return parse_owners(raw.get("owners"))


MAX_ALIAS_NAMES = 200
MAX_ALIAS_TEXTS = 20
MAX_ALIAS_LENGTH = 80


def parse_merchant_aliases(raw: object) -> dict[str, list[str]]:
    """Names that group the ways a merchant is written in the notices, for the panel's ranking.

    ``{"Uber": ["UBER"], ...}``: a merchant whose text contains one of the texts (in any
    case) is shown under that name. They are personal, so they live only in runtime.json.
    """
    if raw is None:
        return {}
    error = (
        "merchant_aliases debe ser un objeto {\"Nombre\": [\"TEXTO DEL AVISO\", ...]} con "
        f"hasta {MAX_ALIAS_NAMES} nombres, {MAX_ALIAS_TEXTS} textos por nombre y {MAX_ALIAS_LENGTH} caracteres."
    )
    if not isinstance(raw, dict) or len(raw) > MAX_ALIAS_NAMES:
        raise ValueError(error)
    aliases = {}
    for name, texts in raw.items():
        if (
            not name.strip() or len(name) > MAX_ALIAS_LENGTH or not isinstance(texts, list)
            or not 1 <= len(texts) <= MAX_ALIAS_TEXTS
            or not all(isinstance(text, str) and text.strip() and len(text) <= MAX_ALIAS_LENGTH for text in texts)
        ):
            raise ValueError(error)
        aliases[name.strip()] = [text.strip().upper() for text in texts]
    return aliases


def load_merchant_aliases(data_dir: Path) -> dict[str, list[str]]:
    """The merchant names of runtime.json; none when it does not exist yet."""
    path = data_dir / "runtime.json"
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Configuración de ejecución inválida.")
    return parse_merchant_aliases(raw.get("merchant_aliases"))


def open_store(data_dir: Path) -> Store:
    """The close's database with the household of runtime.json, migrated to its keys if needed."""
    household = load_household(data_dir)
    configure_owners(household.owners)
    return Store(data_dir / "close.sqlite3", household.previous_keys)


def runtime(data_dir: Path) -> dict:
    path = data_dir / "runtime.json"
    if not path.is_file():
        raise ValueError(
            "Copia config\\monthly-close.example.json a " + str(path)
            + " y configura graph_client_id."
        )
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Configuración de ejecución inválida.")
    url = validate_local_url(raw.get("ollama_url", ""))
    endpoint = urlparse(url)
    if (
        endpoint.port != 11434 or endpoint.username or endpoint.password
        or endpoint.path or endpoint.query or endpoint.fragment
    ):
        raise ValueError("Cierre mensual debe compartir Ollama de facturas en el puerto 11434.")
    if raw.get("source", "graph") != "graph":
        raise ValueError("source debe ser graph: el lector por navegador se retiro.")
    boxes = load_mailboxes(raw)
    primary_mailbox(boxes)  # the first member needs a mailbox, Outlook or Gmail
    if has_graph(boxes):
        if not has_azure_client_id(raw.get("graph_client_id")):
            raise ValueError("Configura graph_client_id con el Application (client) ID de tu app de Azure.")
        if raw.setdefault("graph_authority", "consumers") not in AUTHORITIES:
            raise ValueError("graph_authority debe ser consumers o common.")
    if type(raw.get("max_messages")) is not int or not 1 <= raw["max_messages"] <= 10000:
        raise ValueError("max_messages debe estar entre 1 y 10000.")
    if not isinstance(raw.get("ollama_model"), str) or not raw["ollama_model"].strip():
        raise ValueError("Configura ollama_model.")
    parse_owners(raw.get("owners"))  # open_store already applied the same list
    return raw
