# Diseño: generalizar la instalación para otros usuarios

Fecha: 2026-12-06. Alcance: cierre mensual, facturas y trabajo transversal.

## Intención

El agente funciona para su autor. Otra persona debe poder instalarlo en su propio
Windows y usar ambas funcionalidades sin depender de nada del autor: con su propia app
de Azure si usa Outlook, o con sus propias credenciales de Gmail, y sin editar código.

## Decisiones del usuario

- Cada usuario registra **su propia app de Azure** (Outlook) o **su propio cliente
  OAuth de Google** (Gmail). Nunca se comparte la app del autor.
- Los lectores de bancos se quedan como están (frases de Bancolombia, extractos de
  Bancolombia y Protección, informes de Invesbot). **Todavía no** se permite configurar
  otros bancos; los avisos de otros bancos solo los lee Ollama, como hoy.
- Alguien que **solo tenga Gmail** debe poder usar el cierre mensual completo,
  incluidos `pilot` y el relleno de tarjetas.
- La instalación guiada sigue el enfoque **B** (preparación y diagnóstico).
- Facturas también funciona con un buzón de **Gmail**, con el permiso `gmail.modify`.
  Las reglas de seguridad de facturas son las mismas para cualquier buzón: solo
  lecturas y mover un correo aprobado; nunca borrar, papelera, enviar, marcar ni
  crear carpetas o etiquetas.

## Objetivos

1. Cierre mensual funcional solo con Gmail.
2. `bootstrap.ps1` comprueba requisitos y crea las configuraciones desde las plantillas
   si faltan.
3. Diagnóstico de configuración en ambas funcionalidades que dice qué falta, el
   siguiente paso y la sección de la guía.
4. `docs/configuracion.md` reescrita como recorrido desde cero para un usuario nuevo.
5. Sin supuestos personales del autor en código, plantillas ni documentación.

## No objetivos

- Nuevos lectores de bancos o lectores configurables.
- Asistente interactivo (`setup`) o configuración técnica desde el panel.
- Descargar el modelo de Ollama automáticamente.

## Antiobjetivos (sería un fracaso aunque funcione)

- Que la configuración actual del autor cambie de comportamiento: mismo buzón
  principal, mismos puntos de reanudación (el `scope` de `_scan_mailbox` no puede
  cambiar para una configuración existente).
- Que `bootstrap.ps1` sobrescriba una configuración existente.
- Pedir o guardar credenciales, ampliar permisos o enviar tokens a otros destinos.

## Enfoques considerados

- **A. Asistente `setup` en la terminal**: el más guiado, pero añade mucho código y
  duplica validaciones.
- **B. Preparación y diagnóstico** (elegido): reutiliza `bootstrap.ps1`,
  `check-config` y las plantillas; el usuario sigue editando JSON/YAML, guiado por
  mensajes y por la guía. Si se queda corto, A se puede construir encima.
- **C. Configuración desde el panel**: sin editar archivos, pero el panel escribiría
  identificadores y rutas (más superficie) y facturas no tiene paso 0.

## Diseño

### 1. Cierre mensual solo con Gmail (`src/monthly_close/`)

- `mailboxes.primary_graph` pasa a `primary_mailbox`: el buzón de Graph del primer
  titular si existe; si no, el primer buzón del primer titular en el orden de
  `mailboxes`. Error claro si el primer titular no tiene buzón. Con esta regla, toda
  configuración actual elige el mismo buzón que hoy.
- Sin la clave `mailboxes`, el buzón por defecto sigue siendo el Outlook del primer
  titular (compatibilidad).
- `runtime()` exige `graph_client_id` (y valida `graph_authority`) solo si hay algún
  buzón de Graph. Igual en `open_source` y `login`, que solo lo leen para Graph.
- El requisito global `folder_scan_verified` (en `scan` y `check-config`) se sustituye
  por la verificación de cada buzón (`Mailbox.verified`), que ya existe: para Graph
  sigue saliendo de `folder_scan_verified` y para Gmail de `verified`. Mensajes de error
  que nombran el buzón y la clave que hay que cambiar.
- `pilot`, el relleno de tarjetas, `login` sin `-Mailbox` y el `scope` usan
  `primary_mailbox`. El constructor debe confirmar que pilot y relleno solo usan la
  interfaz común de los lectores; si dependen de algo exclusivo de Graph, lo señala
  antes de seguir.
- `monthly_close` sigue sin poder escribir ni hacer nada que no sea GET.

### 1b. Facturas con Gmail (`src/mail_invoices/`, `src/shared/`)

