"""Household panel flow in Chromium, with synthetic data only."""
from __future__ import annotations

import re
from datetime import datetime

import pytest
from playwright.sync_api import expect

from builders import file_imported
from monthly_close.domain import configure_owners


MONTH = "2026-03"


def member(event_id: str, amount: int, kind: str, decision: str | None, **extra) -> dict:
    return {
        "id": f"titular2:{event_id}", "message_id": f"titular2-import:{event_id}", "owner": "titular2",
        "day": f"{MONTH}-1{len(event_id) % 9}", "time": "10:15", "merchant": extra.pop("merchant", "MERCADO SINTETICO"),
        "account": "TC *0001", "account_label": None, "amount_minor": amount, "currency": "COP",
        "category": extra.pop("category", "Compras"), "kind": kind, "decision": decision,
        "reason": "Sintetico.", "group_key": extra.pop("group_key", None), "note": None,
        "category_uncertain": extra.pop("category_uncertain", 0),
    }


@pytest.fixture
def household(make_store, start_panel, new_page):
    store = make_store()
    store.import_message("s1", [{
        "id": "s1", "message_id": "s1", "day": f"{MONTH}-02", "merchant": "TIENDA S",
        "account": "Tarjeta A", "amount_minor": 100000, "currency": "COP", "category": "Compras",
        "kind": "purchase", "decision": "personal", "reason": "Revisar.",
    }])
    store.import_message("s2", [{
        "id": "s2", "message_id": "s2", "day": f"{MONTH}-03", "merchant": "Transferencia a cuenta *0002",
        "account": "Tarjeta A", "amount_minor": 40000, "currency": "COP", "category": "Otros gastos",
        "kind": "transfer", "decision": None, "reason": "Revisar.",
    }])
    store.decide("s2", "family")
    file_imported(store, [
        member("m1", 20000, "purchase", "personal", category_uncertain=1),
        member("m22", 5000, "card_payment", "third_party_payment", category="Pagos de otras personas"),
        member("m333", 3000, "transfer", None, category="Otros gastos", group_key="tr:55550009999"),
        member("m4444", 7000, "transfer", None, category="Otros gastos", group_key="tr:55550009999"),
    ])
    url = start_panel(store, merchant_aliases={"Uber": ["UBER"]})
    page = new_page(viewport={"width": 1280, "height": 1000})
    page.set_default_timeout(10_000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(f"{url}/?month={MONTH}&year={MONTH[:4]}&currency=COP")
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    yield page, store, errors
    # Every panel test also proves the page raised no JavaScript error.
    assert not errors, f"Errores de JavaScript en el panel: {errors}"


def spend(page) -> str:
    return page.locator("#month-metrics .metric").filter(has_text="Gasto del mes").inner_text()


def choose(page, owner: str) -> None:
    page.locator("#owner-switch").get_by_role("button", name=owner, exact=True).click()


def test_owner_switch_separates_members_and_household_adds_them(household):
    page, store, _ = household
    assert page.locator('#owner-switch button[aria-pressed="true"]').inner_text() == "Hogar"
    # Hogar: 1000 + 400 (Titular uno) + 200 − 50 (Titular dos) = 1550.
    assert re.search(r"\b1[.\s]?550,00", spend(page))
    legend = spend(page)
    assert "Personal Titular uno" in legend and "Personal Titular dos" in legend and "Familiar" in legend
    choose(page, "Titular uno")
    assert re.search(r"\b1[.\s]?400,00", spend(page))
    assert "Titular dos" not in page.locator("#category-details").inner_text()
    choose(page, "Titular dos")
    assert re.search(r"\b150,00", spend(page))
    assert "abonos de terceros" in spend(page)
    assert "owner=titular2" in page.url
    choose(page, "Hogar")
    details = page.locator("#category-details")
    details.locator("summary").first.click()
    assert "Categoría por confirmar" in details.inner_text()


def test_each_members_card_is_its_own_payment_method_in_the_household(household):
    """Both members pay with a Mastercard: the digits, or the member when none is known yet, tell them apart."""
    page, store, _ = household
    master = "Tarjeta de crédito Master"
    for owner, suffix, amount in (("titular1", "1111", 30000), ("titular2", "2222", 20000)):
        store.import_message(f"master-{owner}", [
            {"id": f"{owner}-card", "message_id": f"master-{owner}", "day": f"{MONTH}-05", "merchant": "MERCADO",
             "account": master, "amount_minor": amount, "currency": "COP", "category": "Compras",
             "kind": "purchase", "decision": "personal", "reason": "Sintetico.",
             "card_product": "TARJETA_MASTERCARD", "card_suffix": suffix},
            {"id": f"{owner}-no-number", "message_id": f"master-{owner}", "day": f"{MONTH}-06", "merchant": "FARMACIA",
             "account": master, "amount_minor": amount + 1000, "currency": "COP", "category": "Compras",
             "kind": "purchase", "decision": "personal", "reason": "Sintetico."},
        ], owner=owner)
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.get_by_role("button", name="Medio de pago", exact=True).click()
    labels = page.locator("#category-chart .legend-label").all_text_contents()
    for label in (
        "Mastercard *1111 · Titular uno", "Mastercard *2222 · Titular dos",
        f"{master} sin número · Titular uno", f"{master} sin número · Titular dos",
    ):
        assert label in labels, labels
    choose(page, "Titular dos")
    labels = page.locator("#category-chart .legend-label").all_text_contents()
    assert "Mastercard *2222" in labels and f"{master} sin número" in labels, labels
    assert not any("1111" in label for label in labels)


def test_owner_switch_lists_every_configured_member(make_store, start_panel, new_page):
    configure_owners({"titular1": "Ana", "titular2": "Luz", "titular3": "Teo"})
    url = start_panel(make_store())
    page = new_page(viewport={"width": 1280, "height": 1000})
    page.set_default_timeout(10_000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    # A link to a member the configuration no longer has opens the household view.
    page.goto(f"{url}/?month={MONTH}&owner=titular9")
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    switch = page.locator("#owner-switch button")
    assert switch.all_inner_texts() == ["Ana", "Luz", "Teo", "Hogar"]
    assert page.locator('#owner-switch button[aria-pressed="true"]').inner_text() == "Hogar"
    choose(page, "Teo")
    assert "owner=titular3" in page.url
    assert not errors, f"Errores de JavaScript en el panel: {errors}"


def test_between_members_mark_leaves_money_out_of_household_only(household):
    page, store, _ = household
    choose(page, "Titular uno")
    page.locator("#tab-decisions").click()
    page.locator("#decision-history > summary").click()
    card = page.locator("#history-list .decision-card").filter(has_text="*0002")
    with page.expect_response(lambda response: response.url.endswith("/api/between-owners")) as saved:
        card.get_by_role("button", name="Entre titulares").click()
    assert saved.value.status == 200
    expect(card.get_by_role("button", name="Entre titulares")).to_have_attribute("aria-pressed", "true")
    page.locator("#tab-month").click()
    assert re.search(r"\b1[.\s]?400,00", spend(page))  # unchanged in Titular uno's own view
    choose(page, "Hogar")
    assert re.search(r"\b1[.\s]?150,00", spend(page))
    assert "no cuentan en Hogar" in page.locator("#month-metrics").inner_text()
    assert next(tx for tx in store.state()["transactions"] if tx["id"] == "s2")["between_owners"] == 1


def test_a_pending_transfer_with_a_twin_of_the_other_member_hints_the_mark_without_saving(household):
    page, store, _ = household

    def sent(event_id: str, amount: int, suffix: str) -> dict:
        return {"id": event_id, "message_id": "s5", "day": f"{MONTH}-20", "merchant": f"Transferencia a cuenta *{suffix}",
                "account": "Tarjeta A", "amount_minor": amount, "currency": "COP", "category": "Otros gastos",
                "kind": "transfer", "decision": None, "reason": "Sintetico.", "group_key": f"tr:{suffix}"}

    store.import_message("s5", [
        sent("s5", 300000, "0003"),  # Titular dos received it naming Titular uno two days earlier.
        sent("s6", 12300, "0004"),  # Titular dos sent the same amount: same direction, no twin.
        sent("s7", 45000, "0006"),  # Titular dos received it as a payment to a card.
        sent("s8", 61000, "0007"),  # Titular dos received the same value from a third party.
    ])
    file_imported(store, [  # all on day 18
        member("received", 300000, "income", None, category="Otros ingresos", merchant="Transferencia de TITULAR UNO"),
        member("sentsame", 12300, "transfer", None, category="Otros gastos", group_key="tr:0005"),
        member("cardabon", 45000, "card_payment", "third_party_payment", category="Pago de tarjeta",
               merchant="ABONO SUCURSAL VIRTUAL"),
        member("insurer1", 61000, "income", "income", category="Consignación", merchant="SEGUROS SINTETICOS"),
    ])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    choose(page, "Titular uno")
    page.locator("#tab-decisions").click()
    pending = page.locator("#pending-list")
    twin = pending.locator(".decision-card").filter(has_text="*0003")
    expect(twin.locator(".between-hint")).to_have_text(
        "Parece un traslado con Titular dos: el 18 mar le llegó el mismo valor. Si es así, marca «Entre titulares»."
    )
    expect(pending.locator(".decision-card").filter(has_text="*0004").locator(".between-hint")).to_have_count(0)
    expect(pending.locator(".decision-card").filter(has_text="*0006").locator(".between-hint")).to_contain_text(
        "Parece un traslado con Titular dos"
    )
    expect(pending.locator(".decision-card").filter(has_text="*0007").locator(".between-hint")).to_have_count(0)
    # The hint saves nothing: the movement stays unmarked and undecided.
    saved = next(tx for tx in store.state()["transactions"] if tx["id"] == "s5")
    assert saved["between_owners"] == 0 and saved["decision"] is None
    with page.expect_response(lambda response: response.url.endswith("/api/between-owners")):
        twin.get_by_role("button", name="Entre titulares").click()
    expect(pending.locator(".decision-card").filter(has_text="*0003").locator(".between-hint")).to_have_count(0)


def test_a_transfer_between_members_counts_once_in_the_household_tile(household):
    page, store, _ = household
    # Titular uno pays Titular dos's card: one notice in each mailbox for the same money.
    store.import_message("s4", [{
        "id": "s4", "message_id": "s4", "day": f"{MONTH}-20", "merchant": "Transferencia a tarjeta de credito *0001",
        "account": "Tarjeta A", "amount_minor": 300000, "currency": "COP", "category": "Otros gastos",
        "kind": "transfer", "decision": "personal", "reason": "Sintetico.",
    }])
    file_imported(store, [
        member("m7777777", 300000, "card_payment", "third_party_payment", category="Pago de tarjeta"),
        # A received transfer whose sending notice never arrived still counts.
        member("m55555", 50000, "income", "income", category="Otros ingresos"),
    ])
    with store.connect() as db:
        db.execute(
            "UPDATE transactions SET between_owners=1 WHERE id IN ('s4','titular2:m7777777','titular2:m55555')",
        )
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    tile = page.locator("#month-metrics .metric.minor").filter(has_text="Entre titulares").inner_text()
    assert re.search(r"\b3[.\s]?500,00", tile), tile
    assert "2 traslados · no cuentan en Hogar" in tile


def test_year_view_shows_income_for_each_member_and_household(household):
    page, store, _ = household
    store.import_message("s3", [{
        "id": "s3", "message_id": "s3", "day": f"{MONTH}-15", "merchant": "EMPRESA SINTETICA",
        "account": "Tarjeta A", "amount_minor": 300000, "currency": "COP", "category": "Nómina",
        "kind": "income", "decision": "income", "reason": "Revisar.",
    }])
    file_imported(store, [member("m55555", 50000, "income", "income", category="Nómina")])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.locator("#tab-year").click()
    for owner, income in [("Hogar", r"3[.\s]?500,00"), ("Titular uno", r"3[.\s]?000,00"), ("Titular dos", r"\b500,00")]:
        choose(page, owner)
        metric = page.locator("#year-metrics .metric").filter(has_text="Ingresos del año").inner_text()
        assert re.search(income, metric), (owner, metric)
        assert page.locator("#year-income-chart rect").count() >= 1, owner
        assert re.search(income, page.locator("#year-table").inner_text()), owner


def test_year_summary_capitalizes_months_and_leaves_months_without_data_blank(household):
    page, store, _ = household
    page.clock.set_fixed_time(datetime(2026, 11, 16, 12))  # January elapsed, December still to come
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    page.locator("#tab-year").click()
    rows = page.locator("#year-table tbody tr")
    expect(rows).to_have_count(12)
    march = rows.nth(2).locator("td")
    assert march.first.inner_text() == "Marzo de 2026"
    # A month with data shows a dash for the kinds it did not have; the balance is always computed.
    assert march.nth(1).inner_text() != "—"  # spending
    assert march.nth(2).inner_text() != "—"  # personal spending
    assert [march.nth(index).inner_text() for index in (5, 7, 8)] == ["—", "—", "—"]  # income, investments, cash
    assert re.fullmatch(r"[+−]?[\d.\s]+,\d{2}", march.nth(6).inner_text())  # balance, currency in the caption
    assert "Importes en COP" in page.locator("#year-table caption").inner_text()
    # An elapsed month without movements shows dashes, never 0,00.
    january = rows.nth(0).inner_text()
    assert january.startswith("Enero de 2026")
    assert "—" in january and "0,00" not in january
    # A month still to come waits for the bank's notices.
    december = rows.nth(11)
    assert december.locator("td").nth(1).inner_text() == "Sin notificaciones del banco aún"
    assert "0,00" not in december.inner_text()


def test_month_view_is_interactive_like_the_reference_dashboard(household):
    page, store, _ = household
    for event_id, day, merchant, amount, kind, decision, category in [
        ("u1", "20", "UBER RIDES", 15000, "purchase", "personal", "Transporte"),
        ("u2", "21", "UBER *TRIP", 25000, "purchase", "personal", "Transporte"),
        ("s3", "15", "EMPRESA SINTETICA", 300000, "income", "income", "Nómina"),
    ]:
        store.import_message(event_id, [{
            "id": event_id, "message_id": event_id, "day": f"{MONTH}-{day}", "merchant": merchant,
            "account": "Tarjeta A", "amount_minor": amount, "currency": "COP", "category": category,
            "kind": kind, "decision": decision, "reason": "Sintetico.",
        }])
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    tip = page.locator("#tip")

    # Instant tooltip on a chart slice, and on keyboard focus of a calendar day.
    # Point at the top of the ring (viewBox 240 × 190, center 120,95, radius 54–84).
    box = page.locator("#category-chart-svg").bounding_box()
    page.mouse.move(box["x"] + box["width"] * 121 / 240, box["y"] + box["height"] * 25 / 190)
    expect(tip).to_be_visible()
    assert re.search(r"(Transporte|Compras): .*COP \(", tip.inner_text())
    day = page.locator('#calendar button.day-cell[data-tip*=", 2 "]')
    day.focus()
    expect(tip).to_contain_text(re.compile(r"1[.\s]?000,00"))

    # A day opens its movements and closes on a second click.
    day.click()
    detail = page.locator("#day-detail")
    expect(detail).to_be_visible()
    assert "TIENDA S" in detail.inner_text() and "Personal" in detail.inner_text()
    expect(page.locator("#calendar button.day-cell.selected")).to_have_count(1)
    page.locator("#calendar button.day-cell.selected").click()
    expect(detail).to_be_hidden()
    assert page.locator("#calendar div.day-cell:not(.empty)").count() > 0  # days without spending stay plain

    # Rankings have proportional bars and group the same merchant written two ways
    # under the name configuracion.yaml gives it.
    merchants = page.locator("#merchant-ranking").inner_text()
    assert "Uber · 2" in merchants and "UBER RIDES" not in merchants
    assert page.locator("#weekday-chart .bar-row").count() == 7
    assert page.locator("#merchant-ranking .bar-fill").count() >= 2

    # The income card takes you to its list in «Ingresos por tipo», opened and in view.
    income = page.locator("#month-metrics .metric").filter(has_text="Ingresos").first
    assert income.locator("summary").count() == 0
    income.get_by_role("button", name="Ver el ingreso").click()
    listing = page.locator("#income-card .inline-detail")
    expect(listing).to_have_attribute("open", "")
    expect(listing.get_by_text("EMPRESA SINTETICA")).to_be_in_viewport()
    expect(listing.locator("summary")).to_be_focused()
    # Third-party payments open from their tile.
    spending = page.locator("#month-metrics .metric").filter(has_text="Gasto del mes")
    assert spending.locator("summary").count() == 0  # the spending card only shows the subtraction
    paid_back = page.locator("#month-metrics .metric.minor").filter(has_text="Abonos de terceros")
    paid_back.locator("summary", has_text="Ver el abono").click()
    assert "Pagos de otras personas" in paid_back.inner_text()


def test_months_live_under_the_tabs_and_only_in_the_month_view(household):
    page, store, _ = household
    page.clock.set_fixed_time(datetime(2026, 11, 16, 12))  # the current month is of the same year
    page.reload()
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    chips = page.locator("#month-chips")
    expect(chips).to_be_visible()
    assert chips.bounding_box()["y"] > page.locator(".tabs").bounding_box()["y"]
    # Chronological, short, with the year where it changes.
    months = chips.locator("button").evaluate_all("items => items.map(item => item.dataset.month)")
    assert months[0] == MONTH
    assert months == sorted(months)
    expect(chips.locator("button").first).to_have_attribute("aria-label", "Marzo de 2026")
    assert chips.locator("button").first.inner_text().startswith("Mar")
    assert "2026" in chips.locator("button").first.inner_text()
    assert "2026" not in chips.locator("button").nth(1).inner_text()  # same year: no repeat
    expect(chips.locator('button[aria-pressed="true"]')).to_have_attribute("data-month", MONTH)

    # The Decision tab shows how many destinations are pending, from any tab.
    expect(page.locator("#decision-badge")).to_have_text("1")
    expect(page.locator("#tab-decisions")).to_have_attribute("aria-label", "Decisión, 1 destino por decidir")

    page.locator("#tab-year").click()
    expect(chips).to_be_hidden()
    expect(page.locator("#coverage-summary")).to_be_hidden()
    page.locator("#tab-decisions").click()
    expect(chips).to_be_hidden()

    # A month of the year view opens the month tab on it.
    page.locator(f'#month-chips button:not([data-month="{MONTH}"])').first.evaluate("button => button.click()")
    page.locator("#tab-year").click()
    page.locator("#year-table").get_by_role("button", name="Ver marzo de 2026 en la pestaña Mes").click()
    expect(page.locator("#tab-month")).to_have_attribute("aria-selected", "true")
    expect(chips.locator('button[aria-pressed="true"]')).to_have_attribute("data-month", MONTH)
    assert f"month={MONTH}" in page.url and "tab=month" in page.url

    # A category of the donut opens its movements in the detail.
    page.locator("#category-chart").get_by_role("button", name=re.compile("^Compras:")).click()
    expect(page.locator('#category-details details[data-category="Compras"]')).to_have_attribute("open", "")


def test_destination_card_decides_every_pending_payment_with_audit(household):
    page, store, _ = household
    page.locator("#tab-decisions").click()
    summary = page.locator("#decision-summary").inner_text()
    assert "1" in summary and "Destino · " in summary
    card = page.locator("#pending-list .group-card")
    assert card.count() == 1
    assert "Transferencia a la cuenta *55550009999" in card.inner_text()
    assert "2 movimientos" in card.inner_text()
    card.get_by_label("Aplicar también a pagos futuros a este destino").check()
    with page.expect_response(lambda response: response.url.endswith("/api/decision-group")) as saved:
        card.get_by_role("button", name=re.compile("^Familiar: 2 movimientos")).click()
    assert saved.value.status == 200
    expect(page.locator("#pending-list .group-card")).to_have_count(0)
    decided ={tx["id"]: tx["decision"] for tx in store.state()["transactions"]}
    assert decided["titular2:m333"] == decided["titular2:m4444"] == "family"
    with store.connect() as db:
        audited = db.execute(
            "SELECT target FROM audit WHERE action='decision-group-local-user' ORDER BY target",
        ).fetchall()
    assert [row["target"] for row in audited] == ["titular2:m333", "titular2:m4444"]
    assert store.state()["group_rules"][0]["decision"] == "family"
    page.locator("#tab-month").click()
    assert re.search(r"\b1[.\s]?650,00", spend(page))  # + 100 in family spending


def tiles_page(make_store, start_panel, new_page, **options):
    """A month with two secondary tiles side by side: third-party payments and card payments."""
    store = make_store()
    file_imported(store, [
        member("m1", 20000, "purchase", "personal"),
        member("m22", 5000, "card_payment", "third_party_payment", category="Pagos de otras personas"),
        member("m333", 9000, "card_payment", "exclude", category="Pago de tarjeta"),
    ])
    page = new_page(viewport={"width": 1280, "height": 1000}, **options)
    page.goto(f"{start_panel(store)}/?month={MONTH}&currency=COP")
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")
    return page


def open_paid_back(page) -> tuple[list[int], int]:
    """Opens the third-party tile; returns the height of its list over the next frames and
    the tile animations running in the frame they start, before a slow machine ends them."""
    return page.evaluate("""async () => {
        const strip = document.querySelector('#month-metrics .metric-strip');
        const detail = Array.from(document.querySelectorAll('#month-metrics .metric.minor'))
            .find(tile => tile.textContent.includes('Abonos de terceros')).querySelector('details');
        detail.querySelector('summary').click();
        const heights = [Math.round(detail.getBoundingClientRect().height)];
        // The click's own frame callback, registered first, starts the slide before this one.
        const animations = await new Promise(done => requestAnimationFrame(
            () => done(strip.getAnimations({ subtree: true }).length)));
        for (let frame = 1; frame < 4; frame++) {
            await new Promise(done => setTimeout(done, 50));
            heights.push(Math.round(detail.getBoundingClientRect().height));
        }
        return [heights, animations];
    }""")


def tab_animations_on_click(page, tab: str, panel: str) -> int:
    """Animations of a panel right after its tab is clicked, read before they can end."""
    return page.evaluate(
        """([tab, panel]) => {
            document.querySelector(tab).click();
            return document.querySelector(panel).getAnimations().length;
        }""",
        [tab, panel],
    )


def test_opening_a_tile_list_slides_the_tiles_and_unfolds_the_list(make_store, start_panel, new_page):
    page = tiles_page(make_store, start_panel, new_page)
    assert page.locator("#month-metrics .metric-strip > .metric").count() == 2
    heights, animations = open_paid_back(page)
    # The tiles slide from where they were and the list unfolds from its summary.
    assert animations >= 2
    assert heights == sorted(heights) and heights[0] < heights[-1], heights
    # The state changed at once: the list is already there to read.
    paid_back = page.locator("#month-metrics .metric.minor").filter(has_text="Abonos de terceros")
    expect(paid_back.locator("details")).to_have_attribute("open", "")
    assert "Pagos de otras personas" in paid_back.inner_text()
    assert tab_animations_on_click(page, "#tab-year", "#panel-year") == 1  # the tab fades in


def test_reduced_motion_changes_the_dashboard_without_animations(make_store, start_panel, new_page):
    page = tiles_page(make_store, start_panel, new_page, reduced_motion="reduce")
    heights, animations = open_paid_back(page)
    assert animations == 0
    assert len(set(heights)) == 1, heights  # the list is at its full height from the first frame
    assert tab_animations_on_click(page, "#tab-year", "#panel-year") == 0
