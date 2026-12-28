from __future__ import annotations

import json
import os
import re
import socket
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import httpx
from playwright.sync_api import expect

from builders import movement
from tests.page_checks import assert_readable, in_both_themes
from monthly_close.domain import MODEL_DOUBT_NOTE
from monthly_close.store import Store


def test_idle_browser_connection_does_not_block_dashboard(tmp_path, start_panel):
    url = start_panel(Store(tmp_path / "idle.sqlite3"))
    idle = socket.create_connection(("127.0.0.1", urlsplit(url).port), timeout=10)
    try:
        with httpx.Client(timeout=10, trust_env=False) as client:
            response = client.get(url + "/")
        assert response.status_code == 200
        assert "<title>Cierre mensual" in response.text
    finally:
        idle.close()


@pytest.fixture
def dashboard(make_store, start_panel, new_page):
    store = make_store("dashboard.sqlite3")
    month = date.today().strftime("%Y-%m")
    for index, (decision, amount) in enumerate([(None, 50002), ("personal", 120056), ("family", 30001)]):
        store.import_message(str(index), [{
            "id": str(index), "message_id": str(index), "day": month + "-05",
            "merchant": "<img src=x onerror=alert(1)> Tienda", "account": "Tarjeta A",
            "amount_minor": amount, "currency": "COP", "category": "Compras",
            "kind": "purchase", "decision": decision, "reason": "Revisar movimiento.",
        }])
    store.coverage(month, "partial", "Datos sinteticos, sin correo real.")
    url = start_panel(store)
    page = new_page(viewport={"width": 1440, "height": 1000})
    # With the whole suite in parallel the machine can stall every process for up to ~3 s;
    # 10 s still ends a real hang quickly without failing on those stalls.
    page.set_default_timeout(10_000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url)
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    yield page, store, month, errors
    # Every panel test also proves the page raised no JavaScript error.
    assert not errors, f"Errores de JavaScript en el panel: {errors}"


def test_dashboard_renders_without_scripts_from_untrusted_text(dashboard):
    page, _, _, _ = dashboard
    assert page.get_by_role("tab", name="Mes", exact=True).count() == 1
    assert page.get_by_role("tab", name=re.compile("A.o")).count() == 1
    assert page.locator("img").count() == 0
    assert page.locator("script[src], link[rel=stylesheet]").count() == 0
    text = page.locator("#month-metrics").inner_text()
    # Four-digit amounts are grouped like any other.
    assert re.search(r"\b1\.200,56", text), text
    assert "300,01" in text
    assert "500,02" in text


def test_extraction_review_is_visible_across_currencies_and_renders_only_text(dashboard):
    page, store, month, _ = dashboard
    store.record_extraction_failure(
        "blocked", "avisos@example.test", "<img src=x onerror=alert(1)> Aviso bloqueado",
        month + "-06T12:00:00-05:00", month + "-06", "dinero / banco", "merchant",
    )
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    assert "1 aviso sin extraer" in page.locator("#extraction-warning").inner_text()
    page.locator("#tab-decisions").click()
    review = page.locator("#extraction-review")
    assert review.is_visible()
    assert "Aviso bloqueado" in review.inner_text()
    assert "avisos@example.test" in review.inner_text()
    assert "dinero / banco" in review.inner_text()
    # The notice text never becomes markup, and the only action is to discard it.
    assert review.locator("img").count() == 0
    assert review.locator("button").all_inner_texts() == ["Descartar aviso"]
    store.import_message("blocked", [])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    assert not page.locator("#extraction-warning").is_visible()


