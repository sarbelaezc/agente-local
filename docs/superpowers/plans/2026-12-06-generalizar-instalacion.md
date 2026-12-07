# Generalizar la instalación: plan de implementación

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Objetivo:** que otra persona instale el agente y use el cierre mensual y las facturas con
su propio Outlook o su propio Gmail, guiada por `bootstrap.ps1`, diagnósticos y la guía.

**Arquitectura:** el inicio de sesión de Google pasa a `src/shared/gmail_auth.py`, con el
permiso como parámetro. El cierre elige un buzón principal de cualquier proveedor.
Facturas gana un buzón de Gmail con la misma interfaz que `GraphMailbox`, detrás de
`mail_invoices/mailbox.py`. Diagnósticos con un formato común en `src/shared/diagnosis.py`.

**Tecnologías:** Python 3.12, httpx, MSAL, google-auth-oauthlib, pytest, Windows PowerShell 5.1.

**Diseño:** `docs/superpowers/specs/2026-12-06-generalizar-instalacion-design.md`

## Restricciones globales

- Pruebas: `.\.venv\Scripts\python.exe -m pytest` (una funcionalidad: `... -m pytest tests\mail_invoices`). Nunca leen ni escriben `.local/`.
- Commits: `<tipo>(<ámbito>): <descripción en español, imperativo>` y la línea final `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`; tras cada commit, `git push` a `feature/generalizar-instalacion` y comprobar que el remoto coincide.
- Cierre: Gmail solo con `https://www.googleapis.com/auth/gmail.readonly`; cliente solo GET.
- Facturas: Graph `Mail.ReadWrite` o Gmail `https://www.googleapis.com/auth/gmail.modify`; en ambos, solo lecturas y mover un correo aprobado. Nunca borrar, papelera, enviar, marcar ni crear carpetas o etiquetas.
- Tokens de Gmail solo a `gmail.googleapis.com` (más los puntos de sesión de Google); los de Graph solo a `graph.microsoft.com`.
- `mail_invoices` no importa de `monthly_close` ni al revés; lo común va a `src/shared/` y no depende de ninguna funcionalidad.
- Una configuración existente no cambia de comportamiento: sin `invoices.provider` es `graph`; el buzón principal y el `scope` de `_scan_mailbox` del cierre no cambian.
- Textos al usuario en español con mayúscula inicial (sentence case). Sin `except Exception`.
- PowerShell 5.1: sin `&&`, `$PSScriptRoot` solo en el cuerpo del script.
- Marcador de la plantilla de Azure: `00000000-0000-0000-0000-000000000000`.
- Formato de cada diagnóstico: `Falta <qué>. Siguiente paso: <acción> (docs/configuracion.md#<ancla>)`.
- Anclas de la guía nueva (tarea 8): `#1-requisitos-e-instalación`, `#2-ollama`, `#3-elegir-buzones`, `#4-app-de-microsoft-outlook`, `#5-cliente-de-google-gmail`, `#6-cierre-mensual-runtimejson-y-paso-0`, `#8-facturas-settingsyaml`, `#9-ocr-para-pdf-escaneados-opcional`.
- Un cambio de comportamiento actualiza su guía en `docs/` en el mismo commit; un módulo nuevo actualiza `docs/desarrollo.md` (árbol y listas de módulos) en el mismo commit.

## Foco de revisión

1. Configuración actual del autor (Outlook de `titular1`, `settings.yaml` sin `provider`): mismo buzón principal, mismo `scope` y facturas por Graph. Pruebas en las tareas 2 y 3.
2. Correo de Gmail que ya tenía otras etiquetas de usuario (filtros): mover añade la de destino y quita `INBOX` sin tocar las demás, y la verificación pasa. Prueba en la tarea 4.
3. Token de Google con permisos de más o de menos (p. ej. reutilizar la sesión del cierre para facturas): se rechaza y no se guarda. Pruebas en las tareas 1 y 3.
4. `runtime.json` solo con Gmail que conserva el `graph_client_id` marcador de la plantilla: no falla. Prueba en la tarea 2.
5. `bootstrap.ps1` ejecutado de nuevo con configuraciones existentes: no las toca. Prueba en la tarea 5.

