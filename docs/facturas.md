# Facturas electrónicas de Hotmail o Gmail

Encuentra en la Bandeja de entrada de Hotmail o Gmail los correos con facturas, extrae sus
datos, te los muestra en un panel local para que los revises y, solo con tu
aprobación, registra cada factura en tu Excel y mueve el correo a su carpeta.

Para instalar y configurar, ver
[configuracion.md](configuracion.md#8-facturas-invoices).

- [Cómo funciona](#cómo-funciona)
- Tareas:
  - [Procesar un lote](#procesar-un-lote)
  - [Retomar un lote](#retomar-un-lote)
  - [Corregir un correo bloqueado](#corregir-un-correo-bloqueado)
  - [Comprobar la configuración](#comprobar-la-configuración)
  - [Limpiar lotes](#limpiar-lotes)
  - [Evaluar los prompts del modelo](#evaluar-los-prompts-del-modelo)
- Referencia:
  - [El panel de revisión](#el-panel-de-revisión)
  - [Extracción de las facturas](#extracción-de-las-facturas)
  - [Sugerencia de carpetas](#sugerencia-de-carpetas)
  - [Estados de un lote](#estados-de-un-lote)
  - [El libro de Excel](#el-libro-de-excel)
  - [Acceso al buzón](#acceso-al-buzón)
  - [Datos que se guardan](#datos-que-se-guardan)
- [Estado](#estado)

## Cómo funciona

1. **Candidatos.** Por Microsoft Graph lista los correos de la Bandeja de entrada
   con adjuntos, de los últimos días indicados, cuyo remitente, asunto o vista
   previa mencionan factura, invoice, recibo, CFDI, comprobante o documento
   electrónico (sin importar tildes ni mayúsculas). Listarlos no abre ningún
   correo. Los de `excluded_senders` se ignoran. Se examinan como
   máximo 500 correos con adjuntos en el rango, aunque no parezcan facturas o les
   falte remitente o asunto; si hay más, se detiene y pide reducir `-Days`.
2. **Extracción.** Descarga los adjuntos PDF, XML y ZIP en una carpeta temporal (un
   adjunto con nombre de dispositivo de Windows, como `CON.pdf`, se guarda como `_CON.pdf`) y
   extrae cada factura: primero del XML de la DIAN; si no hay, del texto del PDF o
   con OCR; Ollama completa solo los campos que faltan y cada valor que propone
   debe aparecer en el documento.
3. **Carpeta.** Ollama propone la carpeta destino a partir del contenido de la
   factura y de los ejemplos que ya confirmaste.
4. **Revisión.** El panel muestra cada correo con sus facturas editables y la
   carpeta propuesta. Tú eliges qué correos aprobar.
5. **Ejecución.** Para cada correo aprobado: registra sus facturas en el Excel
   (con copia de seguridad), verifica el registro y solo entonces mueve el correo
   y comprueba que llegó a la carpeta.

Una sugerencia de Ollama nunca es una aprobación. No hay ejecución programada ni
aprobación automática: cada lote necesita a una persona en el panel.

## Procesar un lote

```powershell
.\scripts\agente-local.ps1 invoices                         # 10 correos de los últimos 90 días
.\scripts\agente-local.ps1 invoices -BatchSize 20 -Days 180 # hasta 20 correos, 1 a 365 días
```

1. El lanzador inicia Ollama si hace falta, prepara el lote y abre el panel en el
   navegador. Si falta `configuracion.yaml` en la carpeta de datos, se detiene y
   dice cómo crearlo. Si la sesión venció, se detiene y pide
   `login -Mailbox facturas`.
2. En el panel, revisa cada correo: corrige los campos con el PDF («Ver PDF») y
   confirma la carpeta. La casilla de cada correo empieza vacía y aprueba **todas**
   sus facturas. «Seleccionar correos aptos» marca solo los pendientes sin avisos,
   errores ni campos por contrastar con el PDF, con todos los datos y la carpeta
   completos; los bloqueados y los que tienen avisos se marcan a mano.
3. Pulsa **«Aprobar y ejecutar»**. Antes de guardar nada, el panel pide
   confirmar la lista de lo que hará: cada correo con su carpeta, su número de
   facturas y su total, y las aprobaciones anteriores que se retoman. Después
   muestra el avance de cada correo (registrado, archivado o con error); el error
   que detiene el lote aparece en la tarjeta de su correo. El resultado separa los
   archivados, los aprobados sin terminar (se retoman con `invoices -Resume`), los
   bloqueados y los que no seleccionaste, y enlaza cada correo con error.

Antes de guardar la aprobación, «Cerrar sin ejecutar», o cerrar la pestaña,
termina sin escribir el Excel ni mover correos; los pendientes se conservan para
la próxima vez. Si hay cambios o correos seleccionados, «Cerrar sin ejecutar»
pregunta antes de descartarlos. Una aprobación guardada no se cancela al cerrar: el lote continúa.
El lote se detiene en el primer fallo y conserva las demás aprobaciones.
Si la sesión o Microsoft Graph
fallan mientras se prepara el lote, todo se detiene sin abrir el panel ni cambiar
los pendientes guardados. No se pueden ejecutar dos lotes a
la vez.

Un pendiente sin aprobar que muevas o borres en Outlook sale del lote en la
siguiente ejecución: si la búsqueda no lo devuelve, el agente consulta en Graph (solo
lectura) dónde está y lo quita de la base de lotes si ya no está en la bandeja de
entrada. Sigue en el lote mientras esté en la bandeja, aunque quede fuera de los días
buscados o del tamaño del lote. Nunca quita un correo aprobado, registrado,
moviéndose o bloqueado, ni toca el Excel o el buzón.

Ollama tarda unos 3 a 10 segundos por correo; el límite de 20 es lo que conviene
revisar de una vez. Sin PowerShell:
`.\.venv\Scripts\python.exe -m mail_invoices.main --process-invoice-batch --batch-size 10 --days 90`.

## Retomar un lote

```powershell
.\scripts\agente-local.ps1 invoices -Resume
```

Abre el panel con los pendientes y las aprobaciones anteriores, sin volver a
descargar ni clasificar. Si no hay nada pendiente, termina sin conectarse al buzón.
Pulsar ejecutar continúa lo aprobado sin volver a pedir sus datos:

- Un correo **aprobado** se registra (sin duplicar filas) y se verifica en el Excel.
- Uno **registrado** verifica el libro y continúa con el archivo.
- Uno que quedó **moviéndose** cuando se cortó el proceso solo se comprueba en la
  carpeta aprobada; nunca se vuelve a mover automáticamente. Si no se puede
  verificar, queda pendiente con el error.
- Si el Excel estaba abierto, el correo sigue aprobado con el error y se reintenta
  al cerrarlo, sin volver a aprobarlo.

No borres la base de estados para resolver un movimiento dudoso: perderías las
autorizaciones y el estado de recuperación.

## Corregir un correo bloqueado

Un correo pasa a **bloqueado** cuando su registro choca con el Excel (por ejemplo,
el número ya existe con otra fecha o valor) o cuando su remitente, asunto o cuerpo
cambió después de aprobarlo.

1. Ábrelo:
   - **Conflicto con el Excel:** con `invoices -Resume`; aparece con los campos de la
     última revisión.
   - **Correo cambiado:** con `invoices` (sin `-Resume`), mientras siga en la Bandeja
     de entrada y entre en el lote (`-Days`, `-BatchSize`). Se lee de nuevo y aparece
     con sus datos actuales, aún bloqueado; si no se puede leer sin errores se
     conserva como estaba. Con `-Resume` no se relee y se volvería a bloquear.
2. Corrige el conflicto en el Excel o en los datos del panel.
3. Selecciónalo explícitamente y apruébalo de nuevo. La nueva aprobación vuelve a
   validar todo antes de registrar y mover; nunca modifica en silencio filas
   existentes.

## Comprobar la configuración

```powershell
.\scripts\agente-local.ps1 invoices-check-config
```

Imprime una sola línea con lo primero que falta y el siguiente paso, con la
sección de [configuracion.md](configuracion.md) que lo explica, y termina con
código 1; si no falta nada, lo dice y termina con código 0. El orden es:
`configuracion.yaml` (ausente o inválido), el `microsoft.client_id` de la app de
Azure o el archivo de cliente de Google, la sesión del buzón de facturas
(`login -Mailbox facturas`), el libro de Excel, Ollama y su modelo y, solo si
`invoices.ocr` está en la configuración, el ejecutable de Tesseract.

Solo mira archivos locales y el Ollama local: no contacta el buzón, no inicia
Ollama y no escribe datos: solo deja su registro de ejecución.

## Limpiar lotes

```powershell
.\scripts\agente-local.ps1 invoices-cleanup                    # vista previa, no borra nada
.\scripts\agente-local.ps1 invoices-cleanup -Apply             # borra lo que mostró la vista previa
.\scripts\agente-local.ps1 invoices-cleanup -OlderThanDays 90  # otra retención (0 a 3650 días)
```

Borra de la base de estados (`invoice-batches.sqlite3`) solo esto:

| Grupo | Se borra |
|---|---|
| Correos archivados de la configuración actual | Si se archivaron hace más de `-OlderThanDays` días (30 por defecto; 0 borra todos). El Excel y el buzón ya tienen el resultado |
| Pendientes de un remitente de `excluded_senders` | Siempre: el panel ya no los muestra |
| Registros de otra configuración (otra app, libro u hoja) | Todos: el agente nunca vuelve a usarlos |

- Nunca borra un correo aprobado, registrado, moviéndose o bloqueado de la
  configuración actual, ni un pendiente normal. No toca el Excel, el buzón ni las
  decisiones de carpetas.
- Con `-Apply`, primero copia la base a
  `invoice-batches.sqlite3.backup-AAAAMMDD-HHMMSS`, borra exactamente lo previsto
  (si no coincide, no aplica nada), compacta el archivo y comprueba su integridad y
  el número de registros. Solo entonces borra esa copia y las que quedaran de
  limpiezas anteriores, porque guardan lo que la limpieza quitó. Si algo falla, la
  copia se conserva para restaurar la base y el comando se detiene.
- El informe solo tiene cantidades y queda en el registro de la ejecución con quién
  la aprobó y cuándo. No corre mientras haya un lote en curso.
- Si un correo archivado vuelve a la bandeja, se clasifica como nuevo; al
  aprobarlo, el Excel reconoce la factura ya registrada y no la agrega dos veces.

## El panel de revisión

Se abre en el navegador en `http://127.0.0.1:<puerto libre>/` y se cierra al
terminar, con el mismo estilo del panel del cierre mensual y tema claro u oscuro.
Con `invoices -Red` también se puede revisar y aprobar desde tus dispositivos
emparejados de la red de casa, en `https://<dirección del equipo>:8768/` (ver
[Paneles desde otros dispositivos](configuracion.md#12-paneles-desde-otros-dispositivos-opcional)).
Una aprobación desde otro dispositivo guarda, aparte del nombre escrito en
**Aprobado por**, el nombre del dispositivo emparejado, tomado de su sesión y
nunca de lo que se escribe; la tarjeta del correo lo muestra, por ejemplo:
aprobado por Ana desde el dispositivo «Celular». Antes de aprobar, la revisión termina sin ejecutar
si ningún dispositivo consulta el panel durante 90 segundos.

- **Cada correo es una tarjeta** con sus avisos, la carpeta destino y sus facturas
  editables: empresa, razón social, fecha, valor, número y moneda. El estado solo
  aparece cuando deja de ser «Pendiente de aprobación» (aprobado, archivado,
  bloqueado…). Un correo con errores de extracción se muestra en solo lectura, con
  cada dato junto a su nombre.
- **Carpeta sugerida.** Bajo «Carpeta destino» se indica qué carpeta se sugiere y
  por qué, por ejemplo «Sugerida: Salud (historial del proveedor)».
- **Valor.** Debajo del valor se muestra cómo quedará registrado, por ejemplo «Se
  registrará: $ 119.000 COP», con la misma lectura de separadores que usa el
  agente al escribir el Excel: `1.234` es mil doscientos treinta y cuatro y
  `1.234,5` lleva decimales. Si el valor es ambiguo, lo dice antes de aprobar.
- **Cabecera y barra.** La cabecera muestra solo el nombre del Excel (la ruta
  completa aparece al pasar el cursor). «Seleccionar correos aptos» está encima de
  la lista; la barra fija de abajo deja «Aprobado por», «Cerrar sin ejecutar» y
  «Aprobar y ejecutar», en una sola fila de botones en el móvil. Con poca altura de
  pantalla (menos de 500 px, por ejemplo con zoom o el celular en horizontal) la
  barra deja de estar fija y queda al final de la página.
- **Advertencias corregibles.** Los campos que Ollama no pudo respaldar y una
  diferencia entre el número del asunto y el del documento se muestran como
  advertencias: contrasta con el PDF y corrige antes de aprobar.
- **Empresa.** Se sugiere del historial del Excel cuando todas las filas con esa
  razón social usan la misma empresa; si no, se usa la razón social. «Aprobado
  por» se precarga con `approver`.
- **Validación.** Cada campo se valida al salir de él con las mismas reglas del
  servidor: el valor debe leerse sin ambigüedad y la moneda debe ser COP. Al
  aprobar, un resumen de errores enlaza a cada campo y nombra el correo y, si
  tiene varias, la factura («Factura X · Factura 2 · Valor: …»). El servidor
  vuelve a validar todo, nombra el correo y la factura que rechaza, y guarda todas
  las aprobaciones juntas antes de escribir o mover; si algo falla, no guarda
  ninguna.
- **Conexión.** Si el panel deja de responder durante la revisión (por ejemplo,
  porque terminó la espera de 90 segundos), la página lo dice en ese momento, sin
  esperar a que intentes aprobar. Una página de una ejecución anterior pide
  recargarse, y un dispositivo emparejado cuya sesión venció vuelve a la página de
  emparejamiento.
- **Duplicados históricos.** Si una factura coincide con una fila del Excel sin
  número, debes decidir: asociar el número a esa fila o agregarla como nueva.
  Si esa fila coincide en razón social y fecha pero su «Valor» no es un número,
  el correo se detiene con un error hasta que corrijas la celda en el Excel.
  Un Excel dañado o que no es `.xlsx` detiene el correo con un error, sin
  escribir nada.
- **Cierre.** Cerrar la pestaña con cambios sin aprobar o durante la ejecución pide
  confirmación. Antes de aprobar, si la pestaña se cierra, el panel deja de esperar
  a los 90 segundos; si no se abre en 10 minutos, no se ejecuta nada. Aprobar y
  cerrar se procesan de uno en uno, también entre dispositivos: la primera acción
  procesada gana. Si se guarda la aprobación, otro intento de aprobar o cancelar
  se rechaza y la ejecución continúa aunque cierres la pestaña. Si la aprobación
  falla, puedes corregir y volver a revisar. Un cierre rechazado o sin respuesta
  muestra el error, sin afirmar que se canceló el lote.
- **Seguridad.** Solo escucha en `127.0.0.1`, exige Host y Origin exactos y un
  token por ejecución, y no carga recursos externos. Los PDF se sirven por un
  token del lote, nunca por ruta. Todo texto de un correo se muestra como texto,
  nunca como HTML.

## Extracción de las facturas

- **XML primero.** El XML (UBL de la DIAN) es la fuente preferida. Un PDF que es la
  representación gráfica de un XML (mismo nombre sin extensión, el nombre del XML
  con el prefijo `ad` del documento adjunto de la DIAN, como `adfv….xml` o
  `ad….xml` junto a `fv….pdf`, o el número de la factura en el nombre del PDF, emparejados uno a
  uno) no se analiza, dentro de un
  ZIP o suelto en el correo. Un PDF sin pareja inequívoca se analiza siempre.
- **Contenedores sin factura.** Algunos proveedores envían un `AttachedDocument`
  de la DIAN que solo trae la respuesta de validación. Se omite sin bloquear el
  correo y la factura se lee del PDF que lo acompaña, marcada para revisar contra
  el PDF. Un contenedor sin ningún otro documento es un error.
- **ZIP con fallos.** Si un archivo del ZIP falla y otro es válido, se conservan
  las facturas válidas y el fallo se informa (`adjunto.zip:archivo.pdf`); el correo
  sigue bloqueado hasta revisarlo, porque ese archivo podría ser otra factura.
- **Mismo número dentro de un ZIP.** Si un XML y su PDF no coinciden en fecha o valor,
  se muestran los datos del XML con una advertencia. Dos XML (o dos PDF) con el mismo
  número y distinta fecha, valor o proveedor se muestran como dos facturas.
- **Valores con tres decimales.** Un XML que dice `150000.000` se muestra como 150000;
  el punto nunca se toma como separador de miles. Los valores con más de dos decimales
  distintos de cero no se pueden aprobar sin corregirlos.
- **Adjuntos dañados.** Un ZIP corrupto o con una compresión distinta de la habitual
  (deflate o sin comprimir), o un PDF ilegible, se informa en su correo para revisarlo a mano; los demás correos del lote
  siguen.
- **Límite de lectura.** Leer el texto de los PDF de un mismo correo puede tardar 60
  segundos en total, sin contar el OCR ni Ollama. Los que no alcancen a leerse se informan
  para revisarlos a mano y el lote sigue.
- **Límite de OCR.** Los PDF escaneados de un mismo correo tienen 5 minutos de OCR en total.
  Los que no alcancen a leerse se informan para revisarlos a mano y el lote sigue.
- **PDF que no es factura.** Un PDF cuyo texto no dice «factura» (por ejemplo, un
  recibo de cobro) se informa como «El PDF no se reconoce como factura»: el correo
  queda pendiente, sin registrarse en el Excel ni moverse. Para que deje de salir,
  muévelo tú en Outlook.
- **Fuentes de los PDF.** `fontTools` permite leer el texto de los PDF con fuentes
  CFF Type1, como los de Sura, sin advertencias en la terminal.
- **PDF escaneados.** Si un PDF no tiene texto, se leen hasta 5 páginas con
  Tesseract (`spa+eng`), con límites de tamaño y tiempo. Las páginas se convierten en
  imagen en un proceso aparte, que se cierra si tarda más de 60 segundos. Sin Tesseract, queda para
  revisión manual.
- **Ollama.** Propone solo los campos que las reglas no encontraron (número, razón
  social, fecha, total y moneda COP) y cada valor se acepta solo si aparece en el
  texto del documento. Nunca reemplaza un valor existente. Toda factura que no
  venga completa del XML queda marcada para revisión.
- **Textos demasiado largos.** La ventana del modelo es de 8192 tokens. El agente
  le pide a Ollama que nunca recorte el texto: si una factura o un correo no cabe,
  Ollama lo rechaza en vez de responder sin las instrucciones, y aparece el error
  «El texto no cabe en la ventana de contexto del modelo local», como cualquier
  otro fallo del modelo.
- Un correo con más de 10 facturas requiere revisión manual. Solo las primeras 20 que
  aparecen en sus adjuntos pasan por Ollama (un XML y su PDF pueden contar dos veces);
  si hay más, el correo deja de leerse y queda bloqueado para revisión manual. No se
  descargan enlaces externos ni se inventan valores.

## Sugerencia de carpetas

1. **Proveedor ya confirmado.** Si todas tus decisiones confirmadas con ese
   proveedor (comparado sin tildes, mayúsculas ni espacios de más) fueron a la
   misma carpeta, y esa carpeta existe, se sugiere esa sin consultar a Ollama:
   «Sugerida: Compras/Falabella (tus decisiones anteriores con …)». Si el
   proveedor es nuevo o lo archivaste en carpetas distintas, decide el paso
   siguiente.
2. **Ollama**, a partir del contenido: proveedor, conceptos y texto de hasta 10
   facturas, el asunto y el cuerpo del correo, la lista de carpetas existentes y
   hasta 6 ejemplos confirmados relacionados por contenido. Sin Ollama no hay
   sugerencia para estos correos y eliges la carpeta tú.

`folder_rules` solo se usa cuando no hay contenido (solo metadatos); nunca impone
el destino de una factura. La sugerencia siempre es una carpeta existente; nunca
se crean carpetas. Las decisiones confirmadas en el lote son ejemplos y
antecedentes por proveedor, no entrenamiento del modelo; siempre puedes cambiar la
carpeta antes de aprobar.

## Evaluar los prompts del modelo

Dos comandos miden los dos prompts de facturas (completar campos y sugerir carpeta)
con casos de respuesta conocida, sin mover correos ni escribir en el Excel.

**Capturar casos reales.**

```powershell
.\scripts\agente-local.ps1 invoices-capture-cases
```

- Lee los correos ya archivados en tus carpetas: hasta 20 por carpeta, de los
  últimos 365 días, que parezcan facturas y tengan adjuntos. Solo lee (Graph o
  Gmail); no mueve, no etiqueta y no usa Ollama.
- **Caso de carpeta:** el correo como lo ve la sugerencia de carpeta (remitente,
  asunto, proveedor, cuerpo y facturas leídas sin el modelo), con la carpeta donde
  está como respuesta correcta.
- **Caso de campos:** el texto de cada PDF de factura, suelto o dentro de un ZIP
  (también los que acompañan un XML), cuando coincide con una sola fila del Excel:
  por número y razón social, o en las filas antiguas sin número, por razón social,
  fecha y valor. Lo esperado son los valores de esa fila que aparecen en el texto;
  en las filas antiguas no se mide el número.
- Los adjuntos se descargan en una carpeta temporal que se borra al terminar. Un
  caso ya guardado no se reescribe. La terminal solo muestra cuántos casos se
  guardaron.

**Medir.**

```powershell
.\scripts\agente-local.ps1 invoices-evaluate-model [-Cases synthetic|real|all]
```

- Usa los casos sintéticos de `tests\mail_invoices\model_cases\` y los reales de
  `.local\MailInvoiceAgent\eval\real\`; por defecto, todos. Necesita Ollama con el
  modelo configurado.
- **Campos:** pide siempre los cinco campos y juzga cada uno como la app: un valor
  que no está en el texto se descarta. Cada campo sale como acierto, otro valor,
  descartado o sin respuesta. La razón social se compara sin tildes, mayúsculas ni
  puntuación («S.A.» y «S.A» son iguales).
- **Carpeta:** sugiere la carpeta como un lote, con tus decisiones confirmadas. En
  los casos reales se quita la decisión sobre ese mismo correo. El informe separa
  los aciertos del modelo de los que resolvieron tus decisiones por proveedor.
- La terminal muestra tasas y los identificadores de los casos que fallan, nunca
  textos ni valores de las facturas. El resultado se guarda en
  `.local\MailInvoiceAgent\eval\resultados\` y se compara con la corrida anterior
  del mismo conjunto. Una falla de Ollama detiene la evaluación.

## Estados de un lote

| Estado | Significado |
|---|---|
| `pending` | Preparado, sin aprobar |
| `approved` | Aprobado; falta registrar en el Excel |
| `registered` | Registrado y verificado; falta mover el correo |
| `moving` | Se pidió el movimiento; si se cortó, solo se verifica |
| `moved` | Archivado y verificado; no se procesa de nuevo |
| `blocked` | Conflicto con el Excel, o remitente, asunto o cuerpo cambiados; requiere nueva aprobación |

La identidad de cada correo incluye remitente, asunto y una huella SHA-256 del
cuerpo leído. Se comprueba antes de registrar en el Excel y otra vez antes de
mover: un cambio lo bloquea, y el agente nunca registra ni mueve con una aprobación
obsoleta. El Excel y el buzón no forman una transacción atómica: por
eso existen estos estados y la verificación de cada paso.

## El libro de Excel

- Se usa la hoja `Hoja1` con encabezados en B2:E2; la columna `Número de factura`
  (F2) se agrega al guardar el primer lote aprobado. Las filas existentes se
  conservan.
- **Filtro.** Si los encabezados tienen filtro, cada registro lo amplía para que cubra
  todas las filas y la columna «Número de factura»: así, ordenar desde Excel no separa
  los números de su factura. Conserva tus criterios de filtro y descarta el orden
  recordado, que ya no corresponde.
- Antes de reemplazar el libro se crea una copia en `backup_dir`; tras verificar
  la escritura se conservan las 5 copias más recientes.
- Una factura ya registrada (mismo proveedor y número) no se agrega de nuevo, pero
  su fecha, valor y empresa deben coincidir; una diferencia es un conflicto, sin
  sobrescribir el libro ni archivar el correo.
- Una coincidencia histórica sin número requiere tu confirmación; nunca se
  completa por inferencia.
- Solo se admiten valores en COP. La celda de valor es numérica y copia el formato
  de la fila anterior (o `#,##0.00`).

## Acceso al buzón

El buzón de facturas puede ser Microsoft (`invoices.provider: graph`, por defecto)
o Gmail (`invoices.provider: gmail`). Cada proveedor pide un solo permiso y se
limita en código a las mismas operaciones:

| Proveedor | Permiso | Sesión local | Destino del token |
|---|---|---|---|
| `graph` | `Mail.ReadWrite` | `graph_token_cache.bin` | `graph.microsoft.com` |
| `gmail` | `gmail.modify` | `gmail_token.json` | `gmail.googleapis.com` |

Con `gmail` no se usa `microsoft.client_id`; el cliente OAuth de escritorio se lee de
`invoices.gmail_client_secrets` (por defecto
`.local\MailInvoiceAgent\gmail_client_secret.json`). El cliente de Gmail
(`gmail_mailbox.py`) solo envía `GET` bajo `/gmail/v1/users/me/` y una única
escritura, `POST .../messages/{id}/modify` que agrega una etiqueta existente
(`Label_<número>`) y quita `INBOX`, sin parámetros en la URL. Borrar, enviar,
mover a la papelera, marcar como leído o crear etiquetas se rechaza antes de
salir del equipo.

Con Gmail, las carpetas son etiquetas propias que ya existen: un nombre como
`Facturas/Luz` es una sola etiqueta con ese nombre completo. Créalas tú en Gmail
antes de usarlas; el agente nunca crea etiquetas y, si la etiqueta del destino no
existe, se detiene antes de mover nada. Archivar un correo le agrega la etiqueta de
destino y le quita `INBOX`, conservando sus demás etiquetas, y se verifica después.
Los candidatos son los correos de `INBOX` con adjuntos del rango de `--days`, que
empieza a las 00:00 UTC del primer día, igual que con Outlook. Un correo que solo
trae HTML se lee como texto, sin estilos ni scripts, y un adjunto vacío se anota
como error de ese archivo sin detener el lote. El
inicio de sesión es el mismo comando, `login -Mailbox facturas`; con Gmail abre el
navegador, comprueba que Google concedió solo `gmail.modify` y guarda
`gmail_token.json` únicamente si pudo leer la cuenta.

La app de Microsoft tiene `Mail.ReadWrite`, pero el cliente (`graph_mailbox.py`)
solo envía peticiones `GET` bajo `/v1.0/me/` y una única escritura:
`POST /v1.0/me/messages/{id}/move`, cuyo destino debe ser el id de una carpeta y
nunca un nombre conocido de Graph como `deleteditems`, `archive` o
`recoverableitemsdeletions`. Borrar, enviar, copiar, marcar como leído o
crear carpetas se rechaza antes de salir del equipo. El token solo se envía a
`graph.microsoft.com/v1.0`. Una ruta con segmentos `.` o `..` (también
codificados) se rechaza, porque al enviarla saldría del prefijo comprobado.

- **Cuerpo:** en texto plano, hasta 6000 caracteres.
- **Adjuntos:** solo PDF, XML y ZIP de hasta 10 MB, con nombres saneados. Los
  enlaces a la nube y los correos adjuntos no se descargan.
- **Carpetas:** el árbol completo por ruta («Padre/Hija»), sin las del sistema.
  Solo se omite una carpeta del sistema ausente (HTTP 404). Los demás errores de
  Graph, sesión o conexión, y una respuesta sin identificador reconocible,
  detienen la preparación del lote.
- **Mover:** con identificadores que no cambian al moverse; después se verifica
  que el correo está en la carpeta aprobada con el mismo remitente y asunto. Una
  respuesta perdida no se repite. Un rechazo por exceso de peticiones (429) sí se
  reintenta, porque Graph no actuó. Con Gmail, la cuota por minuto agotada (429 o
  403 de cuota) se reintenta tras 15, 30, 60 y 60 segundos, igual que en el cierre
  mensual; si sigue agotada, el lote se detiene.

## Datos que se guardan

| Dónde | Qué |
|---|---|
| `.local\MailInvoiceAgent\invoice-batches.sqlite3` | Estados de lotes: identificador, metadatos, campos para registrar, extractos acotados de contexto, destino, aprobador, dispositivo emparejado (si se aprobó desde la red de casa), fecha y último error. Sin adjuntos ni el PDF |
| `.local\MailInvoiceAgent\classification-decisions.sqlite3` | Carpetas confirmadas como ejemplo: remitente, asunto, proveedor, extractos acotados del cuerpo y de hasta 10 facturas, carpeta, confirmador, dispositivo emparejado (si se aprobó desde la red de casa) y fecha. Sin adjuntos ni importes |
| `.local\MailInvoiceAgent\graph_token_cache.bin` | Sesión de Microsoft de facturas |
| `backup_dir` | Copias del Excel (las 5 más recientes) |
| `.local\MailInvoiceAgent\logs\` | Registros de ejecución (los 10 más recientes) |
| `.local\MailInvoiceAgent\eval\real\` | Casos de evaluación reales, solo si ejecutas `invoices-capture-cases`: texto de PDF de facturas con los valores aprobados, y correos archivados con su carpeta, recortados a lo que lee el modelo (remitente, asunto, hasta 6000 caracteres del cuerpo y de cada factura hasta 1000 del texto). Bórralos cuando quieras |
| `.local\MailInvoiceAgent\eval\resultados\` | Resultados de `invoices-evaluate-model`: tasas y resultado por caso, sin textos |

Los adjuntos se descargan en `MailInvoiceAgent\attachments` dentro de la carpeta
de datos (`.local` por defecto, o `AGENTE_LOCAL_DATA`), o en
`invoices.attachments_dir`, solo existen durante la ejecución y se borran al
terminar, cancelar o fallar. No se guardan cuerpos completos, salvo en los casos de
`invoices-capture-cases`, solo cuando lo ejecutas. Las dos bases contienen datos
personales: no las subas a Git.

## Estado

**Verificado con datos reales**

- Lote real (2026-12-03): 3 de 4 correos registrados y archivados con
  verificación; el cuarto, un recibo de cobro de Sura sin la palabra «factura»,
  quedó pendiente como se espera. El texto de ese PDF es idéntico con y sin
  `fontTools`.
- Pendiente movido en Outlook (2026-12-03): en el lote siguiente salió de la base
  de lotes («1 pendiente quitado») y la ejecución terminó sin errores.
- Cambios de presentación del panel (vista previa del valor, carpeta sugerida,
  barra compacta en el móvil) y aprobación desde el celular (2026-11-25): usados
  por el usuario con lotes reales.

- Configuración en `configuracion.yaml` y `secretos.yaml` (2026-12-07): las dos
  funcionalidades funcionan con los archivos reales, según la prueba del usuario.
- Lotes completos supervisados en el buzón real: inicio de sesión, lectura,
  revisión en el panel, registro en el Excel y movimiento verificado.
- Registro de ejecuciones y limpieza de lotes en la base real (2026-11-18).
- En los 25 correos procesados hasta noviembre de 2026 todas las facturas llegaron
  en ZIP.
- Sugerencia de carpeta (2026-11-20), en solo lectura con tus 32 decisiones
  confirmadas, ocultando cada una: 24 correctas (75 %) con el proveedor primero,
  frente a 21 (66 %) solo con Ollama. Las 19 resueltas por proveedor fueron todas
  correctas; los errores restantes son proveedores nuevos o archivados en
  carpetas distintas, sobre todo entre subcarpetas de Compras. Restringir la
  respuesta de Ollama a la lista de carpetas no cambió el resultado (el modelo
  nunca propuso una carpeta inexistente) y no se aplicó.

- Evaluación de los prompts (2026-12-09), con qwen2.5:7b: se capturaron 129
  casos de carpeta y 58 de campos de 135 correos archivados en 63 carpetas. Campos:
  53 de 58 aprobados (número, valor y moneda 100 %, fecha 98 %, razón social 93 %),
  después de pedir en el prompt la razón social del emisor y nunca la del cliente
  (antes, 51 y 88 %). Carpeta: 106 de 129 (tus decisiones por proveedor, 78 de 79;
  el modelo, 28 de 50, casi siempre por elegir la carpeta madre o una subcarpeta
  vecina). Pedir la subcarpeta más específica empeoró y no se aplicó.

**Pendiente de validar con un buzón real:** el buzón de facturas por Gmail
(`invoices.provider: gmail`): sesión, lectura, etiquetas como carpetas, lectura de
los correos de una etiqueta (`invoices-capture-cases`), movimiento y verificación.
Solo está cubierto por pruebas con respuestas simuladas.

**Cubierto por pruebas** (`pytest tests\mail_invoices`): Graph simulado (lista de
operaciones permitidas, reintentos, errores de carpetas, límite de mensajes
examinados entre páginas, adjuntos, huella del cuerpo, movimiento y verificación),
aprobación conjunta, persistencia, cancelación, aprobación y cierre simultáneos
(incluido el vencimiento de la revisión), recuperación sin duplicar registros,
bloqueo de lotes simultáneos, el panel en
Chromium (incluido un contraste mínimo de 4,5:1 en ambos temas y que la vista
previa del valor lee los montos igual que el escritor del Excel) y el escritor de
Excel con libros sintéticos.

**Pendiente**

- Los nombres de archivo que usan los proveedores reales para emparejar XML y PDF
  sueltos (probado con archivos sintéticos). No se han visto en datos reales: las
  facturas llegan en ZIP.
- No consta una prueba con un PDF escaneado real (OCR).
- La sugerencia de carpeta del modelo entre una carpeta madre y sus subcarpetas:
  solo se midió con qwen2.5:7b, y sus fallos son de ese tipo.
