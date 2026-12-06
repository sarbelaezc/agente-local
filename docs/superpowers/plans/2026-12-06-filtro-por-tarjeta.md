# Gasto por medio de pago Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Guardar la tarjeta de crédito (franquicia y 4 dígitos) de cada movimiento y permitir ver el gasto de Mes y Año por medio de pago, con un interruptor en las tarjetas de categorías.

**Architecture:** Dos columnas nuevas en `transactions`. Los avisos aportan los dígitos de su propio texto (sin el modelo) y la conciliación de extractos completa franquicia y dígitos de los movimientos que empareja. `Store.state()` resuelve cada movimiento a una clave de tarjeta (uniendo números por `card_series`) y entrega la lista de tarjetas con su nombre. El panel agrupa por esa clave al elegir «Medio de pago».

**Tech Stack:** Python 3.12, SQLite, HTML/JS sin dependencias del panel, pytest + Playwright.

**Spec:** `docs/superpowers/specs/2026-12-06-filtro-por-tarjeta-design.md`

## Global Constraints

- Ningún cambio altera decisiones, importes, categorías ni reglas.
- El modelo nunca decide la tarjeta: solo texto literal del aviso o el extracto.
- El extracto nunca reemplaza un número que dio el aviso; solo completa vacíos (y la franquicia de un número igual).
- Cada número que pone el extracto queda auditado como `card-from-statement`.
- Textos del panel en español, mayúscula inicial (regla de `AGENTS.md`); `test_every_text_of_the_panel_starts_in_uppercase` debe seguir pasando.
- Tests nunca leen `.local/`.
- Commits Conventional en español, con `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`; push a `feature/filtro-tarjetas` tras cada commit.
- Tests: `.\.venv\Scripts\python.exe -m pytest tests\monthly_close` (PowerShell).

## Review Focus

1. Un aviso con dos números «T.Cred» distintos (o un ingreso / pago de tarjeta): no guarda tarjeta. → Task 2.
2. Un movimiento con número del aviso emparejado con una línea de extracto de otro número: conserva el del aviso. → Task 1.
3. Una tarjeta renovada (dos números unidos en `card_series`): una sola opción en Medio de pago. → Task 3.
4. El mismo número en dos titulares en Hogar: dos medios distintos, cada uno con su titular. → Task 3.
5. Un movimiento en USD con tasa: entra al medio con su valor en COP, como en categorías (el panel ya convierte en `transactions()`). → Task 4.

---

### Task 1: Columnas de tarjeta y relleno desde extractos en el Store

**Files:**
- Modify: `src/monthly_close/store.py` (`HOUSEHOLD_COLUMNS`, `STATE_COLUMNS`, `import_message`, `_complete_from_notice`, `record_statements`)
- Test: `tests/monthly_close/test_monthly_close_cards.py` (nuevo)

**Interfaces:**
- Produces:
  - Columnas `card_product TEXT` y `card_suffix TEXT` en `transactions` (NULL por defecto), agregadas en `HOUSEHOLD_COLUMNS` y en `STATE_COLUMNS`.
  - `import_message` guarda `event.get("card_suffix")` y `event.get("card_product")`. `_complete_from_notice` hace `card_suffix=COALESCE(card_suffix, ?)`.
  - `Store.record_statements(checks, events, twins=None, cards=None) -> int`, con `cards: list[tuple[str, str, str]] | None` = `(row_id, product, suffix)`. Los `events` pueden traer `card_product` y `card_suffix`, que se insertan.
  - Regla de `cards`: si la fila no tiene `card_suffix`, se ponen producto y número. Si tiene el mismo número y le falta producto, se pone el producto. En cualquier otro caso no se toca. Cada cambio se audita con `card-from-statement`, target `row_id` y valor `"{product}:*{suffix}"`.

- [ ] **Step 1: Write the failing tests** en `test_monthly_close_cards.py`, con `make_store` y un helper `purchase(store, ident, **extra)` que importa una compra sintética:
  - `test_a_notice_card_suffix_is_stored`: importar con `card_suffix="1234"` → `state()["transactions"][0]["card_suffix"] == "1234"` y `card_product is None`.
  - `test_a_statement_fills_the_card_of_a_movement_without_one`: `record_statements([], [], cards=[("a", "TARJETA_VISA", "0002")])` → `("TARJETA_VISA", "0002")` y una fila de auditoría `card-from-statement` con valor `TARJETA_VISA:*0002`.
  - `test_a_statement_never_replaces_the_number_from_the_notice`: aviso `1234`, cards `("a","TARJETA_VISA","0002")` → sigue `(None, "1234")`, sin auditoría.
  - `test_a_statement_adds_the_brand_to_the_same_number`: aviso `0002`, cards con `0002` → `("TARJETA_VISA", "0002")`.
  - `test_statement_events_keep_their_card`: un evento `stmt:x` con `card_product`/`card_suffix` entra con ellos.
  - `test_cards_change_no_decision_or_amount`: tras el relleno, `decision`, `amount_minor` y `category` siguen iguales.