---

### Tarea 1: Inicio de sesión de Google compartido

**Archivos:**
- Crear: `src/shared/gmail_auth.py`
- Modificar: `src/monthly_close/gmail_client.py` (`_google`, `_save`, `_read_only`, `_access_token`, `silent_token`, `interactive_login` pasan a usar el módulo compartido)
- Prueba: `tests/shared/test_gmail_auth.py`; las de `tests/monthly_close/test_monthly_close_mailboxes.py` siguen pasando
- Docs: `docs/desarrollo.md` (árbol y lista de `shared/`), `AGENTS.md` (línea de `shared/` en Architecture)

**Interfaces:**
- Produce, en `shared.gmail_auth`:
  - `READONLY = "https://www.googleapis.com/auth/gmail.readonly"`, `MODIFY = "https://www.googleapis.com/auth/gmail.modify"`
  - `class GoogleAuthError(RuntimeError)`, `class GoogleSessionError(GoogleAuthError)`
  - `silent_token(cache_path: Path, scope: str) -> Callable[[], str]`: solo la sesión guardada; renueva y guarda; nunca abre el navegador.
  - `sign_in(client_secrets: Path, scope: str, timeout_seconds: int | None = None) -> Credentials`: abre el navegador; rechaza si los permisos concedidos ≠ `{scope}`.
  - `access_token(credentials) -> str`, `save(credentials, cache_path: Path) -> None` (escritura atómica, como hoy).
- `monthly_close.gmail_client` mantiene su API pública (`silent_token(cache_path)`, `interactive_login(...)`, `GmailError`, `GmailSessionError`) y traduce los errores compartidos a los suyos (`raise GmailSessionError(str(e)) from e`).

- [ ] **Paso 1: Pruebas que fallan** en `tests/shared/test_gmail_auth.py`, con credenciales simuladas (monkeypatch de `_google`):
  - `test_sign_in_refuses_a_session_with_other_scopes`: concedidos `{READONLY, MODIFY}` con `scope=MODIFY` → `GoogleAuthError`; no se escribe nada.
  - `test_silent_token_requires_a_saved_session`: sin archivo → `GoogleSessionError`.
  - `test_silent_token_refreshes_and_saves_only_when_expired`.
- [ ] **Paso 2:** ejecutar `... -m pytest tests\shared\test_gmail_auth.py`; falla por import.
- [ ] **Paso 3:** implementar `shared/gmail_auth.py` moviendo la lógica actual de `monthly_close/gmail_client.py` y parametrizando el permiso; adaptar `gmail_client.py` con `READONLY`. Los mensajes de error compartidos no nombran ninguna funcionalidad.
- [ ] **Paso 4:** ejecutar `... -m pytest tests\shared tests\monthly_close`; todo pasa (incluido `test_gmail_session_is_required_and_only_read_only_scopes_are_kept`).
- [ ] **Paso 5:** actualizar docs; commit `refactor(compartido): Mueve el inicio de sesión de Google a shared con el permiso como parámetro`.

### Tarea 2: Cierre mensual solo con Gmail

**Archivos:**
- Modificar: `src/monthly_close/mailboxes.py:122-133` (`primary_graph` → `primary_mailbox`; `find`)
- Modificar: `src/monthly_close/main.py:74-103` (`runtime`), `:111` (`open_source`), `:315` (`scan`), `:405` (`_scan_mailbox`), `:1055` (`check-config`) y el uso en `pilot` y relleno de tarjetas
- Prueba: `tests/monthly_close/test_monthly_close_mailboxes.py`, `tests/monthly_close/test_monthly_close_scan.py`
- Docs: `docs/cierre-mensual.md` (buzón principal; Estado: «solo Gmail» pendiente de validar con datos reales)

**Interfaces:**
- Produce: `primary_mailbox(boxes: list[Mailbox]) -> Mailbox`: el de `provider == "graph"` y `owner == PRIMARY_OWNER` si existe; si no, el primero de `PRIMARY_OWNER` en el orden de la lista; si no hay ninguno, `ValueError("Falta un buzón del primer titular en mailboxes.")`. `primary_graph` desaparece (sin restos).
- Produce: `has_graph(boxes: list[Mailbox]) -> bool`.