def test_queued_notice_can_be_discarded_from_the_panel(dashboard):
    page, store, month, _ = dashboard
    store.record_extraction_failure(
        "informative", "avisos@example.test", "Aviso informativo",
        month + "-06T12:00:00-05:00", month + "-06", "dinero / banco", "amount_text",
    )
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.locator("#tab-decisions").click()
    review = page.locator("#extraction-review")
    assert "El monto que propuso Ollama no aparece en el aviso" in review.inner_text()
    assert "12:00" in review.inner_text()  # the time, to find it among the same day's alerts
    # The queue and the movements to decide never overlap: the queue ends before the list starts.
    expect(page.locator("#pending-heading")).to_be_visible()
    queue_box = review.bounding_box()
    list_box = page.locator("#pending-list").bounding_box()
    assert queue_box["y"] + queue_box["height"] < list_box["y"]
    # Cancelling the confirmation keeps the notice in the queue.
    asked = []
    page.once("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))
    review.get_by_role("button", name=re.compile("Descartar")).click()
    assert "Aviso informativo" in asked[0]
    assert len(store.state()["extraction_failures"]) == 1
    page.once("dialog", lambda dialog: dialog.accept())
    with page.expect_response(lambda response: response.url.endswith("/api/failure/dismiss")) as saved:
        review.get_by_role("button", name=re.compile("Descartar")).click()
    assert saved.value.status == 200
    review.wait_for(state="hidden")
    assert store.state()["extraction_failures"] == []
    assert store.seen("informative")


def test_decision_persists_and_updates_totals(dashboard):
    page, store, _, _ = dashboard
    page.get_by_role("tab", name=re.compile("Decisi")).click()
    button = page.get_by_role("button", name="Gasto personal", exact=True).first
    assert button.count(), page.locator("#panel-decisions").inner_text()[:3000]
    with page.expect_response(
        lambda response: response.url.endswith("/api/decision") and response.request.method == "POST"
    ) as saved:
        button.click()
    assert saved.value.status == 200, saved.value.text()
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    assert store.state()["transactions"][0]["decision"] == "personal"
    assert re.search(r"\b1[.\s]?700,58", page.locator("#month-metrics").inner_text())


def test_counting_a_possible_duplicate_whose_twin_counts_asks_first(dashboard):
    """Movement 2 already counts as family; its possible duplicate must not silently count too."""
    page, store, month, _ = dashboard
    store.import_message("dup", [movement(
        "dup", "TIENDA DUPLICADA", message_id="dup", day=f"{month}-05", amount_minor=30001,
        note="Posible duplicado de 1 movimientos importados con el mismo valor",
    )])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.get_by_role("tab", name=re.compile("Decisi")).click()
    card = page.locator("#panel-decisions .decision-card").filter(has_text="TIENDA DUPLICADA")
    asked = []
    page.on("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))
    card.get_by_role("button", name="Familiar", exact=True).first.click()
    assert len(asked) == 1 and asked[0].startswith("Posible duplicado: ya cuenta un movimiento del")
    assert "se contaría dos veces" in asked[0] and "«Familiar»" in asked[0]
    assert {row["id"]: row["decision"] for row in store.state()["transactions"]}["dup"] is None
    # «No cuenta» is the answer for the same money, so it is saved without asking.
    with page.expect_response(lambda response: response.url.endswith("/api/decision")) as saved:
        card.get_by_role("button", name="No cuenta", exact=True).first.click()
    assert saved.value.status == 200 and len(asked) == 1
    assert {row["id"]: row["decision"] for row in store.state()["transactions"]}["dup"] == "exclude"


def test_a_destination_decision_that_would_count_a_duplicate_twice_asks_first(dashboard):
    page, store, month, _ = dashboard
    for identifier, amount in (("dup-a", 30001), ("dup-b", 777)):
        store.import_message(identifier, [movement(
            identifier, "TIENDA DUPLICADA", message_id=identifier, day=f"{month}-05", amount_minor=amount,
            note="Posible duplicado de 1 movimientos importados con el mismo valor",
        )])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.get_by_role("tab", name=re.compile("Decisi")).click()
    card = page.locator("#panel-decisions .group-card").filter(has_text="TIENDA DUPLICADA")
    asked = []
    page.on("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))
    card.get_by_role("button", name=re.compile("^Gasto personal")).first.click()
    assert len(asked) == 1 and "se contaría dos veces" in asked[0]
    assert {row["id"]: row["decision"] for row in store.state()["transactions"]}["dup-a"] is None


def test_decision_card_shows_the_hour_next_to_the_date(dashboard):
    page, store, month, _ = dashboard
    store.import_message("m-hour", [movement("hour", "TIENDA CON HORA", message_id="m-hour", day=f"{month}-05", time="10:32")])
    page.reload()
    page.get_by_role("tab", name=re.compile("Decisi")).click()
    card = page.locator("#panel-decisions .decision-card").filter(has_text="TIENDA CON HORA")
    expect(card.locator(".decision-meta > span").first).to_have_text(re.compile(r"^5 \w+\.? \d{4} · 10:32$"))
    expect(card.locator("p.hint").filter(has_text="Hora")).to_have_count(0)
    # The month's category detail shows the same date and hour.
    page.get_by_role("tab", name="Mes").click()
    detail = page.locator('#category-details details[data-category="Compras"]')
    detail.locator("summary").click()
    expect(detail.locator('button.detail-row[data-tx-id="hour"]')).to_contain_text(re.compile(r"5 \w+\.? \d{4} · 10:32 · TIENDA CON HORA"))


# Every text starts in uppercase, chart axes and the calendar's weekday header included.
VISIBLE_TEXTS = """() => {
  const texts = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode;
    const parent = node.parentElement;
    const text = node.textContent.trim();
    // A text right after a figure or a separator in the same element continues its sentence.
    const before = node.previousSibling ? (node.previousSibling.textContent || "").trim() : "";
    if (text && parent && parent.getClientRects().length && !before) texts.push(text);
  }
  document.querySelectorAll("[aria-label],[title],[placeholder],[data-tip]").forEach(element => {
    for (const name of ["aria-label", "title", "placeholder", "data-tip"]) {
      const value = (element.getAttribute(name) || "").trim();
      if (value) texts.push(value);
    }
  });
  return texts;
}"""


def test_every_text_of_the_panel_starts_in_uppercase(dashboard):
    page, store, month, _ = dashboard
    day = month + "-07"
    store.import_message("x", [
        movement("inc", "EMPRESA", message_id="x", day=day, kind="income", category="Otros ingresos", time="09:00"),
        movement("card", "Pago tarjeta", message_id="x", day=day, kind="card_payment", category="Pago de tarjeta"),
        movement("own-card", "tarjeta de credito *5678", message_id="x", day=day, kind="card_payment",
                 category="Pago de tarjeta", decision="exclude"),
        movement("inv", "FONDO", message_id="x", day=day, kind="investment"),
        movement("wd", "FONDO RETIRO", message_id="x", day=day, kind="unknown", group_key="fd:ab12"),
        movement("usd", "AMAZON", message_id="x", day=day, currency="USD"),
        movement("tr1", "PERSONA", message_id="x", day=day, kind="transfer", group_key="tr:1234"),
        movement("tr2", "PERSONA", message_id="x", day=month + "-08", kind="transfer", group_key="tr:1234"),
        movement("loan", "Cuota credito", message_id="x", day=day, kind="loan"),
    ], owner="titular2")
    store.decide("inc", "income", "Otros ingresos")
    store.decide("inv", "investment")
    store.decide("wd", "investment_withdrawal")
    store.decide("card", "third_party_payment")
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    lowercase = set()
    for owner in ["hogar", "titular1", "titular2"]:
        page.locator(f'[data-owner="{owner}"]').first.click()
        for tab in ["month", "year", "decisions"]:
            page.locator("#tab-" + tab).click()
            page.evaluate("() => document.querySelectorAll('details').forEach(detail => { detail.open = true; })")
            lowercase.update(
                text for text in page.evaluate(VISIBLE_TEXTS)
                if text[0].islower()
            )
    assert not lowercase, sorted(lowercase)
    # A card payment is named by its digits, which stay visible in the bar's name.
    page.locator('[data-owner="hogar"]').first.click()
    page.locator("#tab-month").click()
    expect(page.locator("#card-payment-ranking .bar-name")).to_have_text(["Tarjeta *5678 · 1"])


def test_usd_decision_requires_manual_rate_and_updates_cop_reports(dashboard):
    page, store, month, _ = dashboard
    store.import_message("usd", [{
        "id": "usd", "message_id": "usd", "day": month + "-06",
        "merchant": "AMAZON MKTPLACE", "account": "Tarjeta A",
        "amount_minor": 1234, "currency": "USD", "category": "Compras",
        "kind": "purchase", "decision": None, "reason": "Aviso USD.",
    }])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.locator("#tab-decisions").click()
    card = page.locator("#pending-list .decision-card").filter(has_text="AMAZON MKTPLACE")
    assert "USD" in card.inner_text()
    with page.expect_response(lambda response: response.url.endswith("/api/decision")) as saved:
        card.get_by_role("button", name="Gasto personal", exact=True).click()
    assert saved.value.status == 400
    assert next(t for t in store.state()["transactions"] if t["id"] == "usd")["decision"] is None
    card.get_by_label(re.compile("Tasa estimada COP por USD")).fill("4200,50")
    with page.expect_response(lambda response: response.url.endswith("/api/decision")) as saved:
        card.get_by_role("button", name="Gasto personal", exact=True).click()
    assert saved.value.status == 200
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    # Existing COP expenses (1500.57) plus the USD estimate (51834.17).
    assert re.search(r"\b53[.\s]?334,74", page.locator("#month-metrics").inner_text())
    page.locator("#tab-year").click()
    assert re.search(r"\b53[.\s]?334,74", page.locator("#year-metrics").inner_text())
    page.locator("#tab-decisions").click()
    page.locator("#decision-history > summary").click()
    history = page.locator("#history-list .decision-card").filter(has_text="AMAZON MKTPLACE")
    assert "12,34" in history.inner_text()
    assert re.search(r"51[.\s]?834,17", history.inner_text())
    assert history.get_by_label(re.compile("Tasa estimada COP por USD")).input_value() == "4200.50"


def test_what_the_model_read_as_no_expense_waits_with_its_note_and_every_option(dashboard):
    page, store, month, _ = dashboard
    store.import_message("doubt", [movement(
        "doubt", "PAGO DUDOSO", message_id="doubt", day=f"{month}-07", kind="unknown", note=MODEL_DOUBT_NOTE,
    )])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.get_by_role("tab", name=re.compile("Decisi")).click()
    card = page.locator("#pending-list .decision-card").filter(has_text="PAGO DUDOSO")
    assert MODEL_DOUBT_NOTE in card.inner_text()
    for option in ("Gasto personal", "No cuenta"):
        expect(card.get_by_role("button", name=option, exact=True)).to_be_visible()
    with page.expect_response(lambda response: response.url.endswith("/api/decision")):
        card.get_by_role("button", name="Abono de tercero", exact=True).click()
    assert {row["id"]: row["decision"] for row in store.state()["transactions"]}["doubt"] == "third_party_payment"


def test_a_copied_third_party_payment_asks_first_and_the_between_mark_says_it_does_not_decide(dashboard):
    page, store, month, _ = dashboard
    paid = {"day": f"{month}-07", "amount_minor": 4300, "kind": "card_payment", "category": "Pago de tarjeta"}
    store.import_message("paid", [movement("paid", "ABONO CONTADO", message_id="paid", **paid)])
    store.decide("paid", "third_party_payment")
    store.import_message("copy", [movement(
        "copy", "ABONO COPIADO", message_id="copy", note="Posible duplicado de 1 movimiento importado", **paid,
    )])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.get_by_role("tab", name=re.compile("Decisi")).click()
    card = page.locator("#pending-list .decision-card").filter(has_text="ABONO COPIADO")
    asked = []
    page.on("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))
    card.get_by_role("button", name="Abono de tercero", exact=True).click()
    assert len(asked) == 1 and "se contaría dos veces" in asked[0]
    with page.expect_response(lambda response: response.url.endswith("/api/between-owners")):
        card.get_by_role("button", name="Entre titulares", exact=True).click()
    expect(page.locator("body")).to_contain_text("La marca no lo decide: elige también una decisión.")
    row = next(row for row in store.state()["transactions"] if row["id"] == "copy")
    assert (row["between_owners"], row["decision"]) == (1, None)


def test_year_tab_lists_frequent_merchants_of_the_year(dashboard):
    page, store, month, _ = dashboard
    year = month[:4]
    other = f"{year}-01" if month != f"{year}-01" else f"{year}-02"
    store.import_message("y1", [movement("y1", "FERRETERIA DEL ANO", message_id="y1", day=f"{other}-10",
                                         amount_minor=900000, decision="personal")])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.locator("#tab-year").click()
    ranking = page.locator("#year-merchant-ranking")
    # The decided movements of every month count; the pending one of the fixture does not.
    expect(ranking).to_contain_text("FERRETERIA DEL ANO · 1")
    assert ranking.inner_text().count(" · ") == 2  # the fixture's merchant and the new one
    for letter in "ABCDEFGHIJ":
        store.import_message(letter, [movement(letter, f"COMERCIO {letter * 3}", message_id=letter, day=f"{other}-11",
                                               amount_minor=800000, decision="personal")])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.locator("#tab-year").click()
    expect(ranking).to_contain_text("COMERCIO III")
    assert ranking.inner_text().count(" · ") == 10


def test_grouped_usd_purchases_show_dollars_not_zero_cop(dashboard):
    page, store, month, _ = dashboard
    for number, amount in (("1", 1000), ("2", 2500)):
        store.import_message(f"usd-group-{number}", [{
            "id": f"usd-group-{number}", "message_id": f"usd-group-{number}", "day": f"{month}-0{number}",
            "merchant": "OPENAI CHATGPT", "account": "Tarjeta A",
            "amount_minor": amount, "currency": "USD", "category": "Compras",
            "kind": "purchase", "decision": None, "reason": "Aviso USD.",
        }])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.locator("#tab-decisions").click()
    card = page.locator("#pending-list .group-card").filter(has_text="OPENAI CHATGPT")
    amount = card.locator(".group-amount").inner_text()
    assert "35,00" in amount and "US$" in amount
    assert "0,00" not in amount.replace("35,00", "")


def test_legacy_cop_record_can_be_corrected_to_usd_only_on_decision(dashboard):
    page, store, _, _ = dashboard
    page.locator("#tab-decisions").click()
    card = page.locator("#pending-list .decision-card").first
    card.get_by_text("Corregir moneda").click()  # folded away: rarely needed
    card.get_by_label("Moneda original del aviso", exact=True).select_option("USD")
    assert store.state()["transactions"][0]["currency"] == "COP"
    card.get_by_label(re.compile("Tasa estimada COP por USD")).fill("4000")
    with page.expect_response(lambda response: response.url.endswith("/api/decision")) as saved:
        card.get_by_role("button", name="Familiar", exact=True).click()
    assert saved.value.status == 200
    row = next(tx for tx in store.state()["transactions"] if tx["id"] == "0")
    assert row["currency"] == "USD"
    assert row["amount_minor"] == 50002
    assert row["cop_amount_minor"] == 200008000


def test_stale_backend_cannot_silently_ignore_exchange_fields(dashboard):
    page, _, _, _ = dashboard

    def stale_state(route):
        response = route.fetch()
        data = response.json()
        for tx in data["transactions"]:
            tx.pop("exchange_rate")
            tx.pop("cop_amount_minor")
        route.fulfill(response=response, json=data)

    page.route("**/api/state", stale_state)
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    assert "Reinicia el servidor" in page.locator("body").inner_text()
    assert not page.locator("#dashboard-area").is_visible()


def test_investment_choice_updates_separate_month_year_totals_and_history(dashboard):
    page, store, month, _ = dashboard
    page.get_by_role("tab", name=re.compile("Decisi")).click()
    with page.expect_response(
        lambda response: response.url.endswith("/api/decision") and response.request.method == "POST"
    ) as saved:
        page.locator("#pending-list").get_by_role("button", name="Inversión", exact=True).click()
    assert saved.value.status == 200
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    row = next(tx for tx in store.state()["transactions"] if tx["id"] == "0")
    assert row["decision"] == "investment"
    assert row["category"] == "Inversiones"
    metric = page.locator("#month-metrics .metric").filter(has_text="Inversiones")
    assert "500,02" in metric.inner_text()
    total = page.locator("#month-metrics .metric").filter(has_text="Total decidido").inner_text()
    assert re.search(r"\b1[.\s]?500,57", total)
    assert "inversiones 500.02" in store.summary(month)
    investment_detail = page.locator("#category-details summary").filter(has_text="Inversiones")
    assert "500,02" in investment_detail.inner_text()
    assert "en inversiones" in investment_detail.inner_text()
    page.locator("#tab-year").click()
    assert "500,02" in page.locator("#year-metrics").inner_text()
    assert page.get_by_role("columnheader", name="Inversiones", exact=True).count() == 1
    assert "Inversiones" not in page.locator("#year-category-legend").inner_text()
    page.get_by_role("tab", name=re.compile("Decisi")).click()
    assert page.locator("#pending-list .decision-card").count() == 0
    assert page.locator('#history-list button[aria-pressed="true"]').filter(
        has_text="Inversión",
    ).count() == 1


def test_dashboard_mobile_and_desktop_screenshots(dashboard, tmp_path):
    page, _, _, _ = dashboard
    output = Path(os.environ.get("MONTHLY_CLOSE_SCREENSHOTS", str(tmp_path)))
    output.mkdir(parents=True, exist_ok=True)
    for width, label in [(1440, "desktop"), (390, "mobile"), (320, "narrow")]:
        page.set_viewport_size({"width": width, "height": 1000})
        for index, tab in enumerate(["month", "year", "decisions"]):
            page.locator("#tab-" + tab).click()
            assert page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            ), f"Desbordamiento horizontal en {label}/{tab}"
            page.screenshot(path=str(output / f"{label}-{index}.png"), full_page=True)
    page.get_by_role("button", name=re.compile("tema", re.I)).click()
    page.locator("#tab-month").click()
    page.screenshot(path=str(output / "mobile-dark.png"), full_page=True)


def test_phone_controls_are_easy_to_tap_and_the_year_table_note_fits(dashboard):
    page, _, _, _ = dashboard
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator("#tab-decisions").click()
    # Every visible control is at least 44 px tall (checkboxes sit in a 44 px label row), and
    # text fields use 16 px so a phone does not zoom in while typing.
    sizes = page.evaluate("""() => [...document.querySelectorAll(
        '#main-content button, #main-content select, #main-content input:not([type=checkbox]), #main-content summary, .top-actions button, .check-line'
      )].filter(e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden').map(e => ({
        name: (e.textContent || e.getAttribute('aria-label') || e.id).trim().slice(0, 30),
        height: e.getBoundingClientRect().height,
        font: e.matches('select, input') ? parseFloat(getComputedStyle(e).fontSize) : 16,
      }))""")
    assert sizes
    # Layout works in 1/64 px, so a 44 px control can measure 43.9998: compare to the hundredth.
    assert [item for item in sizes if round(item["height"], 2) < 44 or item["font"] < 16] == []
    page.locator("#tab-year").click()
    note = page.locator("#year-table .table-note")
    expect(note).to_be_visible()
    box, screen = note.bounding_box(), page.viewport_size
    assert box["x"] >= 0 and box["x"] + box["width"] <= screen["width"]


def test_safety_note_can_be_closed_and_stays_closed_in_this_browser(dashboard):
    page, _, _, _ = dashboard
    note = page.locator("#safety-note")
    expect(note).to_be_visible()
    expect(note).to_contain_text("No introduzcas credenciales")
    note.get_by_role("button", name=re.compile("^Cerrar este aviso")).click()
    expect(note).to_be_hidden()
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    expect(note).to_be_hidden()


def test_a_movement_of_the_category_detail_can_be_changed_in_place(dashboard):
    page, store, _, _ = dashboard
    detail = page.locator('#category-details details[data-category="Compras"]')
    detail.locator("summary").click()
    row = detail.locator("button.detail-row").filter(has_text="Personal")
    expect(row).to_have_attribute("aria-expanded", "false")
    row.click()
    expect(row).to_have_attribute("aria-expanded", "true")
    editor = detail.locator(".detail-editor .decision-card")
    expect(editor).to_have_count(1)
    with page.expect_response(lambda response: response.url.endswith("/api/decision")) as saved:
        editor.get_by_role("button", name="Familiar", exact=True).click()
    assert saved.value.status == 200
    assert next(tx for tx in store.state()["transactions"] if tx["id"] == "1")["decision"] == "family"
    # After the save the card closes, and the category stays open with the focus on that movement.
    expect(detail).to_have_attribute("open", "")
    expect(detail.locator(".detail-editor .decision-card")).to_have_count(0)
    saved_row = detail.locator('button.detail-row[data-tx-id="1"]')
    expect(saved_row).to_be_focused()
    expect(saved_row).to_contain_text("Familiar")
    expect(saved_row).to_have_attribute("aria-expanded", "false")

    # Only one movement is open at a time.
    rows = detail.locator("button.detail-row")
    rows.nth(0).click()
    rows.nth(1).click()
    expect(detail.locator(".detail-editor .decision-card")).to_have_count(1)
    expect(rows.nth(0)).to_have_attribute("aria-expanded", "false")
    expect(rows.nth(1)).to_have_attribute("aria-expanded", "true")

    # A movement saved into another category is followed there.
    moved = detail.locator('button.detail-row[data-tx-id="1"]')
    if moved.get_attribute("aria-expanded") != "true":
        moved.click()
    card = detail.locator(".detail-editor .decision-card")
    card.get_by_label(re.compile("^Categoría para")).select_option("Transporte")
    card.get_by_role("button", name="Familiar", exact=True).click()
    target = page.locator('#category-details details[data-category="Transporte"]')
    expect(target).to_have_attribute("open", "")
    expect(target.locator('button.detail-row[data-tx-id="1"]')).to_be_focused()
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM audit WHERE target='1' AND action LIKE 'decision%'").fetchone()[0] >= 1


def test_owner_switch_and_tabs_stay_at_the_top_while_scrolling(dashboard):
    page, _, _, _ = dashboard
    page.set_viewport_size({"width": 390, "height": 700})
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    for locator in (page.locator("#owner-switch"), page.locator(".tabs")):
        box = locator.bounding_box()
        assert box is not None and 0 <= box["y"] < 140


def test_amounts_are_always_in_the_close_currency_without_a_currency_selector(dashboard):
    page, store, month, _ = dashboard
    # Dollars with a rate count in pesos; an old link asking for USD still shows pesos.
    store.import_message("usd", [{
        "id": "usd", "message_id": "usd", "day": month + "-07", "merchant": "TIENDA EN DOLARES",
        "account": "Tarjeta A", "amount_minor": 1000, "currency": "USD", "category": "Compras",
        "kind": "purchase", "decision": None, "reason": "Revisar.",
    }])
    store.decide("usd", "personal", exchange_rate="4000")
    page.goto(f"{page.url.split('?')[0]}?month={month}&currency=USD")
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    expect(page.locator("#currency-select")).to_have_count(0)
    assert "COP" in page.locator("#month-metrics").inner_text()
    assert "currency" not in page.evaluate("Object.fromEntries(new URLSearchParams(location.search))")
    compras = page.locator('#category-details details[data-category="Compras"]')
    compras.locator("summary").click()
    row = compras.locator("button.detail-row").filter(has_text="TIENDA EN DOLARES")
    expect(row).to_contain_text(re.compile(r"40[.\s]?000,00"))
    # Its card edits the stored movement: in dollars, with its rate, and saving keeps both.
    row.click()
    card = compras.locator(".detail-editor .decision-card")
    expect(card.get_by_label("Moneda original del aviso", exact=True)).to_have_value("USD")
    expect(card.locator('input[name="exchange_rate"]')).to_have_value("4000")
    card.get_by_role("button", name="Familiar", exact=True).click()
    expect(compras.locator(".detail-editor .decision-card")).to_have_count(0)
    saved = next(tx for tx in store.state()["transactions"] if tx["id"] == "usd")
    assert (saved["currency"], saved["exchange_rate"], saved["decision"]) == ("USD", "4000", "family")


def test_dashboard_links_reopen_selected_view_and_keyboard_can_skip_to_content(dashboard):
    page, _, month, _ = dashboard
    page.goto(f"{page.url.split('?')[0]}?tab=year&month={month}&year={month[:4]}&currency=COP")
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.keyboard.press("Tab")
    skip_link = page.locator(".skip-link")
    assert skip_link.get_attribute("href") == "#main-content"
    assert skip_link.evaluate("element => getComputedStyle(element).transform === 'matrix(1, 0, 0, 1, 0, 0)'")

    assert page.locator("#tab-year").get_attribute("aria-selected") == "true"
    assert page.locator("#year-select").input_value() == month[:4]

    params = page.evaluate("Object.fromEntries(new URLSearchParams(location.search))")
    assert params == {"tab": "year", "month": month, "year": month[:4], "owner": "hogar"}
    page.locator("#tab-decisions").click()
    assert page.evaluate("new URLSearchParams(location.search).get('tab')") == "decisions"


def test_decision_lists_only_render_fifty_cards_at_a_time(dashboard):
    page, store, _, _ = dashboard
    original = next(tx for tx in store.state()["transactions"] if tx["id"] == "1")
    for index in range(51):
        event_id = f"pending-{index}"
        store.import_message(event_id, [{
            **original, "id": event_id, "message_id": event_id, "decision": None,
            "merchant": f"Tienda {index}",  # one destination per movement
        }])

    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.locator("#tab-decisions").click()
    pending = page.locator("#pending-list .decision-card")
    assert pending.count() == 50
    page.get_by_role("button", name="Mostrar 2 destinos pendientes más").click()
    assert pending.count() == 52


def test_legacy_cash_withdrawal_updates_cumulative_personal_total(dashboard):
    page, store, _, _ = dashboard
    store.decide("0", "cash_withdrawal")
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    text = page.locator("#cumulative-chart .legend-row").inner_text()
    assert re.search(r"Personal\s+1[.\s]?700,58", text), text
    assert "Familiar 300,01" in text


@pytest.mark.parametrize("configured", [True, False])
def test_failed_state_load_can_be_retried(dashboard, configured):
    page, store, _, _ = dashboard
    if not configured:
        with store.connect() as db:
            db.execute("DELETE FROM settings")
    page.route("**/api/state", lambda route: route.abort())
    page.reload()
    page.locator("#load-error").wait_for(state="visible")
    retry = page.get_by_role("button", name="Actualizar", exact=True)
    assert retry.is_visible()
    page.unroute("**/api/state")
    retry.click()
    page.locator("#dashboard-area" if configured else "#setup-area").wait_for(state="visible")
    assert page.locator("#load-error").is_hidden()


def test_saving_blocks_duplicate_decisions_and_recovers_after_error(dashboard):
    page, store, _, _ = dashboard
    requests = []
    page.route("**/api/decision", lambda route: requests.append(route))
    page.locator("#tab-decisions").click()
    button = page.locator("#pending-list").get_by_role("button", name="Gasto personal", exact=True)
    button.evaluate("""button => {
        button.click();
        button.dispatchEvent(new MouseEvent("click", {bubbles: true}));
    }""")
    page.wait_for_function("() => document.querySelector('#refresh-button').disabled")
    assert len(requests) == 1
    assert page.locator(
        "button:not(#theme-toggle):enabled, input:enabled, select:enabled, textarea:enabled"
    ).count() == 0
    requests[0].fulfill(status=500, json={"error": "Fallo simulado."})
    page.wait_for_function("() => !document.querySelector('#refresh-button').disabled")
    assert "Fallo simulado" in page.locator("#global-message").inner_text()
    assert next(tx for tx in store.state()["transactions"] if tx["id"] == "0")["decision"] is None
    assert button.is_enabled()


def test_save_and_error_messages_float_in_view_wherever_the_page_is_scrolled(dashboard):
    page, store, month, _ = dashboard
    store.import_message("otra", [{
        "id": "otra", "message_id": "otra", "day": month + "-06", "merchant": "OTRA TIENDA",
        "account": "Tarjeta A", "amount_minor": 1000, "currency": "COP", "category": "Compras",
        "kind": "purchase", "decision": None, "reason": "Revisar.",
    }])
    page.set_viewport_size({"width": 390, "height": 600})
    page.clock.install()
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.locator("#tab-decisions").click()
    button = page.locator("#pending-list").get_by_role("button", name="Gasto personal", exact=True).first
    button.scroll_into_view_if_needed()
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")

    def in_view(locator) -> bool:
        box = locator.bounding_box()
        return box is not None and 0 <= box["y"] and box["y"] + box["height"] <= 600

    button.click()
    message = page.locator("#global-message")
    expect(message).to_contain_text("Decisión guardada.")
    assert in_view(message)
    # A confirmation goes away by itself.
    page.clock.run_for(5000)
    expect(message).to_be_hidden()

    # An error stays until it is closed.
    page.route("**/api/decision", lambda route: route.fulfill(status=500, json={"error": "Fallo simulado."}))
    page.locator("#pending-list").get_by_role("button", name="Familiar", exact=True).first.click()
    expect(message).to_contain_text("Fallo simulado")
    page.clock.run_for(10000)
    expect(message).to_be_visible()
    assert in_view(message)
    message.get_by_role("button", name="Cerrar mensaje").click()
    expect(message).to_be_hidden()


def test_category_chart_uses_unique_consistent_colors_for_every_category(dashboard, categories):
    page, store, month, _ = dashboard
    original = next(tx for tx in store.state()["transactions"] if tx["id"] == "1")
    extended_categories = categories + ["Categoria adicional A", "Categoria adicional B"]
    store.configure({**store.preferences().to_dict(), "categories": extended_categories})
    for index, category in enumerate(extended_categories):
        event_id = f"legend-{index}"
        store.import_message(event_id, [{
            **original, "id": event_id, "message_id": event_id,
            "day": month + "-06", "category": category, "amount_minor": 100,
        }])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    labels = page.locator("#category-chart .legend-label").all_text_contents()
    assert set(labels) == set(extended_categories)
    month_colors = page.locator("#category-chart .legend-row").evaluate_all("""rows =>
        Object.fromEntries(rows.map(row => {
            const label = row.querySelector(".legend-label");
            return [label.lastElementChild.textContent, getComputedStyle(label.firstElementChild).backgroundColor];
        }))
    """)
    assert len(set(month_colors.values())) == len(extended_categories)
    page.locator("#tab-year").click()
    year_colors = page.locator("#year-category-legend .legend-label").evaluate_all("""labels =>
        Object.fromEntries(labels.map(label => [
            label.lastElementChild.textContent,
            getComputedStyle(label.firstElementChild).backgroundColor
        ]))
    """)
    assert month_colors == year_colors


def import_card_purchases(page, store, month):
    """Two decided Visa *0002 purchases and a larger one paid from an unknown account."""
    day = month + "-09"
    store.import_message("visa", [
        movement("visa-1", "FARMACIA", message_id="visa", day=day, amount_minor=12000, category="Salud y farmacia",
                 decision="personal", card_product="TARJETA_VISA", card_suffix="0002"),
        movement("visa-2", "TAXI", message_id="visa", day=day, amount_minor=3000, category="Transporte",
                 decision="personal", card_product="TARJETA_VISA", card_suffix="0002"),
        movement("unknown", "TIENDA", message_id="visa", day=day, amount_minor=500000, account="Desconocida",
                 decision="personal"),
    ])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")


def test_spending_can_be_seen_by_payment_method(dashboard):
    page, store, month, _ = dashboard
    import_card_purchases(page, store, month)
    chart = page.locator("#category-chart")
    page.get_by_role("button", name="Medio de pago", exact=True).click()
    expect(page.get_by_role("heading", name="Gasto por medio de pago")).to_be_visible()
    rows = chart.locator(".legend-row").all_inner_texts()
    visa = next(row for row in rows if "Visa *0002" in row)
    assert "150,00" in visa
    assert "Sin identificar" in rows[-1]
    assert page.evaluate("new URLSearchParams(location.search).get('by')") == "medio"
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    expect(page.get_by_role("button", name="Medio de pago", exact=True)).to_have_attribute("aria-pressed", "true")
    expect(chart.locator(".legend-row").filter(has_text="Visa *0002")).to_have_count(1)
    page.get_by_role("button", name="Categoría", exact=True).click()
    expect(page.get_by_role("heading", name="Gasto por categoría")).to_be_visible()
    assert page.evaluate("new URLSearchParams(location.search).get('by')") is None


def test_a_settled_credit_stops_counting_as_debt(dashboard):
    page, store, month, _ = dashboard
    store.record_statements([{
        "identity": "credit", "owner": "titular1", "product": "CREDITO", "suffix": "7736", "period_start": month + "-01",
        "period_end": month + "-05", "movements": 0, "matched": 0, "missing": 0, "balance_minor": 92741900,
    }], [])
    store.set_credit_settled("titular1", "CREDITO", "7736", date.fromisoformat(month + "-06"))
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    section = page.locator("#statement-sections details").filter(has_text="Créditos")
    assert section.locator("summary strong").inner_text().startswith("0,00")
    section.locator("summary").click()
    expect(section).to_contain_text("según tu registro de pagos")


def test_a_credit_instalment_shows_how_it_was_paid(dashboard):
    page, store, month, _ = dashboard
    day = month + "-09"
    store.import_message("ledger:CREDITO:7736:payroll", [movement(
        "ledger:a", "Cuota quincenal crédito Carro *7736", message_id="ledger:CREDITO:7736:payroll", day=day,
        account="Crédito Carro", kind="loan", category="Transporte", decision="family", amount_minor=70000)])
    store.import_message("ledger:HIPOTECARIO:2366:own", [movement(
        "ledger:b", "Cuota crédito Casa *2366", message_id="ledger:HIPOTECARIO:2366:own", day=day,
        account="Crédito Casa", kind="loan", category="Vivienda", decision="family", amount_minor=90000)])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.get_by_role("button", name="Medio de pago", exact=True).click()
    rows = page.locator("#category-chart .legend-row").all_inner_texts()
    assert any("Nómina" in row for row in rows) and any("Cuenta de ahorros" in row for row in rows)
    assert not any("Crédito" in row for row in rows)


def test_opening_a_payment_method_shows_its_categories(dashboard):
    page, store, month, _ = dashboard
    import_card_purchases(page, store, month)
    chart = page.locator("#category-chart")
    page.get_by_role("button", name="Medio de pago", exact=True).click()
    chart.locator(".legend-row").filter(has_text="Visa *0002").click()
    back = chart.get_by_role("button", name="Todos los medios")
    expect(back).to_be_visible()
    labels = chart.locator(".legend-label").all_text_contents()
    assert sorted(labels) == ["Salud y farmacia", "Transporte"]
    back.click()
    expect(back).to_have_count(0)
    expect(chart.locator(".legend-row").filter(has_text="Sin identificar")).to_have_count(1)


def test_the_month_legend_says_where_picking_leads(dashboard):
    page, store, month, _ = dashboard
    import_card_purchases(page, store, month)
    chart = page.locator("#category-chart")
    category = chart.locator(".legend-row").filter(has_text="Transporte")
    expect(category).to_have_attribute("aria-label", re.compile(r"\. Ver sus movimientos en Detalle por categoría$"))
    page.get_by_role("button", name="Medio de pago", exact=True).click()
    medium = chart.locator(".legend-row").filter(has_text="Visa *0002")
    expect(medium).to_have_attribute("aria-label", re.compile(r"\. Ver sus categorías$"))
    medium.click()
    category = chart.locator(".legend-row").filter(has_text="Transporte")
    expect(category).to_have_attribute("aria-label", re.compile(r"\. Ver sus movimientos en Detalle por categoría$"))


def test_switching_owner_resets_the_open_payment_method(dashboard):
    page, store, month, _ = dashboard
    import_card_purchases(page, store, month)
    chart = page.locator("#category-chart")
    page.get_by_role("button", name="Medio de pago", exact=True).click()
    chart.locator(".legend-row").filter(has_text="Visa *0002").click()
    expect(chart.get_by_role("button", name="Todos los medios")).to_be_visible()
    page.locator("#owner-switch button[data-owner='titular1']").click()
    expect(chart.get_by_role("button", name="Todos los medios")).to_have_count(0)
    expect(chart.locator(".legend-row").filter(has_text="Visa *0002")).to_have_count(1)


def test_the_year_follows_the_payment_method_switch(dashboard):
    page, store, month, _ = dashboard
    year, number = month.split("-")
    other = f"{year}-{'02' if number == '01' else '01'}"
    store.import_message("visa-year", [
        movement("visa-a", "FARMACIA", message_id="visa-year", day=month + "-09", amount_minor=12000,
                 category="Salud y farmacia", decision="personal", card_product="TARJETA_VISA", card_suffix="0002"),
        movement("visa-b", "TAXI", message_id="visa-year", day=other + "-09", amount_minor=3000,
                 category="Transporte", decision="personal", card_product="TARJETA_VISA", card_suffix="0002"),
        movement("unknown", "TIENDA", message_id="visa-year", day=month + "-09", amount_minor=500,
                 account="Desconocida", decision="personal"),
    ])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.locator("#tab-year").click()
    ranking = page.locator("#year-categories")
    legend = page.locator("#year-category-legend .legend-label")
    page.locator("#year-breakdown-switch").get_by_role("button", name="Medio de pago", exact=True).click()
    expect(ranking).to_contain_text("Visa *0002")
    expect(page.get_by_role("heading", name="Totales mensuales por medio de pago")).to_be_visible()
    media = legend.all_text_contents()
    assert any("Visa *0002" in label for label in media), media
    assert "Tarjeta A · Titular uno" in media  # Hogar names whose account it is
    assert media[-1] == "Sin identificar"
    assert "Transporte" not in media

    ranking.locator(".bar-row").filter(has_text="Visa *0002").click()
    expect(ranking.get_by_role("button", name="Todos los medios")).to_be_visible()
    expect(legend).to_have_count(2)
    assert sorted(legend.all_text_contents()) == ["Salud y farmacia", "Transporte"]

    page.get_by_role("tab", name="Mes", exact=True).click()
    expect(page.locator("#month-breakdown-switch").get_by_role("button", name="Medio de pago", exact=True)
           ).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_role("heading", name="Gasto por medio de pago")).to_be_visible()


def test_the_year_keeps_the_unidentified_spending_among_many_media(dashboard):
    page, store, month, _ = dashboard
    store.import_message("many-cards", [
        movement(f"card-{suffix}", "TIENDA", message_id="many-cards", day=month + "-09", amount_minor=10000 + suffix,
                 category="Transporte", decision="personal", card_suffix=str(1000 + suffix))
        for suffix in range(13)
    ] + [movement("unknown", "TIENDA", message_id="many-cards", day=month + "-09", amount_minor=500,
                  account="Desconocida", decision="personal")])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.locator("#tab-year").click()
    page.locator("#year-breakdown-switch").get_by_role("button", name="Medio de pago", exact=True).click()
    rows = page.locator("#year-categories .bar-row")
    expect(rows).to_have_count(12)
    expect(rows.last).to_contain_text("Sin identificar")


def test_a_movement_line_names_its_card(dashboard):
    page, store, month, _ = dashboard
    import_card_purchases(page, store, month)
    page.evaluate("() => document.querySelectorAll('#category-details details').forEach(d => { d.open = true; })")
    expect(page.locator("#category-details").get_by_text("Visa *0002").first).to_be_visible()


def test_the_payment_accounts_card_is_gone(dashboard):
    page, _, _, _ = dashboard
    assert page.locator("#account-ranking").count() == 0
    assert page.get_by_text("Cuentas de pago").count() == 0


def test_primary_buttons_have_readable_contrast_in_both_themes(dashboard):
    page, _, _, _ = dashboard
    for theme in in_both_themes(page):
        assert_readable(page.locator("#coverage-form button"), theme)


def test_closing_configuration_returns_keyboard_focus(dashboard):
    page, _, _, _ = dashboard
    page.locator("#edit-config-button").click()
    page.locator("#close-config-button").click()
    assert page.locator("#edit-config-button").evaluate("button => button === document.activeElement")


@pytest.mark.parametrize("decision,label,category", [
    ("investment_withdrawal", "Retiro de inversión", "Retiros de inversión"),
    ("personal", "Gasto personal", "Retiro en efectivo"),
])
def test_withdrawal_buttons_persist_and_apply_correct_expense_totals(
    dashboard, decision, label, category,
):
    page, store, _, _ = dashboard
    page.get_by_role("tab", name=re.compile("Decisi")).click()
    assert next(tx for tx in store.state()["transactions"] if tx["id"] == "0")["decision"] is None
    assert page.get_by_role("button", name="Retiro en efectivo", exact=True).count() == 0
    if category == "Retiro en efectivo":
        page.locator("#pending-list select[name=category]").select_option(category)
    with page.expect_response(
        lambda response: response.url.endswith("/api/decision") and response.request.method == "POST"
    ) as saved:
        page.locator("#pending-list").get_by_role("button", name=label, exact=True).click()
    assert saved.value.status == 200
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    row = next(tx for tx in store.state()["transactions"] if tx["id"] == "0")
    assert (row["decision"], row["category"]) == (decision, category)
    total = page.locator("#month-metrics .metric").filter(has_text="Total decidido").inner_text()
    expected = r"\b2[.\s]?000,59" if category == "Retiro en efectivo" else r"\b1[.\s]?500,57"
    assert re.search(expected, total)
    if decision == "investment_withdrawal":
        metric = page.locator("#month-metrics .metric").filter(has_text="neto, no saldo")
        assert re.search(r"[-−].*500,02", metric.inner_text())
    else:
        assert "500,02" in page.locator("#month-metrics .metric").filter(
            has_text="Retiro en efectivo",
        ).inner_text()
        assert "Retiro en efectivo" in page.locator("#category-details").inner_text()
        assert "Retiro en efectivo" in page.locator("#category-chart").inner_text()
        calendar_labels = page.locator("#calendar .day-cell[aria-label]").evaluate_all(
            "items => items.map(item => item.getAttribute('aria-label'))"
        )
        assert any(re.search(r"\b2[.\s]?000,59", label) for label in calendar_labels)
    page.locator("#tab-year").click()
    assert "500,02" in page.locator("#year-metrics").inner_text()
    assert "500,02" in page.locator("#year-table").inner_text()
    if category == "Retiro en efectivo":
        assert "Retiro en efectivo" in page.locator("#year-category-legend").inner_text()
        assert re.search(expected, page.locator("#year-metrics").inner_text())
    page.get_by_role("tab", name=re.compile("Decisi")).click()
    assert page.locator("#pending-list .decision-card").count() == 0
    assert page.locator("#history-list .decision-card").filter(
        has=page.locator('select[name=category] option:checked').filter(has_text=category),
    ).locator('button[aria-pressed="true"]').filter(has_text=label).count() == 1
    page.locator("#decision-history > summary").click()
    # The three movements share a merchant, so they form one destination card.
    page.locator("#history-list .group-card").get_by_text(re.compile(r"^Ver \d+ movimientos$")).click()
    with page.expect_response(
        lambda response: response.url.endswith("/api/decision") and response.request.method == "POST"
    ) as excluded:
        page.locator("#history-list .decision-card").filter(
            has=page.locator('select[name=category] option:checked').filter(has_text=category),
        ).filter(
            has=page.locator('button[aria-pressed="true"]').filter(has_text=label),
        ).get_by_role(
            "button", name="No cuenta", exact=True,
        ).click()
    assert excluded.value.status == 200


def test_configuration_form_saves_all_step_zero_answers(dashboard):
    page, store, _, _ = dashboard
    with store.connect() as db:
        db.execute("DELETE FROM settings")
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    host = page.locator("#setup-form-host")
    host.locator("[name=location]").fill("Ciudad de prueba")
    host.locator("[name=timezone]").fill("America/Bogota")
    host.locator("[name=currency]").select_option("COP")
    host.locator("[name=accounts]").fill("Tarjeta A")
    host.locator("[name=excluded_accounts]").fill("Cuenta B")
    host.locator("[name=transfer_label]").fill("Entre mis cuentas")
    host.locator("[name=approved_senders]").fill("avisos@example.test")
    category_field = host.locator("[name=categories]")
    assert category_field.input_value() == ""
    category_field.fill("Compras\nVacaciones")
    host.locator("[name=ask_savings]").check()
    host.locator("[name=ask_people]").check()
    host.locator("[name=confidential_confirmed]").check()
    with page.expect_response(
        lambda response: response.url.endswith("/api/config") and response.request.method == "POST"
    ) as response:
        host.get_by_role("button", name="Guardar configuración", exact=True).click()
    assert response.value.status == 200, response.value.text()
    saved = store.preferences()
    assert saved.excluded_accounts == ["Cuenta B"]
    assert saved.transfer_label == "Entre mis cuentas"
    assert saved.categories == ["Compras", "Vacaciones"]
    assert saved.ask_savings and saved.ask_people


def test_configuration_edit_preserves_existing_decisions(dashboard):
    page, store, _, _ = dashboard
    page.locator("button").filter(has_text="Configuración").click()
    host = page.locator("#config-form-host")
    host.locator("[name=timezone]").fill("Europe/Madrid")
    host.locator("[name=confidential_confirmed]").check()
    invalid = host.locator("input:invalid, select:invalid, textarea:invalid").evaluate_all(
        "items => items.map(item => ({name:item.name,message:item.validationMessage}))"
    )
    assert not invalid, invalid
    with page.expect_response(
        lambda response: response.url.endswith("/api/config") and response.request.method == "POST"
    ) as response:
        host.get_by_role("button", name="Guardar cambios", exact=True).click()
    assert response.value.status == 200, response.value.text()
    assert store.preferences().timezone == "Europe/Madrid"
    assert len(store.state()["transactions"]) == 3
    assert next(row for row in store.state()["transactions"] if row["id"] == "1")["decision"] == "personal"


def test_annual_chart_has_visible_numeric_axis_labels(dashboard):
    page, _, _, _ = dashboard
    page.locator("#tab-year").click()
    labels = page.locator("#panel-year svg text").evaluate_all(
        """nodes => nodes.map(node => {
          const box = node.getBBox();
          return {
            text: [...node.childNodes].filter(child => child.nodeType === 3)
              .map(child => child.textContent).join('').trim(),
            x: box.x, width: box.width, height: box.height,
            fill: getComputedStyle(node).fill
          };
        })"""
    )
    numeric = [label for label in labels if re.match(r"^\d", label["text"])]
    assert numeric, labels
    assert all(label["x"] >= 0 and label["width"] > 0 and label["height"] > 0 for label in numeric), numeric


def test_year_category_legend_sits_under_the_chart(dashboard):
    page, _, _, _ = dashboard
    page.locator("#tab-year").click()
    # One reading for both: the tab fades in moving, so separate readings differ.
    chart, legend = page.locator("#year-chart-svg, #year-category-legend").evaluate_all(
        "nodes => nodes.map(node => node.getBoundingClientRect().toJSON())"
    )
    assert legend["y"] >= chart["y"] + chart["height"] - 1
    assert legend["width"] > chart["width"] * .8  # it spans the card instead of a side column


def test_pending_card_hides_when_everything_is_decided_and_the_rest_share_one_row(dashboard):
    page, store, _, _ = dashboard
    for panel in ("#month-metrics", "#year-metrics"):
        if panel == "#year-metrics":
            page.locator("#tab-year").click()
        expect(page.locator(f"{panel} .metric.hero.action")).to_have_count(1)
    page.get_by_role("tab", name=re.compile("Decisi")).click()
    with page.expect_response(
        lambda response: response.url.endswith("/api/decision") and response.request.method == "POST"
    ) as saved:
        page.locator("#pending-list").get_by_role("button", name="Familiar", exact=True).click()
    assert saved.value.status == 200
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    for tab, panel in (("#tab-month", "#month-metrics"), ("#tab-year", "#year-metrics")):
        page.locator(tab).click()
        heroes = page.locator(f"{panel} .metric.hero")
        expect(heroes).to_have_count(3)
        assert "Por decidir" not in page.locator(panel).inner_text()
        # One reading for all: the tab fades in moving, so separate readings differ.
        tops = set(heroes.evaluate_all("nodes => nodes.map(node => Math.round(node.getBoundingClientRect().y))"))
        assert len(tops) == 1, (panel, tops)


def test_cash_hint_shows_only_where_a_destination_can_be_cash(dashboard):
    page, store, month, _ = dashboard
    store.import_message("tr", [{
        "id": "tr", "message_id": "tr", "day": month + "-06", "merchant": "Traslado a Nequi",
        "account": "Ahorros", "amount_minor": 70000, "currency": "COP", "category": "Otros gastos",
        "kind": "transfer", "decision": None, "reason": "Transferencia.",
    }])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.get_by_role("tab", name=re.compile("Decisi")).click()
    expect(page.locator("#panel-decisions .section-heading p")).to_have_text(
        "Agrupadas por destino, de la más antigua a la más reciente.",
    )
    hint = "Si fue efectivo, elige «Retiro en efectivo»."
    transfer = page.locator("#pending-list article").filter(has_text="Traslado a Nequi")
    shop = page.locator("#pending-list article").filter(has_text="Tienda")
    expect(transfer.get_by_text(hint, exact=False)).to_be_visible()
    expect(shop.get_by_text(hint, exact=False)).to_have_count(0)


def test_income_and_balance_cards_show_their_split_and_coverage(dashboard):
    page, store, month, _ = dashboard
    store.import_message("in", [
        {
            "id": f"in{index}", "message_id": "in", "day": month + "-07", "merchant": f"Pagador {index}",
            "account": "Ahorros", "amount_minor": amount, "currency": "COP", "category": category,
            "kind": "income", "decision": "income", "reason": "Ingreso.",
        } for index, (amount, category) in enumerate([(80000, "Nómina"), (20000, "Otros ingresos")])
    ])
    metrics = page.locator("#month-metrics .metric.hero")
    income = metrics.filter(has_text="Ingresos").first
    for owner in ("hogar", "titular1"):
        page.goto(page.url.split("?")[0] + f"?month={month}&owner={owner}")
        expect(page.locator("main")).to_have_attribute("aria-busy", "false")
        # The kinds of income, also in Hogar; never who earned it.
        expect(income.locator(".split-legend")).to_contain_text("Nómina")
        expect(income.locator(".split-legend")).to_contain_text("Otros ingresos")
        expect(income.locator(".split-legend")).not_to_contain_text("Titular uno")
    # Spending decided is 1500,57: 1000,00 of income covers 67 % of it.
    balance = metrics.filter(has_text="Balance")
    expect(balance.get_by_role("img")).to_have_attribute("aria-label", "Los ingresos cubren el 67 % del gasto")
    expect(balance).to_contain_text("Los ingresos cubren el 67 % del gasto")
    # Against: the bar takes the red of the theme; in favour it would take the green.
    expect(balance.locator(".meter")).not_to_have_class(re.compile("favor"))
    fill, red = balance.evaluate('''card => {
      const probe = document.createElement('span');
      probe.style.color = 'var(--bad)';
      card.append(probe);
      const colours = [getComputedStyle(card.querySelector('.meter span')).backgroundColor, getComputedStyle(probe).color];
      probe.remove();
      return colours;
    }''')
    assert fill == red, (fill, red)


def test_the_list_of_incomes_keeps_small_amounts_and_scrolls_inside_its_card(dashboard):
    page, store, month, _ = dashboard
    store.decide("0", "personal")  # nothing pending: the three cards share one row
    store.import_message("in", [
        {
            "id": f"in{index}", "message_id": "in", "day": month + "-07", "merchant": "Descuento de nómina: cuota quincenal",
            "account": "Ahorros", "amount_minor": 190000000 + index, "currency": "COP", "category": "Nómina",
            "kind": "income", "decision": "income", "reason": "Ingreso.",
        } for index in range(14)
    ])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    income = page.locator("#month-metrics .metric.hero").filter(has_text="Ingresos").first
    income.get_by_role("button", name="Ver los 14 ingresos").click()
    sizes = page.locator("#income-card").evaluate("""card => ({
      amount: parseFloat(getComputedStyle(card.querySelector('.detail-row strong')).fontSize),
      list: card.querySelector('.detail-rows').scrollHeight > card.querySelector('.detail-rows').clientHeight,
    })""")
    assert sizes["amount"] == 13, sizes
    # Fourteen movements scroll inside the card instead of stretching it.
    assert sizes["list"], sizes


def test_tile_figures_go_right_of_the_name_unless_a_tile_of_the_row_has_no_room(dashboard):
    page, _, _, _ = dashboard
    page.set_viewport_size({"width": 1440, "height": 1000})
    page.evaluate("""() => {
      const strip = document.createElement('div');
      strip.className = 'metric-strip';
      for (let index = 0; index < 2; index++) {  // one row on both screens
        const tile = document.createElement('div');
        tile.className = 'metric minor';
        for (const [tag, cls, text] of [['span', 'label', 'Inversión neta'], ['strong', '', '-43.624.110,00 COP'], ['small', '', 'Fuera del gasto']]) {
          const part = document.createElement(tag);
          if (cls) part.className = cls;
          part.textContent = text;
          tile.append(part);
        }
        strip.append(tile);
      }
      document.querySelector('#month-metrics').append(strip);
    }""")
    # Wide: the figure beside the name. On a phone the row has no room: both below the name.
    # The panel refits the tiles when their summary changes size.
    for width, stacked in ((1440, False), (390, True)):
        page.set_viewport_size({"width": width, "height": 1000})
        page.wait_for_function("""stacked => {
          const tiles = [...document.querySelectorAll('#month-metrics .metric-strip .metric.minor')];
          const beside = tile => Math.abs(tile.querySelector('strong').getBoundingClientRect().top
            - tile.querySelector('.label').getBoundingClientRect().top) < 8;
          return tiles.length === 2 && tiles.every(tile => tile.classList.contains('stacked') === stacked && beside(tile) !== stacked);
        }""", arg=stacked)


def test_secondary_figures_fill_each_row_without_overflowing(dashboard):
    page, _, _, _ = dashboard
    # The longest figures and notes the month and year views show, seven of them.
    notes = ["Por mes cerrado · 10 meses", "Agosto de 2026", "56 aportes − 47 retiros · neto, no saldo · fuera del gasto",
             "Fuera del gasto", "Ya incluido en el gasto", "15 · restan del gasto", "Revisados o conciliados"]
    for width in (1440, 390):
        page.set_viewport_size({"width": width, "height": 1000})
        rows = page.evaluate("""notes => {
          document.querySelectorAll('#month-metrics .metric-strip').forEach(node => node.remove());
          const strip = document.createElement('div');
          strip.className = 'metric-strip';
          notes.forEach(note => {
            const tile = document.createElement('div');
            tile.className = 'metric minor';
            for (const [tag, text] of [['span', 'Inversión neta'], ['strong', '-43.624.110,00 COP'], ['small', note]]) {
              const part = document.createElement(tag);
              part.textContent = text;
              tile.append(part);
            }
            strip.append(tile);
          });
          document.querySelector('#month-metrics').append(strip);
          const right = strip.getBoundingClientRect().right;
          const tiles = [...strip.children];
          return {
            overflow: tiles.filter(tile => tile.scrollWidth > tile.clientWidth).length,
            // Each row ends at the strip's right edge: no ragged gap after the last tile.
            ragged: tiles.filter((tile, index) => {
              const next = tiles[index + 1];
              const lastInRow = !next || next.getBoundingClientRect().top > tile.getBoundingClientRect().top + 1;
              return lastInRow && Math.abs(tile.getBoundingClientRect().right - right) > 1;
            }).length,
            rowCount: new Set(tiles.map(tile => Math.round(tile.getBoundingClientRect().top))).size,
          };
        }""", notes)
        assert rows["overflow"] == 0 and rows["ragged"] == 0, (width, rows)
    # On a phone two tiles share each row, instead of seven tall rows.
    assert rows["rowCount"] == 4, rows


def test_a_new_card_number_is_asked_in_decisions_with_the_option_of_a_new_card(dashboard):
    page, store, _, _ = dashboard

    def card(product: str, suffix: str, start: str) -> dict:
        return {
            "identity": f"{product}|{suffix}|{start}", "owner": "titular1", "product": product, "suffix": suffix,
            "period_start": start, "period_end": start[:8] + "28", "movements": 0, "matched": 0, "missing": 0,
            "balance_minor": None,
        }

    store.record_statements([
        card("TARJETA_VISA", "0002", "2026-01-01"), card("TARJETA_VISA", "0002", "2026-02-01"),
        card("TARJETA_AMEX", "0005", "2026-01-01"), card("TARJETA_VISA", "0009", "2026-03-01"),
    ], [])
    store.update_reconciled_coverage(date(2026, 4, 15))
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.locator("#tab-decisions").click()
    review = page.locator("#card-review")
    expect(review).to_be_visible()
    assert "Visa *0009" in review.inner_text()
    assert "2026-03" in review.inner_text()
    assert review.locator("option").all_inner_texts() == [
        "Es la Visa *0002 con número nuevo, último extracto 2026-02",
        "Es la Amex *0005 con número nuevo, último extracto 2026-01",
        "Es una tarjeta de crédito nueva",
    ]
    # Cancelling the confirmation saves nothing.
    page.once("dialog", lambda dialog: dialog.dismiss())
    review.get_by_role("button", name=re.compile("Guardar")).click()
    assert len(store.state()["card_questions"]) == 1
    review.locator("select").select_option("TARJETA_VISA:0002")
    page.once("dialog", lambda dialog: dialog.accept())
    with page.expect_response(lambda response: response.url.endswith("/api/card-series")) as saved:
        review.get_by_role("button", name=re.compile("Guardar")).click()
    assert saved.value.status == 200
    review.wait_for(state="hidden")
    with store.connect() as db:
        assert db.execute("SELECT replaces FROM card_series WHERE suffix='0009'").fetchone()[0] == "TARJETA_VISA:0002"


def test_rule_panel_buttons_and_fields_are_readable_in_both_themes(dashboard):
    page, _, _, _ = dashboard
    page.route("**/api/rules/suggest", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body='{"suggestions":[{"pattern":"FLYPASS PEAJE","category":"Compras","count":2}]}',
    ))
    page.get_by_role("tab", name=re.compile("Decisi")).click()
    page.locator("#rules-detail > summary").click()
    page.get_by_role("button", name="Sugerir reglas").click()
    expect(page.get_by_role("button", name="Aprobar regla")).to_be_visible()
    expect(page.get_by_label("El comercio contiene").last).to_have_value("FLYPASS PEAJE")
    controls = page.locator("#rules-detail button:visible, #rules-detail input:visible, #rules-detail select:visible")
    for theme in in_both_themes(page):
        assert_readable(controls, theme, at_least=7)


def test_ollama_category_suggestion_is_preselected_and_saved_only_on_decision(dashboard):
    page, store, month, _ = dashboard
    store.import_message("stmt", [
        {
            "id": f"stmt:{index}", "message_id": "stmt", "day": f"{month}-0{index}",
            "merchant": "FLYPASS PEAJE", "account": "Tarjeta A", "amount_minor": 1000000,
            "currency": "COP", "category": "Compras", "kind": "purchase", "decision": None,
            "reason": "Extracto.",
        } for index in (6, 7)
    ])
    suggestions = {key: {"category": "Transporte", "source": "history"} for key in ("stmt:6", "stmt:7")}

    def answer(route):
        # Stands in for the server with Ollama: it saves the suggestions, then answers.
        store.save_category_suggestions(suggestions, replace=True)
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"by_id": suggestions}))

    page.route("**/api/category-suggestions", answer)
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.get_by_role("tab", name=re.compile("Decisi")).click()
    page.get_by_role("button", name="Volver a sugerir categorías").click()
    group_select = page.locator("#pending-list .group-card").filter(has_text="FLYPASS PEAJE").get_by_label(
        re.compile("Categoría para los 2 movimientos"),
    )
    expect(group_select).to_have_value("Transporte")
    expect(page.locator('#pending-list [data-suggestion-source="history"]').first).to_be_visible()
    assert all(row["decision"] is None for row in store.state()["transactions"] if row["id"].startswith("stmt:"))
    page.get_by_role("button", name=re.compile("^Familiar: 2 movimientos")).click()
    expect(page.get_by_role("status").filter(has_text="2 movimientos")).to_be_visible()
    saved = {row["id"]: (row["decision"], row["category"]) for row in store.state()["transactions"]}
    assert saved["stmt:6"] == saved["stmt:7"] == ("family", "Transporte")


