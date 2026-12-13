# Desarrollo

Referencia para modificar el proyecto: tecnologías, organización del código,
pruebas y asistentes de código. Las reglas obligatorias (seguridad, aprobación
humana, privacidad, ramas y commits) están en [AGENTS.md](../AGENTS.md).

## Tecnologías

| Parte | Tecnología |
|---|---|
| Lenguaje | Python 3.12 o posterior; dependencias en `pyproject.toml`, fijadas en `requirements.lock` |
| Modelo local | Ollama (`qwen2.5:7b`), con un cliente propio sin herramientas |
| Outlook | Microsoft Graph con `msal`, una app compartida: `Mail.Read` (cierre, solo `GET`) y `Mail.ReadWrite` (facturas, solo leer y mover) |
| Gmail | API de Gmail con `google-auth-oauthlib` (solo inicio de sesión y renovación) y `httpx`: `gmail.readonly` (cierre, solo lectura) y `gmail.modify` (facturas, solo leer y mover) |
| Facturas | `openpyxl` (Excel), `defusedxml` (XML), `pypdf` y `fontTools` (PDF con texto), `pypdfium2` y `Pillow` (renderizar PDF escaneados), Tesseract (OCR, instalación aparte) |
| Persistencia | SQLite de la biblioteca estándar |
| Zonas horarias | `zoneinfo` con `tzdata`, necesario en Windows para las zonas IANA y el horario de verano |
| Paneles | Servidores web locales en `127.0.0.1`, HTML y JS en línea sin recursos externos. Los dos heredan sus validaciones de `shared/local_panel.py`; un panel nuevo debe heredar de `LocalPanelHandler` y no redefinirlas. Con `-Red`, `shared/lan_access.py` sirve el mismo manejador por HTTPS en la dirección privada, con `cryptography` para el certificado |
| Pruebas | pytest, `pytest-cov`, `pytest-xdist` y Playwright para Python (solo pruebas del panel; ninguna funcionalidad controla un navegador) |
| Lanzador | Windows PowerShell 5.1 (`scripts\agente-local.ps1`) |

## Organización del código

```text
src/
  shared/          lo que usan ambas funcionalidades; no depende de ninguna
    storage.py       carpeta de datos (.local o AGENTE_LOCAL_DATA) y aviso si queda
                     dentro de OneDrive mientras OneDrive está en ejecución
    config.py        configuracion.yaml y secretos.yaml: lectura, secciones
                     compartidas (ollama, microsoft, con la validación del
                     client id y la authority de Azure) y la vista que lee cada
                     funcionalidad; da al lanzador la URL y el modelo de Ollama
    local_model.py   cliente de Ollama: solo direcciones locales, sin proxy ni herramientas
    run_log.py       registro por ejecución, conserva los 10 más recientes; líneas
                     solo para la terminal (el código de emparejamiento) y el
                     «Punto de parada» de un error
    pdf_errors.py    errores que pypdf lanza con un PDF dañado, para leerlo sin adivinar
    pdf_text.py      texto de las páginas de un PDF con límite de tiempo, también en otro proceso
    gmail_auth.py    inicio de sesión de Google y renovación del token, con el permiso
                     de Gmail como parámetro
    mail_api.py      lo que los clientes de Graph y Gmail comparten: comprobación de
                     URL, esperas y cuota de Gmail, partes y base64url de un mensaje
    local_panel.py   seguridad común de los paneles: Host y Origin exactos, token
                     CSRF, cuerpo JSON con límite, encabezados y respuestas 403
                     (con código csrf o pairing) y 503 (lista de dispositivos
                     ilegible); en la red, sesión de un dispositivo emparejado
    lan_access.py    acceso opcional desde la red de casa (-Red): dirección privada,
                     certificado, códigos de emparejamiento, dispositivos y el
                     comando que los lista o revoca
    pairing.html     página de emparejamiento
    prompts.py       carga los prompts del modelo desde la carpeta prompts/ de cada
                     funcionalidad (UTF-8; se quita un solo salto de línea final, por
                     eso extraction.md termina en una línea vacía; un archivo vacío o ausente
                     detiene la ejecución)
    diagnosis.py     formato de «qué falta» (Falta…, Siguiente paso…, sección de la
                     guía) y comprobación de Ollama local
  monthly_close/   cierre mensual (Graph, Gmail, extractos, panel); ver la tabla
    prompts/         un .md por prompt: extraction, extraction_correction, category_suggestion
  mail_invoices/   facturas (Graph, extracción, panel de revisión, Excel); ver la tabla
    prompts/         un .md por prompt: invoice_fields, folder_suggestion
tests/
  conftest.py      dirige cada prueba a una carpeta de datos temporal
  local_config.py  escribe configuracion.yaml y secretos.yaml de una prueba
  hostile_pdf.py   PDF sintéticos que tardarían horas en leerse o convertirse
  shared/  monthly_close/  mail_invoices/
  monthly_close/model_cases/  casos sintéticos de la evaluación del modelo
  mail_invoices/model_cases/  casos sintéticos de la evaluación de los prompts de facturas
requirements.lock  versiones exactas y hashes de las dependencias
scripts/
  agente-local.ps1          lanzador único
  bootstrap.ps1             comprueba requisitos, prepara .venv y crea la configuración inicial
  register-monthly-close.ps1  instala o quita la tarea programada
config/            solo plantillas; lo personal lo ignora Git
.local/            datos y configuración locales, ignorados por Git
```