- [ ] **Paso 1: Pruebas que fallan:**
  - `test_primary_mailbox_is_first_members_outlook_when_present`: lista `[gmail titular1, graph titular1]` → el de Graph.
  - `test_primary_mailbox_is_first_members_first_box_without_outlook`: `[gmail titular2, gmail titular1 "a", gmail titular1 "b"]` → `"a"`.
  - `test_runtime_without_outlook_does_not_require_graph_client_id`: `mailboxes` solo Gmail, sin `graph_client_id` y en otro caso con el marcador → `runtime()` no falla.
  - `test_runtime_with_outlook_still_requires_graph_client_id`.
  - `test_scan_requires_each_mailbox_verified`: Gmail con `verified: false` → `ValueError` que nombra el buzón y la clave `verified`; Graph sin `folder_scan_verified` → nombra `folder_scan_verified`.
  - `test_scope_of_an_existing_outlook_configuration_is_unchanged`: fija el hash de `scope` para una configuración sin `mailboxes` (calcularlo con el código actual **antes** del cambio y escribirlo literal en la prueba).
  - Sustituir `test_runtime_requires_first_members_outlook_among_the_mailboxes` por la versión de `primary_mailbox`.
- [ ] **Paso 2:** ejecutar `... -m pytest tests\monthly_close\test_monthly_close_mailboxes.py tests\monthly_close\test_monthly_close_scan.py`; fallan.
- [ ] **Paso 3:** implementar. `runtime()` valida `graph_client_id`/`graph_authority` solo si `has_graph(load_mailboxes(raw))`. Verificación por buzón con `Mailbox.verified` en `scan` y `check-config`. `pilot` y el relleno de tarjetas usan `primary_mailbox`; si alguno usa algo exclusivo de `GraphSourceReader`, **parar y avisar al usuario** antes de seguir.
- [ ] **Paso 4:** ejecutar `... -m pytest tests\monthly_close`; todo pasa.
- [ ] **Paso 5:** docs; commit `feat(cierre): Permite usar el cierre mensual solo con buzones de Gmail`.

### Tarea 3: Configuración y cliente de Gmail de facturas

**Archivos:**
- Modificar: `src/mail_invoices/settings.py` (`MailSettings`, `load_settings`)
- Crear: `src/mail_invoices/gmail_mailbox.py` (en esta tarea, solo el cliente y su validación)
- Modificar: `src/mail_invoices/graph_mailbox.py:96-158` (`InvoiceGraphClient` con validación y cabeceras sobrescribibles)
- Prueba: `tests/mail_invoices/test_invoice_settings.py`, `tests/mail_invoices/test_gmail_mailbox.py`
- Docs: `config/settings.example.yaml` (`provider: graph`, `gmail_client_secrets` comentado); `docs/facturas.md` (permisos por proveedor); `AGENTS.md` (facturas: Graph `Mail.ReadWrite` o Gmail `gmail.modify`, la misma lista cerrada para ambos; tecnología de Gmail con los dos permisos), en este mismo commit porque aquí aparece el permiso