- [ ] **Step 2: Run** `.\.venv\Scripts\python.exe -m pytest tests\monthly_close\test_monthly_close_cards.py -v`. Expected: FAIL (columna o parámetro inexistente).
- [ ] **Step 3: Implement** lo descrito en Interfaces. El relleno es un método `_set_statement_cards(db, cards)` llamado dentro de la transacción de `record_statements`, antes de `_decide_fixed_statement_lines`.
- [ ] **Step 4: Run** el archivo y `tests\monthly_close` completo. Expected: PASS.
- [ ] **Step 5: Commit** `feat(cierre): Guarda la tarjeta de cada movimiento y la completa desde los extractos`.

### Task 2: Dígitos de la tarjeta leídos del aviso

**Files:**
- Modify: `src/monthly_close/extraction.py`
- Test: `tests/monthly_close/test_monthly_close_extraction.py`

**Interfaces:**
- Produces: `_card_suffix(source: str) -> str | None`. Devuelve el número si el aviso nombra exactamente un número distinto con `T\.\s?Cred\w*\s+\*(\d{4})` (sin distinguir mayúsculas); si no, `None`. Las tarjetas débito no cuentan. `extract` agrega `card_suffix` a cada propuesta cuyo `kind` no sea `income` ni `card_payment`, en las dos salidas (frases fijas y modelo). El id de la propuesta no cambia.

- [ ] **Step 1: Write the failing tests:**
  - `test_a_credit_card_purchase_keeps_the_cards_digits`: con `PURCHASE` y `FakeExtractionModel(merchant="APORTE FICTICIO*CO", amount_text="COP1.234,56")` → `event["card_suffix"] == "1234"`.
  - Parametrizado `test_no_card_digits_without_one_literal_credit_card`: el cuerpo con «T.Deb \*1234» en lugar de «T.Cred \*1234», y el cuerpo más « Tambien T.Cred \*9999.» → `"card_suffix" not in event or event["card_suffix"] is None`.
  - `test_income_never_takes_card_digits`: `kind="income"` con un aviso de abono que nombra «T.Cred \*1234» → sin `card_suffix`. Si ese aviso se reclasifica como compra por la frase fija, usar un cuerpo de ingreso de `builders` y agregarle el texto.
- [ ] **Step 2: Run** `... -m pytest tests\monthly_close\test_monthly_close_extraction.py -v`. Expected: los nuevos FAIL.
- [ ] **Step 3: Implement** `_card_suffix` y un `_with_card(proposals, source)` aplicado a ambos `return` de `extract`.
- [ ] **Step 4: Run** `tests\monthly_close`. Expected: PASS (ningún test existente compara el diccionario completo; si alguno lo hace, agrega la clave esperada).
- [ ] **Step 5: Commit** `feat(cierre): Lee los dígitos de la tarjeta de crédito del aviso`.

### Task 3: Conciliación que pasa las tarjetas y estado con la tarjeta resuelta

**Files:**
- Modify: `src/monthly_close/statements.py` (`missing_event`), `src/monthly_close/main.py` (`reconcile_statements`), `src/monthly_close/store.py` (`state`, refactor de la raíz de `_join_card_series`)
- Test: `tests/monthly_close/test_monthly_close_statements.py`, `tests/monthly_close/test_monthly_close_cards.py`