Módulos del cierre mensual (`src/monthly_close/`):

| Módulo | Responsabilidad |
|---|---|
| `main.py` | Argumentos, comandos, lectura de los buzones, registro de la ejecución y reporte de errores |
| `diagnosis.py` | Qué falta para el cierre (`check-config`), en orden y sin contactar un buzón |
| `runtime_config.py` | Lectura de la sección `monthly_close` (con `ollama` y `microsoft`), el hogar y la base; los usan el comando principal y el diagnóstico, sin que este importe a aquel |
| `mailboxes.py` | Buzones de `monthly_close.mailboxes`: proveedor, sesión, titular y verificación del recorrido |
| `outlook.py` | Tipos comunes de lectura (`Candidate`, `StatementFile`), el error que detiene la lectura y el de un aviso dañado, que va a la cola |
| `graph_client.py`, `graph_reader.py` | Cliente de Graph con lista cerrada (solo `GET`), su sesión, y el recorrido de carpetas y avisos |
| `gmail_client.py`, `gmail_reader.py` | Cliente de Gmail con lista cerrada (solo lectura), su sesión, y el recorrido de avisos |
| `source_reader.py` | Del mensaje en bruto al aviso que se extrae, la comprobación DMARC del remitente y la clave de avance de cada carpeta |
| `prompts/*.md` | Los prompts del modelo, uno por archivo; su hash es la versión del prompt de la evaluación |
| `extraction.py`, `destinations.py`, `model.py` | Extracción de movimientos con evidencia literal (lectores fijos y Ollama), destinos de las salidas y cliente JSON de Ollama |
| `model_cases.py` | Formato de los casos de evaluación del modelo (sintéticos y reales), su carga y escritura |
| `evaluation.py` | Evaluación de la extracción sobre esos casos: puntaje por campo, informe y comparación con la corrida anterior |
| `rule_suggestions.py` | Sugerencias de reglas y categorías con Ollama, filtradas a lo autorizado |
| `statements.py` | Lectura, verificación y conciliación de los extractos en PDF |
| `credit_ledger.py` | Excel de pagos de un crédito como evidencia complementaria |
| `invesbot.py` | Informes de Invesbot: lectura de los PDF, cifras del período y aportes por corregir, sin tocar la base |
| `store.py` | Base local (`close.sqlite3`): esquema y migraciones, avisos, reglas, decisiones, titulares y estado del panel; la clase `Store` reúne los dos módulos siguientes |
| `store_credits.py` | Registros de pagos de créditos y nómina espejo |
| `store_statements.py` | Extractos, informes de Invesbot, series de tarjetas y cobertura de cada mes |
| `domain.py` | Reglas y tipos comunes (titulares, decisiones, preferencias, palabras del comercio) |
| `server.py`, `dashboard.html` | Panel web local del cierre |