def test_group_category_can_be_set_without_suggestions_or_kept_per_movement(dashboard):
    page, store, month, _ = dashboard
    def purchase(event_id, merchant, category, day):
        return movement(event_id, merchant, message_id="g", day=f"{month}-0{day}", amount_minor=1000000, category=category)
    store.import_message("g", [
        purchase("same:1", "PEAJE NORTE", "Compras", 6), purchase("same:2", "PEAJE NORTE", "Compras", 7),
        purchase("mixed:1", "TIENDA SOL", "Compras", 6), purchase("mixed:2", "TIENDA SOL", "Transporte", 7),
    ])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.get_by_role("tab", name=re.compile("Decisi")).click()
    same = page.locator(".group-card").filter(has_text="PEAJE NORTE")
    mixed = page.locator(".group-card").filter(has_text="TIENDA SOL")
    expect(same.get_by_label(re.compile("Categoría para los 2 movimientos"))).to_have_value("Compras")
    expect(mixed.get_by_label(re.compile("Categoría para los 2 movimientos"))).to_have_value("")

    same.get_by_label(re.compile("Categoría para los 2 movimientos")).select_option("Transporte")
    same.get_by_role("button", name=re.compile("^Gasto personal: 2 movimientos")).click()
    expect(page.get_by_role("status").filter(has_text="2 movimientos")).to_be_visible()
    mixed = page.locator(".group-card").filter(has_text="TIENDA SOL")
    # The card is there before and after the save, so wait for the save itself.
    with page.expect_response(lambda response: response.url.endswith("/api/decision-group")) as saved_group:
        mixed.get_by_role("button", name=re.compile("^Familiar: 2 movimientos")).click()
    assert saved_group.value.ok
    expect(page.locator(".group-card").filter(has_text="TIENDA SOL")).to_have_count(1)

    saved = {row["id"]: (row["decision"], row["category"]) for row in store.state()["transactions"]}
    assert saved["same:1"] == saved["same:2"] == ("personal", "Transporte")
    # "Keep each one's" sends no category, so each movement keeps its own.
    assert saved["mixed:1"] == ("family", "Compras") and saved["mixed:2"] == ("family", "Transporte")


