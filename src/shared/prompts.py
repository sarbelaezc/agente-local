from __future__ import annotations

from functools import cache
from importlib import resources


class PromptFileError(RuntimeError):
    """A model prompt file is missing, unreadable or empty."""


@cache
def load_prompt(package: str, name: str) -> str:
    """Return the prompt stored in `<package>/prompts/<name>` as UTF-8 text.

    Line endings are normalized to "\n" and one final newline is dropped, so an
    editor that adds it does not change what the model receives. An empty or
    missing file stops the run: the model never gets an empty prompt.
    """
    path = resources.files(package).joinpath("prompts", name)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PromptFileError(f"No se pudo leer el prompt {package}/prompts/{name}: {exc}") from exc
    text = text.replace("\r\n", "\n").removesuffix("\n")
    if not text.strip():
        raise PromptFileError(f"El prompt {package}/prompts/{name} está vacío.")
    return text
