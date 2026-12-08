# Evaluación del modelo del cierre mensual — plan de implementación

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Un comando `evaluate-model` que mide cuánto acierta la extracción de avisos del cierre mensual (lectores fijos + Ollama + validación) sobre casos sintéticos versionados y casos reales capturados opcionalmente, y compara cada corrida con la anterior.

**Architecture:** Dos módulos nuevos en `src/monthly_close/`: `model_cases.py` (formato, lectura y escritura de casos) y `evaluation.py` (correr casos, puntuar, informe, resultados). `main.py` añade la captura opcional dentro del escaneo y el comando; el lanzador añade el comando y el parámetro de captura.

**Tech Stack:** Python 3.12, pytest, Windows PowerShell 5.1, Ollama local (solo en el comando, nunca en pytest).

**Spec:** `docs/superpowers/specs/2026-12-08-evaluacion-modelo-design.md`

## Global Constraints

- Las pruebas nunca leen ni escriben `.local/` (`tests/conftest.py` redirige `AGENTE_LOCAL_DATA`) y nunca llaman a Ollama.
- Ningún texto real de correo en `tests/` ni en Git; los sintéticos usan remitentes `@example.test` y datos inventados.
- La evaluación no escribe en `close.sqlite3` (solo `SELECT`).
- La captura solo ocurre con `--save-cases` (Python) / `-SaveCases` (lanzador), solo en `scan` sin `--read-only`; `pilot` no captura.
- Textos al usuario en español, sentence case; nombres de código en inglés; PEP 8; tipos en interfaces públicas; sin `except Exception`.
- Commits Conventional Commits en español, imperativo, con trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`; push a `feature/evaluacion-modelo` tras cada commit.
- Tests: `.\.venv\Scripts\python.exe -m pytest tests\monthly_close -q` (PowerShell).

## Review Focus

- Un caso real cuyo movimiento fue absorbido por una fila existente (`import_message` completa una fila de extracto y no crea la suya): la consulta de categoría no encuentra el id y debe conservar la categoría capturada, sin fallar. → Task 3.
- Un archivo de caso dañado o editado a mano con un error (JSON inválido, `confirmed` no booleano, `outcome` desconocido): la evaluación se detiene nombrando el archivo, sin imprimir el cuerpo. → Task 1.
- Carpeta de casos reales inexistente o vacía con `--cases real`/`all`: informe sin casos reales, no error. → Task 4.
- Primera corrida (sin resultado anterior del mismo conjunto): informe sin diferencia, no error. → Task 2.
- Un aviso recapturado en un escaneo posterior (cola de revisión o `--reprocess-empty`): el archivo existente no se reescribe. → Task 3.

---

### Task 1: Formato de casos (`model_cases.py`)

**Files:**
- Create: `src/monthly_close/model_cases.py`
- Create: `tests/monthly_close/model_cases/_context.json`, `tests/monthly_close/model_cases/compra-tarjeta.json`, `tests/monthly_close/model_cases/pago-tarjeta-fijo.json`
- Test: `tests/monthly_close/test_monthly_close_model_cases.py`

**Interfaces:**
- Produces:
  - `SYNTHETIC_DIR: Path = REPO_ROOT / "tests" / "monthly_close" / "model_cases"` (de `shared.storage.REPO_ROOT`).
  - `def real_dir(data_dir: Path) -> Path` → `data_dir / "eval" / "real"`; `def results_dir(data_dir: Path) -> Path` → `data_dir / "eval" / "resultados"`.
  - `OUTCOMES = ("events", "queued", "error")`; `EVENT_FIELDS = ("merchant", "amount_minor", "currency", "day", "kind", "category", "account")`.
  - `@dataclass(frozen=True) class CaseContext: preferences: dict; own_accounts: list[str]; known_credits: list[dict]; card_accounts: dict[str, str]; other_cards: list[str]; own_cards: list[str]`.
  - `@dataclass(frozen=True) class Expected: outcome: str; field: str | None; events: list[dict]` (`field` solo con `queued`; cada evento tiene `EVENT_FIELDS` y opcionalmente `id`).
  - `@dataclass(frozen=True) class Case: id: str; origin: str; confirmed: bool; note: str; owner: str; mail: Mail; context: CaseContext; expected: Expected`.
  - `def load_cases(directory: Path) -> list[Case]` — todos los `*.json` salvo los que empiezan por `_`, ordenados por nombre; si existe `_context.json`, cada caso hereda sus claves de `context` y sobrescribe las que trae (merge superficial por clave de `context`, y por clave dentro de `preferences`). Carpeta inexistente → `[]`.
  - `def case_preferences(case: Case) -> Preferences` → `Preferences.parse(case.context.preferences)`.
  - `def case_to_dict(case: Case) -> dict` y `def write_case(directory: Path, case: Case) -> bool` — escribe `<directory>/<case.id[:24]>.json` (UTF-8, `ensure_ascii=False`, `indent=2`, crea la carpeta); si el archivo ya existe no escribe y devuelve `False`.
  - `class CaseError(ValueError)` con mensaje `"Caso de evaluacion invalido: <nombre de archivo> (<motivo>)."` — nunca incluye el cuerpo.
- JSON de un caso: claves `id, origin ("synthetic"|"real"), confirmed, note, owner, mail {sender, subject, received, body}, context {...}, expected {outcome, field?, events}` como en el spec.

- [ ] **Step 1: Escribir las pruebas que fallan**

```python
def test_synthetic_cases_load_with_the_shared_context():
    cases = load_cases(SYNTHETIC_DIR)
    assert len(cases) >= 2 and all(c.origin == "synthetic" and c.confirmed for c in cases)
    assert all(case_preferences(c).approved_senders == [c.mail.sender] for c in cases)
    assert all(c.mail.sender.endswith("@example.test") for c in cases)