**Interfaces:**
- Produce en `MailSettings`: `provider: str = "graph"` (`"graph"` o `"gmail"`), `gmail_client_secrets: Path | None`. `graph_client_id` solo se exige y valida con `graph`; con `graph`, el marcador se rechaza: `"Configura invoices.graph_client_id con el Application (client) ID de tu app de Azure."`. Con `gmail`, falta de `gmail_client_secrets` → error que nombra la clave. Por defecto `gmail_client_secrets` es `<data_root>/MailInvoiceAgent/gmail_client_secret.json`.
- `InvoiceGraphClient` gana atributos de clase `service: str = "Microsoft Graph"`, `headers: dict[str, str] = {"Prefer": PREFER}` y un método `validate(self, method: str, url: str, payload: dict | None) -> None` (hoy `validate_request`); `_send` los usa.
- Produce en `gmail_mailbox`: `GMAIL_ROOT = "https://gmail.googleapis.com/gmail/v1/users/me"`, `validate_gmail_request(method: str, url: str, payload: dict | None) -> None`, `class InvoiceGmailClient(InvoiceGraphClient)`, `gmail_token_path() -> Path` (`<data_root>/MailInvoiceAgent/gmail_token.json`).
- Lista cerrada de `validate_gmail_request`: https, host `gmail.googleapis.com`, puerto 443 o ninguno, sin credenciales en la URL, ruta bajo `/gmail/v1/users/me/` sin `.`/`..`; GET permitido; POST solo a `/gmail/v1/users/me/messages/{id}/modify`, sin query y con un cuerpo exactamente `{"addLabelIds": [<un id que cumpla ^Label_\d+$>], "removeLabelIds": ["INBOX"]}`. Todo lo demás → `MailboxError("Operación de Gmail no permitida: el agente solo lee y mueve correos.")`.

- [ ] **Paso 1: Pruebas que fallan:**
  - `test_settings_without_provider_keep_graph` (foco 1).
  - `test_gmail_settings_do_not_require_graph_client_id`; `test_graph_settings_reject_the_template_placeholder`.
  - `test_gmail_client_allows_reads_and_the_single_move` y, parametrizada, `test_gmail_client_refuses_anything_else`: `messages/x/trash`, `DELETE`, `messages/send`, `labels` POST, dos etiquetas, quitar `UNREAD`, añadir `INBOX`, añadir `TRASH`, otro host, `..` en la ruta, query en el modify.
  - `test_invoice_gmail_session_requires_exactly_modify` (foco 3): un token con solo `READONLY` se rechaza al iniciar sesión.
- [ ] **Paso 2:** ejecutar `... -m pytest tests\mail_invoices\test_invoice_settings.py tests\mail_invoices\test_gmail_mailbox.py`; fallan.
- [ ] **Paso 3:** implementar. Errores HTTP de Gmail: reintentar GET con 429/5xx como en Graph; un 403 por cuota (`rateLimitExceeded`, `userRateLimitExceeded`) también espera.
- [ ] **Paso 4:** ejecutar `... -m pytest tests\mail_invoices`; todo pasa.
- [ ] **Paso 5:** docs y `docs/desarrollo.md` (módulo nuevo); commit `feat(facturas): Agrega la configuración y el cliente restringido de Gmail para facturas`.

### Tarea 4: Buzón de Gmail de facturas

**Archivos:**
- Modificar: `src/mail_invoices/gmail_mailbox.py` (clase `GmailMailbox`)
- Crear: `src/mail_invoices/mailbox.py` (protocolo, apertura y login según el proveedor)
- Modificar: `src/mail_invoices/graph_mailbox.py` (`MessageDetail`, `verify_destination`, tipos), `batch_workflow.py:19-20,252`, `classification.py:14-15,63`, `workflow.py:55-70,153-155`
- Prueba: `tests/mail_invoices/test_gmail_mailbox.py`, `tests/mail_invoices/test_invoice_batch.py`
- Docs: `docs/facturas.md` (Gmail: etiquetas de usuario existentes como carpetas; Estado: Gmail pendiente de validar con un buzón real), `docs/desarrollo.md`