def test_group_category_shows_for_transfers_but_not_for_investments(dashboard):
    page, store, month, _ = dashboard
    def of_kind(event_id, merchant, kind, day):
        return movement(event_id, merchant, message_id="k", day=f"{month}-0{day}", amount_minor=1000000, kind=kind)
    store.import_message("k", [
        of_kind("tr:1", "TRASLADO A NEQUI", "transfer", 6), of_kind("tr:2", "TRASLADO A NEQUI", "transfer", 7),
        of_kind("inv:1", "TRASLADO A FONDO", "investment", 6), of_kind("inv:2", "TRASLADO A FONDO", "investment", 7),
    ])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.get_by_role("tab", name=re.compile("Decisi")).click()
    label = re.compile("Categoría para los 2 movimientos")
    transfer = page.locator("#pending-list .group-card").filter(has_text="TRASLADO A NEQUI")
    investment = page.locator("#pending-list .group-card").filter(has_text="TRASLADO A FONDO")
    expect(investment.get_by_label(label)).to_have_count(0)
    transfer.get_by_label(label).select_option("Retiro en efectivo")
    transfer.get_by_role("button", name=re.compile("^Familiar: 2 movimientos")).click()
    expect(page.locator("#pending-list .group-card").filter(has_text="TRASLADO A NEQUI")).to_have_count(0)

    saved = {row["id"]: (row["decision"], row["category"]) for row in store.state()["transactions"]}
    assert saved["tr:1"] == saved["tr:2"] == ("family", "Retiro en efectivo")