Módulos de facturas (`src/mail_invoices/`):

| Módulo | Responsabilidad |
|---|---|
| `main.py` | Argumentos, registro de la ejecución y reporte de errores |
| `diagnosis.py` | Qué falta para las facturas (`--check-config`), en orden y sin contactar el buzón |
| `batch_workflow.py`, `batch_state.py` | Ejecución recuperable de lotes y sus estados |
| `batch_review.py` | Qué muestra el panel y las reglas de aprobación, sin interfaz |
| `review_server.py`, `review.html` | Panel web local de revisión |
| `batch_cleanup.py` | Limpieza de estados de lotes |
| `mailbox.py` | Lo común a los dos proveedores: modelo del buzón (carpetas, candidatos, detalle y errores), cliente HTTP base con reintentos (`MailboxApiClient`, cuya lista cerrada pone cada proveedor), protocolo, apertura e inicio de sesión según `invoices.provider`, y las operaciones del lote (verificar que el correo no cambió, mover y comprobar el destino) |
| `graph_mailbox.py` | Buzón por Graph: su cliente con lista cerrada (lecturas y mover un correo aprobado), carpetas, candidatos, adjuntos y sesión |
| `gmail_mailbox.py` | Buzón por Gmail (etiquetas como carpetas), su cliente con lista cerrada (lecturas y mover un correo aprobado) y su sesión |
| `prompts/*.md` | Los prompts del modelo, uno por archivo |
| `documents.py`, `ocr.py`, `assist.py` | Extracción de XML, PDF y OCR, y completado con Ollama |
| `folders.py`, `classification.py`, `classification_decisions.py` | Sugerencia de carpetas y ejemplos confirmados |
| `workbook.py` | Validación, duplicados, copia y escritura verificada del Excel, y lectura de las facturas registradas |
| `review.py`, `settings.py`, `workflow.py` | Campos revisados, configuración, inicio de sesión y extracción de cada adjunto |
| `model_cases.py` | Formato de los casos de evaluación de facturas (campos y carpeta), su carga y escritura |
| `case_capture.py` | Captura de casos reales desde los correos archivados y el Excel, solo leyendo |
| `evaluation.py` | Evaluación de los dos prompts: resultado por campo y por carpeta, informe y comparación con la corrida anterior |

Cada funcionalidad mantiene separados su acceso al buzón, su uso de Ollama, su
interfaz de aprobación, su persistencia y su configuración. Lo que use más de una
va en `src/shared/`.

## Dependencias

`pyproject.toml` declara las versiones mínimas y `requirements.lock` fija la versión exacta
y los hashes de cada paquete, incluidos los indirectos, los de prueba y `setuptools`, que
construye el proyecto. `bootstrap.ps1` instala solo desde ese archivo con
`--require-hashes`: pip se detiene si un paquete no está fijado o su archivo es distinto.