**Interfaces:**
- Consume: `InvoiceGmailClient`, `gmail_token_path`, `MailSettings.provider` (tarea 3); `shared.gmail_auth.silent_token/sign_in/MODIFY` (tarea 1).
- `MessageDetail` gana `label_ids: frozenset[str] = frozenset()`.
- Produce en `mailbox.py`: `class InvoiceMailbox(Protocol)` con los métodos que hoy usa el flujo: `folders() -> list[MailFolder]`, `folder(path: str) -> MailFolder`, `candidates(days: int, today: date) -> list[InboxCandidate]`, `message(identifier: str) -> MessageDetail`, `inbox_id() -> str`, `folder_of(identifier: str) -> str | None`, `download_attachments(identifier: str, target_dir: Path) -> tuple[list[Path], list[str]]`, `history(authorized: list[str], limit: int = 5) -> list[FiledMessage]`, `move(identifier: str, folder: MailFolder) -> str`, `holds(detail: MessageDetail, folder: MailFolder) -> bool`; `open_mailbox(settings: MailSettings) -> ContextManager[InvoiceMailbox]`; `login(settings: MailSettings) -> str` (devuelve la cuenta).
- `GraphMailbox.holds`: `detail.folder_id == folder.id`. `GmailMailbox.holds`: `folder.id in detail.label_ids and "INBOX" not in detail.label_ids`. `verify_destination` usa `mailbox.holds`.
- `GmailMailbox`: carpetas = etiquetas `type == "user"` (`path` = nombre, p. ej. `Facturas/Luz`; `id` = id de la etiqueta); candidatos = `messages.list` con `labelIds=INBOX` y `q="newer_than:{days}d"`, aplicando el mismo filtro de candidatos que Graph; `inbox_id() -> "INBOX"`; `folder_of`: `None` en 404, `"INBOX"` si lo tiene, `"OTRA"` si no; adjuntos por `messages/{id}/attachments/{attachmentId}` con los mismos límites y extensiones que Graph; `move` = el `modify` permitido y devuelve el mismo id; `history` = últimos mensajes de cada etiqueta autorizada.
- Las funciones de lote (`discover_folders`, `scan_candidates`, `read_history`, `verify_*`, `move_registered_message`) se tipan con `InvoiceMailbox`; los textos que dicen «Outlook» pasan a «el buzón».

- [ ] **Paso 1: Pruebas que fallan** (cliente HTTP simulado):
  - `test_gmail_folders_are_existing_user_labels`.
  - `test_gmail_candidates_come_from_inbox_within_days`.
  - `test_gmail_move_adds_target_label_removes_inbox_and_verifies` y `test_gmail_move_keeps_other_user_labels` (foco 2).
  - `test_gmail_nothing_moves_without_approval` (`approved=False` → `ValueError`, ninguna petición POST).
  - `test_gmail_unverified_destination_stops` (tras mover sigue con `INBOX` → `LookupError`).
  - `test_gmail_missing_label_stops_before_any_request` (`folder("No existe")` → error, sin POST).
  - `test_open_mailbox_uses_the_configured_provider` (Graph y Gmail).
- [ ] **Paso 2:** ejecutar `... -m pytest tests\mail_invoices\test_gmail_mailbox.py`; fallan.
- [ ] **Paso 3:** implementar; `workflow.login` usa `mailbox.login` e imprime para Gmail: `Sesión de Gmail para facturas guardada para {cuenta}. Permiso: gmail.modify; el agente solo lee correos y mueve los aprobados.`
- [ ] **Paso 4:** ejecutar `... -m pytest tests\mail_invoices`; todo pasa.
- [ ] **Paso 5:** docs; commit `feat(facturas): Permite usar un buzón de Gmail para las facturas`.

### Tarea 5: `bootstrap.ps1` con comprobaciones y plantillas

**Archivos:**
- Modificar: `scripts/bootstrap.ps1`
- Prueba: `tests/shared/test_bootstrap.py` (mismo patrón que `tests/monthly_close/test_monthly_close_powershell.py`: copia el script a `tmp_path`, se salta si no hay `powershell.exe`)

**Interfaces:**
- El script acepta `-SkipInstall` (solo para las pruebas: omite venv/pip/playwright) y respeta `AGENTE_LOCAL_DATA` para la carpeta de datos.
- Orden: 1) Python ≥ 3.12 (`py -3.12` o `python`; si falta: `throw "Falta Python 3.12 o posterior: https://www.python.org/downloads/windows/"`); 2) instalación actual; 3) copia `config\monthly-close.example.json` → `<datos>\MonthlyCloseAgent\runtime.json` y `config\settings.example.yaml` → `config\settings.yaml` solo si no existen, diciendo «Creado …» o «Ya existe …, no se modifica»; 4) informa sin fallar sobre Ollama (`ollama` en PATH y `GET http://127.0.0.1:11434/api/tags`; si falta el modelo de la plantilla, muestra `ollama pull qwen2.5:7b`) y Tesseract; 5) termina con `Siguiente paso: docs/configuracion.md#3-elegir-buzones`.