- `settings.yaml` gana `invoices.provider: graph | gmail` (por defecto `graph`, para
  que la configuración actual no cambie) y, para Gmail, `gmail_client_secrets`
  (archivo en `.local\MailInvoiceAgent\`). Con Gmail no se exige `graph_client_id`.
- Inicio de sesión y renovación de Google pasan a `src/shared/gmail_auth.py`, con el
  permiso como parámetro y la comprobación de que el token concedido tiene
  **exactamente** ese permiso. El cierre lo usa con `gmail.readonly`; facturas, con
  `gmail.modify`. Cada funcionalidad mantiene su propio cliente, su lista cerrada y su
  caché (`.local\MailInvoiceAgent\gmail_token.json`). Facturas no importa nada de
  `monthly_close`.
- Cliente de Gmail de facturas con lista cerrada en código: GET bajo
  `gmail.googleapis.com/gmail/v1/users/me/` y un único POST,
  `messages/{id}/modify`, cuyo cuerpo solo puede añadir **una** etiqueta de usuario
  existente y quitar `INBOX`. Cualquier otra petición o cuerpo se rechaza antes de
  salir. Tokens solo a `gmail.googleapis.com` (y a los puntos de sesión de Google).
- Buzón de Gmail con la misma interfaz que `GraphMailbox` (el resto del flujo no sabe
  qué proveedor usa): las carpetas son las etiquetas de usuario existentes (las
  anidadas como `Padre/Hija`); los candidatos salen de `INBOX`; los adjuntos, de la API
  de adjuntos; mover = el `modify` anterior; la verificación tras mover comprueba que el
  mensaje tiene la etiqueta de destino y ya no `INBOX`. Una respuesta perdida se
  verifica en vez de repetirse, como en Graph.
- `login -Mailbox facturas` usa el proveedor configurado. La aprobación humana, el
  registro de quién aprobó y la detención ante cualquier fallo no cambian.
- `AGENTS.md` se actualiza: facturas usa Graph `Mail.ReadWrite` o Gmail
  `gmail.modify`, con la misma lista cerrada para ambos.

### 2. `scripts/bootstrap.ps1`

- Comprueba Python 3.12 o posterior antes de crear `.venv`; si falta, se detiene con
  el enlace de instalación.
- Tras instalar, informa (no falla) sobre: Ollama instalado y en marcha, y si el modelo
  de las plantillas está descargado (muestra el `ollama pull` a ejecutar); Tesseract
  presente (opcional, solo PDF escaneados).
- Crea `.local\MonthlyCloseAgent\runtime.json` y `config\settings.yaml` desde las
  plantillas **solo si no existen**, y lo dice. Nunca sobrescribe.
- Termina con el siguiente paso: la sección de la guía para elegir buzones.
- Compatible con Windows PowerShell 5.1 (sin `&&`; `$PSScriptRoot` en el cuerpo).

### 3. Diagnóstico de configuración

- `check-config` (cierre) revisa en orden y se detiene en lo primero que falte, con
  «Falta …. Siguiente paso: … (docs/configuracion.md#…)»:
  `runtime.json` existe; `graph_client_id` no es el marcador de la plantilla
  (`00000000-…`) si hay Graph; archivo de cliente de Gmail presente por buzón de Gmail;
  sesión iniciada por buzón (caché de token presente; sin llamar a la red); paso 0
  completo y remitentes aprobados; cada buzón verificado; Ollama accesible y modelo
  descargado (consulta local a 127.0.0.1). Si todo está, el mensaje actual.
- Comando nuevo del launcher `invoices-check-config` (facturas), mismo formato:
  `settings.yaml` carga; según el proveedor, `graph_client_id` no es el marcador o el
  archivo de cliente de Google existe; sesión de facturas
  iniciada (caché presente); el libro de Excel existe; Ollama y modelo; Tesseract si
  `ocr` está configurado. Sin leer correo ni escribir nada.
- El marcador de la plantilla se rechaza también al cargar la configuración, con el
  mismo mensaje, en ambas funcionalidades.

### 4. Documentación (español)

- `docs/configuracion.md` como recorrido desde cero: requisitos; elegir buzones
  (Outlook, Gmail o ambos); crear **tu** app de Azure y **tu** cliente de Google;
  configurar con ejemplos para solo Outlook y solo Gmail; `check-config` como
  comprobación de cada paso.
- README: inicio rápido según el nuevo recorrido, `invoices-check-config` en la tabla
  del launcher, y qué bancos se leen sin Ollama (los demás, solo con Ollama).
- `docs/cierre-mensual.md`: buzón principal que puede ser Gmail; Estado: «solo Gmail»
  pendiente de validar con datos reales.
- Sustituir ejemplos con datos del autor (p. ej. «Santi (desde Celular)» en
  `docs/facturas.md`) por genéricos.

### 5. Pruebas

- Cierre solo con Gmail: `check-config`, `pilot`, `login` y `scan` eligen el Gmail del
  primer titular y no exigen `graph_client_id`.
- Configuración con Outlook del primer titular: mismo buzón principal y mismo `scope`
  que antes.
- Marcador de la plantilla rechazado; cada fallo del diagnóstico da su siguiente paso.
- `invoices-check-config` no llama a Graph ni a Gmail ni escribe nada.
- Cliente de Gmail de facturas: rechaza todo lo que no sea GET o el `modify` permitido
  (papelera, borrar, enviar, crear etiqueta, más de una etiqueta, quitar otra que no
  sea `INBOX`, otro host); un token con permisos distintos de `gmail.modify` se rechaza.
- Facturas con Gmail: nada se mueve sin aprobación; lo movido coincide con lo aprobado;
  se detiene si la verificación tras mover falla o la etiqueta no existe.
- El cierre sigue rechazando un token de Gmail que no sea exactamente `gmail.readonly`.
- Las pruebas nunca leen `.local/`.

## Decisiones del constructor (propuestas, corregibles)

- Nombre del comando `invoices-check-config`, por simetría con `check-config`.
- El diagnóstico se detiene en el primer fallo en vez de listarlos todos: así el
  siguiente paso es único.
- `bootstrap.ps1` informa sobre Ollama y Tesseract sin fallar, porque se pueden
  instalar después.
- Facturas con Gmail mueve solo a etiquetas que ya existen, igual que Graph solo usa
  carpetas existentes; el usuario las crea en Gmail.
- Las pruebas de Gmail de facturas usan respuestas simuladas; la validación con un
  buzón real de Gmail queda pendiente y se anota en el Estado de `docs/facturas.md`.
