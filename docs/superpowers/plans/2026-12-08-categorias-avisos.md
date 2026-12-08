# Categoría de las compras de avisos — plan de implementación

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Las compras extraídas de avisos reciben su categoría con la cadena reglas → decisiones anteriores → Ollama con ejemplos que ya usan los extractos, y `evaluate-model` mide ese camino.

**Architecture:** `rule_suggestions.py` separa la historia de decisiones de la base (para construirla una vez por escaneo y, en la evaluación, sin el propio aviso) y generaliza la propuesta de categorías de extractos a cualquier lista de movimientos. `main._walk` la aplica a cada aviso antes de importarlo; `evaluation.run_case` la aplica igual.

**Tech Stack:** Python 3.12, pytest, Ollama local (nunca en pytest).

**Spec:** `docs/superpowers/specs/2026-12-08-categorias-avisos-design.md`

## Global Constraints

- Solo cambia la categoría (y la razón) de movimientos `kind == "purchase"`; nada se decide; el prompt de extracción no cambia.
- Una `LocalModelError` en este paso no detiene el `import`: se usan reglas e historial y se avisa una vez con `attention("Ollama no respondio: las categorias se sugirieron solo con tus reglas y decisiones anteriores.")` (mismo texto que los extractos).
- La evaluación nunca escribe en `close.sqlite3` y, para un caso real, la historia excluye los movimientos con `message_id == case.mail.id`.
- Pruebas sin Ollama ni `.local/`; PEP 8; nombres en inglés; textos en español; sin `except Exception`.
- Commits Conventional Commits en español con trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` y push a `feature/categorias-avisos`.
- Tests: `.\.venv\Scripts\python.exe -m pytest tests\monthly_close -q`.

## Review Focus

- Un aviso con dos compras de comercios distintos: cada una recibe su categoría, y una sin regla ni historial va al modelo junto con las demás desconocidas del aviso. → Task 1.
- Un comercio decidido con dos categorías distintas: no se resuelve por historial (va al modelo), como hoy en extractos. → Task 1 (cubierto por pruebas existentes; verificar que siguen pasando).
- La historia construida una sola vez por escaneo no incluye las decisiones tomadas en el mismo escaneo (aceptado: nada se decide durante el escaneo salvo reglas). → Task 2.
- Un caso real cuyo comercio solo tiene historia en ese mismo aviso: con la exclusión cae al modelo. → Task 3.

---

### Task 1: Historia y propuesta de categorías reutilizables

**Files:**
- Modify: `src/monthly_close/rule_suggestions.py`, `src/monthly_close/store.py` (`confirmed_purchase_categories` devuelve también `message_id`)
- Modify (call site): `src/monthly_close/main.py:~693` (extractos)
- Test: `tests/monthly_close/` — el archivo que hoy prueba `rule_suggestions` (búscalo con `grep -l rule_suggestions tests/monthly_close`)

**Interfaces:**
- Produces:
  - `CategoryHistory.__init__(self, purchases: list[dict], rules: list[dict], categories: list[str])` — `purchases` son filas `{merchant, category, message_id}`; `rules` son filas de `store.rules()`. Mismo comportamiento que hoy.
  - `CategoryHistory.from_store(store: Store, categories: list[str], exclude_message: str | None = None) -> CategoryHistory` — omite las compras con ese `message_id`.
  - `CategoryHistory.empty(categories: list[str]) -> CategoryHistory`.
  - `_categorize(history: CategoryHistory, categories: list[str], model, by_merchant, limit)` — recibe la historia en vez de construirla.
  - `propose_purchase_categories(history: CategoryHistory, categories: list[str], model: CategoryModel | None, events: list[dict], limit: int = 60) -> tuple[dict[str, dict], bool]` — lo que hoy hace `propose_statement_categories` (misma razón añadida, misma tolerancia a `LocalModelError`). `propose_statement_categories` desaparece; su llamada en `main.py` pasa a `propose_purchase_categories(CategoryHistory.from_store(store, store.preferences().categories), ...)`. `suggest_rules` y `suggest_pending_categories` construyen la historia con `from_store` y mantienen su firma.

- [ ] **Step 1: Pruebas que fallan**: `from_store` con `exclude_message` omite esa compra (un comercio que solo tenía esa decisión deja de resolverse por historial); `propose_purchase_categories` con una historia vacía y un modelo falso que responde una categoría → la compra la recibe con razón «…Categoría sugerida por Ollama; confírmala al decidir.»; movimientos no `purchase` no cambian; un modelo que lanza `LocalModelError` → devuelve `failed=True` y reglas/historial siguen aplicando. Las pruebas existentes de extractos y sugerencias siguen pasando sin cambiar sus aserciones.
- [ ] **Step 2: Correr y ver que fallan.**
- [ ] **Step 3: Implementar.**
- [ ] **Step 4: Correr `tests\monthly_close` y ver que pasa.**
- [ ] **Step 5: Commit** `refactor(monthly_close): Separa la historia de categorías y su propuesta para cualquier compra`.

### Task 2: Aplicarla a los avisos en el `import`

**Files:**
- Modify: `src/monthly_close/main.py` (`_walk` / `visit`)
- Modify: `src/monthly_close/evaluation.py` (`RecordingModel.suggest_categories`)
- Modify: `docs/cierre-mensual.md` (sección «Sugerencias de categoría para pendientes» y el paso 2 de «Cómo funciona»)
- Test: `tests/monthly_close/test_monthly_close_scan.py`

**Interfaces:**
- Consumes: Task 1.
- Produces: `RecordingModel.suggest_categories(merchants, categories, examples=None)` delega y suma 1 a `calls`.
- En `_walk`: una historia por escaneo de buzón (`functools.cache`, como `owner_ledgers`), construida con `CategoryHistory.from_store(store, preferences.categories)`. En `visit`, tras `extract` y antes de `store.import_message`: `proposals_by_id, failed = propose_purchase_categories(history(), preferences.categories, <el modelo usado en extract, es decir recorder o model>, proposals)`; si `failed` y aún no se avisó en este escaneo, `attention(...)` con el texto de Global Constraints; tras `import_message`, `store.save_category_suggestions(proposals_by_id, replace=False)` si hay. La captura de `-SaveCases` guarda lo esperado después de este paso.

- [ ] **Step 1: Pruebas que fallan** (en el estilo de `test_scan_queues_invalid_evidence...`): con una regla por comercio para «Tienda», el movimiento importado del aviso queda con la categoría de la regla y su razón lo dice, sin llamar a `suggest_categories`; sin regla ni historial, el modelo falso de `suggest_categories` decide la categoría; un `suggest_categories` que lanza `LocalModelError` no detiene el escaneo, el movimiento se importa con la categoría del extractor y la salida tiene el aviso de Ollama una sola vez; la sugerencia queda guardada (`store.state()["category_suggestions"]` o equivalente).
- [ ] **Step 2: Correr y ver que fallan.**
- [ ] **Step 3: Implementar.** Documentar en `docs/cierre-mensual.md` que las compras de avisos reciben la categoría con la misma cadena que las de extractos.
- [ ] **Step 4: Correr `tests\monthly_close`.**
- [ ] **Step 5: Commit** `feat(monthly_close): Sugiere la categoría de las compras de avisos con tus reglas y decisiones`.

### Task 3: Medirla en `evaluate-model`

**Files:**
- Modify: `src/monthly_close/evaluation.py` (`run_case`, `evaluate`), `src/monthly_close/main.py` (`evaluate_model`)
- Modify: `docs/cierre-mensual.md` (sección de evaluación: los casos reales usan tu historial sin el propio aviso)
- Test: `tests/monthly_close/test_monthly_close_evaluation.py`

**Interfaces:**
- Consumes: Tasks 1–2.
- Produces: `run_case(case: Case, model, history: CategoryHistory | None = None) -> CaseRun` aplica `propose_purchase_categories` tras `extract` con `history or CategoryHistory.empty(categories)`; una `LocalModelError` de este paso se propaga (detiene la evaluación). `evaluate(cases, model, case_set, model_name, history_for: Callable[[Case], CategoryHistory | None] = lambda case: None)`. `evaluate_model` pasa, para casos reales y si existe `close.sqlite3`, `CategoryHistory.from_store(Store.attach(database), case_preferences(case).categories, exclude_message=case.mail.id)`; sintéticos sin historia.

- [ ] **Step 1: Pruebas que fallan**: un caso cuyo comercio tiene una regla en la historia recibe la categoría de la regla sin llamar a `suggest_categories`; un caso real cuya única decisión del comercio es la del propio aviso no la usa (cae al modelo falso); `close.sqlite3` sigue con los mismos bytes.
- [ ] **Step 2: Correr y ver que fallan.**
- [ ] **Step 3: Implementar y documentar.**
- [ ] **Step 4: Correr la suite completa** `.\.venv\Scripts\python.exe -m pytest -q`.
- [ ] **Step 5: Commit** `feat(monthly_close): Mide en la evaluación la categoría sugerida con tu historial`.

### Task 4: Medición real (controlador)

- [ ] `evaluate-model -Cases real` y `-Cases synthetic`; comparar con las corridas anteriores (categoría real 46 %, sintética 82 %) y actualizar «Estado» en `docs/cierre-mensual.md`.
