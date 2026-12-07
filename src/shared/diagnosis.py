"""What a feature's configuration still lacks: one finding, its next step and the guide section."""
from __future__ import annotations

from dataclasses import dataclass

import httpx

from shared.local_model import validate_local_url

# Value the Azure app template ships with; it never identifies a real app.
PLACEHOLDER_CLIENT_ID = "00000000-0000-0000-0000-000000000000"


@dataclass(frozen=True)
class Missing:
    """The first thing a configuration lacks, with what to do and where the guide explains it."""

    what: str
    next_step: str
    anchor: str

    @property
    def message(self) -> str:
        return f"Falta {self.what}. Siguiente paso: {self.next_step} (docs/configuracion.md#{self.anchor})"


def model_name(name: str) -> str:
    """Ollama lists a model pulled without a tag as name:latest."""
    return name if ":" in name else f"{name}:latest"


def ollama_has_model(url: str, model: str, http: httpx.Client | None = None) -> bool | None:
    """Whether the local Ollama lists the model; None when it does not answer.

    Only a local address is ever contacted.
    """
    endpoint = validate_local_url(url)
    client = http or httpx.Client(timeout=5, trust_env=False)
    try:
        response = client.get(endpoint + "/api/tags")
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    finally:
        if http is None:
            client.close()
    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, list):
        return False
    wanted = model_name(model)
    return any(
        isinstance(item, dict) and isinstance(item.get("name"), str) and model_name(item["name"]) == wanted
        for item in models
    )
