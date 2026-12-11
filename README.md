# Agente local

Agente personal que corre en tu equipo Windows para dos tareas financieras:

- **Cierre mensual de gastos:** lee los avisos del banco en los buzones de
  Outlook y Gmail de los titulares del hogar, propone cada movimiento y te deja decidir en un
  panel local cuánto fue gasto personal, familiar, ingreso o inversión.
- **Facturas electrónicas:** encuentra las facturas que llegan al correo de
  Hotmail o Gmail, las registra en tu Excel y archiva cada correo en su carpeta.

Cómo trabaja:

- **Todo es local.** La inteligencia artificial es [Ollama](https://ollama.com)
  en tu equipo; ningún correo se envía a servicios de IA externos.
- **Tú apruebas.** Nada se escribe en el Excel, se mueve en el buzón ni cuenta
  como gasto sin tu aprobación en el panel. Lo que propone el modelo es solo una
  sugerencia y se valida contra el texto original.
- **Tus datos se quedan en el equipo.** Viven en la carpeta `.local`, que Git
  ignora (ver [Datos locales y privacidad](#datos-locales-y-privacidad)).

## Funcionalidades

| Funcionalidad | Estado | Comando principal | Guía |
|---|---|---|---|
| Cierre mensual de gastos | Estable; en uso con datos reales de 2026, incluido el cierre programado de noviembre | `.\scripts\agente-local.ps1 import` | [docs/cierre-mensual.md](docs/cierre-mensual.md) |
| Facturas electrónicas de Hotmail o Gmail | En uso con el buzón real de Hotmail; Gmail pendiente de validar con un buzón real | `.\scripts\agente-local.ps1 invoices` | [docs/facturas.md](docs/facturas.md) |

Lo verificado y lo pendiente de cada una está en la sección **Estado** de su guía.

## Inicio rápido

Requisitos: Windows, Git, Python 3.12 o posterior y Ollama.

1. Clona el repositorio y prepara el entorno (crea `.venv`, instala las
   dependencias y el navegador de las pruebas):

   ```powershell
   git clone <URL_DEL_REPOSITORIO>
   Set-Location agente-local
   .\scripts\bootstrap.ps1
   ```

   El script comprueba Python, crea la configuración inicial desde las plantillas
   (solo si no existe) y avisa si falta Ollama, su modelo o Tesseract.
2. Descarga el modelo, una sola vez: `ollama pull qwen2.5:7b`. No hace falta
   iniciar Ollama a mano; el lanzador lo hace.
3. Comprueba la instalación sin credenciales ni datos personales:
   `.\.venv\Scripts\python.exe -m pytest`.
4. Elige tus buzones y crea tus propias credenciales siguiendo
   [docs/configuracion.md](docs/configuracion.md#3-elegir-buzones): tu app de
   Azure para Outlook o tu cliente OAuth de Google para Gmail (nunca los de otra
   persona), y completa `.local\configuracion.yaml`: las secciones `ollama` y
   `microsoft`, compartidas, y `monthly_close` (cierre) y/o `invoices` (facturas).
5. Comprueba la configuración; cada comando dice qué falta y qué hacer:

   ```powershell
   .\scripts\agente-local.ps1 check-config            # cierre mensual
   .\scripts\agente-local.ps1 invoices-check-config   # facturas
   ```

6. Primer uso:

   ```powershell
   # Cierre mensual
   .\scripts\agente-local.ps1 login                    # sesión del Outlook del primer titular
   .\scripts\agente-local.ps1 login -Mailbox gmail     # un buzón de Gmail (su name en monthly_close.mailboxes)
   .\scripts\agente-local.ps1                          # panel: completa el paso 0
   .\scripts\agente-local.ps1 import                   # lee los avisos y abre el panel

   # Facturas
   .\scripts\agente-local.ps1 login -Mailbox facturas  # sesión del buzón de facturas
   .\scripts\agente-local.ps1 invoices                 # revisa y aprueba un lote
   ```

## Comandos del lanzador

`scripts\agente-local.ps1` es la entrada única. Inicia Ollama solo cuando el
comando lo necesita (y al terminar cierra únicamente la instancia que abrió),
guarda un [registro de cada ejecución](#datos-locales-y-privacidad) y traduce
estas opciones a los comandos de Python.

| Comando | Qué hace | Ollama |
|---|---|---|
| `serve [-Red] [-Port N]` (predeterminado) | Abre el panel del cierre mensual; con `-Red`, también para tus [dispositivos emparejados](docs/configuracion.md#12-paneles-desde-otros-dispositivos-opcional); con `-Port`, en otro puerto de 127.0.0.1 (por defecto 8766, el único que `import` reutiliza). `-Port` solo se admite con `serve` | Opcional: solo los botones de sugerencias |
| `login [-Mailbox <buzón>]` | Inicia sesión: sin `-Mailbox`, el buzón principal (el Outlook del primer titular o, si no tiene, su primer buzón); con el nombre de un buzón de `monthly_close.mailboxes`, ese buzón; `-Mailbox facturas`, el buzón de facturas | No |
| `check-config` | Dice qué falta para el cierre (configuración, archivos de cliente, sesiones, paso 0, verificación de los buzones y Ollama), sin contactar el buzón | No |
| `import [-Start AAAA-MM-DD -End AAAA-MM-DD] [-Red] [-SaveCases] [-ReprocessEmpty]` | `check-config`, `scan` y apertura del panel (con `-Red`, también para tus dispositivos emparejados); al leer concilia los extractos, importa el Excel de los créditos y lee los informes de Invesbot; con `-SaveCases`, guarda los avisos que lee el modelo para [evaluarlo](docs/cierre-mensual.md#evaluación-del-modelo); con `-ReprocessEmpty`, relee los avisos ya procesados que no dejaron movimientos | Sí; en los extractos, solo sugiere categorías de compras |
| `scan [-Start … -End …] [-ReadOnly] [-ReprocessEmpty]` | Lee los buzones: sin fechas, solo lo nuevo; con fechas, el rango completo | Sí, salvo con `-ReadOnly` |
| `pilot [-ReadOnly]` | Prueba la lectura con un solo aviso | Sí, salvo con `-ReadOnly` |
| `evaluate-model [-Cases synthetic\|real\|all]` | Mide cuánto aciertan la extracción y la categoría de los avisos | Sí |
| `summary -Month AAAA-MM [-Owner titular1\|titular2…\|hogar]` | Resumen de un mes en la terminal | No |
| `owner-account -Owner <titular> -Suffix NNNN` | Registra una cuenta (últimos 4 dígitos) de un titular | No |
| `payroll-deduction -Owner <titular> -Suffix NNNN` | Marca un crédito cuyas cuotas se descuentan de la nómina | No |
| `merge-category -FromCategory <a> -ToCategory <b>` | Une una categoría de gasto a otra | No |
| `scheduled` | Cierre automático de la tarea programada | Solo si toca cerrar |
| `invoices [-BatchSize 1-20] [-Days 1-365] [-Resume] [-Red]` | Lote de facturas: 10 correos de los últimos 90 días por defecto; con `-Red`, el panel también para tus dispositivos emparejados | Sí |
| `invoices-check-config` | Dice qué falta para las facturas (configuración, sesión, libro, Ollama y, si lo configuraste, Tesseract), sin contactar el buzón | No |
| `invoices-cleanup [-OlderThanDays N] [-Apply]` | Limpia estados de lotes que ya no hace falta guardar | No |
| `invoices-capture-cases` | Guarda casos de evaluación de los correos ya archivados y del Excel, solo leyendo | No |
| `invoices-evaluate-model [-Cases synthetic\|real\|all]` | Mide los prompts de facturas con esos casos, sin buzón ni Excel | Sí |
| `devices [-Revoke <nombre> \| -RevokeAll]` | Lista o revoca los dispositivos emparejados con los paneles | No |
| `lan-firewall [-Remove]` | Como administrador, crea (o quita) la regla del firewall que deja entrar a los paneles desde tu red privada | No |

Si la política de PowerShell bloquea los scripts, ejecútalo así desde CMD o Git
Bash:
`powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File scripts\agente-local.ps1 <comando>`.
También puedes habilitarlo solo para la terminal actual con
`Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned`.

## Cierre mensual de gastos

- **Alcance.** Lee en solo lectura los avisos del banco de los buzones de los
  titulares del hogar, en Outlook (Microsoft Graph) y Gmail (API de Gmail), además
  de los extractos PDF del banco y de Protección. Los titulares se declaran en
  `monthly_close.owners` (uno o más; cada uno con una clave `titular1`, `titular2`… y el
  nombre que muestra el panel). Los movimientos de todos los titulares se obtienen
  del correo, desde la misma fecha y con la misma información; los que un titular
  trajo una vez por archivo se completan con sus avisos. Ollama propone los
  movimientos; tú decides en el
  panel si cada uno es gasto personal, familiar, ingreso, inversión o no cuenta.
  El panel muestra el mes, el año y los pendientes de cada titular o del
  Hogar. En Mes y Año, un interruptor «Categoría | Medio de pago» reparte el
  gasto por cada tarjeta de crédito (con sus últimos 4 dígitos, tomados del aviso
  o del extracto, nunca del modelo), la cuenta o «Sin identificar».
- **Configuración.** Sección `monthly_close` de `.local\configuracion.yaml`
  (titulares, buzones, alias de comercios y, opcionalmente, remitentes de extractos
  y registros de créditos), las secciones compartidas `ollama` y `microsoft`, las
  contraseñas de los extractos en `.local\secretos.yaml` y el paso 0 del panel
  (cuentas, categorías y remitentes aprobados). Ver
  [docs/configuracion.md](docs/configuracion.md).
- **Uso.** `import` para leer y revisar; la tarea programada cierra cada mes el
  día 2 del mes siguiente a las 22:00. Los extractos se buscan en todos los buzones y cada uno
  se concilia con los movimientos de su titular. Cuando los extractos de todos los titulares
  cuadran y no queda nada pendiente, el mes se marca solo como **Conciliado**. Un
  extracto que no se puede leer se omite entero, queda a la vista en «Avisos sin
  extraer» y su mes no se concilia. Un correo cuyo remitente no pasa la comprobación
  DMARC de tu proveedor se importa, pero sus movimientos quedan pendientes y marcados. Si
  aparece una tarjeta de crédito con un número nuevo, el panel pregunta si
  reemplaza a otra tarjeta o si es una tarjeta nueva. Los informes mensuales de
  Invesbot que dejes en `invesbot\<clave del titular>` (dentro de la
  carpeta de datos del cierre) se leen en cada recorrido sin Ollama: cada plan
  aparece en Inversiones y los aportes del plan que figuren «No cuenta» y el
  informe muestre pasan a Inversión, salvo cuando podrían contarse dos veces (entonces
  solo se avisa); un informe que no se lee con exactitud
  detiene todo sin guardar nada. Ver
  [docs/cierre-mensual.md](docs/cierre-mensual.md).
- **Créditos y categorías.** Los pagos del registro en Excel se separan por
  titular y producto y se contrastan solo con sus extractos. Si un pago coincide
  con uno histórico, conserva su ID y su decisión; dos IDs guardados para el mismo
  pago detienen la ejecución sin guardar cambios de ese crédito. Al unir categorías se actualizan
  también las sugerencias guardadas.
- **Lo que se lee sin Ollama.** Las frases fijas de los avisos (pagos de
  tarjeta, transferencias entre cuentas, por llave o QR, retiros de inversión,
  transferencias recibidas y aportes a Invesbot, además de las propias de
  Bancolombia: abonos a tarjeta y recarga de Tarjeta Cívica), los extractos PDF
  (del banco y de Protección) y los informes de Invesbot. Cualquier otro aviso lo
  interpreta Ollama y se valida contra el texto. Detalle en
  [docs/cierre-mensual.md](docs/cierre-mensual.md#frases-del-banco-leídas-sin-ollama).
- **Seguridad.** El cliente de Graph solo hace peticiones `GET` y el de Gmail
  usa el permiso `gmail.readonly`: nunca envía, mueve ni marca correos. Solo abre
  mensajes de remitentes aprobados y no guarda cuerpos de correo. Única excepción,
  solo cuando lo pides: `import -SaveCases` guarda el texto de los avisos que
  van a Ollama en `.local\MonthlyCloseAgent\eval\real\`; borrar esa carpeta los
  elimina. Toda decisión queda auditada.

## Facturas electrónicas

- **Alcance.** Busca en la Bandeja de entrada de Hotmail (Outlook) o de Gmail,
  según `invoices.provider`, los correos con facturas (XML, PDF o ZIP), extrae sus datos (XML de la DIAN, texto del PDF,
  OCR y Ollama para lo que falte), propone la carpeta y, tras tu aprobación,
  registra cada factura en el Excel y mueve el correo (en Gmail, le pone la
  etiqueta de la carpeta y lo quita de la Bandeja de entrada).
- **Configuración.** Sección `invoices` de `.local\configuracion.yaml`: proveedor
  (`provider: graph` por defecto, o `gmail`), cliente de Google, libro de Excel, OCR, remitentes excluidos y aprobador; el Ollama y la app de Microsoft son las secciones compartidas `ollama` y `microsoft`. Ver
  [docs/configuracion.md](docs/configuracion.md).
- **Uso.** `login -Mailbox facturas` inicia la sesión del buzón elegido;
  `invoices-check-config` dice qué falta. `invoices` abre el panel de revisión con un lote; `invoices -Resume`
  retoma lo aprobado. `invoices-capture-cases` e `invoices-evaluate-model` miden
  los prompts del modelo con tus correos archivados y el Excel. Ver
  [docs/facturas.md](docs/facturas.md).
- **Seguridad.** Con Outlook la app tiene `Mail.ReadWrite` y con Gmail el permiso
  es `gmail.modify`; en ambos el cliente solo lee y mueve correos; borrar, enviar o marcar como leído se rechaza en el código. Cada
  correo se mueve solo después de verificar su registro en el Excel, y si su
  cuerpo cambió desde la aprobación, se bloquea. Solo si lo pides,
  `invoices-capture-cases` guarda el texto de facturas y correos archivados en
  `.local\MailInvoiceAgent\eval\real\`; borrar esa carpeta los elimina. Cerrar cancela solo antes de
  guardar la aprobación; una aprobación guardada continúa aunque cierres el panel.

## Datos locales y privacidad

Los datos y la configuración del agente viven en `.local` dentro del proyecto;
Git lo ignora. Para guardarlos en otro lugar, define la variable de entorno
`AGENTE_LOCAL_DATA` con esa carpeta y ajusta las rutas de la sección `invoices`
que apunten a `.local` (ver [Carpeta de datos](docs/configuracion.md#11-carpeta-de-datos)).

| Ruta | Contenido |
|---|---|
| `.local\configuracion.yaml` | La configuración de las dos funcionalidades ([archivos de configuración](docs/configuracion.md#archivos-de-configuración)) |
| `.local\secretos.yaml` | Solo si el cierre lee extractos: la contraseña de los extractos de cada titular |
| `.local\MonthlyCloseAgent\` | `close.sqlite3` (movimientos, decisiones, reglas y auditoría) y sus 3 copias más recientes, sesiones de Microsoft y Google, `invesbot\` (los informes PDF de Invesbot, en una carpeta por titular), `last-close.txt` y `eval\` (los casos reales guardados con `-SaveCases` y los resultados de `evaluate-model`) |
| `.local\MailInvoiceAgent\` | Sesión de Microsoft o de Gmail de facturas, estados de lotes, decisiones de carpetas, copias del Excel (las 5 más recientes), `tessdata`, `attachments\` (los adjuntos de la ejecución en curso, que se borran al terminar) y `eval\` (los casos reales guardados con `invoices-capture-cases` y los resultados de `invoices-evaluate-model`) |
| `.local\red-local\` | Solo si usas `-Red`: el certificado de la red de casa y su clave, el certificado del servidor y los dispositivos emparejados de cada panel (solo un resumen de su sesión) |
| `…\logs\` (en cada carpeta) | Un registro por ejecución; se conservan los 10 más recientes |

- **Sesiones y contraseñas.** El agente nunca ve tus contraseñas: inicias sesión
  en el navegador del sistema. Las sesiones son archivos locales; borrarlos cierra
  la sesión.
- **Registros de ejecución.** Guardan lo que el programa muestra (pasos,
  cantidades, el motivo de una parada), nunca cuerpos de correo, tokens ni
  contraseñas. Los modos de facturas que listan remitentes o datos de facturas no
  copian ese listado al registro.
- **Sin cifrado propio.** Usa una cuenta de Windows protegida y cifrado de disco.
  Otros procesos del equipo pueden acceder a los paneles locales.
- **Otros dispositivos.** Los paneles solo escuchan en tu equipo, salvo que los
  abras con `-Red`. Entonces también responden por HTTPS en tu red privada, pero
  solo a los dispositivos que emparejas con un código que aparece en la terminal;
  sus cambios quedan registrados con el nombre del dispositivo. Ver
  [docs/configuracion.md](docs/configuracion.md#12-paneles-desde-otros-dispositivos-opcional).
- **Borrar datos.** Con el agente cerrado, borra la carpeta de la funcionalidad
  en `.local`. En facturas, `invoices-cleanup` borra solo los estados de lotes
  que ya no hacen falta.

## Desarrollo

Arquitectura, pruebas, asistentes de código (GitHub Copilot y Claude Code) y
flujo de ramas: [docs/desarrollo.md](docs/desarrollo.md). Las reglas que siguen
los asistentes están en [AGENTS.md](AGENTS.md).

## Aviso

Proyecto personal y experimental, sin relación con Microsoft ni con Google. Usa
sus API oficiales con tu propia cuenta: eres responsable de cumplir sus términos
de servicio. Nunca subas al repositorio tu configuración personal, libros de
Excel, facturas ni bases de datos.

## Licencia

MIT. Ver [LICENSE](LICENSE).