- [ ] **Paso 1: Pruebas que fallan:** `test_bootstrap_creates_missing_configuration_from_templates`; `test_bootstrap_never_overwrites_existing_configuration` (foco 5: contenido idéntico byte a byte); `test_bootstrap_without_ollama_only_warns` (código 0, aviso en la salida).
- [ ] **Paso 2:** ejecutar `... -m pytest tests\shared\test_bootstrap.py`; fallan.
- [ ] **Paso 3:** implementar con sintaxis de PowerShell 5.1.
- [ ] **Paso 4:** las pruebas pasan.
- [ ] **Paso 5:** actualizar el paso de instalación de `docs/configuracion.md` y `docs/desarrollo.md` (prueba nueva); commit `feat(instalacion): Comprueba requisitos y crea la configuración inicial en bootstrap`.

### Tarea 6: Diagnóstico del cierre (`check-config`)

**Archivos:**
- Crear: `src/shared/diagnosis.py`
- Crear: `src/monthly_close/diagnosis.py`
- Modificar: `src/monthly_close/main.py` (`check-config` usa el diagnóstico; `runtime()` rechaza el marcador con su mensaje)
- Prueba: `tests/shared/test_diagnosis.py`, `tests/monthly_close/test_monthly_close_diagnosis.py`

**Interfaces:**
- Produce en `shared.diagnosis`: `@dataclass(frozen=True) class Missing: what: str; next_step: str; anchor: str` con `message` → `f"Falta {what}. Siguiente paso: {next_step} (docs/configuracion.md#{anchor})"`; `PLACEHOLDER_CLIENT_ID = "00000000-0000-0000-0000-000000000000"`; `ollama_has_model(url: str, model: str, http: httpx.Client | None = None) -> bool | None` (`None` si Ollama no responde; solo URL local validada con `validate_local_url`).
- Produce en `monthly_close.diagnosis`: `first_missing(data_dir: Path, ollama: Callable[[str, str], bool | None] = ollama_has_model) -> Missing | None`. Orden y anclas: sin `runtime.json` (`1-requisitos-e-instalación`); `graph_client_id` ausente o marcador con Graph (`4-app-de-microsoft-outlook`); archivo de cliente de un buzón de Gmail (`5-cliente-de-google-gmail`); caché de sesión de cada buzón (`6-cierre-mensual-runtimejson-y-paso-0`, «ejecuta login -Mailbox <nombre>»); paso 0 o remitentes aprobados (`6-…`); buzón sin verificar (`6-…`, nombra buzón y clave); Ollama sin responder o sin el modelo (`2-ollama`). No llama a Graph ni a Gmail.
- `check-config`: con `Missing` imprime `message` y sale con código 1; si no, el mensaje actual.

- [ ] **Paso 1: Pruebas que fallan:** una por cada fallo de la lista anterior, comprobando `what` y `anchor`; `test_complete_configuration_has_nothing_missing`; `test_diagnosis_never_contacts_a_mailbox` (sin clientes de Graph ni Gmail construidos: monkeypatch que falla si se instancian).
- [ ] **Paso 2:** ejecutar `... -m pytest tests\shared\test_diagnosis.py tests\monthly_close\test_monthly_close_diagnosis.py`; fallan.
- [ ] **Paso 3:** implementar.
- [ ] **Paso 4:** ejecutar `... -m pytest tests\shared tests\monthly_close`; todo pasa (el lanzador sigue tratando `check-config` ≠ 0 como bloqueo).
- [ ] **Paso 5:** docs (`docs/cierre-mensual.md`, `docs/desarrollo.md`); commit `feat(cierre): Indica en check-config qué falta y el siguiente paso`.

### Tarea 7: Diagnóstico de facturas (`invoices-check-config`)

**Archivos:**
- Crear: `src/mail_invoices/diagnosis.py`
- Modificar: `src/mail_invoices/main.py` (opción `--check-config`), `scripts/agente-local.ps1` (`ValidateSet` y rama del comando; mensajes de `:224` y `:248` sin mencionar solo `graph_client_id`)
- Prueba: `tests/mail_invoices/test_invoice_diagnosis.py`