**Interfaces:**
- Consumes: `record_statements(..., cards=...)` de la Task 1.
- Produces:
  - `missing_event` agrega `card_product`/`card_suffix` cuando `statement.product in CARD_PRODUCTS` (importar de `store` crearía un ciclo; define el mismo conjunto en `statements.py` como `CARD_PRODUCTS` y haz que `store.py` lo importe de allí).
  - `reconcile_statements` pasa `cards=[(row_id, c.statement.product, c.statement.suffix) for c, row_id in report.matched if c.statement.product in CARD_PRODUCTS]`.
  - `Store._series_root(db) -> Callable[[tuple[str,str,str]], tuple[str,str,str]]`, extraído de `_join_card_series` (que pasa a usarlo).
  - `state()["transactions"][i]["card"]`: `str | None`, la clave `"{owner}|{product}|{suffix}"` de la raíz de la serie. Un número sin producto toma el único producto de tarjeta con ese número en los `statement_checks` del mismo titular; si no hay uno solo, la clave es `"{owner}||{suffix}"`.
  - `state()["cards"]`: `list[{"key", "owner", "label"}]` para cada clave usada, con `label` igual a nombre corto + números de la serie en orden: `"Visa *1111 / *2222"`. Nombres cortos: `TARJETA_VISA` → `Visa`, `TARJETA_MASTERCARD` → `Mastercard`, `TARJETA_AMEX` → `Amex`; sin producto, `Tarjeta *1234`.

- [ ] **Step 1: Write the failing tests:**
  - En `test_monthly_close_statements.py`, extender el patrón de `test_each_mailbox_statements_reconcile_against_its_owners_movements` en un test nuevo, `test_reconciliation_stores_the_card_of_matched_and_imported_lines`: la compra emparejada `visa-purchase` queda con `("TARJETA_VISA", "0002")`, y toda fila `stmt:` de la Visa también.
  - En `test_monthly_close_cards.py`:
    - `test_state_names_each_card`: movimiento con `TARJETA_VISA/0002` → `tx["card"] == "titular1|TARJETA_VISA|0002"` y `cards == [{"key": ..., "owner": "titular1", "label": "Visa *0002"}]`.
    - `test_a_renewed_card_is_one_card`: `statement_checks` de Visa 1111 (ene) y 2222 (mar) del mismo titular, con `decide_card_series("titular1","TARJETA_VISA","2222","TARJETA_VISA:1111")`; movimientos con cada número → los dos con la misma `card` y la etiqueta `"Visa *1111 / *2222"`. Usa el helper `check` de `test_monthly_close_reconciliation.py` copiado o importado.
    - `test_a_notice_number_takes_the_brand_of_its_statements`: aviso `0002` sin producto y un `statement_check` Visa `0002` del titular → `card == "titular1|TARJETA_VISA|0002"`.
    - `test_the_same_number_of_two_owners_is_two_cards`: dos titulares con `0002` → dos claves.
    - `test_an_unknown_number_is_a_card_of_its_own`: `card_suffix="7777"` sin extractos → `"titular1||7777"`, label `"Tarjeta *7777"`.
- [ ] **Step 2: Run** los dos archivos. Expected: FAIL.
- [ ] **Step 3: Implement** lo descrito en Interfaces.
- [ ] **Step 4: Run** `tests\monthly_close`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(cierre): Une la tarjeta de cada movimiento con sus extractos y renovaciones`.

### Task 4: Interruptor «Categoría | Medio de pago» en Mes

**Files:**
- Modify: `src/monthly_close/dashboard.html`
- Test: `tests/monthly_close/test_monthly_close_dashboard.py`

**Interfaces:**
- Consumes: `tx.card`, `state.data.cards` (Task 3).
- Produces (JS, reutilizado por la Task 5):
  - `state.breakdown`: `"category" | "medium"`, en la URL como `by=medio` (sin el parámetro, `category`). `state.medium`: clave abierta o `null`, que no va en la URL y vuelve a `null` al cambiar de titular.
  - `mediumOf(tx) -> {key, label}`: la tarjeta si `tx.card`. Si no, la cuenta (`tx.account`, salvo `Desconocida`/vacía), con clave `account:<texto>`. Si tampoco, `{key: "none", label: "Sin identificar"}`. En Hogar, la etiqueta de la tarjeta lleva ` · <titular>`.
  - `mediumColor(key)`: color estable por clave. Usa la paleta de `categoryColorsFor`; «Sin identificar» va en gris `--muted`.
  - `breakdownSwitch()`: grupo de dos botones con `aria-pressed` («Categoría», «Medio de pago») en el encabezado de la tarjeta.
- Comportamiento:
  - «Categoría»: igual que hoy.
  - «Medio de pago»: el título pasa a «Gasto por medio de pago». La dona y la leyenda agrupan `counted(items)` por `mediumOf`, de mayor a menor con «Sin identificar» al final. Tocar un medio pone `state.medium` y muestra, en la misma tarjeta, un botón «Todos los medios» y la dona por categoría solo de ese medio, cuyo toque abre `openCategoryDetail` como hoy.
  - Generaliza `renderDonut(items)` a `renderDonut(entries, colorOf, onPick, label)` para no duplicar el SVG.
  - Se elimina la ficha «Cuentas de pago» (`#account-ranking`, su `<article>`, su `renderRanking` y el CSS `.account-list` si queda sin uso).
  - Las líneas de movimiento (`appendFlags` o el texto de origen) muestran la tarjeta («Visa \*0002») cuando `tx.card` existe.

