from __future__ import annotations

import secrets
import sqlite3
from datetime import datetime
from http.server import HTTPServer, ThreadingHTTPServer
from importlib.resources import files
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from shared.local_model import LocalModelError
from shared.local_panel import LocalPanelHandler
from monthly_close.rule_suggestions import CategoryModel, suggest_pending_categories, suggest_rules
from monthly_close.store import Store

# Changes that can complete or reopen a month, so its reconciliation is checked again.
# A change and the reconciliation after it are separate transactions: the page reloads to show what was kept.
DATABASE_BUSY = "La base de datos local no respondió (otra ejecución puede estar usándola). Recarga el panel y vuelve a intentarlo."
RECONCILE_FAILED = (
    "No se pudo recalcular la cobertura de los meses (la base de datos local no respondió); "
    "se recalcula con el próximo cambio o escaneo."
)
# Movements one decision by destination may name: more than a month of a busy destination.
MAX_GROUP_IDS = 2000
RECONCILE_AFTER = {"/api/decision", "/api/decision-group", "/api/failure/dismiss", "/api/card-series"}


def required_texts(raw: dict, *names: str, error: str) -> tuple:
    """The named fields of a request, all text; otherwise the request is refused."""
    values = tuple(raw.get(name) for name in names)
    if not all(isinstance(value, str) for value in values):
        raise ValueError(error)
    return values


def optional_text(raw: dict, name: str, error: str) -> str | None:
    """An optional request field: missing, or text."""
    value = raw.get(name)
    if value is not None and not isinstance(value, str):
        raise ValueError(error)
    return value


def create_server(
    store: Store, port: int = 8766, model: CategoryModel | None = None,
    merchant_aliases: dict[str, list[str]] | None = None,
) -> HTTPServer:
    """Serve the dashboard on loopback only, with the checks every local panel shares.

    `model` is the optional local Ollama client used only to suggest rules; it never writes.
    `merchant_aliases` come from the configuration and only group the merchant ranking.
    """
    token = secrets.token_urlsafe(32)
    aliases = merchant_aliases or {}

    def configured_model() -> CategoryModel:
        if model is None:
            raise ValueError("Ollama no está configurado: revisa la sección ollama de configuracion.yaml.")
        return model

    class Handler(LocalPanelHandler):
        csrf = token

        def do_GET(self) -> None:
            if not self.allowed_get():
                return
            path = self.route
            if path == "/":
                self.respond(
                    200, files("monthly_close").joinpath("dashboard.html").read_bytes(),
                    "text/html; charset=utf-8",
                )
            elif path == "/api/state":
                try:
                    state = store.state()
                except sqlite3.Error:
                    self.json_response(503, {"error": DATABASE_BUSY})
                    return
                self.json_response(200, {**state, "merchant_aliases": aliases, "csrf": token})
            else:
                self.json_response(404, {"error": "Ruta inexistente."})

        def do_POST(self) -> None:
            if not self.allowed_post():
                return
            try:
                raw = self.read_json()
                if self.route == "/api/config":
                    store.configure(raw)
                elif self.route == "/api/decision":
                    event_id, decision = required_texts(raw, "id", "decision", error="Decisión inválida.")
                    store.decide(
                        event_id, decision, optional_text(raw, "category", "Categoría inválida."),
                        currency=optional_text(raw, "currency", "Moneda inválida."),
                        exchange_rate=optional_text(raw, "exchange_rate", "Tasa inválida: debe enviarse como texto decimal."),
                    )
                elif self.route == "/api/decision-group":
                    owner, group, decision = required_texts(
                        raw, "owner", "group", "decision", error="Decisión por destino inválida.",
                    )
                    scope, remember = raw.get("scope", "pending"), raw.get("remember", False)
                    if scope not in {"pending", "all"} or type(remember) is not bool:
                        raise ValueError("Alcance de la decisión inválido.")
                    ids = raw.get("ids")
                    if ids is not None and (
                        not isinstance(ids, list) or not 0 < len(ids) <= MAX_GROUP_IDS
                        or not all(isinstance(item, str) for item in ids)
                    ):
                        raise ValueError("Movimientos de la decisión por destino inválidos.")
                    store.decide_group(
                        owner, group, decision, pending_only=scope == "pending", remember=remember, ids=ids,
                        category=optional_text(raw, "category", "Categoría inválida."),
                        exchange_rate=optional_text(raw, "exchange_rate", "Tasa inválida: debe enviarse como texto decimal."),
                    )
                elif self.route == "/api/between-owners":
                    owner, group = required_texts(raw, "owner", "group", error="Marca entre titulares inválida.")
                    remember, value = raw.get("remember", False), raw.get("value")
                    if type(remember) is not bool or type(value) is not bool:
                        raise ValueError("Marca entre titulares inválida.")
                    store.mark_between_owners(owner, group, value, remember=remember)
                elif self.route == "/api/group-rules/delete":
                    store.delete_group_rule(*required_texts(raw, "owner", "group", error="Regla de destino inválida."))
                elif self.route == "/api/rules":
                    store.add_rule(*required_texts(raw, "pattern", "category", "decision", error="Regla inválida."))
                elif self.route == "/api/rules/suggest":
                    self.json_response(200, {"suggestions": suggest_rules(store, configured_model())})
                    return
                elif self.route == "/api/category-suggestions":
                    suggestions = suggest_pending_categories(store, configured_model())
                    store.save_category_suggestions(suggestions, replace=True)
                    self.json_response(200, {"by_id": suggestions})
                    return
                elif self.route == "/api/rules/delete":
                    if type(raw.get("id")) is not int:
                        raise ValueError("Regla inválida.")
                    store.delete_rule(raw["id"])
                elif self.route == "/api/failure/dismiss":
                    store.dismiss_failure(*required_texts(raw, "message_id", error="Aviso inválido."))
                elif self.route == "/api/card-series":
                    error = "Respuesta de tarjeta inválida."
                    owner, product, suffix = required_texts(raw, "owner", "product", "suffix", error=error)
                    store.decide_card_series(owner, product, suffix, optional_text(raw, "replaces", error))
                elif self.route == "/api/coverage":
                    if raw.get("status") != "reviewed":
                        raise ValueError("Solo se permite confirmar una revisión manual.")
                    store.coverage(raw.get("month", ""), "reviewed", raw.get("note", ""))
                else:
                    self.json_response(404, {"error": "Ruta inexistente."})
                    return
            except (ValueError, TypeError, ZoneInfoNotFoundError, LocalModelError) as exc:
                self.json_response(400, {"error": str(exc)})
                return
            except sqlite3.Error:
                self.json_response(503, {"error": DATABASE_BUSY})
                return
            if self.route in RECONCILE_AFTER and not reconcile():
                # The change is already committed: say so, so the page does not report it as lost.
                self.json_response(200, {"ok": True, "warning": RECONCILE_FAILED})
                return
            self.json_response(200, {"ok": True})

    def reconcile() -> bool:
        """Check again which months a change completed or reopened; False when it could not."""
        try:
            store.update_reconciled_coverage(datetime.now(ZoneInfo(store.preferences().timezone)).date())
        except (sqlite3.Error, ValueError, ZoneInfoNotFoundError):
            return False
        return True

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.timeout = 1
    return server