def test_saved_suggestions_survive_a_reload_and_the_owner_switch_filters_the_view(dashboard):
    page, store, month, _ = dashboard
    def purchase(event_id, merchant, day):
        return movement(event_id, merchant, day=f"{month}-0{day}", amount_minor=1000000)
    store.import_message("p-s", [purchase("s1", "PEAJE NORTE", 6)])
    store.import_message("p-m", [purchase("m1", "TIENDA SOL", 7)], owner="titular2")
    store.save_category_suggestions({"s1": {"category": "Transporte", "source": "history"}}, replace=True)
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.get_by_role("tab", name=re.compile("Decisi")).click()
    card = page.locator("#pending-list .decision-card").filter(has_text="PEAJE NORTE")
    expect(card.get_by_label(re.compile("Categoría para PEAJE NORTE"))).to_have_value("Transporte")
    expect(card.locator('[data-suggestion-source="history"]')).to_be_visible()

    # The decisions follow the owner chosen at the top of the panel.
    page.locator("#owner-switch button[data-owner='titular2']").click()
    expect(page.locator("#pending-list").get_by_text("PEAJE NORTE")).to_have_count(0)
    expect(page.locator("#pending-list").get_by_text("TIENDA SOL")).to_be_visible()


def test_focus_moves_to_the_next_pending_card_after_a_decision(dashboard):
    page, store, month, _ = dashboard
    store.import_message("f", [{
        "id": f"f{index}", "message_id": "f", "day": f"{month}-0{index}", "merchant": f"COMERCIO {name}",
        "account": "Tarjeta A", "amount_minor": amount, "currency": "COP", "category": "Compras",
        "kind": "purchase", "decision": None, "reason": "Aviso.",
    } for index, name, amount in ((2, "UNO", 9000000), (3, "DOS", 8000000))])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.get_by_role("tab", name=re.compile("Decisi")).click()
    first = page.locator("#pending-list > article").first
    expect(first).to_contain_text("COMERCIO UNO")
    first.get_by_role("button", name="Gasto personal").first.click()
    expect(page.locator("#pending-list > article").first).to_contain_text("COMERCIO DOS")
    focused = page.evaluate("document.activeElement && document.activeElement.textContent")
    assert focused == "COMERCIO DOS"