**Interfaces:**
- Consume: `shared.diagnosis.Missing`, `ollama_has_model`, `PLACEHOLDER_CLIENT_ID`; `gmail_token_path`, `token_cache_path` (tareas 3 y 4).
- Produce: `first_missing(config: Path, ollama: Callable[[str, str], bool | None] = ollama_has_model) -> Missing | None`. Orden: `settings.yaml` ausente o inválido (`8-facturas-settingsyaml`, con el texto del error); Graph: id ausente o marcador (`4-app-de-microsoft-outlook`); Gmail: archivo de cliente (`5-cliente-de-google-gmail`); sesión de facturas (`8-…`, «ejecuta login -Mailbox facturas»); libro de Excel inexistente (`8-…`); Ollama o modelo (`2-ollama`); con `ocr` configurado, ejecutable de Tesseract (`9-ocr-para-pdf-escaneados-opcional`).
- Lanzador: `.\scripts\agente-local.ps1 invoices-check-config` ejecuta `mail_invoices.main --config config\settings.yaml --check-config`; código 1 si falta algo.

- [ ] **Paso 1: Pruebas que fallan:** una por fallo; `test_complete_invoice_configuration_has_nothing_missing`; `test_invoice_diagnosis_never_contacts_a_mailbox_or_writes` (sin clientes instanciados; árbol de archivos idéntico antes y después).
- [ ] **Paso 2:** ejecutar `... -m pytest tests\mail_invoices\test_invoice_diagnosis.py`; fallan.
- [ ] **Paso 3:** implementar.
- [ ] **Paso 4:** ejecutar `... -m pytest tests\mail_invoices`; todo pasa.
- [ ] **Paso 5:** README (tabla del lanzador) y `docs/facturas.md`; commit `feat(facturas): Agrega invoices-check-config para diagnosticar la configuración`.

### Tarea 8: Guía desde cero, README y reglas

**Archivos:**
- Modificar: `docs/configuracion.md` (reescritura con las anclas de las restricciones globales), `README.md` (inicio rápido, bancos que se leen sin Ollama, enlaces a anclas nuevas), `docs/cierre-mensual.md` y `docs/facturas.md` (enlaces a anclas nuevas; en `docs/facturas.md:188` el ejemplo «Santi (desde Celular)» pasa a «Ana (desde Celular)»)

- [ ] **Paso 1:** cargar la skill `documentation-writer`; proponer al usuario el índice de `docs/configuracion.md` (1 Requisitos e instalación, 2 Ollama, 3 Elegir buzones, 4 App de Microsoft (Outlook), 5 Cliente de Google (Gmail), 6 Cierre mensual: runtime.json y paso 0, 7 Extractos, créditos e informes de Invesbot, 8 Facturas: settings.yaml, 9 OCR para PDF escaneados (opcional), 10 Tarea programada del cierre (opcional), 11 Carpeta de datos, 12 Paneles desde otros dispositivos (opcional)) y esperar su visto bueno.
- [ ] **Paso 2:** escribir la guía: tu propia app de Azure (con `Mail.Read` y `Mail.ReadWrite` solo si usas facturas con Outlook) y tu propio cliente OAuth de escritorio de Google (permisos `gmail.readonly` y, si usas facturas con Gmail, `gmail.modify`; usuario de prueba); ejemplos de `runtime.json` solo Outlook y solo Gmail y de `settings.yaml` con cada proveedor; `check-config` e `invoices-check-config` al final de cada sección.
- [ ] **Paso 3:** comprobar que todas las anclas citadas en código y docs existen: `Grep` de `configuracion.md#` en `src/`, `docs/`, `README.md` y `scripts/`, y comparar con los encabezados.
- [ ] **Paso 4:** ejecutar la suite completa `.\.venv\Scripts\python.exe -m pytest`; todo pasa.
- [ ] **Paso 5:** commit `docs(instalacion): Reescribe la guía de configuración como recorrido para un usuario nuevo`.