def test_a_case_round_trips_and_is_never_overwritten(tmp_path):
    case = load_cases(SYNTHETIC_DIR)[0]
    assert write_case(tmp_path, case) is True
    assert write_case(tmp_path, replace(case, note="otra")) is False
    assert load_cases(tmp_path) == [case]

@pytest.mark.parametrize("broken", ["{no json", '{"id": "x"}', <caso con confirmed "si">, <caso con outcome "otro">, <queued sin field>])
def test_a_broken_case_names_its_file_without_the_body(tmp_path, broken):
    (tmp_path / "roto.json").write_text(broken, encoding="utf-8")
    with pytest.raises(CaseError, match="roto.json") as error:
        load_cases(tmp_path)
    assert "CUERPO" not in str(error.value)   # el cuerpo del caso roto lleva la palabra CUERPO

def test_a_missing_folder_has_no_cases(tmp_path):
    assert load_cases(tmp_path / "no-existe") == []
```

- [ ] **Step 2: Correr y ver que fallan** — `python -m pytest tests\monthly_close\test_monthly_close_model_cases.py -q` → falla al importar `monthly_close.model_cases`.
- [ ] **Step 3: Implementar `model_cases.py` y los tres archivos JSON.** `_context.json` con preferencias completas de `Preferences.parse` (como `tests/monthly_close/builders.SETTINGS`: `approved_senders: ["avisos@example.test"]`, cuentas `["Tarjeta A", "Cuenta de ahorros"]`, `excluded_accounts: []`, categorías `["Compras", "Mercado", "Restaurantes", "Transporte", "Salud y farmacia", "Servicios", "Inversiones", "Otros gastos"]`, `currency: "COP"`, `timezone: "America/Bogota"`), resto de `context` vacío. `compra-tarjeta.json`: «Compraste COP $54.900,00 en PANADERIA EL TRIGO con tu T.Cred *4321, el 05/10/2026 a las 18:20.» → un evento `purchase`. `pago-tarjeta-fijo.json`: la frase de `builders.CARD_NOTICE` con datos propios → evento `card_payment`, categoría `Pago de tarjeta`, cuenta `Desconocida`. Validar tipos de cada campo y `owner` como texto.
- [ ] **Step 4: Correr y ver que pasan.**
- [ ] **Step 5: Commit** `feat(monthly_close): Define el formato de los casos de evaluación del modelo`.

### Task 2: Evaluador (`evaluation.py`)

**Files:**
- Create: `src/monthly_close/evaluation.py`
- Test: `tests/monthly_close/test_monthly_close_evaluation.py`

**Interfaces:**
- Consumes: Task 1 (`Case`, `Expected`, `EVENT_FIELDS`, `case_preferences`); `monthly_close.extraction.extract`, `EvidenceError`; `shared.local_model.JsonModel`, `LocalModelError`, `PromptTooLongError`.
- Produces:
  - `class RecordingModel:` `__init__(self, model: JsonModel)`, `calls: int`, `complete_json(system, user)` delega y cuenta.
  - `@dataclass(frozen=True) class CaseRun: outcome: str; field: str | None; events: list[dict]; model_calls: int`.
  - `def run_case(case: Case, model: JsonModel) -> CaseRun` — llama a `extract(case.mail, case_preferences(case), recorder, own_accounts=..., known_credits=..., card_accounts=..., other_cards=frozenset(...), own_cards=frozenset(...))`. `EvidenceError` → `queued` con `exc.field`; `PromptTooLongError` no llega (extract la convierte); otro `LocalModelError` se propaga (detiene la evaluación); `ValueError` → `error`, `field=None`. Los eventos se reducen a `EVENT_FIELDS`.
  - `@dataclass(frozen=True) class CaseScore: case_id: str; group: str; used_model: bool; passed: bool; fields: dict[str, bool]; mismatches: list[str]` — `group` es `"synthetic"`, `"real-confirmed"` o `"real-unconfirmed"`; `fields` incluye `outcome`, `count` y cada `EVENT_FIELDS`.
  - `def score(case: Case, run: CaseRun) -> CaseScore` — empareja eventos esperados y obtenidos por `(amount_minor, currency)` y, entre empates, por orden; un campo cuenta como acertado si coincide en todos los pares; si el número difiere, `count` falla y los campos se comparan sobre los pares emparejados. `mismatches` son líneas `"<campo>: esperado <x>, obtenido <y>"` sin texto del correo.
  - `@dataclass(frozen=True) class Report: case_set: str; model: str; prompt_hash: str; scores: list[CaseScore]; seconds: float`.
  - `def evaluate(cases: list[Case], model: JsonModel, case_set: str, model_name: str) -> Report` — `prompt_hash` = primeros 12 hex de `sha256(extraction.SYSTEM)`.
  - `def accuracy(scores: list[CaseScore]) -> dict[str, float]` — por campo, solo casos con `used_model`.
  - `def save_report(directory: Path, report: Report, now: datetime) -> Path` → `<directory>/<YYYYMMDD-HHMMSS>-<case_set>.json`.
  - `def previous_report(directory: Path, case_set: str) -> dict | None` — el más reciente con el mismo `case_set` (antes de guardar el actual).
  - `def format_report(report: Report, previous: dict | None) -> str` — por grupo: casos, aprobados, acierto por campo (porcentaje entero), casos de lector fijo aparte, fallos con sus `mismatches`; con `previous`: modelo y hash de ambas corridas y casos que pasaron a aprobar o a fallar.

- [ ] **Step 1: Pruebas que fallan** (modelos falsos en el estilo de `builders.FakeExtractionModel`):

```python
def test_a_correct_answer_scores_every_field(): ...        # compra-tarjeta + modelo falso con el evento correcto → passed, used_model
def test_a_wrong_category_fails_only_that_field(): ...     # fields["category"] False, el resto True, mismatch "category: esperado Compras, obtenido Mercado"
def test_a_fixed_reader_case_does_not_count_for_the_model(): ...  # pago-tarjeta-fijo con un modelo que falla si lo llaman → used_model False, passed; accuracy() lo excluye
def test_a_queued_and_an_error_outcome_are_scored(): ...   # merchant inventado en ambos intentos → queued "merchant"; cuenta no configurada → outcome error; ambos comparados con su Expected
def test_an_ollama_failure_stops_the_evaluation(): ...     # LocalModelError → se propaga
def test_reports_compare_only_with_the_same_case_set(tmp_path): ...  # previous_report ignora otro case_set; primera corrida → None y format_report sin diferencia
def test_the_report_never_prints_the_notice_body(): ...    # el cuerpo del caso lleva CUERPO_PRIVADO; no aparece en format_report
```

- [ ] **Step 2: Correr y ver que fallan.**
- [ ] **Step 3: Implementar `evaluation.py`.**
- [ ] **Step 4: Correr y ver que pasan.**
- [ ] **Step 5: Commit** `feat(monthly_close): Evalúa la extracción sobre casos y compara corridas`.

### Task 3: Captura opcional durante el escaneo

**Files:**
- Modify: `src/monthly_close/main.py` (`ScanMode` línea ~330, `scan` ~247, `_walk`/`visit` ~436-460, argparse ~1046-1096, llamada a `scan` en `run` ~1027)
- Modify: `src/monthly_close/store.py` (método nuevo)
- Test: `tests/monthly_close/test_monthly_close_scan.py`, `tests/monthly_close/test_monthly_close_evaluation.py`

**Interfaces:**
- Consumes: Task 1 (`Case`, `CaseContext`, `Expected`, `write_case`, `real_dir`), Task 2 (`RecordingModel`).
- Produces:
  - `ScanMode` gana `capture: bool = False`; `scan(..., capture_cases: bool = False)`; opción `--save-cases` (solo `scan` sin `--read-only`; si no, `parser.error("--save-cases solo se permite con scan, sin --read-only.")`).
  - En `visit`: con `mode.capture`, envolver el modelo en `RecordingModel` para ese aviso; tras `extract` (con movimientos, `EvidenceError` o cualquier otra excepción, que se re-lanza después de escribir) y solo si `recorder.calls > 0`, escribir con `write_case(real_dir(data_dir), case)` un `Case(id=mail.id, origin="real", confirmed=False, note="", owner=box.owner, mail=mail, context=<lo que recibió extract: preferences.to_dict(), own_account_suffixes, owner_ledgers(), card_accounts, sorted(other_cards), sorted(own_cards)>, expected=<events con EVENT_FIELDS + "id" | queued+field | error>)`.
  - `Store.categories_of(ids: list[str]) -> dict[str, str]` — `SELECT id, category FROM transactions WHERE id IN (...)`; ids que no están se omiten.
  - `evaluation.with_panel_categories(case: Case, categories: dict[str, str]) -> Case` — reemplaza la categoría esperada de cada evento con `id` presente en `categories`; los demás quedan igual.

- [ ] **Step 1: Pruebas que fallan**
  - `test_scan_saves_cases_only_when_asked_and_only_for_the_model`: escaneo como `test_scan_queues_invalid_evidence...` con tres avisos (uno que lee un lector fijo con `CARD_NOTICE`, uno normal, uno que va a `queued`); sin `capture_cases` no existe `real_dir(tmp_path)`; con `capture_cases=True` hay exactamente 2 archivos, `confirmed` False, el `queued` tiene su campo, y ninguno es el del lector fijo.
  - `test_a_captured_case_is_not_rewritten_on_a_later_scan`: segundo escaneo (retry de la cola) no cambia el archivo (mismo contenido y `mtime_ns`).
  - `test_a_hard_failure_is_captured_and_still_stops_the_scan`: modelo que propone una cuenta no configurada → el escaneo lanza `ValueError` y el caso queda con `outcome: "error"`.
  - `test_panel_category_replaces_the_captured_one_when_the_row_exists` (evaluation): `with_panel_categories` con un id presente y otro ausente.
  - `test_save_cases_is_refused_outside_scan`: `main()` con `pilot --save-cases` y `scan --read-only --save-cases` → `SystemExit` 2.
- [ ] **Step 2: Correr y ver que fallan.**
- [ ] **Step 3: Implementar.**
- [ ] **Step 4: Correr `tests\monthly_close` completo y ver que pasa.**
- [ ] **Step 5: Commit** `feat(monthly_close): Captura opcional de avisos reales para evaluar el modelo`.

### Task 4: Comando `evaluate-model`, lanzador y documentación

**Files:**
- Modify: `src/monthly_close/main.py` (choices, `--cases`, rama en `run` antes de `preferences = store.preferences()`)
- Modify: `scripts/agente-local.ps1` (ValidateSet, `$needsOllama`, parámetros `-Cases` y `-SaveCases`, argumentos)
- Modify: `README.md` (tabla del lanzador), `docs/cierre-mensual.md` (sección de evaluación y privacidad), `docs/desarrollo.md` (módulos y árbol), `AGENTS.md` (aclaración de la regla de detenerse)
- Test: `tests/monthly_close/test_monthly_close_evaluation.py`, `tests/monthly_close/test_monthly_close_powershell.py`

**Interfaces:**
- Consumes: Tasks 1–3.
- Produces: `python -m monthly_close.main evaluate-model --cases synthetic|real|all` (por defecto `all`; `--cases` solo con `evaluate-model`). Comportamiento: `require_model(runtime())`; carga sintéticos de `SYNTHETIC_DIR` y reales de `real_dir(data_dir)`; si hay reales y existe `close.sqlite3`, aplica `with_panel_categories` con `Store.categories_of` (sin abrir la base si no existe); evalúa con `OllamaJsonModel(settings["ollama_url"], settings["ollama_model"])`; imprime `format_report` y guarda con `save_report` en `results_dir(data_dir)`. Lanzador: `evaluate-model` en el ValidateSet, en `$needsOllama`, `[ValidateSet("synthetic","real","all")][string]$Cases` → `--cases`, `[switch]$SaveCases` solo con `import` → `--save-cases`.

- [ ] **Step 1: Pruebas que fallan**
  - `test_evaluate_model_reports_and_saves_without_touching_the_close(tmp_path, monkeypatch)`: modelo falso vía `monkeypatch` de `OllamaJsonModel` y `require_model`; base del cierre creada con un movimiento; tras `evaluate-model --cases all` el archivo `close.sqlite3` tiene los mismos bytes, existe un resultado en `results_dir`, y la salida tiene los tres grupos.
  - `test_evaluate_model_without_real_cases_reports_only_synthetic`.
  - `test_cases_option_is_refused_with_other_commands` → `SystemExit` 2.
  - En `test_monthly_close_powershell.py`, siguiendo `test_household_commands_pass_arguments_without_ollama`: `evaluate-model -Cases real` pasa `evaluate-model --cases real` y requiere Ollama; `import -SaveCases` pasa `scan --save-cases`; `-SaveCases` con otro comando falla.
- [ ] **Step 2: Correr y ver que fallan.**
- [ ] **Step 3: Implementar comando y lanzador.**
- [ ] **Step 4: Documentar.** README: fila `evaluate-model` («Mide cuánto acierta la extracción de avisos; `-Cases synthetic|real|all`», Ollama «Sí») y `-SaveCases` en la fila de `import`. `docs/cierre-mensual.md`: sección «Evaluación del modelo» (para qué sirve, comandos, cómo confirmar un caso real editando su archivo y poniendo `confirmed: true`, cómo leer los grupos y la comparación) y en «Privacidad y límites» que `-SaveCases` guarda el texto de los avisos que van a Ollama en `.local/MonthlyCloseAgent/eval/real/`, solo cuando se pide, y que borrar esa carpeta los elimina. `docs/desarrollo.md`: `model_cases.py` y `evaluation.py` en la tabla de módulos, `tests/monthly_close/model_cases/` en el árbol. `AGENTS.md`, en la regla de detenerse: «`evaluate-model` only reads and scores: a case that fails validation counts as an `error` outcome and the evaluation continues; an Ollama failure still stops it.»
- [ ] **Step 5: Correr la suite completa** `.\.venv\Scripts\python.exe -m pytest -q` → todo pasa.
- [ ] **Step 6: Commit** `feat(monthly_close): Añade el comando evaluate-model al lanzador`.

### Task 5: Conjunto sintético

**Files:**
- Create: ~23 archivos más en `tests/monthly_close/model_cases/` (total ~25)
- Test: `tests/monthly_close/test_monthly_close_model_cases.py`

**Interfaces:**
- Consumes: Tasks 1–2.

- [ ] **Step 1: Prueba** `test_fixed_reader_cases_match_without_the_model`: para cada caso sintético cuyo `note` empieza por `"Lector fijo:"`, `run_case` con un modelo que falla si lo llaman da `passed` en `score`. Y `test_synthetic_cases_cover_every_outcome`: hay al menos un caso de cada `OUTCOMES` y de cada kind `purchase, pse, transfer, own_transfer, investment, loan, income, rejected`.
- [ ] **Step 2: Escribir los casos.** Datos inventados; redacciones que imiten los avisos de bancos colombianos descritos en `docs/cierre-mensual.md` y en las frases de `extraction.py`, con variantes que NO casen con los lectores fijos (para medir al modelo): compra con tarjeta (varias), compra en USD, PSE, transferencia a una persona por nombre, transferencia a cuenta propia (`own_accounts`), ingreso por nómina, transferencia recibida con otra redacción, aporte a fondo de inversión, pago a un crédito de `known_credits`, pago de tarjeta con otra redacción (esperado `events: []`), compra rechazada, promoción (`[]`), código de verificación (`[]`), aviso informativo sin monto (`[]`), aviso con dos movimientos, aviso con mucho pie legal y publicidad (sin superar la ventana), moneda ambigua COP y USD (`error`), y 3–4 casos `Lector fijo:` (QR, Bre-B, abono de tercero, recarga Cívica). Lo esperado es lo correcto según las reglas del prompt `SYSTEM` y la validación, no lo que responda un modelo.
- [ ] **Step 3: Correr la suite completa.**
- [ ] **Step 4: Commit** `test(monthly_close): Añade el conjunto sintético de evaluación del modelo`.

### Task 6: Verificación con Ollama real (sin subagente implementador)

- [ ] Iniciar Ollama, correr `.\scripts\agente-local.ps1 evaluate-model -Cases synthetic` dos veces (la segunda muestra la comparación), y reportar al usuario el acierto por campo y los casos que fallan. Los fallos del modelo son hallazgos, no se corrigen cambiando lo esperado.