def test_pending_destinations_are_ordered_oldest_first(dashboard):
    page, store, month, _ = dashboard
    store.import_message("o", [{
        "id": f"o{day}", "message_id": "o", "day": f"{month}-0{day}", "merchant": name,
        "account": "Tarjeta A", "amount_minor": amount, "currency": "COP", "category": "Compras",
        "kind": "purchase", "decision": None, "reason": "Aviso.",
    } for day, name, amount in ((8, "RECIENTE GRANDE", 90000000), (2, "ANTIGUO PEQUENO", 100), (4, "MEDIO", 500))])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.get_by_role("tab", name=re.compile("Decisi")).click()
    titles = page.locator("#pending-list > article h3").all_inner_texts()
    order = [title for title in titles if title in {"RECIENTE GRANDE", "ANTIGUO PEQUENO", "MEDIO"}]
    assert order == ["ANTIGUO PEQUENO", "MEDIO", "RECIENTE GRANDE"]


def test_income_and_spending_bars_use_colours_apart_for_colour_blindness(dashboard):
    page, store, month, _ = dashboard
    store.import_message("pay", [{
        "id": "pay", "message_id": "pay", "day": month + "-03", "merchant": "EMPRESA", "account": "Cuenta A",
        "amount_minor": 500000, "currency": "COP", "category": "Nómina", "kind": "income",
        "decision": None, "reason": "Revisar.",
    }])
    store.decide("pay", "income")
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.locator("#tab-year").click()
    fills = page.evaluate("""() => {
      const style = getComputedStyle(document.documentElement);
      const bars = [...document.querySelectorAll('#year-income-chart-svg rect[data-tip]')];
      const fillOf = name => bars.find(bar => bar.dataset.tip.includes(name)).getAttribute('fill');
      return [fillOf('Ingresos'), fillOf('Gastos'), style.getPropertyValue('--s1').trim(), style.getPropertyValue('--s2').trim()];
    }""")
    assert fills[0] == fills[2] and fills[1] == fills[3]