- [ ] **Step 1: Write the failing tests** (fixture `dashboard`; importar movimientos decididos con `card_product`/`card_suffix` y `page.reload()`):
  - `test_spending_can_be_seen_by_payment_method`: dos compras Visa 0002 (`120,00` y `30,00`) y una sin tarjeta con `account="Desconocida"`. Clic en «Medio de pago» → la leyenda de `#category-chart` contiene «Visa \*0002» con `150,00` y «Sin identificar» al final; la URL tiene `by=medio`; tras `reload` sigue en medio de pago.
  - `test_opening_a_payment_method_shows_its_categories`: clic en la fila «Visa \*0002» → aparecen «Todos los medios» y las categorías solo de esa tarjeta; «Todos los medios» vuelve.
  - `test_the_payment_accounts_card_is_gone`: `page.locator("#account-ranking").count() == 0`.
  - Que `test_every_text_of_the_panel_starts_in_uppercase` siga pasando.
- [ ] **Step 2: Run** `... -m pytest tests\monthly_close\test_monthly_close_dashboard.py -v -k "payment_method or payment_accounts or uppercase"`. Expected: los nuevos FAIL.
- [ ] **Step 3: Implement** lo descrito.
- [ ] **Step 4: Run** `tests\monthly_close`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(cierre): Muestra el gasto del mes por medio de pago`.

### Task 5: Medio de pago en Año

**Files:**
- Modify: `src/monthly_close/dashboard.html` (`renderYear`, `renderYearChart`)
- Test: `tests/monthly_close/test_monthly_close_dashboard.py`

**Interfaces:**
- Consumes: `state.breakdown`, `state.medium`, `mediumOf`, `mediumColor`, `breakdownSwitch` (Task 4).
- Comportamiento:
  - «Categorías del año» lleva el mismo interruptor (una sola elección compartida con Mes).
  - En medio de pago, con `state.medium == null`, la tarjeta lista los medios con barras y porcentaje, y cada fila abre ese medio. Con un medio abierto, muestra «Todos los medios» y las categorías de ese medio.
  - «Totales mensuales por categoría»: sin medio abierto, apila los medios por mes (título «Totales mensuales por medio de pago») con `mediumColor`. Con un medio abierto, apila las categorías solo de ese medio.
  - Los buckets guardan también un `Map` por medio, calculado junto al de categorías.

- [ ] **Step 1: Write the failing test** `test_the_year_follows_the_payment_method_switch`: Visa 0002 en dos meses del año y un movimiento sin tarjeta. En Año, clic en «Medio de pago» → `#year-categories` contiene «Visa \*0002» y la leyenda `#year-category-legend` lista los medios. Clic en la fila de Visa → la leyenda lista solo sus categorías. Volver a Mes conserva «Medio de pago».
- [ ] **Step 2: Run** con `-k year_follows`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests\monthly_close`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(cierre): Muestra el gasto del año por medio de pago`.

### Task 6: Documentación

**Files:**
- Modify: `docs/cierre-mensual.md` (El panel › Mes y Año; Conciliar extractos: el número de la tarjeta; Estado: pendiente validar con datos reales), `README.md` (sección del cierre, si nombra lo que muestra el panel), `docs/desarrollo.md` (lista de tests si enumera archivos: agregar `test_monthly_close_cards.py`).

- [ ] **Step 1:** Documentar en español, sin historia: el interruptor, el desglose por medio, «Sin identificar», que los números vienen del aviso o del extracto (nunca del modelo), que los avisos anteriores sin extracto se completan con el siguiente corte, y que la ficha «Cuentas de pago» ya no existe.
- [ ] **Step 2: Run** `.\.venv\Scripts\python.exe -m pytest` completo. Expected: PASS.
- [ ] **Step 3: Commit** `docs(cierre): Documenta el gasto por medio de pago`.