Para añadir una dependencia o actualizar versiones, edita `pyproject.toml` y regenera el
archivo con [uv](https://docs.astral.sh/uv/) (añade `--upgrade` para subir todas las versiones):

```powershell
uv pip compile pyproject.toml --extra dev --universal --python-version 3.12 --generate-hashes --no-annotate -o requirements.lock
```

Después ejecuta `.\scripts\bootstrap.ps1` y las pruebas antes de versionar el cambio.

## Pruebas

```powershell
.\.venv\Scripts\python.exe -m pytest                       # todas
.\.venv\Scripts\python.exe -m pytest tests\monthly_close   # una funcionalidad
.\.venv\Scripts\python.exe -m pytest tests\mail_invoices --cov=mail_invoices --cov-report=term-missing
```

- No necesitan credenciales, correos ni libros reales: usan datos sintéticos,
  buzones de Graph y Gmail simulados y libros de Excel temporales.
- `tests/conftest.py` cambia `AGENTE_LOCAL_DATA` a una carpeta temporal en cada
  prueba: ninguna lee ni escribe `.local`.
- `tests/local_config.py` escribe la configuración de una prueba en esa carpeta:
  `write_close_settings(ajustes)` recibe los ajustes del cierre como los lee el
  cierre (`ollama_url`, `graph_client_id`…) y los reparte en sus secciones;
  `update_close(**claves)` y `write_secrets(...)` cambian solo su parte.
- Las pruebas del panel usan Chromium con Playwright (lo instala
  `bootstrap.ps1`). Las del lanzador ejecutan PowerShell con un Python y un Ollama
  simulados. `tests/shared/test_bootstrap.py` ejecuta `bootstrap.ps1 -SkipInstall` en una
  copia temporal con un Ollama inalcanzable.
- Datos sintéticos del cierre: `tests/monthly_close/builders.py` construye un
  movimiento de aviso (`movement`), una línea de extracto (`statement_line`) y las
  respuestas del paso 0 (`settings`); cada prueba indica solo los campos que le
  importan. Las fixtures `make_store(**cambios)`, `make_preferences(**cambios)`,
  `preferences` y `mail` (`tests/monthly_close/conftest.py`) dan una tienda y unas
  preferencias configuradas sin repetir la configuración.
- Titulares del cierre: la fixture automática `two_owners` declara en cada prueba
  los dos titulares de `OWNERS` (`builders.py`), con claves `titular1` y `titular2`
  y nombres genéricos, como lo haría `monthly_close.owners`. Una prueba que necesite otro
  hogar llama a `monthly_close.domain.configure_owners`. Usa siempre claves y
  nombres genéricos, nunca los de personas reales.
- Las pruebas del cierre van por tema: `extraction` (leer avisos), `decisions`
  (qué cuenta), `scan` (lectura de buzones y cierre programado), `panel`
  (servidor), `dashboard` (página), `rules`, `statements`, `reconciliation` y las
  demás de `tests/monthly_close/`.
- Para escribir una prueba del panel, usa las fixtures, no arranques nada a mano:
  - `new_page(**opciones)` (`tests/conftest.py`) abre una página en un contexto
    nuevo de un único Chromium por ejecución; lanzar uno por prueba costaba cerca
    de un segundo cada vez.
  - `start_panel(store, model=None, merchant_aliases=None)` (`tests/monthly_close/conftest.py`) arranca el
    panel del cierre y devuelve su URL; se detiene solo al terminar la prueba y su
    cierre no espera medio segundo.
  - Tras abrir o recargar el panel del cierre, espera
    `expect(page.locator("main")).to_have_attribute("aria-busy", "false")`, que
    marca el fin de la primera carga, en vez de `networkidle` (que espera medio
    segundo sin tráfico).
  - Las fixtures `dashboard` y `household` fallan solas si la página lanzó algún
    error de JavaScript; la prueba no necesita comprobarlo.
  - Legibilidad: `tests/page_checks.py` (compartido por las dos funcionalidades) da `in_both_themes(page)` y
    `assert_readable(locator, tema, at_least=…, min_height=…)`, que exige contraste
    de al menos 4,5:1 frente al fondo real y, si se pide, una altura mínima. Úsalo
    para cada control nuevo del panel.
- Textos en las pruebas:
  - Escribe literalmente los nombres con que se usa un control (botones,
    etiquetas, roles: `get_by_role`, `get_by_label`) y los textos que llegan de
    fuera, como las frases fijas del banco. Son el contrato: si cambian, que falle
    una prueba es lo correcto. No importes esas constantes del código, porque la
    prueba ya no detectaría un valor equivocado.
  - No compruebes ayudas ni notas por su redacción: expón el dato en un atributo
    (por ejemplo `data-suggestion-source="history"`) y comprueba el atributo.
  - Busca por rol y nombre, no por estructura genérica como `details > summary`,
    que se rompe al añadir otro desplegable.
- Deben demostrar que nada se escribe ni se mueve sin aprobación, que lo aprobado
  coincide con lo escrito, que el agente se detiene ante errores de sesión o de
  buzón y que nunca ejecuta código del modelo.
- La configuración de pytest usa captura `sys`; no la cambies a `fd`.
- `pytest-xdist` reparte las pruebas entre todos los núcleos (`-n auto` en
  `pyproject.toml`). Para depurar una prueba en un solo proceso, añade `-n 0`.
  Por eso ninguna prueba puede usar un puerto fijo ni una carpeta compartida:
  usan el puerto 0 y la carpeta temporal de cada prueba.
- Para ver la cobertura en el navegador, con las líneas y las ramas sin cubrir marcadas,
  genera el informe HTML y abre su `index.html`:

  ```powershell
  .\.venv\Scripts\python.exe -m pytest --cov=src --cov-branch --cov-report=html
  Start-Process .\htmlcov\index.html
  ```

  Queda en `htmlcov\` dentro del proyecto, que Git ignora igual que el archivo
  `.coverage`. Cada ejecución reemplaza el informe anterior. Para una funcionalidad,
  cambia la ruta de las pruebas y `--cov` como en el ejemplo anterior.
- La cobertura con `--cov=src --cov-branch` está cerca del 100 %. `pyproject.toml`
  excluye solo los bloques `if __name__ == "__main__":` y los `raise
  AssertionError` que el verificador de tipos necesita pero ninguna entrada alcanza.
  Un cambio nuevo llega con pruebas de cada rechazo y cada rama que añade.
- `tests/conftest.py` hace que los paneles comprueben cada 0,05 s si deben
  detenerse (0,5 s fuera de las pruebas), para que detener uno no sume medio segundo.

## Registro de ejecuciones

`shared/run_log.py` copia a `logs\AAAAMMDD-HHMMSS-<comando>.log` lo que imprime
cada ejecución y, al terminar, deja los 10 registros más recientes (un registro
aún abierto se borra en una ejecución posterior). El lanzador crea el archivo y
añade sus líneas `[lanzador]`. Las barras de progreso no se guardan. Una parada deja su motivo y el archivo y la línea
donde ocurrió, sin traza completa.

## Asistentes de código

| Archivo | Quién lo lee | Contenido |
|---|---|---|
| [`AGENTS.md`](../AGENTS.md) | GitHub Copilot directamente; Claude Code a través de `CLAUDE.md` | Reglas del proyecto, seguridad y catálogo de skills |
| [`CLAUDE.md`](../CLAUDE.md) | Claude Code | Una línea, `@AGENTS.md`, porque Claude Code no lee `AGENTS.md` por sí solo |
| [`.claude/skills/`](../.claude/skills/) | Ambos | Única ubicación de las skills del proyecto |
| [`.claude/settings.json`](../.claude/settings.json) | Claude Code | Permisos compartidos: impide leer las sesiones de Microsoft y Google, los clientes OAuth de Gmail, las contraseñas de los extractos y las claves de la red local |

Para cambiar una regla, edita solo `AGENTS.md`. Los ajustes personales de Claude
Code van en `.claude/settings.local.json`, que Git ignora.

## Ramas y cambios

El repositorio sigue GitFlow (`main`, `develop`, `feature/*`, `release/*`,
`hotfix/*`) con mensajes Conventional Commits en español. Todo cambio a `develop`
o `main` entra por pull request, después de pasar `pytest`. Las reglas completas
están en [AGENTS.md](../AGENTS.md#version-control-gitflow).

Un cambio de código solo actualiza la documentación cuando cambia el
comportamiento: lo que hace una funcionalidad, sus comandos, su configuración, sus
restricciones de seguridad o su estado. Ese cambio actualiza en el mismo commit su
guía en `docs/` y, si cambia su alcance, comandos, configuración o estado, su
sección del [README](../README.md). Las refactorizaciones, las pruebas y los
cambios internos que no alteran el comportamiento no tocan la documentación,
salvo que modifiquen la estructura del código: al agregar, quitar, renombrar o
mover directorios, paquetes o módulos de código o pruebas, actualiza en el mismo
cambio el árbol y las listas de módulos de esta guía.