def test_invesbot_plans_are_investments_with_their_figures(dashboard):
    page, store, month, _ = dashboard
    today = date.today()
    previous = (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")

    def report(period: str, balance: int, returns: int, expected: int, recorded: int,
               plan: str = "Plan Ficticio") -> dict:
        return {
            "identity": f"INVESBOT|{plan}|{period}", "owner": "titular1", "product": "INVESBOT",
            "suffix": plan, "period_start": f"{period}-01", "period_end": f"{period}-28",
            "movements": 0, "matched": 0, "missing": 0, "balance_minor": balance, "opening_minor": 100000000,
            "contributions_minor": 80000000, "withdrawals_minor": 0, "returns_minor": returns,
            "expected_contributions_minor": expected, "recorded_contributions_minor": recorded,
        }

    store.record_statements([
        report(previous, 150000000, 2000000, 60000000, 50000000),
        report(month, 170000000, -5000000, 80000000, 70000000),
        report(month, 90000000, 1000000, 90000000, 90000000, plan="Plan Igual"),
    ], [])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")

    def investment_rows():
        block = page.locator("#statement-sections details").filter(has_text="Inversiones")
        block.locator("summary").click()
        return block.locator(".statement-row")

    rows = investment_rows()
    assert rows.count() == 2
    text = rows.filter(has_text="Plan Ficticio").inner_text()
    assert "Invesbot Plan Ficticio" in text and "*" not in text
    assert re.search(r"aportes .*800\.000.* · retiros .* · rendimientos [-−]\s?.*50\.000", text), text
    assert re.search(r"El informe cuenta .*800\.000.* en aportes; hay .*700\.000.* registrados", text), text
    # The report says as much as was recorded: no difference line.
    assert "El informe cuenta" not in rows.filter(has_text="Plan Igual").inner_text()
    # The older report has its own difference, but only the newest report of a plan shows one.
    page.locator(f"#month-chips button[data-month='{previous}']").click()
    older = investment_rows().filter(has_text="Plan Ficticio").inner_text()
    assert "Invesbot Plan Ficticio" in older and "El informe cuenta" not in older, older
    page.locator("#tab-year").click()
    expect(page.locator("#investment-balances")).to_contain_text("Invesbot Plan Ficticio")


# ---------------------------------------------------------------- failures the page explains


def _decide_first_pending(page):
    page.locator("#tab-decisions").click()
    card = page.locator("#pending-list .decision-card").first
    card.get_by_role("button", name="Gasto personal", exact=True).click()


def test_a_page_from_an_earlier_run_reloads_its_token_and_asks_to_repeat(dashboard):
    page, store, _, _ = dashboard
    page.route("**/api/decision", lambda route: route.fulfill(status=403, json={
        "error": "La página quedó de una ejecución anterior del panel.", "code": "csrf",
    }))
    with page.expect_response(lambda response: response.url.endswith("/api/state")):
        _decide_first_pending(page)
    expect(page.locator("#global-message")).to_contain_text("El panel se reinició")
    assert "Nada cambió" not in page.locator("body").inner_text()
    assert {row["id"]: row["decision"] for row in store.state()["transactions"]}["0"] is None
    # With the fresh token the same action goes through.
    page.unroute("**/api/decision")
    with page.expect_response(lambda response: response.url.endswith("/api/decision")) as saved:
        _decide_first_pending(page)
    assert saved.value.status == 200


def test_a_lost_connection_does_not_claim_the_change_was_or_was_not_saved(dashboard):
    page, _, _, _ = dashboard
    page.route("**/api/decision", lambda route: route.abort())
    _decide_first_pending(page)
    message = page.locator("#global-message")
    expect(message).to_contain_text("no se sabe si el cambio se guardó")
    assert "Failed to fetch" not in message.inner_text()
    # The panel stays usable, with the last data it loaded.
    assert page.locator("#dashboard-area").is_visible()


def test_a_reload_that_fails_after_saving_keeps_the_view_and_says_it_was_saved(dashboard):
    page, store, _, _ = dashboard
    page.locator("#tab-decisions").click()
    page.route("**/api/state", lambda route: route.fulfill(status=503, json={"error": "La base de datos local no respondió."}))
    with page.expect_response(lambda response: response.url.endswith("/api/decision")):
        _decide_first_pending(page)
    expect(page.locator("#global-message")).to_contain_text("Decisión guardada")
    expect(page.locator("#load-error")).to_contain_text("La base de datos local no respondió")
    assert page.locator("#dashboard-area").is_visible()
    assert {row["id"]: row["decision"] for row in store.state()["transactions"]}["0"] == "personal"


def test_a_load_error_shows_the_server_reason(dashboard):
    page, _, _, _ = dashboard
    page.route("**/api/state", lambda route: route.fulfill(status=503, json={"error": "La base de datos local no respondió."}))
    page.reload()
    expect(page.locator("#load-error")).to_contain_text("La base de datos local no respondió")
    assert "503" not in page.locator("#load-error").inner_text()


def test_a_saved_decision_with_a_failed_reconciliation_is_reported_as_saved(dashboard, monkeypatch):
    import sqlite3

    page, store, _, _ = dashboard

    def busy(today):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(store, "update_reconciled_coverage", busy)
    with page.expect_response(lambda response: response.url.endswith("/api/decision")):
        _decide_first_pending(page)
    message = page.locator("#global-message")
    expect(message).to_contain_text("Decisión guardada")
    expect(message).to_contain_text("No se pudo recalcular la cobertura")
    assert {row["id"]: row["decision"] for row in store.state()["transactions"]}["0"] == "personal"


def test_pending_figures_use_the_same_units_and_keep_income_and_unrated_dollars_apart(dashboard):
    page, store, month, _ = dashboard
    store.import_message("salary", [{
        "id": "salary", "message_id": "salary", "day": month + "-07", "merchant": "NOMINA EMPRESA",
        "account": "Tarjeta A", "amount_minor": 850000000, "currency": "COP", "category": "Ingresos",
        "kind": "income", "decision": None, "reason": "Ingreso por confirmar.",
    }])
    store.import_message("usd", [{
        "id": "usd", "message_id": "usd", "day": month + "-08", "merchant": "AMAZON MKTPLACE",
        "account": "Tarjeta A", "amount_minor": 1234, "currency": "USD", "category": "Compras",
        "kind": "purchase", "decision": None, "reason": "Aviso USD.",
    }])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    hero = page.locator("#month-metrics .metric.action")
    texts = [(hero.locator("strong").inner_text(), hero.locator("small").inner_text())]
    page.locator("#tab-decisions").click()
    summary = page.locator("#decision-summary")
    texts.append((summary.locator("strong").inner_text(), summary.locator("small").inner_text()))
    for figure, text in texts:
        # Three destinations, three movements; the salary is not spending.
        assert figure == "3"
        assert text.startswith("Destinos por decidir · 3 movimientos · "), text
        assert re.search(r"500,02\sCOP en gastos que aún no suman", text), text
        assert re.search(r"8[.\s]?500[.\s]?000,00\sCOP en ingresos por confirmar", text), text
        assert "1 compra en USD sin tasa, que no suma" in text


def test_a_month_with_open_items_is_marked_reviewed_only_on_purpose(dashboard):
    page, store, month, _ = dashboard
    store.record_extraction_failure(
        "pendiente", "avisos@example.test", "Aviso sin extraer",
        month + "-06T12:00:00-05:00", month + "-06", "dinero / banco", "merchant",
    )
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.locator("#coverage-month").select_option(month)
    # The notice in the queue leaves the month partial; the line says what is still open.
    summary = page.locator("#coverage-summary")
    expect(summary).to_contain_text("Cobertura: parcial")
    expect(summary).to_contain_text("Falta: 1 movimiento por decidir y 1 aviso sin extraer")
    page.locator("#coverage-note").fill("Revisado a mano")
    # A notice still to extract blocks the review, as on the server.
    page.get_by_role("button", name="Marcar revisado").click()
    expect(page.locator("#global-message")).to_contain_text("tiene 1 aviso sin extraer: resuélvelos en Decisión")
    store.dismiss_failure("pendiente")
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.locator("#coverage-month").select_option(month)
    page.locator("#coverage-note").fill("Revisado a mano")
    # A movement still to decide only asks first; cancelling saves nothing.
    asked, sent = [], []
    page.on("request", lambda request: sent.append(request.method) if request.url.endswith("/api/coverage") else None)
    page.once("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))
    page.get_by_role("button", name="Marcar revisado").click()
    assert "aún tiene 1 movimiento por decidir. ¿Marcarlo revisado de todos modos?" in asked[0]
    assert not any(row["status"] == "reviewed" for row in store.state()["coverage"])
    page.once("dialog", lambda dialog: dialog.accept())
    with page.expect_response(lambda response: response.url.endswith("/api/coverage")) as saved:
        page.get_by_role("button", name="Marcar revisado").click()
    assert saved.value.status == 200
    # Any request from the cancelled click would have left before this one: there was none.
    assert sent == ["POST"]
    assert [row["status"] for row in store.state()["coverage"] if row["month"] == month] == ["reviewed"]


def test_with_little_height_the_tabs_scroll_with_the_page(dashboard):
    page, _, _, _ = dashboard
    nav = page.locator(".sticky-nav")
    assert nav.evaluate("nav => getComputedStyle(nav).position") == "sticky"
    page.set_viewport_size({"width": 640, "height": 360})
    assert nav.evaluate("nav => getComputedStyle(nav).position") == "static"
