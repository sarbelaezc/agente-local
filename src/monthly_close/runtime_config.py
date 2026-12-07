"""What the monthly close reads before anything runs: its configuration, the household and its database."""
from __future__ import annotations

from pathlib import Path

from shared.config import (
    config_path, load_config, ollama_settings, runtime_view,
)
from shared.diagnosis import PLACEHOLDER_CLIENT_ID
from monthly_close.domain import Household, configure_owners, parse_owners
from monthly_close.graph_client import AUTHORITIES, CLIENT_ID
from monthly_close.mailboxes import has_graph, load_mailboxes, primary_mailbox
from monthly_close.store import Store


def has_azure_client_id(value: object) -> bool:
    """Whether the configuration holds a real Application (client) ID, not the template placeholder."""
    return isinstance(value, str) and value != PLACEHOLDER_CLIENT_ID and CLIENT_ID.fullmatch(value) is not None


# Keys of the monthly_close section; a misspelled one stops instead of being ignored.
CLOSE_KEYS = frozenset({
    "max_messages", "folder_scan_verified", "mailboxes", "owners", "merchant_aliases",
    "statement_senders", "credit_ledgers",
})


def close_view(config: dict) -> dict:
    """The monthly close's view of a configuration, refusing keys it does not know."""
    unknown = sorted(str(key) for key in set(config.get("monthly_close", {})) - CLOSE_KEYS)
    if unknown:
        raise ValueError(
            f"monthly_close no admite {', '.join(unknown)}; las claves válidas son {', '.join(sorted(CLOSE_KEYS))}."
        )
    return runtime_view(config)


def close_settings() -> dict:
    """The monthly close's view of configuracion.yaml, without validating its values yet."""
    return close_view(load_config())


def load_household() -> Household:
    """Household members of the configuration; one generic member when it does not exist yet.

    Read before anything else, even by the panel, because the database is migrated to
    these keys when it opens. An invalid list stops everything.
    """
    if not config_path().is_file():  # the panel still opens to answer step zero
        return parse_owners(None)
    return parse_owners(close_settings().get("owners"))


MAX_ALIAS_NAMES = 200
MAX_ALIAS_TEXTS = 20
MAX_ALIAS_LENGTH = 80


def parse_merchant_aliases(raw: object) -> dict[str, list[str]]:
    """Names that group the ways a merchant is written in the notices, for the panel's ranking.

    ``{"Uber": ["UBER"], ...}``: a merchant whose text contains one of the texts (in any
    case) is shown under that name. They are personal, so they live only in the local
    configuration.
    """
    if raw is None:
        return {}
    error = (
        "merchant_aliases debe ser una sección {Nombre: [TEXTO DEL AVISO, ...]} con "
        f"hasta {MAX_ALIAS_NAMES} nombres, {MAX_ALIAS_TEXTS} textos por nombre y {MAX_ALIAS_LENGTH} caracteres."
    )
    if not isinstance(raw, dict) or len(raw) > MAX_ALIAS_NAMES:
        raise ValueError(error)
    aliases = {}
    for name, texts in raw.items():
        if (
            not isinstance(name, str) or not name.strip() or len(name) > MAX_ALIAS_LENGTH
            or not isinstance(texts, list) or not 1 <= len(texts) <= MAX_ALIAS_TEXTS
            or not all(isinstance(text, str) and text.strip() and len(text) <= MAX_ALIAS_LENGTH for text in texts)
        ):
            raise ValueError(error)
        aliases[name.strip()] = [text.strip().upper() for text in texts]
    return aliases


def load_merchant_aliases() -> dict[str, list[str]]:
    """The merchant names of the configuration; none when it does not exist yet."""
    if not config_path().is_file():
        return {}
    return parse_merchant_aliases(close_settings().get("merchant_aliases"))


def open_store(data_dir: Path) -> Store:
    """The close's database with the configured household, migrated to its keys if needed."""
    household = load_household()
    configure_owners(household.owners)
    return Store(data_dir / "close.sqlite3", household.previous_keys)


def runtime() -> dict:
    """The validated monthly close settings, with the shared Ollama and Azure app."""
    config = load_config()
    raw = close_view(config)
    raw["ollama_url"], raw["ollama_model"] = ollama_settings(config)
    boxes = load_mailboxes(raw)
    primary_mailbox(boxes)  # the first member needs a mailbox, Outlook or Gmail
    if has_graph(boxes):
        if not has_azure_client_id(raw.get("graph_client_id")):
            raise ValueError("Configura microsoft.client_id con el Application (client) ID de tu app de Azure.")
        if raw.setdefault("graph_authority", "consumers") not in AUTHORITIES:
            raise ValueError("microsoft.authority debe ser consumers o common.")
    if type(raw.get("max_messages")) is not int or not 1 <= raw["max_messages"] <= 10000:
        raise ValueError("monthly_close.max_messages debe estar entre 1 y 10000.")
    parse_owners(raw.get("owners"))  # open_store already applied the same list
    return raw
