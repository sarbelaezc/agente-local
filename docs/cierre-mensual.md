# Cierre mensual de gastos

Lee los avisos del banco de los titulares del hogar (Outlook y, si se configura,
Gmail), propone cada movimiento con Ollama local y te deja decidir en un panel cuánto fue gasto, ingreso
o inversión. Nada cuenta hasta que una persona lo decide.

Para instalar y configurar, ver [configuracion.md](configuracion.md).

- [Cómo funciona](#cómo-funciona)
- [Primer uso](#primer-uso)
- Tareas:
  - [Importar avisos](#importar-avisos)
  - [Decidir movimientos](#decidir-movimientos)
  - [Reglas por comercio](#reglas-por-comercio)
  - [Compras en dólares](#compras-en-dólares)
  - [Ingresos](#ingresos)
  - [Inversiones y retiros](#inversiones-y-retiros)
  - [Avisos sin extraer](#avisos-sin-extraer)
  - [Movimientos que vinieron por archivo](#movimientos-que-vinieron-por-archivo)
  - [Cuentas y transferencias entre titulares](#cuentas-y-transferencias-entre-titulares)
  - [Conciliar extractos](#conciliar-extractos)
  - [Conciliación automática del mes](#conciliación-automática-del-mes)
  - [Créditos y nómina](#créditos-y-nómina)
  - [Unir categorías](#unir-categorías)
  - [Cierre y tarea programada](#cierre-y-tarea-programada)
  - [Probar con un solo aviso](#probar-con-un-solo-aviso)
  - [Evaluación del modelo](#evaluación-del-modelo)
- Referencia:
  - [El panel](#el-panel)
  - [Lectura de los buzones](#lectura-de-los-buzones)
  - [Frases del banco leídas sin Ollama](#frases-del-banco-leídas-sin-ollama)
  - [Validación de lo que propone Ollama](#validación-de-lo-que-propone-ollama)
  - [Privacidad y límites](#privacidad-y-límites)
- [Estado](#estado)

## Cómo funciona

1. **Lectura.** El agente recorre los buzones en solo lectura y abre únicamente
   los mensajes de los remitentes exactos que aprobaste en el paso 0. Valida el
   origen de cada mensaje y nunca guarda su cuerpo.
2. **Propuesta.** Las frases fijas del banco (pagos de tarjeta, transferencias…)
   se leen con reglas deterministas, sin el modelo. El resto lo interpreta Ollama
   local, y cada dato que propone (comercio, monto) debe aparecer literalmente en
   el aviso; si no, el aviso va a una cola de revisión en vez de inventarse algo.
   Las compras reciben además una categoría sugerida con tus reglas, tus decisiones
   anteriores y, si no bastan, Ollama (ver «Sugerencias de categoría para pendientes»).
3. **Decisión.** Todo movimiento entra **pendiente**. Tú lo decides en el panel
   (o lo decide una regla que tú escribiste): gasto personal, familiar, ingreso,
   inversión, abono de tercero o no cuenta. Cada decisión queda auditada y una
   nueva importación nunca la reemplaza.
4. **Totales.** El panel suma solo lo decidido, con enteros en centésimas, nunca
   con aritmética del modelo.

**Titulares.** El hogar tiene uno o más titulares, declarados en `monthly_close.owners`
(ver [titulares del hogar](configuracion.md#titulares-del-hogar)). Cada uno tiene
una clave fija por su orden en la lista (`titular1`, `titular2`…) y el nombre que
le pongas, que es el que muestra el panel. Cada movimiento pertenece a un titular:
el dueño del buzón o del extracto del que vino. El panel muestra a cada titular por
separado o el **Hogar**, que los suma.

| Tema | Regla |
|---|---|
| Gasto | Personal + familiar − abonos de terceros. El balance es ingresos confirmados − ese gasto |
| No es gasto | Préstamos (salvo cuotas de crédito decididas), compras rechazadas, promociones, códigos, pagos de tarjeta e inversiones. Transferencias propias o a cuentas excluidas solo admiten Familiar o No cuenta |
| «Familiar» en Hogar | Un solo rubro del hogar; el detalle muestra el titular de cada movimiento |
| Entre titulares | Conservan su decisión en la vista de cada titular y no cuentan en Hogar, para no contar dos veces el mismo dinero |
| Retiro en cajero | Gasto personal de quien retira, para cualquier titular |
| Abono de tercero a una tarjeta | Resta del gasto. Solo en pagos a tarjeta, y solo lo que quede decidido como abono de tercero (a mano o por la [regla del extracto](#cuentas-y-transferencias-entre-titulares)) |

**Monedas y fechas.** No se mezclan monedas: un cierre en COP admite avisos en USD
solo con una tasa que pones tú. Las fechas con zona horaria se convierten a la
zona del paso 0; nunca se supone UTC. Si el aviso no tiene fecha de compra, se usa
la fecha local del aviso y la propuesta lo indica.

**Cobertura.** Cada mes importado empieza **parcial**: contar correos no demuestra
que estén todos. Se confirma de dos formas:

- **Conciliado** (automático): el agente lo marca cuando los extractos de todos
  los titulares cuadran. Ver [Conciliación automática del mes](#conciliación-automática-del-mes).
- **Revisado** (manual): lo marcas tú en el panel, con una nota de conciliación.
  La línea de cobertura dice qué falta en el mes («Falta: 2 movimientos por
  decidir y 1 aviso sin extraer»). Con avisos sin extraer no se puede marcar; con
  movimientos por decidir, el panel pregunta antes de marcarlo.

Un movimiento nuevo en un mes conciliado o revisado lo devuelve a parcial.

## Primer uso

Con la [configuración](configuracion.md#6-cierre-mensual-monthly_close-y-paso-0)
completa (paso 0, `configuracion.yaml`, sesión y recorrido validado):

1. Aprueba en el panel las direcciones exactas de los avisos de tu banco. Una
   dirección con comodín (`*`) se rechaza.
2. Importa: `.\scripts\agente-local.ps1 import`. La primera vez lee desde el 1 de
   enero del año en curso; después, solo lo nuevo.
3. En la pestaña **Decisión**, decide los pendientes.
4. Revisa el mes en la pestaña **Mes** y compáralo con tus extractos.

## Importar avisos

```powershell
.\scripts\agente-local.ps1 import                                   # solo lo nuevo
.\scripts\agente-local.ps1 import -Start 2026-01-01 -End 2026-11-01 # rango completo
```

`import` comprueba la configuración y el modelo, inicia Ollama si hace falta, lee
los buzones y al terminar abre el panel en `http://127.0.0.1:8766` (o reutiliza el
que esté abierto). Mantén abierta la terminal del panel mientras revisas. Si la
lectura falló, el panel se abre igual pero se conserva el código de error:
abrirlo no significa que el recorrido terminara bien. `scan` hace lo mismo sin
abrir el panel. Si la sesión de un buzón de Gmail venció, ambos abren su inicio
de sesión de Google y esperan 15 minutos antes de leer (ver
[Buzones de Gmail](#buzones-de-gmail)).

Con `import -Red` el panel que se abre al terminar queda también disponible para tus
[dispositivos emparejados](configuracion.md#12-paneles-desde-otros-dispositivos-opcional);
la dirección y los códigos aparecen en la ventana de terminal del panel. Si ya hay un
panel abierto sin `-Red`, se detiene antes de importar. Si el equipo no está en una
red privada, lo importado se conserva, el panel no se abre y el comando termina con
error.

- **Sin fechas (incremental).** Lee solo lo que cambió desde la ejecución
  anterior, incluido el mes en curso. Ver
  [Lectura incremental](#lectura-incremental).
- **Con fechas (recorrido completo).** `-End` es exclusivo: usa `-End 2026-11-03`
  para incluir el 2 de noviembre. Este modo comprueba además que cada carpeta
  coincida con su total, así que es el que demuestra la cobertura de un rango.
- **Repetir es seguro.** Los mensajes ya importados se omiten por `Message-ID`,
  aunque aparezcan en otra carpeta, y las decisiones no se sobrescriben.
- **Reanudar.** Si una ejecución con fechas se interrumpe, repetirla con el mismo
  rango no vuelve a abrir los avisos ya completados. El progreso se guarda como
  huellas, sin asuntos ni cuerpos, y se borra al terminar.
- **Progreso.** En una terminal interactiva se ve una sola barra para todo el
  recorrido, que nunca retrocede
  (`[#########...] 37% | outlook · Dinero / Bancolombia | 2026-08-02 | 12 avisos`).
  Cada buzón ocupa una parte igual. En Outlook esa parte se reparte entre sus
  carpetas, y cada carpeta se anuncia al empezar aunque no traiga avisos
  (`Carpeta 3/15`). En Gmail, la mitad es la revisión de los datos básicos de cada
  mensaje (`Revisando lista: 3/12 mensajes`) y la otra mitad la lectura de los
  avisos. Dentro de cada parte avanza según la fecha de los avisos: con fechas se
  lee del más nuevo al más viejo y, sin fechas, del más viejo al más nuevo. No
  aparece en la tarea programada ni al redirigir la salida, y nunca muestra
  contenido.
- **Límite de consultas de Gmail.** Google limita las consultas por minuto de
  cada usuario. Si Gmail responde que se agotó esa cuota, el agente lo dice
  (`Gmail pidio esperar o fallo un momento; se reintenta en 15 s.`) y
  reintenta tras 15, 30, 60 y 60 segundos. Si sigue agotada, se detiene sin
  guardar la posición del buzón. Un 403 por cualquier otro motivo, como falta de
  permisos, detiene la ejecución sin reintentar.
- Al terminar de leer los avisos, cada `scan`, `import` o `scheduled` (sin
  `-ReadOnly`) concilia los extractos si están configurados (`statement_senders` o
  `secretos.yaml`) e importa los registros de créditos si hay `credit_ledgers`. Un fallo en cualquier
  paso detiene todo.
- **Resumen en la terminal.** Al terminar, la terminal muestra una línea por fuente
  (correo, extractos, créditos e Invesbot) y una línea final con los movimientos
  nuevos, los que quedan por decidir y los avisos sin extraer, seguida de la ruta del
  registro de la ejecución:

  ```text
  Correo: 2 buzones, 16 carpetas; 0 avisos de remitentes autorizados.
  Extractos: 152 leidos.
  Creditos *7736, *9055 y *2366: cuadran con el banco; sin cambios.
  Invesbot: 8 informes leidos; 0 aportes contados de nuevo.
  Importacion terminada: 0 movimientos nuevos; 3 por decidir; 0 avisos sin extraer.
  Detalle en el registro: …\MonthlyCloseAgent\logs\20261206-101500-import.log
  ```

  En una consola, el total final sale en verde y las líneas de «Atencion:» en amarillo;
  la salida redirigida, el registro y `NO_COLOR` quedan sin color.

  Lo que pide revisar sale siempre en la terminal con el prefijo «Atencion:»: avisos
  sin extraer, extractos omitidos, correos de un remitente sin verificar, movimientos
  que solo están en los extractos, compras del extracto
  parecidas a otra, un crédito con pagos quitados, cuotas reemplazadas o posibles
  duplicados (si solo tiene pagos nuevos, su línea sale sin ese prefijo), una diferencia de Invesbot, meses que dejaron de estar conciliados y
  Ollama sin responder al sugerir categorías. El detalle por buzón, carpeta, extracto,
  crédito y plan de Invesbot queda solo en el registro, igual que la comprobación de
  la configuración y el aviso de que se reutiliza un Ollama ya abierto.

## Decidir movimientos

La pestaña **Decisión** agrupa los pendientes por **destino**: titular más
destino del pago (o las palabras del comercio, si el aviso no trae destino), con
los más antiguos primero: va primero el destino cuyo movimiento más antiguo es más
viejo, y a igual fecha el de mayor total, para cerrar antes los meses que bloquean
la conciliación. Cada tarjeta muestra el número de movimientos, el rango de fechas,
el total y una pista, con botones que deciden todos sus movimientos a la vez.
«Decisiones anteriores» va del más reciente al más antiguo.

- **Progreso.** Arriba, «Por decidir» muestra los destinos del titular elegido
  en «Titular» y, debajo, los movimientos, el gasto que aún no suma, los
  ingresos por confirmar (aparte: no son gasto) y las compras en USD sin tasa.
  La ficha «Por decidir» de Mes y Año usa las mismas cifras y las mismas palabras.
- **Siguiente tarjeta.** Al decidir un destino o un movimiento, el foco pasa a la
  tarjeta que ocupa ahora su lugar, para seguir con el teclado o sin desplazarte.
- **Todo o nada.** Si un movimiento no pasa la validación (por ejemplo, una compra
  en USD sin tasa), no cambia ninguno.
- **Solo lo que ves.** La decisión aplica a los movimientos que muestra la tarjeta. Uno
  que llegó a ese destino después de abrir la página queda pendiente; si uno de los
  que ves ya cambió (otra persona lo decidió, por ejemplo), no cambia ninguno y el
  panel pide actualizar.
- **Tasa del destino.** Si el destino tiene compras en USD, la tarjeta trae
  «Tasa estimada COP por USD para los N movimientos»: la tasa que escribes se
  aplica a todas sus compras en dólares al decidir, y las compras en pesos del
  mismo destino no la usan (ver [Compras en dólares](#compras-en-dólares)).
- **Pagos futuros.** «Aplicar también a pagos futuros a este destino, con la
  categoría elegida» crea una regla de destino que recuerda la decisión y, si
  elegiste una, la categoría. Decide lo que llegue a ese destino por aviso o por
  extracto (por ejemplo un «TRASLADO A NEQUI» como Retiro en efectivo y Gasto
  personal), salvo posibles duplicados, lo que el modelo cree que no es gasto y lo que no pase la validación, como una
  compra en USD sin tasa, que queda pendiente con la decisión de la regla
  propuesta (ver [Compras en dólares](#compras-en-dólares)). Una regla de Ingreso solo
  decide dinero recibido: lo que le envías a ese destino queda pendiente. Se puede borrar en
  «Reglas por destino». Sin esa casilla no se crea ninguna regla.
- **Categoría del destino.** Una tarjeta con varios movimientos que admiten Gasto
  personal o Familiar (compras, transferencias como un traslado a Nequi, cuotas
  de crédito o movimientos sin tipo) tiene el selector «Categoría para los N
  movimientos (Gasto personal o Familiar)», que incluye «Retiro en efectivo» para
  traslados que sacaste en efectivo. Los traslados a inversiones no lo
  tienen: Inversión y Retiro de inversión asignan su propia categoría. Al decidir
  Gasto personal o Familiar, todos toman esa categoría, con la misma validación
  todo o nada y una auditoría por movimiento; las demás decisiones no la usan.
  En destinos que no son solo compras en comercios (también con un solo
  movimiento), una nota debajo recuerda elegir «Retiro en efectivo» si fue
  efectivo.
  Muestra la sugerencia común si la pediste, si no la categoría que ya comparten,
  y si no «Mantener la de cada movimiento», que no cambia ninguna. También está
  en «Decisiones anteriores» para recategorizar un destino ya decidido.
- **Uno por uno.** «Ver los N movimientos y decidir uno por uno», en cada
  tarjeta, permite decidir cada movimiento con su categoría. En «Decisiones anteriores» se llama «Ver N
  movimientos». Decidir un movimiento confirma su categoría. Cada
  movimiento indica su origen («Extracto Visa *1234») o el motivo del aviso; la
  moneda se corrige en «Corregir moneda», que viene cerrado, salvo en los
  movimientos en USD, que muestran «Moneda y tasa» abierto.
- **Corregir.** «Decisiones anteriores» muestra el historial y permite cambiar
  una decisión. Para volver un movimiento a gasto, elige primero una categoría de
  consumo.
- La pestaña muestra todos los meses, también los movimientos en USD (para
  ponerles tasa), en tandas de hasta 50.

## Reglas por comercio

En **Decisión**, «Reglas por comercio» evita repetir la misma decisión: «si el
comercio contiene `PRIMAX`, es Transporte y Familiar». Las escribes tú; Ollama no
las aplica ni decide nada por su cuenta.

- Coinciden por palabras completas, sin distinguir mayúsculas ni signos: `UBER`
  coincide con `UBER*RIDES`, pero `IPS` no coincide con `TIPS`. Si coinciden
  varias, gana la más larga.
- Solo deciden **compras** pendientes como Gasto personal o Familiar con una
  categoría configurada. También admiten el tipo **Ingreso** para dinero recibido
  («si quien paga contiene `EMPRESA`, es Nómina»).
- Deciden lo que llega por avisos y por extractos. Nunca deciden transferencias,
  inversiones, cuentas excluidas, compras en USD sin tasa, posibles duplicados,
  lo que [el modelo cree que no es gasto](#lo-que-el-modelo-cree-que-no-es-gasto) ni
  movimientos de un [remitente sin verificar](#remitente-sin-verificar-dmarc).
  Una compra en USD sin tasa que coincide con una regla queda pendiente con la
  decisión y la categoría de la regla ya elegidas (ver
  [Compras en dólares](#compras-en-dólares)).
- Se aplican al importar avisos o extractos y al guardar la regla. Nunca cambian una decisión ya
  tomada; cada decisión automática indica su regla y se puede corregir. Borrar una
  regla no deshace lo que ya decidió.

### Sugerencias de reglas

El botón **Sugerir reglas** (en «Reglas por comercio») propone una categoría para
los comercios de compras pendientes que ninguna regla cubre (hasta 25,
los más frecuentes primero). Usa el mismo historial y los mismos ejemplos que las
[sugerencias de categoría](#sugerencias-de-categoría-para-pendientes). Requiere un
`configuracion.yaml` válido y Ollama activo.

- Cada sugerencia aparece con el comercio (editable), la categoría y el tipo
  (Gasto personal o Familiar). **Aprobar regla** la guarda como una regla normal,
  con su auditoría; **Descartar** la quita. Ollama no elige Personal o Familiar,
  y mientras no apruebes no se guarda ni se decide nada.
- Las sugerencias no se conservan: al recargar el panel hay que pedirlas de nuevo.
- Si no queda ninguna compra pendiente sin regla, no hay nada que sugerir.

### Sugerencias de categoría para pendientes

Las compras llegan ya con una **categoría sugerida**, tanto las de un aviso como
las que solo muestra un extracto, con la misma cadena: al importar avisos y al
conciliar extractos (en cada `scan` o `import`) se calcula como
se explica abajo y la razón del movimiento dice su origen («Categoría sugerida por
tus decisiones anteriores de este comercio; confírmala al decidir»). No decide nada:
siguen pendientes. Si Ollama no responde, la importación sigue con solo tus reglas
y decisiones anteriores, y lo demás conserva la categoría que propuso la lectura
del aviso (o «Otros gastos» en un extracto); la lectura lo avisa una vez por buzón.

En **Decisión**, el botón **Volver a sugerir categorías** recalcula la sugerencia
para todas las compras pendientes, por ejemplo después de crear reglas o decidir
más movimientos, o para las que se importaron antes con «Otros gastos». Solo
preselecciona, sin guardar. Requiere un `configuracion.yaml` válido y Ollama activo.

- Primero, sin Ollama: si una de tus reglas por comercio coincide, se sugiere su
  categoría; si no, y ya decidiste ese mismo comercio como Gasto personal o
  Familiar siempre con la misma categoría, se sugiere esa. Un comercio decidido
  con categorías distintas no se sugiere así.
- Los demás van a Ollama (hasta 60, los más frecuentes) con tu lista de
  categorías y, como ejemplos, hasta 5 comercios ya decididos por cada uno que
  comparten palabras con él (los números de sucursal no cuentan) o reglas tuyas
  parecidas, con un máximo de 150 ejemplos por consulta. Ollama no recibe todo tu
  historial ni aprende de él: cada consulta empieza de cero.
- Ollama solo ve nombres de comercio y categorías, sin importes, fechas ni
  cuentas. Su respuesta se trata como texto no confiable: se descartan los
  comercios no preguntados y las categorías fuera de tu lista. No incluye ingresos.
- La sugerencia solo **preselecciona** la categoría, con una nota que dice si
  viene de tus reglas, de tus decisiones anteriores o de Ollama: en cada
  movimiento, y en el selector de categoría de la tarjeta del destino cuando
  todos sus movimientos tienen la misma sugerencia (ver
  [Decidir movimientos](#decidir-movimientos)).
- Nada se decide hasta que pulsas una decisión. Las sugerencias se guardan aparte
  de los movimientos (tabla `category_suggestions`, solo categoría y origen), así
  que siguen ahí al recargar el panel; dejan de mostrarse cuando decides el
  movimiento. «Volver a sugerir categorías» las reemplaza todas.

## Compras en dólares

En un cierre en COP, un aviso que dice `USD` o `US$` se guarda en dólares; el
nombre del comercio (por ejemplo, AMAZON MKTPLACE) nunca decide la moneda. Un
aviso con marcas de COP y USD a la vez queda en «Avisos sin extraer» por ambiguo.

1. En **Decisión**, que también muestra los movimientos en USD, escribe la
   **tasa estimada COP por USD** de la fecha del movimiento, por ejemplo `4200,50`
   (punto o coma decimal, sin separador de miles, hasta seis decimales).
2. Confirma la decisión. El importe en USD queda intacto y se guarda su
   equivalente en COP, que es el que suman los totales. Sin tasa, el movimiento
   no suma a COP; «No cuenta» lo excluye sin tasa.

**Varias compras del mismo destino.** La tarjeta del destino trae el campo
«Tasa estimada COP por USD para los N movimientos». La tasa que escribes se
aplica a todas sus compras en dólares al pulsar la decisión, con la misma
validación todo o nada y una auditoría por movimiento. Las compras en pesos del
mismo destino no la usan. Si las compras ya tienen tasas distintas, el campo
viene vacío: déjalo así para conservar la de cada una, o decide cada compra en
«Ver los N movimientos y decidir uno por uno».

**Compras que coinciden con una regla.** Las reglas por comercio y por destino
nunca deciden una compra en USD sin tasa, porque la tasa la pones tú. En cambio,
la tarjeta muestra «Tu regla elige «Familiar». Solo falta la tasa», con la
categoría de la regla ya elegida y su botón resaltado: escribe la tasa y pulsa ese
botón. En la tarjeta de un destino, la propuesta aparece solo si todas sus compras
tienen la misma.

La tarjeta de un destino con varias compras muestra su total en la moneda de cada
movimiento (por ejemplo `US$ 35,00`), nunca 0,00 COP por falta de tasa. Añade
el estimado en COP solo si todos sus movimientos en dólares tienen tasa.

La tasa la pones tú: no se consulta una tasa externa ni la propone el modelo. Si
un aviso en USD quedó guardado como COP, comprueba el correo original, cambia
**Moneda original del aviso** a USD en «Corregir moneda» y pon la tasa al decidir.

Tras actualizar el código, reinicia el servidor del panel: recargar la página no
basta, y el panel bloquea las decisiones si detecta un servidor anterior.

## Ingresos

El dinero recibido (nómina, transferencias recibidas, consignaciones) entra como
ingreso **pendiente**. En **Decisión** se confirma con **Ingreso** o se descarta
con **No cuenta** (por ejemplo, un traslado entre cuentas propias o un reembolso).

- El tipo (`Nómina`, `Transferencia recibida`, `Consignación`, `Otros ingresos`)
  sale de las palabras del aviso, no del modelo, y se puede cambiar. Un ingreso
  nunca puede marcarse como gasto.
- Un movimiento clasificado como transferencia o desconocido también ofrece
  **Ingreso**, por si llegó mal clasificado. Una compra no.
- Un retiro del propio fondo o la devolución de una compra no son ingresos:
  llegan como desconocidos para que decidas.

**Recuperar avisos que no dejaron movimientos.** Un aviso ya procesado no se
vuelve a leer. Para releer solo los que no dejaron ningún movimiento (por ejemplo,
ingresos que versiones anteriores descartaban):

```powershell
.\scripts\agente-local.ps1 scan -Start 2026-01-01 -End 2026-12-01 -ReprocessEmpty
```

No toca los avisos que ya tienen movimientos ni sus decisiones. También reemplaza
los pagos de tarjeta que el modelo hubiera adivinado por el pago leído del aviso.

## Inversiones y retiros

| Decisión | Efecto |
|---|---|
| **Inversión** (botón) | Aporte a un fondo propio. Suma en un total aparte de inversiones; no es gasto |
| **Retiro de inversión** (botón) | Resta de las inversiones netas del mes y del año (puede dar un neto negativo). No es gasto ni ingreso |
| **Retiro en efectivo** (categoría) | Elige la categoría «Retiro en efectivo» y confirma Gasto personal o Familiar. Cuenta como gasto; no registres de nuevo lo que pagaste con ese efectivo |

El total de inversiones es aportes menos retiros confirmados: no es el saldo del
fondo, ni rendimientos, ni patrimonio (el saldo real viene de los
[extractos](#conciliar-extractos)). Ingresos, préstamos, pagos de tarjeta y
cuentas excluidas no se pueden sumar a inversiones.

## Avisos sin extraer

Cuando lo que propone Ollama no aparece literalmente en el aviso, se le pide
**una sola corrección**. Si vuelve a fallar, el aviso no se importa ni se marca
como procesado: queda en «Avisos sin extraer» (en **Decisión**, en un bloque aparte
de los movimientos por decidir) con remitente, asunto, fecha y hora, carpeta y el
motivo, y el recorrido sigue con los demás.

El agente **no guarda** la propuesta rechazada ni el texto del correo: la propuesta
no es confiable (no coincidió con el aviso) y el cuerpo nunca se almacena. Por eso
la tarjeta no muestra monto ni comercio. Para decidir, abre el aviso en Outlook por
su fecha, hora y remitente: si trae un movimiento, déjalo en la cola (cada lectura
lo reintenta); si no trae ninguno, descártalo.

- El campo rechazado indica el motivo: `merchant` (comercio), `amount_text`
  (monto), `events` (el aviso dice que salió dinero y no se extrajo nada),
  `correction` (la corrección cambió otros datos o quitó movimientos), `length`
  (no cabe en la ventana del modelo), `unreadable` (el correo está dañado o le falta
  un encabezado, el asunto o el texto), `invalid` (los datos son ambiguos, como dos
  monedas, o no pasan otra validación) o `statement` (un
  [extracto](#conciliar-extractos) que no se pudo leer; su asunto es el nombre del PDF
  y su carpeta, el buzón).
- Un aviso `unreadable` o `invalid`, o un extracto ilegible, no detiene el recorrido: si lo hiciera, cualquiera
  que envíe un correo dañado a nombre del banco podría bloquear todas las ejecuciones.
- Mientras haya avisos en esa cola, el panel advierte que faltan movimientos y no
  deja marcar el mes como revisado.
- Cada ejecución siguiente los reintenta.
- **Descartar aviso** lo saca de la cola cuando no trae nada que importar; queda
  auditado y `scan -ReprocessEmpty` lo vuelve a leer.
- Un aviso que dice «Transferiste/Compraste/Retiraste/Enviaste» con un importe y
  del que el modelo no saca nada también va a la cola, en vez de perderse.

Los fallos de sesión, de Graph, de Gmail o de Ollama, un buzón que no se puede listar
completo y un aviso sin fecha válida en la lista sí detienen la ejecución.

## Movimientos que vinieron por archivo

Todos los movimientos de los titulares se obtienen del correo, cada buzón con su
API (Outlook por Microsoft Graph y Gmail por la API de Gmail), desde la misma
fecha de inicio y con la misma información. El agente no importa archivos.

Una base local puede conservar movimientos de un titular que llegaron una sola vez
desde los archivos exportados de un panel anterior (su mensaje empieza por
`<clave>-import:`), con las decisiones, categorías y notas que ese titular aprobó.
Al leer su buzón, cada movimiento de un aviso se compara con ellos por día,
importe, moneda y tipo (abono a tarjeta, ingreso u otra salida; uno «desconocido»
vale para cualquiera):

- **Coincide con uno solo.** Ese movimiento pasa a venir del aviso: toma su
  identificador de mensaje, su comercio, su cuenta y su hora, y conserva la
  decisión, la categoría y la nota del titular. No se crea un movimiento nuevo. Se
  audita como `mailbox-complete-file-import`.
- **Coincide con varios del mismo tipo.** Se completa el único cuya hora esté a un
  minuto o menos de la del aviso.
- **Coincide con varios que la hora no distingue, o solo con otro tipo.** Entra **pendiente** con la nota «Posible duplicado…»
  y ninguna regla lo decide. Si es el mismo dinero, elige «No cuenta».

Si decides un posible duplicado como gasto, ingreso, inversión, retiro o abono de
tercero y otro movimiento del mismo titular, día, valor y moneda (abonos a tarjeta
solo con abonos a tarjeta) ya cuenta, el panel pregunta antes de
guardar («Posible duplicado: ya cuenta un movimiento del …»), también al decidir un
destino completo. Cancelar no guarda nada; «No cuenta» se guarda sin preguntar.
- **No coincide con ninguno.** Entra como cualquier aviso nuevo.

Un aviso que llega después del extracto se une al movimiento que el extracto ya trajo
si hay uno solo del mismo titular, tipo, valor, moneda y comercio a 3 días o menos: no
se crea otro y se conserva su decisión (`mailbox-complete-statement`). Si hay varios,
entra pendiente como «Posible duplicado».

Los movimientos del archivo sin aviso en el correo se quedan como están. Los que
traían una categoría dudosa siguen marcados «Categoría por confirmar» hasta que
alguien los decida. Reprocesar un aviso con `-ReprocessEmpty` nunca borra el
movimiento del archivo que ese aviso completó.

## Cuentas y transferencias entre titulares

Registra las cuentas de cada titular (solo los últimos 4 dígitos, en la base
local):

```powershell
.\scripts\agente-local.ps1 owner-account -Owner titular1 -Suffix NNNN
.\scripts\agente-local.ps1 owner-account -Owner titular2 -Suffix NNNN
```

- Registrar una cuenta revisa todos los movimientos existentes: los que nombran
  una cuenta registrada de otro titular (`*NNNN` o un destino `tr:` que termina en
  esos dígitos) se marcan **entre titulares**. La marca automática nunca
  quita una puesta a mano.
- La marca no decide el movimiento: sigue pendiente hasta que elijas una decisión.
- **Pagar la tarjeta de otro titular** («Pagaste $X en la tarjeta de credito *NNNN»,
  cuando solo los extractos de otro titular muestran esa tarjeta) entra como
  transferencia pendiente entre titulares, no como pago de tarjeta: puede ser gasto
  de quien paga y no cuenta en Hogar, donde ya cuentan las compras. Con «Aplicar
  también a pagos futuros a este destino» la decisión vale para esa tarjeta. Una
  tarjeta que no está en ningún extracto entra igual, pero sin la marca entre
  titulares (mientras no haya extractos de tarjeta propios, se toma como propia).
- **El abono en la tarjeta de quien lo recibe**: si el extracto trae «ABONO SUCURSAL
  VIRTUAL» y el otro titular pagó esa tarjeta el mismo día (mismo valor en pesos, o en
  dólares con la tasa que resulta), queda como «Abono de tercero» entre titulares y no
  cuenta en Hogar (`decision-statement-member-abono`). Un pago que ya tiene su abono no
  se usa otra vez; si hay varios posibles, el abono queda pendiente.
- También se marca a mano con el botón «Entre titulares» de la tarjeta del
  destino, que vale para pagos futuros a ese destino.
- **Pista de traslado.** En **Decisión**, una tarjeta pendiente sin la marca muestra
  «Parece un traslado con <titular>…» cuando otro titular tiene un movimiento del
  mismo valor y moneda, con hasta 3 días de diferencia y en sentido contrario (uno
  sale y el otro llega). Lo que llega debe ser un abono a una tarjeta o nombrar al
  titular que envía por su nombre en `monthly_close.owners`: un ingreso del mismo valor
  pagado por un tercero (un fondo, una aseguradora) no cuenta. Solo informa: no
  marca, no decide ni guarda nada; si es un traslado, pulsa «Entre titulares».
- **La ficha «Entre titulares» de Hogar** suma cada traslado una sola vez.
  El mismo dinero suele dejar un aviso en cada buzón: el que sale (por ejemplo, la
  transferencia de un titular a la tarjeta de otro) y el que llega (el abono de
  tercero o el ingreso de quien lo recibe). Cuenta lo que salió, y lo que llegó solo si no
  hay una salida de otro titular por el mismo valor y en la misma moneda con hasta
  3 días de diferencia. Si un traslado cruza el fin de mes, cada mes muestra su lado.
- Las cuentas propias también se le indican a Ollama, para que una transferencia a
  ellas quede como transferencia propia.
- Un pago por QR solo queda como transferencia propia si la llave termina en una
  cuenta registrada del mismo titular. Si Ollama lo propone así por otra llave (por
  ejemplo, porque el aviso nombra a quien paga), queda como transferencia pendiente,
  que admite Gasto personal. Al abrir el cierre se corrigen igual los ya guardados,
  sin cambiar su decisión, y cada cambio queda en la auditoría.
- Lo mismo vale para cualquier aviso: solo queda como transferencia propia si el
  destino que el aviso escribe («a la cuenta *N», «a la llave K») termina en una
  cuenta registrada del titular; la cuenta de origen («desde tu cuenta *N») no
  cuenta. «Transferiste $X a NOMBRE desde tu cuenta…» o una cuenta no registrada
  quedan como transferencia pendiente para que decidas. Al abrir el cierre se
  corrigen igual las transferencias propias ya guardadas con destino de cuenta no
  registrado, sin cambiar su decisión; las que no tienen destino legible quedan como
  están.
- Si el aviso dice a qué cuenta se envió («… a la cuenta *N»), el comercio de esa
  transferencia es «cuenta *N» (los cuatro últimos dígitos), como en la frase fija,
  aunque Ollama haya copiado la cuenta de origen.
- En un aviso de un solo movimiento, el comercio sale de la frase fija del banco
  cuando dice el mismo monto: el fondo en «Retiraste $X de tu cuenta de inversión
  *N del fondo de inversión colectiva F» y quien paga en «Recibiste un pago de
  Nomina de X por $Y» o «Recibiste un pago PROVEEDOR de X por $Y», aunque Ollama
  haya escrito «Nomina de X» o «PROVEEDOR».

**Destino completo.** Cada aviso guarda el destino del pago al importarse, con
la cuenta o la llave Bre-B o QR completa (o los dígitos que el aviso escriba).

**Hora de cada movimiento.** El panel muestra la hora junto a la fecha en todas
partes (tarjetas de la pestaña Decisión, detalle por categoría, ingresos, abonos de
terceros y detalle de un día del calendario, ordenados por fecha y hora) para
identificar el movimiento: la que escribe el aviso o, si no
la escribe, la hora en que llegó el aviso. Solo se pone cuando el aviso trae un
único movimiento del mismo día en que llegó; un aviso con varios movimientos o de
otro día no da hora. Los movimientos de extractos, del Excel de créditos y de los
descuentos de nómina no tienen hora.

## Conciliar extractos

Requiere `monthly_close.statement_senders` y `secretos.yaml` ([configuración](configuracion.md#7-extractos-créditos-e-informes-de-invesbot-opcional)).
Se ejecuta con cada `scan` o `import` (sin `-ReadOnly`) y con la tarea programada,
desde el 1 de enero del año en que empieza la lectura. Durante el primer trimestre lee
también los del año anterior, porque los de sus últimos meses llegan en el nuevo. No hay
un comando aparte: para conciliar ahora, corre un `import`.

**Extractos del banco** (cuenta de ahorros, tarjetas en pesos y dólares,
Fiducuenta, crédito de consumo e hipotecario):

- Se buscan en **todos los buzones** configurados (Outlook por Graph y Gmail por
  la API de Gmail), solo en los correos de los
  remitentes de `statement_senders` y solo los adjuntos con nombre de extracto. En
  Gmail se piden solo los nombres y tamaños de las partes del correo, nunca su
  texto. En Outlook, un correo de otro remitente detiene la ejecución. La búsqueda de
  Gmail también trae correos que solo nombran al remitente (en el nombre visible o junto
  a otra dirección): esos se ignoran. Un adjunto con nombre de extracto que Gmail entrega
  dentro del correo, y no como archivo, queda en [Avisos sin extraer](#avisos-sin-extraer).
  Cada PDF se descifra con la contraseña de su titular y se lee en memoria; no se guarda.
- **Cada extracto es del titular del buzón donde llegó**, y sus movimientos solo
  se comparan con los de ese titular: lo que falta en un extracto de un titular
  entra pendiente a su nombre. Si el mismo extracto de un producto
  (mismo número y corte) llega a los buzones de dos titulares, no se sabe de quién es:
  la conciliación se detiene sin importar nada. Si alguno de los dos viene de un
  [remitente sin verificar](#remitente-sin-verificar-dmarc), ese se omite y queda en
  [Avisos sin extraer](#avisos-sin-extraer), y la conciliación sigue con los demás.
- **Número de la tarjeta.** Cada movimiento con tarjeta de crédito guarda
  su franquicia y sus últimos 4 dígitos para el
  [gasto por medio de pago](#el-panel). El número sale del aviso (cualquier
  movimiento del aviso salvo ingresos y pagos de tarjeta, cuando el texto nombra
  exactamente un número de tarjeta de crédito, como «con tu T.Cred *NNNN») o de
  los extractos, nunca del modelo. En cada conciliación, cada línea de un extracto
  de tarjeta (Visa, Master, Amex) que coincide con un movimiento, o que se importa
  por faltar, le da su franquicia y su número solo si aún no tiene número (o añade
  la franquicia al mismo número); nunca reemplaza el del aviso. Como la línea se
  empareja solo por titular, moneda, valor y fecha, el extracto no da su tarjeta a
  un ingreso ni a un movimiento de la cuenta de ahorros, de otro producto que no es
  tarjeta (Fiducuenta, créditos, Protección) o de una cuenta excluida. Queda auditado como
  `card-from-statement`. Así, cada aviso y cada extracto dan su número al leerse. Un
  movimiento que vino por archivo sin número guardado y cuya cuenta es «TC \*NNNN»
  cuenta como esa tarjeta, con la franquicia que los extractos de su titular dan a
  ese número; el movimiento guardado no cambia. Un movimiento con tarjeta cuyo número
  no dio ninguno de los dos aparece como «… sin número»; uno sin tarjeta ni cuenta
  conocida queda «Sin identificar».
- Se leen con lectores deterministas, sin Ollama. Un extracto que no se lee con
  exactitud (PDF dañado, de más de 10 MB o 100 páginas, que tarda más de 30 segundos en leerse, contraseña que no lo abre, formato
  desconocido o cifras que no cuadran) **se omite entero** y los demás se concilian.
  Queda en [Avisos sin extraer](#avisos-sin-extraer), en el mes que dice su nombre, y
  ese mes no se concilia ni se puede marcar como revisado. Cada lectura lo intenta de
  nuevo y, si ya se lee, sale solo de la cola; si no era un extracto tuyo, descártalo.
  En tarjetas, una fila de movimiento con un importe vacío o sin los dos decimales
  esperados hace omitir el extracto completo; nunca se importan solo las demás filas.
- Un PDF sin contraseña se acepta. Si el correo no pasa la comprobación DMARC, el
  extracto se importa con las limitaciones de
  [Remitente sin verificar](#remitente-sin-verificar-dmarc).
- El de ahorros se lee conservando cada fila impresa (desde la segunda página el
  texto simple separa fechas, descripciones y valores) y se valida dos veces: el
  saldo corrido, línea a línea, y el resumen del extracto. Saldo anterior más
  abonos menos cargos debe dar el saldo actual, y las líneas leídas deben sumar
  exactamente los abonos y los cargos del resumen. Si falta una sola línea, se
  omite el extracto.
- El mismo dinero del mismo titular visto en dos extractos se cuenta una vez
  (pago de una tarjeta, adición o retiro del fondo, cuota de un crédito), y se omiten los movimientos
  que extractos consecutivos repiten. Compras con el mismo día, importe y moneda
  pero distinto comercio o referencia bancaria se conservan por separado.
- Un movimiento del extracto **coincide** con uno conocido del mismo importe y
  moneda con hasta 5 días de diferencia; cada uno se usa una sola vez. Lo que solo
  muestra el extracto entra **pendiente** (`statement-import`); si es una compra,
  con una categoría sugerida (ver
  [Sugerencias de categoría](#sugerencias-de-categoría-para-pendientes)). Repetir no
  importa nada dos veces.
- **Compras parecidas.** Una compra que solo muestra el extracto puede ser la misma que
  otra del panel registrada en otra moneda o por otro valor, o una segunda compra real.
  Se comparan con los movimientos del mismo titular y comercio (sin espacios ni símbolos)
  con hasta 3 días de diferencia que no coincidieron con ninguna línea del extracto.
  - Las dos reciben la nota «Posible duplicado…», con el valor y la fecha de la otra
    (`statement-possible-duplicate`). Ninguna decisión cambia: la línea del extracto queda
    pendiente y ninguna regla la decide.
  - Si son la misma compra, elige «No cuenta» en una de las dos. Si son dos compras,
    decide la pendiente como siempre.
  - Cada línea se compara a lo sumo con una compra, la más cercana en fecha; lo ya
    marcado «No cuenta» no se toca, y cada pareja se pregunta una sola vez. Volver a
    conciliar también revisa las líneas importadas en conciliaciones anteriores.
- Al registrar extractos se aplican tus [reglas por comercio](#reglas-por-comercio)
  y tus reglas por destino, con las mismas salvaguardas que para los avisos: nunca
  deciden posibles duplicados, compras en USD sin tasa ni cuentas excluidas, ni
  cambian una decisión tomada. Ollama nunca decide.
- Excepción: las líneas con un texto fijo que los titulares confirmaron que
  siempre significa lo mismo quedan decididas al registrar extractos
  (`decision-statement-phrase`), también las que ya estaban pendientes:

  | Texto exacto | Dónde | Decisión |
  |---|---|---|
  | «ABONO SUCURSAL VIRTUAL» | Extracto de tarjeta de crédito | **No cuenta**: pago propio desde la cuenta de ahorros; el gasto son las compras (salvo que lo haya pagado el otro titular) |
  | «PAGO SUC VIRT TC MASTER», «… AMEX» o «… VISA», con o sin «DOLAR» | Cuenta de ahorros | **No cuenta**: la salida con la que pagaste tu tarjeta |
  | «ABONO INTERESES AHORROS» | Cuenta de ahorros | **Ingreso**, categoría «Otros ingresos» |

  Cualquier otro texto, aunque se parezca (por ejemplo «PAGO AUTOM TC…»), sigue
  pendiente. Nunca cambia una decisión tomada y se puede corregir en el historial.
- Se guarda el saldo de cada inversión de Fiducuenta y el saldo de capital de cada
  crédito. Un extracto de Fiducuenta sin la fila de su nuevo saldo se omite; nunca
  toma el saldo de una línea de movimiento.
- Las cuotas de crédito cuentan como gasto si se deciden Personal o Familiar.
- Las recargas de tarjetas prepagadas (por ejemplo, «RECARGA DE TARJETA CIVICA»,
  el pase del metro de Medellín) entran como compra, no como pago de tarjeta.
- Dos líneas iguales de un mismo extracto de ahorros son dos movimientos; la misma
  línea repetida en extractos consecutivos es uno. En los de tarjeta, el PDF repite
  filas, así que solo las filas con la misma descripción original, referencia,
  fecha, importe y moneda cuentan una vez. La referencia se usa en memoria para
  distinguir las compras; el panel sigue mostrando el nombre limpio del comercio.
- En ahorros, dinero que entra nunca se empareja con un gasto o inversión decididos,
  ni dinero que sale con un ingreso.
- Una adición a un fondo nunca se empareja con un retiro del mismo valor, ni al revés.
- Si un lector mejora, al conciliar de nuevo se corrige el tipo de los movimientos
  importados de extractos que siguen pendientes (`statement-reclassify`).

**Extractos de Protección** (agrega `afp_proteccion@proteccion.com` a
`statement_senders`; se abren con la misma contraseña del titular). No traen número
de producto, así que el buzón dice de quién es cada uno:

| Producto | Correo | Adjunto | Frecuencia |
|---|---|---|---|
| Pensión voluntaria | «Extracto Pensiones Voluntarias Protección S.A.» | `<id>_PensionVoluntaria_AAAAMM.pdf` | Mensual |
| Cesantías | «Extracto de Cesantias Protección.» | `<id>_PensionesCesantias_AAAAMM.pdf` | Semestral |
| Pensión obligatoria | «Extracto de Pensiones Obligatorias Protección S.A» | `<id>_PensionesObligatorias_AAAAMM.pdf` | Trimestral |

- Solo guardan cifras, no movimientos: no duplican los avisos de aportes ni
  cambian el gasto. Por producto y período: saldo inicial, aportes, retiros
  (incluidos traslados), rendimientos y saldo final. Los rendimientos son la
  diferencia del saldo descontados aportes y retiros, así que incluyen la comisión.
- Las cifras deben sumar el saldo final con una diferencia de hasta $10, porque
  Protección redondea a pesos. Con una diferencia mayor o un concepto que
  falte, se omite el extracto.
- La pensión obligatoria no imprime un saldo inicial. El saldo final es «Mi saldo
  total ahorrado», que debe ser la suma del resumen de toda la vida laboral
  (aportes obligatorios, voluntarios, rendimientos y bono) y coincidir con «Aportes
  totales» y «Rendimientos totales». Los aportes son los obligatorios del trimestre
  más los voluntarios netos, y el saldo inicial es el saldo final menos esos aportes
  y los rendimientos del trimestre.
- Los correos de Protección no se envían a Ollama: se marcan como procesados sin
  movimientos, porque la información la aporta el PDF.

### Informes de Invesbot

Los informes mensuales de cada plan de Invesbot no llegan al correo: los descargas del
banco y los dejas en una carpeta del cierre. El informe lo genera el banco y prima sobre
lo registrado.

- **Carpetas.** `invesbot\<clave del titular>` (`invesbot\titular1`, `invesbot\titular2`…),
  dentro de la carpeta de datos del cierre (`.local\MonthlyCloseAgent\` por defecto, o la
  que fije `AGENTE_LOCAL_DATA`). El titular es el de la carpeta, no se lee del PDF. Solo se
  leen los `*.pdf` de las carpetas de los titulares declarados, de hasta 10 MB; no hace
  falta contraseña. Si no hay ningún PDF, no pasa nada.
- **Cuándo se leen.** En cada `scan`, `import` y cierre programado sin `-ReadOnly`, después
  de conciliar los extractos de ahorros (que pueden importar traslados) y de importar los
  créditos. Se leen en memoria, sin Ollama, y se usan todos en cada ejecución, así que un
  informe antiguo agregado después recalcula el siguiente. Repetir no cambia nada.
- **Qué se valida.** El nombre del plan sale de la página 1 (la línea que sigue al título
  «Invesbot | Reporte plan inversión»). De la página 2 salen el mes del informe, la fecha de
  inicio, el saldo al cierre, la apertura, los aportes adicionales (y cuántos son), los
  retiros y los rendimientos acumulados. Apertura + aportes adicionales − retiros +
  rendimientos debe dar el saldo, exacto al centavo. Un informe ilegible, sin alguno de
  esos rótulos, cuyas cifras no suman, o que difiere de otro del mismo titular, plan y mes,
  detiene todo sin guardar nada y dice qué archivo es; dos informes iguales cuentan una
  vez. No se guarda el contenido del PDF, solo las cifras.
- **Cifras del período.** El informe trae cifras acumuladas desde el inicio del plan. Las
  del mes salen de la diferencia con el informe anterior del mismo plan (si faltan meses,
  la diferencia cubre el hueco); sin informe anterior, desde el inicio del plan con saldo
  0. Los rendimientos son el saldo menos la apertura del período, menos los aportes, más
  los retiros, y pueden ser negativos. No se usan las cifras «último mes» del informe:
  contradicen las acumuladas.
- **Panel.** Cada plan aparece en Inversiones como «Invesbot \<plan\>» (pestaña Mes y
  gráfica del año), con saldo, aportes, retiros y rendimientos del período. En **Hogar**
  lleva la etiqueta del titular.

**Aportes registrados.** Para cada informe, de más antiguo a más nuevo, se compara lo que
el informe espera (apertura + aportes adicionales − retiros, acumulado al cierre del mes)
con lo registrado desde el inicio del plan hasta el último día del mes. Registrado son los
movimientos del plan decididos como Inversión, menos los decididos como Retiro de
inversión. Son del plan los de comercio «Invesbot \<plan\>», o «Invesbot» a secas cuando el
titular solo tiene un plan con informes, y los «TRASLADO A FONDO DE INVERSION» del ahorro
de ese mes ya decididos como Inversión que quepan en lo que falta (un traslado grande a
una Fiducuenta queda fuera). Un traslado pendiente o decidido «No cuenta» no cuenta. Un
traslado cuenta para un solo mes y un solo plan; si el titular tiene dos planes con
informes, va al primero en orden alfabético.

**Corrección automática.** Si al informe le falta un aporte, se buscan los movimientos del
plan por nombre de ese mismo mes decididos «No cuenta», del más antiguo al más nuevo, y
pasan a Inversión mientras quepan en lo que falta: uno que no cabe se salta y se prueban
los siguientes (lo mismo vale para los traslados). Se corrige también un «No cuenta» que
se marcó como copia de otro aviso («Mismo aporte que…» o «Posible duplicado»): el informe
del banco prima. Solo se corrige un movimiento que la decisión Inversión admite: uno que
no sea pago de tarjeta, rechazado, promoción, verificación, préstamo ni ingreso, y cuya
cuenta no esté excluida en el paso 0.

No se corrige nada, y la diferencia se avisa, cuando podría contarse dos veces el mismo
dinero:

- En un mes con un «TRASLADO A FONDO DE INVERSION» del titular aún sin decidir: decídelo y
  la siguiente ejecución vuelve a comparar.
- Para todos los planes de un titular que tiene algún movimiento decidido como Inversión
  con comercio «Invesbot…» que no es de ningún plan con informes (otro nombre de plan, o
  «Invesbot» a secas con dos planes). La terminal lo dice, sin cifras: «Invesbot
  (\<titular\>): hay aportes de Invesbot que no son de ningún plan con informe; no se
  corrige ninguno automáticamente.»

Cuando sí se corrige:

- Cada cambio queda auditado como `invesbot-restore`, con el informe que lo justificó, y el
  movimiento recibe al final de su nota «Contado como aporte: el informe de Invesbot de
  \<mes\> de \<año\> muestra el aporte.»; una nota anterior se conserva.
- Un movimiento corregido una vez no se vuelve a tocar, aunque lo devuelvas a «No cuenta».
- Nunca se crean movimientos: el informe no trae fechas de aportes.
- Ejemplo ficticio con aportes mensuales de 100: el informe de julio espera 700 y hay 600
  registrados; un aporte del plan del 1 de julio marcado «No cuenta» pasa a Inversión. En
  agosto espera 800 y hay 700: un traslado del ahorro de 100 de ese mes, decidido como
  Inversión, cuenta para el plan y otro «No cuenta» de agosto no se toca.

**Aviso de diferencia.** Lo que sigue faltando, o sobrando, no se resuelve solo. Se avisa
solo la diferencia del informe más reciente de cada plan, porque es acumulada: en la
terminal («Invesbot \<plan\>: el informe de \<mes\> cuenta más (o menos) aportes que los
registrados; revisa el panel.») y en la fila del plan del panel («El informe cuenta X en
aportes; hay Y registrados»). Al terminar, la terminal dice cuántos informes leyó y
«N aportes contados de nuevo»: solo los corregidos en esa ejecución, no los de ejecuciones
anteriores. El registro de la ejecución tiene esas cifras por plan.

En el panel, la tarjeta «Extractos y saldos» de la pestaña Mes tiene un bloque
por tipo de producto. Cada extracto con corte en el mes va en una fila con su
nombre a la izquierda y su saldo o estado a la derecha.

- **Tarjetas y cuentas:** la conciliación con los avisos. Una marca verde
  («✓ 21/21») indica que todos los movimientos coinciden. Una naranja («⚠ 3
  pendientes») indica que algunos solo venían en el extracto: entraron como
  pendientes y debajo se indica cuántos coinciden.
- **Inversiones** (Fiducuenta, pensión voluntaria, cesantías, pensión obligatoria y los
  planes de Invesbot) y **Créditos**: el
  total del último saldo conocido de cada producto hasta ese mes, con la fecha
  del saldo. Protección e Invesbot muestran además aportes, retiros y rendimientos.

Un extracto sin movimientos no muestra conciliación. Cada titular ve sus
extractos; **Hogar** los ve todos, con la etiqueta del titular.

Cada bloque aparece plegado: solo su título con el total, o en Tarjetas y
cuentas cuántos extractos hay y si todos cuadran. Se abre con un clic. Un bloque
con algún extracto que trajo movimientos sin aviso aparece abierto. El panel
recuerda lo que abres o cierras en cada mes mientras sigue abierto.

## Conciliación automática del mes

Después de cada lectura (`scan`, `import`, la tarea programada) y de cada
decisión en el panel, el agente revisa los meses ya cerrados (anteriores al mes en
curso). Un mes queda **Conciliado** si se cumple todo:

1. Cada producto **de cualquier titular** que lista movimientos (cuenta de
   ahorros, tarjetas y Fiducuenta) y que ya existía ese mes tiene extractos que
   cubren todos sus días
   (en las tarjetas, los de ese mes y el siguiente; ver abajo).
   Los créditos (solo traen saldos; sus pagos salen de la cuenta de ahorros) y
   Protección e Invesbot (solo cifras) no cuentan.
2. Ninguno de esos extractos dejó movimientos sin coincidir.
3. No hay movimientos pendientes de decisión ese mes, **de ningún titular**.
4. No hay avisos de ese mes en la cola «Avisos sin extraer», de ningún buzón.

- La nota dice con cuántos extractos y de qué titulares se concilió. Queda
  auditado como `coverage-reconciled`.
- Si una condición deja de cumplirse (por ejemplo, una nueva lectura de un extracto
  encuentra un movimiento sin coincidir), el mes vuelve a parcial con el motivo
  (`coverage-reconcile-revoked`).
- Un mes cerrado que aún no se concilia muestra en su nota el motivo, por ejemplo
  «falta el extracto de CTA_AHORROS *NNNN de <nombre del titular> que cubre el 2026-10-01».
- Nunca reemplaza tu revisión manual: un mes **Revisado** sigue así.
- **Tarjetas.** Cada extracto lleva el mes de su fecha de corte (a mitad de mes) y
  lista los movimientos desde el corte anterior: el extracto de noviembre trae las
  compras de la segunda mitad de octubre. Por eso un mes se concilia cuando llegan
  los extractos de la tarjeta de ese mes **y del siguiente**. Esos días son también
  los que más suelen traer compras sin aviso del banco, que entran pendientes desde
  el extracto aunque el mes ya haya pasado.
- La cuenta de ahorros envía extractos **trimestrales**, así que un mes se concilia
  cuando llega el extracto de su trimestre (los de octubre a diciembre, en enero).
- **Tarjeta con número nuevo.** Si llegan extractos de una tarjeta de crédito con un
  número que no se había visto y el mismo titular ya tenía otra tarjeta con
  extractos anteriores, el panel pregunta en **Decisiones › Tarjetas con número
  nuevo** qué tarjeta es:
  - «Es la Visa \*NNNN con número nuevo»: elige la tarjeta anterior del mismo
    titular que reemplaza (primero las de la misma franquicia y las que dejaron de
    enviar extractos más recientemente). Los extractos de los dos números se juntan
    en una sola tarjeta, y los meses del cambio se concilian con el extracto final
    del número viejo y el primero del nuevo.
  - «Es una tarjeta de crédito nueva»: se concilia por su cuenta desde su primer
    extracto, y la tarjeta anterior se sigue exigiendo.

  Mientras no respondas, los meses desde su primer extracto no se concilian y su
  nota lo dice. La respuesta pide confirmación, queda auditada
  (`card-series-local-user`) y no se cambia desde el panel. Las tarjetas que
  aparecen desde los primeros extractos no se preguntan.
- Si un producto deja de enviar extractos sin reemplazo (por ejemplo, una tarjeta
  cancelada), los meses siguientes ya no se concilian solos; márcalos como revisados
  a mano.

## Créditos y nómina

**Cuotas descontadas de la nómina.** Si la cuota de un crédito se descuenta de la
nómina, el aviso de nómina llega neto y la cuota también cuenta como gasto: el
descuento restaría dos veces. Registra el crédito una vez:

```powershell
.\scripts\agente-local.ps1 payroll-deduction -Owner titular1 -Suffix NNNN
```

Desde entonces, cada cuota de ese crédito decidida Personal o Familiar crea un
ingreso «Nómina» espejo por el mismo valor y fecha (`payroll-deduction-income`).
Si la cuota deja de contar, el espejo desaparece. Aplica a las cuotas ya decididas
y a las futuras.

**Pagos desde tu registro en Excel.** El extracto de un crédito solo muestra el
último pago de cada periodo. Si llevas tus pagos en Excel (configurado en
`monthly_close.credit_ledgers`), cada `scan` o `import` (sin `-ReadOnly`) y la tarea
programada los importan después de conciliar los extractos. No hay un comando
aparte: para aplicar ahora un cambio del Excel, corre un `import`.

- **Hoja.** Encabezados en cualquiera de las primeras 10 filas: «Fecha», «Pago
  Capital», «Pago Intereses», «Seguros y Cargos Adicionales» y «Pago Total»;
  «Abono Capital» es opcional (sin ella, una fila con solo capital es un abono).
  Las demás columnas se ignoran.
- **Contraste obligatorio.** El registro debe coincidir con el banco en cada
  periodo, usando solo los extractos del mismo titular, producto y últimos cuatro
  dígitos, dentro de 1 peso (por capital o por pagos, según `contrast`), y cada
  fila debe sumar su total (con hasta 2 centavos de diferencia por fórmulas). Si
  algo no cuadra, no se importa nada. Solo se leen las filas desde el primer
  extracto disponible; las filas con total 0 se omiten.
- **Reemplaza al extracto.** Las cuotas de ese crédito leídas del extracto se
  eliminan (con auditoría) y la conciliación deja de importarlas.
- Cada pago entra **pendiente**, con capital, intereses y seguros en la nota, en el
  destino `cr:NNNN`. Dos pagos del mismo día e importe pero de distintos titulares
  o productos tienen IDs distintos. Un pago histórico que coincida en titular,
  producto, dígitos, fecha e importe conserva su ID y sus decisiones. Si ya están
  guardados tanto su ID histórico como el nuevo, la ejecución se detiene: ese
  crédito revierte sus cambios y los créditos importados antes en la misma
  ejecución se conservan. Requiere revisión local; no borra ni combina
  decisiones automáticamente.
- **Correcciones en el Excel.** El registro manda sobre sus pagos desde el primer
  extracto. Si corriges en el Excel la fecha o el total de un pago, en el
  siguiente `import`:
  - El pago anterior se quita del panel, con su ingreso de nómina espejo
    (`ledger-row-removed`).
  - El pago corregido entra en su lugar. Si el anterior contaba como Gasto
    personal o Familiar, el pago pendiente del mismo crédito más cercano en fecha
    (hasta 10 días) toma esa decisión y categoría (`ledger-correction`).
  - Si el anterior estaba en «No cuenta», solo se quita.
  - Un pago que borras del Excel también se quita.
  - Si solo cambias cómo se reparte un pago (capital, intereses o seguros) sin
    cambiar su fecha ni su total, conserva su decisión y su nota se actualiza
    (`ledger-update`).
  - El resultado dice cuántos pagos se quitaron. El corregido igual debe cuadrar
    con el banco: si no cuadra, no cambia nada.
- **Origen del dinero.** Las cuotas quincenales son descuento de nómina; un abono
  a capital en un mes de `bonus_months` es descuento de prima y queda como ingreso
  pendiente; fuera de esos meses salió de tu cuenta y no suma ingreso.
- **Cuota ordinaria.** Al calcular el ingreso espejo de una cuota leída del
  extracto, el valor por pagar se toma solo del crédito del mismo titular: primero
  del extracto anterior y, si falta, del actual. Sin ese dato se usa el pago,
  nunca la cuota de otra persona.
- Un movimiento pendiente de tu cuenta con el mismo valor a menos de 3 días de un pago
  del registro recibe la nota «Posible duplicado…» para que lo marques «No cuenta» si
  es el mismo dinero. Conserva la nota que ya tenía (por ejemplo «Remitente sin
  verificar») y ninguna regla lo decide.
- Los créditos registrados se le indican a Ollama, para que un aviso de pago a
  ellos se clasifique como préstamo.

**Crédito nuevo.** No hace falta configurarlo para que cuente: cada conciliación
importa pendiente la cuota que muestra su extracto y su saldo aparece en
«Créditos». Si después configuras su registro, el registro manda, como arriba.

**Crédito saldado.** Puedes dejarlo en `credit_ledgers` o quitarlo, junto con
su Excel. Las cuotas que su registro ya importó se conservan con sus decisiones, y
los extractos de los periodos que el registro cubrió (hasta su último pago
importado) nunca vuelven a importar esas cuotas. Si llega un extracto de un periodo
posterior, su cuota entra desde el extracto. Quita el registro solo cuando el
crédito esté saldado: mientras siga activo, el extracto muestra solo el último pago
de cada periodo.

El banco deja de enviar extractos de un crédito saldado. Si el capital de los pagos
del registro posteriores al último extracto cubre todo su saldo (dentro de 1 peso), el
panel lo muestra en $0 y como saldado desde el día del último pago. Se recalcula en
cada importación: si corriges el registro y ya no cubre el saldo, o llega otro extracto,
vuelve a valer el del banco. Un cambio queda auditado (`credit-settled`). Solo aplica con
`contrast: capital`; el saldo de un hipotecario incluye intereses y no se deduce así.

## Unir categorías

```powershell
.\scripts\agente-local.ps1 merge-category -FromCategory Predial -ToCategory Vivienda
```

Mueve los movimientos, las reglas y las sugerencias guardadas de la primera
categoría a la segunda, en una sola operación con auditoría, y la quita de la
lista. Decisiones e importes no cambian; las sugerencias conservan su origen.

## Cierre y tarea programada

La [tarea programada](configuracion.md#10-tarea-programada-del-cierre-opcional)
corre el **día 2 de cada mes a las 22:00** y cierra el mes anterior, así ya llegaron
los avisos de las compras de su último día. Si el equipo estaba apagado o sin tu
sesión de Windows, corre en cuanto lo enciendas e inicies sesión.

- **Qué mes cierra.** El último mes cuyo cierre ya venció (el día 2 del mes
  siguiente desde las 22:00, en la zona del paso 0) y que no se ha cerrado.
  Cada cierre queda registrado y auditado (`scheduled-close`), así que nunca cierra
  dos veces el mismo mes. Si se perdieron varios meses, cierra solo el más
  reciente; la lectura incremental igual importa todo lo pendiente.
- **Qué hace.** Comprueba las sesiones, lee todos los buzones (solo lo nuevo),
  concilia extractos y créditos y escribe el resumen en `last-close.txt`.
- **Sesiones vencidas.** Si la de Microsoft venció, se detiene y pide `login`. Si
  venció la de un buzón de Gmail, abre su inicio de sesión de Google y espera
  15 minutos (necesita `address` en ese buzón); si nadie inicia sesión, se detiene
  sin importar nada. Con la app de Google en Testing esto pasa casi cada mes.
  Un token de acceso de Google ausente o vacío se rechaza; una renovación sin
  token válido nunca sobrescribe la sesión guardada.
- **Si algo falla,** no registra el cierre, muestra una notificación de Windows con
  la ruta del registro y la siguiente ejecución lo reintenta.
- **Requisitos.** Tu sesión de Windows abierta y Ollama instalado. Tiene un límite
  de 2 horas y no se detiene por estar con batería.

Si cambias el día o la hora del cierre al actualizar el código, vuelve a correr
`.\scripts\register-monthly-close.ps1` para reemplazar la tarea registrada. Para ver
el resumen de un mes en la terminal
(gasto confirmado, familiar, ingresos, balance y dudas, nunca totales sin
aprobar):

```powershell
.\scripts\agente-local.ps1 summary -Month 2026-10 -Owner hogar
```

## Probar con un solo aviso

```powershell
.\scripts\agente-local.ps1 pilot -ReadOnly   # lectura e identidad, sin Ollama
.\scripts\agente-local.ps1 pilot             # además propone movimientos
```

Toma el aviso autorizado más reciente entre los últimos 50 mensajes del buzón
principal, sin recorrer el histórico: cada carpeta del Outlook del primer titular o,
si no tiene Outlook, los mensajes de sus remitentes aprobados en su Gmail (Spam y
Papelera incluidos, solo lectura). Repetirlo no duplica nada.

Si PowerShell no permite scripts, la entrada de Python equivalente es
(requiere Ollama activo para los comandos que lo usan):

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m monthly_close.main serve
.\.venv\Scripts\python.exe -m monthly_close.main scan --read-only --start 2026-10-01 --end 2026-11-01
```

## Evaluación del modelo

`evaluate-model` mide cuánto acierta la extracción de avisos con el modelo de
Ollama configurado. Solo lee y puntúa: no toca la base del cierre, el buzón ni
ningún libro. Sirve para comparar un modelo o un cambio del prompt antes de
adoptarlo.

```powershell
.\scripts\agente-local.ps1 evaluate-model                 # todos los casos
.\scripts\agente-local.ps1 evaluate-model -Cases synthetic  # solo los del repositorio
.\scripts\agente-local.ps1 evaluate-model -Cases real       # solo los guardados de tu buzón
```

Hay dos orígenes de casos:

- Sintéticos: avisos inventados del repositorio (`tests/monthly_close/model_cases/`).
- Reales: avisos de tu buzón. No existen hasta que los pides con
  `.\scripts\agente-local.ps1 import -SaveCases`, que guarda el texto de cada
  aviso que lee el modelo y lo que extrajo en `.local/MonthlyCloseAgent/eval/real/`.

`evaluate-model` necesita la misma configuración que `import` (buzones y sección
`ollama`), incluso con `-Cases synthetic`.

Un caso real nace sin confirmar: lo que extrajo el modelo es solo una propuesta.
Para confirmarlo, abre su archivo, corrige el resultado esperado hasta que sea
lo correcto y pon `"confirmed": true`. Las categorías esperadas de un caso real
se toman de la categoría que el panel tiene hoy para ese movimiento, cuando
existe: el `id` de cada evento esperado es el vínculo con el panel. Las
categorías que pone una decisión («Inversiones», «Retiros de inversión»,
«Retiro en efectivo») no se toman, porque la extracción no puede proponerlas. Una vez
que confirmas el caso (`"confirmed": true`), manda el archivo y la categoría del
panel ya no lo reemplaza.

Las compras de los casos también pasan por la cadena de categorías (tus reglas,
tus decisiones anteriores y Ollama con ejemplos), igual que al importar. Los
casos reales usan tus reglas y decisiones guardadas, sin contar las del propio
aviso del caso; los sintéticos no usan historial y la categoría la decide Ollama.
Si Ollama falla al sugerir categorías, la evaluación se detiene.

El informe separa tres grupos: sintéticos, reales confirmados y reales sin
confirmar (estos últimos son una referencia, no una medida). Por grupo muestra
los casos aprobados, el acierto por campo (solo de los casos que pasaron por el
modelo), los casos que lee un lector fijo (aparte, no miden la extracción del modelo; si Ollama sugiere su categoría, cuentan como casos con modelo) y, por
cada caso que falla, qué campo difiere, sin el cuerpo del aviso. Un caso que falla
la validación cuenta como resultado `error` y la evaluación continúa; si Ollama
falla, la evaluación se detiene.

Cada corrida se guarda en `.local/MonthlyCloseAgent/eval/resultados/` y se
compara con la anterior del mismo conjunto de casos: muestra el modelo y la
versión del prompt de cada una (el hash de los tres prompts de
`src/monthly_close/prompts/`) y qué casos pasaron a aprobar o a fallar.

## El panel

Se abre con `.\scripts\agente-local.ps1` en `http://127.0.0.1:8766`, solo en tu
equipo; `serve -Port <puerto>` lo abre en otro puerto de 127.0.0.1, pero `import`
solo reutiliza el del 8766. Con `serve -Red` o `import -Red` también se puede usar desde tus dispositivos emparejados
de la red de casa, en `https://<dirección del equipo>:8767/` (ver
[Paneles desde otros dispositivos](configuracion.md#12-paneles-desde-otros-dispositivos-opcional)). Arriba eliges el titular (un botón con el nombre de cada titular y **Hogar**, Hogar por defecto) y
debajo las pestañas **Mes**, **Año** y **Decisión**; los dos siguen visibles al
desplazarte, salvo con poca altura de pantalla (zoom o celular en horizontal),
donde se desplazan con la página para no tapar el contenido. Todo se muestra en la moneda del cierre (COP): las compras en
dólares cuentan con la tasa que les pusiste al decidirlas, y las que aún no la
tienen esperan en **Decisión**, sin sumar a los totales. No hay selector de
moneda: una vista en USD solo mostraría esas compras sin tasa. La
vista se guarda en la URL, así que se puede volver a ella. El tema sigue el modo
claro u oscuro del sistema y el botón «Tema» puede fijar uno.

El aviso amarillo de arriba (datos que pueden estar incompletos, sugerencias del
modelo que hay que revisar, no escribir credenciales) se cierra con **×**. Cada
navegador recuerda que lo cerraste, igual que el tema; en otro dispositivo, o
con otra dirección, como la de `-Red`, aparece de nuevo hasta cerrarlo allí. El
aviso del formulario de configuración inicial no se puede cerrar.

Cuando algo falla, el panel dice qué pasó con el cambio:

- **Base de datos ocupada** (por ejemplo, la usa otra ejecución): muestra el
  motivo y pide recargar en vez de quedarse sin respuesta. Si un cambio no se
  guardó, lo dice con el motivo del servidor.
- **Cambio guardado sin conciliar.** Si la decisión se guardó pero no se pudo
  recalcular la cobertura de los meses, el panel dice que se guardó y que la
  cobertura se recalcula con el próximo cambio o escaneo.
- **Vista sin actualizar.** Si un cambio se guardó pero no se pudo volver a
  cargar la vista, el panel conserva lo que mostraba y avisa que puede estar
  desactualizado.
- **Sin conexión con el panel** (la terminal se cerró o se cortó la red): dice
  que no se sabe si el cambio se guardó y que lo compruebes con «Actualizar».
- **Panel reiniciado.** Una pestaña abierta antes de reiniciar el panel tiene el
  token de la ejecución anterior: el primer cambio se rechaza, el panel carga el
  token nuevo y pide repetir el cambio.
- **Sesión de red vencida.** En un dispositivo emparejado, el panel vuelve a la
  página de emparejamiento.

Los cambios del panel se animan para que se vea qué pasó: una lista o un detalle
se despliega desde su título y se pliega de vuelta en él; al abrir la lista de
una ficha pequeña, la ficha se extiende hasta ocupar la fila y las demás se
deslizan a su nuevo lugar; al cambiar de pestaña o de mes, el contenido nuevo
aparece con un fundido corto, y la tarjeta de decisión de un movimiento se
despliega bajo él. El cambio ocurre de inmediato y la animación solo lo
acompaña (dura cerca de un cuarto de segundo). Si el sistema tiene activado
reducir el movimiento (en Windows: Configuración > Accesibilidad > Efectos
visuales > Efectos de animación), el panel cambia sin animaciones.

**Mes**

- Meses en orden cronológico con nombre corto y la línea de cobertura del mes.
- Cuatro cifras: **Gasto del mes** (con barra por titular y familiar),
  **Ingresos** (con barra por tipo de ingreso cuando hay más de uno, también en
  Hogar), **Balance** (con una barra que dice qué parte del gasto cubren los
  ingresos: verde si el balance es a favor, roja si es en contra; el texto lo
  dice igual) y **Por decidir** (cuenta destinos, como Decisión, con los
  movimientos, el gasto, los ingresos por confirmar y las compras en USD sin tasa
  debajo; lleva a Decisión; solo aparece si queda algo pendiente, y sin ella las
  otras tres van en una fila). Debajo, en
  fichas pequeñas y solo si existen: primero lo que toca el gasto (retiro en
  efectivo, abonos de terceros) y luego lo que queda fuera (pagos a tarjetas,
  movimientos entre titulares, inversiones). Cada ficha lleva el nombre con la
  cifra a la derecha y una nota debajo; si en una fila alguna ficha no tiene
  espacio para eso (en el celular, por ejemplo), toda la fila pone la cifra
  debajo del nombre. Las filas se reparten parejas (siete fichas van
  4 + 3, nunca 5 + 2) y llenan el ancho; en el celular van de a dos por fila.
  La ficha «Abonos de terceros» (en Mes y en Año) abre la lista de esos abonos;
  el Gasto solo muestra la resta en su nota. Con la lista abierta, la ficha ocupa
  toda la fila y una lista larga se desplaza dentro de ella. La lista de los
  ingresos está en la tarjeta «Ingresos por tipo», bajo el reparto por tipo;
  «Ver los N ingresos» en la cifra Ingresos lleva a esa tarjeta con la lista
  abierta.
- Calendario por día (tocar un día muestra sus movimientos), dona por categoría
  (tocar una categoría abre su detalle), acumulado, días de la semana, ingresos,
  pagos por tarjeta y comercios frecuentes. «Comercios frecuentes»
  agrupa variantes del mismo comercio (por ejemplo `UBER RIDES` y `UBER *TRIP`
  como «Uber») con los nombres de `monthly_close.merchant_aliases` (ver
  [configuración](configuracion.md#6-cierre-mensual-monthly_close-y-paso-0)), y
  los pagos por Bold, Wompi o Mercado Pago bajo la pasarela con el comercio entre
  paréntesis; lo guardado conserva el texto del aviso. «Pagos por tarjeta»
  nombra cada tarjeta por sus dígitos («Tarjeta *1234»), y los nombres que el
  aviso escribe en minúscula se muestran con mayúscula inicial.
- **Medio de pago.** El encabezado de «Gasto por categoría» tiene el interruptor
  «Categoría | Medio de pago» (por defecto, Categoría). Con «Medio de pago» la
  tarjeta pasa a «Gasto por medio de pago» y reparte el mismo gasto (personal y
  familiar decidido) por cada tarjeta de crédito («Mastercard *1234»), la cuenta de
  ahorros y los demás medios, y al final «Sin identificar» (sin tarjeta ni cuenta
  conocida), de mayor a menor importe. En **Hogar** cada medio lleva el nombre del
  titular («Mastercard *1234 · <titular>»), así que dos tarjetas de la misma
  franquicia nunca se juntan. Un movimiento con tarjeta cuyo número aún no se conoce
  va con el titular en «Tarjeta de crédito Master sin número» hasta que el siguiente
  extracto le dé su número. Un crédito nunca es un medio de pago: cada cuota va
  donde salió el dinero. Las del registro en Excel van en «Nómina» si se
  descontaron de la nómina o de la prima, y en «Cuenta de ahorros» si salieron de tu
  cuenta. Las que solo dio el extracto del crédito van en «Sin identificar», porque
  el extracto no dice de dónde se pagaron. El débito que muestra un aviso o el
  extracto de ahorros va en su cuenta. Así, un crédito nuevo o saldado no cambia la
  lista de medios. Tocar un
  medio, en la dona o en la lista, muestra sus categorías en la misma tarjeta;
  «Todos los medios» vuelve. Tocar una categoría lleva al detalle como siempre.
  Una tarjeta con número nuevo que respondiste como reemplazo cuenta como una sola,
  con los dos números («Visa *1111 / *2222»). Cambiar de titular cierra el medio
  abierto.
- **Detalle por categoría** separa gastos, inversiones, ingresos y pagos de
  tarjeta, e indica cuántos movimientos faltan por decidir. Tocar un movimiento
  abre debajo su tarjeta de decisión, la misma de la pestaña Decisión, para
  cambiar la categoría, la moneda y la tasa o la decisión. Cada cambio queda
  auditado igual que en Decisión. Solo hay un movimiento abierto a la vez: abrir
  otro cierra el anterior. Al guardar, la tarjeta se cierra y la vista queda en
  ese movimiento, resaltado un momento; si cambió de categoría, se abre su
  categoría nueva. Cada línea de movimiento muestra su tarjeta («Visa *1234») cuando
  la tiene.
- Cada cifra muestra su valor al pasar el mouse, tocar o llegar con el teclado.

**Año**

- Las mismas cuatro cifras para el año (Por decidir se oculta si todo está
  decidido) y las mismas fichas pequeñas: primero el gasto (promedio por mes
  cerrado, sin el mes en curso; el mes de mayor gasto; efectivo y abonos) y luego
  la inversión neta, los retiros de inversión y la cobertura («X de N» meses
  revisados a mano o conciliados con los extractos).
- Gráfica de ingresos (azul) y gastos (naranja), dos colores que se distinguen
  también con daltonismo rojo-verde; categorías del año con barras y porcentaje;
  los 10 comercios del año con más gasto, agrupados igual que en el mes; y columnas por
  categoría con los mismos colores que el mes. El mes en curso se ve
  más claro.
- **Medio de pago.** «Categorías del año» tiene el mismo interruptor «Categoría |
  Medio de pago»; la elección es una sola para Mes y Año y se guarda en la
  dirección (`by=medio`). Con «Medio de pago» pasa a «Medios de pago del año» y
  «Totales mensuales por medio de pago» apila los medios por mes. La lista muestra
  hasta 12 medios y «Sin identificar» siempre queda visible al final. Al abrir un
  medio, la tarjeta muestra sus categorías (con «Todos los medios» para volver) y
  los totales mensuales apilan solo las categorías de ese medio.
- **Inversiones y créditos:** una gráfica de línea para cada grupo con el saldo
  al cierre de cada mes, hasta el mes en curso: verde azulado para inversiones y
  morado para créditos, distintos del azul y el naranja de ingresos y gastos.
  Cuánto subió o bajó cada saldo usa los colores del Balance del resumen por mes:
  verde si favorece (inversiones que suben, créditos que bajan) y rojo si no. Arriba está el saldo total del
  último extracto y cuánto subió o bajó en el año.
  - El saldo de un mes suma el último extracto de cada producto hasta ese mes;
    un mes sin extracto nuevo repite el saldo anterior.
  - El mes en que un producto empieza a contarse lleva un punto hueco; al pasar
    el cursor o tocarlo dice qué producto empieza. En la lista de productos,
    ese producto dice «Se suma al total desde abril de 2026; ese salto no es
    dinero que entró.»
  - Por defecto solo se ven los totales. Debajo, «N productos» despliega cada
    producto con su saldo y su variación en el año, o desde su primer extracto
    si empezó a mitad de año. Tocar un producto cambia la gráfica a solo ese
    producto, con su propia escala. Tocarlo otra vez, pulsar «Ver total» o
    plegar la lista vuelve al total.
  - Tocar un mes de la gráfica muestra su saldo y abre ese mes.
  - Solo cuentan los productos con algún extracto en el año; en **Hogar** llevan
    la etiqueta del titular. Si un titular solo tiene uno de los dos grupos (por
    ejemplo, inversiones sin créditos), su gráfica se muestra centrada.
- **Resumen por mes:** Gasto, Personal, Familiar, Abonos, Ingresos, Balance (con
  signo y color), Inversiones, Efectivo, Pendiente y Cobertura, con fila de total.
  Un guion (—) significa que no hubo movimientos de ese tipo, nunca gasto cero; los
  meses que aún no llegan dicen «Sin notificaciones del banco aún». La fila del mes
  en curso lleva una barra de color a la izquierda, y el total de Cobertura se
  muestra como «X/Y» (el detalle completo aparece al pasar el cursor).
- Tocar un mes de la tabla o una barra abre ese mes.

**En el celular**

- El encabezado queda en una fila: el subtítulo se oculta y «Tema» queda como un
  icono.
- Los botones, selectores y campos tienen al menos 44 px de alto para tocarlos
  sin errores, y los campos usan letra de 16 px para que el teléfono no acerque
  la vista al escribir.
- El titular y las pestañas siguen visibles al desplazarte, salvo con poca altura
  de pantalla (menos de 500 px), donde se desplazan con la página.
- Los botones de una decisión van en dos columnas; si sobra uno, ocupa la fila
  completa.
- Las listas con barras muestran el nombre completo en su propia línea.
- En **Resumen por mes**, la nota de importes queda fuera de la tabla, que se
  desplaza de lado con el mes siempre visible.

**Decisión:** ver [Decidir movimientos](#decidir-movimientos),
[Reglas por comercio](#reglas-por-comercio) y
[Avisos sin extraer](#avisos-sin-extraer).

**Comportamiento seguro.** Durante una carga o un guardado se bloquean los
controles para evitar envíos dobles. Los mensajes de guardado y de error flotan
abajo de la pantalla, así se ven aunque estés al final de la lista: una
confirmación se oculta sola a los pocos segundos y un error queda visible, con
su motivo, hasta que lo cierras con **×**; se puede reintentar con
**Actualizar**. Borrar una regla o descartar un aviso pide
confirmación. Nada se decide sin pulsar un botón de aprobación. El panel
responde solo a sí mismo (Host, Origin y token por ejecución) y, con `-Red`, solo a
dispositivos emparejados con su sesión vigente.

## Lectura de los buzones

El **buzón principal** es el Outlook del primer titular si lo tiene; si no, el primer
buzón de ese titular en `mailboxes`. Lo leen por defecto `pilot` y las comprobaciones;
un `mailboxes` sin ningún buzón del primer titular se rechaza («Falta un buzón del
primer titular en mailboxes.»).

`microsoft.client_id` y `microsoft.authority` solo se exigen cuando algún buzón es de
Outlook: un cierre solo con Gmail no necesita la app de Azure. Cada buzón se
verifica con su propia clave: `verified` en Gmail y `folder_scan_verified` en
Outlook; `scan`, `import` y `check-config` nombran los buzones que aún faltan.

`check-config` dice exactamente qué falta y qué hacer: imprime una sola línea
`Falta <qué>. Siguiente paso: <acción> (docs/configuracion.md#<sección>)` en el
canal de errores y termina con código 1 (el lanzador lo trata como bloqueo antes de
importar). Revisa, en este orden: `configuracion.yaml`; `microsoft.client_id` (ausente o con el
valor de la plantilla, si algún buzón es de Outlook); el archivo de cliente de Google
de cada buzón de Gmail; la sesión guardada de cada buzón (`login -Mailbox <nombre>`);
el paso 0 y los remitentes aprobados; los buzones sin verificar, con su clave; y
Ollama, que debe responder y tener el modelo. Solo mira archivos locales, la base y
el Ollama local: no contacta ningún buzón. Sin faltantes, muestra el mensaje de
éxito de siempre. La opción `--skip-ollama` omite esa última comprobación: el
lanzador la usa antes de `import` (también con `-ReadOnly`) y
`register-monthly-close.ps1` la usa al registrar la tarea, porque el lanzador
inicia Ollama y comprueba el modelo después; así `import` funciona con Ollama
apagado. `.\scripts\agente-local.ps1 check-config` sí lo comprueba.

### Remitente sin verificar (DMARC)

El remitente que muestra un correo se puede falsificar. Outlook y Gmail lo comprueban
al recibirlo (DMARC) y escriben el resultado en el encabezado
`Authentication-Results`. El agente lee solo el primero, que es el de tu proveedor, y
da por verificado el correo si dice `dmarc=pass` para el dominio del remitente o para el
dominio de su organización (`banco.com` para `avisos.banco.com`), que es el que anota Gmail.

Un aviso o un extracto que falla esa comprobación, o que no la trae, **se importa
igual**, porque también le ocurre a correo legítimo, pero:

- Sus movimientos llevan la marca «Remitente sin verificar (DMARC)» y quedan
  pendientes: no los deciden las reglas, los textos fijos ni el tipo del aviso.
- No ocupa el lugar del aviso verdadero: si un correo falso copia su `Message-ID`, el
  verdadero se importa igual y verás los dos. Si el verdadero ya se importó, la copia se omite.
- Un aviso sin verificar no completa un movimiento del extracto ni uno que vino por
  archivo, que quedan como estaban: entra aparte, como posible duplicado. Tampoco hace que se decida solo el pago de la tarjeta del otro titular.
- De un extracto sin verificar solo entran los movimientos. No se guardan su saldo, su
  tarjeta ni su periodo, así que no concilia el mes ni obliga a tener más extractos de un
  producto inventado. Tampoco marca compras parecidas, da el número de tarjeta a otros
  movimientos, cambia el tipo de un movimiento pendiente ni ocupa los que corresponden a uno
  verificado. Un aviso verificado no se une a una línea suya: entra aparte, como posible
  duplicado. Si el mismo extracto llega
  también verificado, se usa el verificado.
- Si falta la contraseña de los extractos de su titular, un extracto sin verificar queda en
  [Avisos sin extraer](#avisos-sin-extraer). Uno verificado detiene la conciliación.
- Todos los extractos sin verificar de una lectura comparten 30 segundos para leerse. Los que
  no alcancen quedan en [Avisos sin extraer](#avisos-sin-extraer). Los de cuenta de ahorros se
  leen en un proceso aparte que se detiene al acabarse ese tiempo, porque su lectura por
  filas no se puede interrumpir dentro de una página.
- La lectura dice en la terminal cuántos hubo, con «Atencion:».
- Cuentan para `max_messages` como los demás avisos: no tienen un límite aparte, para que
  nadie pueda llenar la cola ni ocupar el modelo sin tope. Si llegan tantos correos falsos a
  nombre del banco que superan el límite, la lectura se detiene sin darse por completa.
  Bórralos definitivamente (también de la papelera y del correo no deseado, que se leen) o
  sube `max_messages`, y vuelve a leer.

Antes de decidir uno, comprueba el movimiento en la app del banco.

### Lo que el modelo cree que no es gasto

Si el modelo lee un movimiento como pago de tarjeta, compra rechazada, promoción o código
de verificación, no lo deja fuera por sí solo: entra **pendiente**, de tipo desconocido, con la
nota «Tipo por confirmar: el modelo cree que no es gasto», y ninguna regla lo decide. En
Decisión eliges «No cuenta», «Abono de tercero» o cualquier otra opción. Los pagos de
tarjeta con el texto fijo del banco se leen sin el modelo y siguen entrando como «No cuenta».

### Outlook (Microsoft Graph)

- **Permisos.** Permiso `Mail.Read` y cliente limitado a `GET`: no puede enviar,
  mover, borrar ni marcar mensajes. El token solo se envía a
  `graph.microsoft.com/v1.0`; cualquier otro destino, incluido un enlace de
  paginación o una ruta con segmentos `.` o `..`, detiene la ejecución. `scan` y la tarea nunca abren un navegador.
- **Carpetas.** Bandeja de entrada, Correo no deseado, Elementos eliminados y
  **Dinero** con todas sus subcarpetas. Si falta Dinero o cambia su árbol durante
  el recorrido, se detiene sin declarar cobertura completa.
- **Recorrido completo.** Lee cada carpeta de la más reciente a la más antigua y la
  contrasta con el total que anuncia Graph antes y después; si no coincide tras
  tres intentos, se detiene. El primer aviso anterior a `-Start` termina esa
  carpeta. Un orden inesperado, identificadores repetidos o superar `max_messages`
  también detienen el recorrido.
- **Cada mensaje.** Se descarga su origen (máximo 2 MB, en memoria) y se exige un
  único `From`, `Subject`, `Message-ID` y `Date` que coincidan con el listado, con
  fechas con zona horaria. Solo se decodifica el texto (o el HTML sin scripts ni
  recursos remotos). No se guardan adjuntos.
- **Identidad.** Cada mensaje se identifica con un hash de su origen
  (`outlook.live.com`) y su `Message-ID`; ese origen es fijo. Uno sin verificar (DMARC)
  lleva un identificador aparte.
- **Reintentos.** Los fallos momentáneos (red, 429, 500, 502, 503 y 504) se
  reintentan hasta tres veces.

### Buzones de Gmail

- Permiso `gmail.readonly`. El token solo se envía a
  `gmail.googleapis.com/gmail/v1/users/me/`, sin segmentos `.` o `..` en la
  ruta; la renovación usa el servidor de Google.
- Se buscan los mensajes de los remitentes aprobados en todo el buzón, incluidos
  Spam y Papelera, sin enviados ni borradores. El remitente debe coincidir
  exactamente. Cada mensaje pasa por las mismas validaciones y la misma extracción
  que Outlook. No se leen adjuntos.
- Antes de leer cualquier buzón se comprueba la sesión de Gmail. Si venció,
  `scan`, `import` y la tarea programada abren el inicio de sesión de Google en el
  navegador y esperan 15 minutos a que su titular inicie sesión con la cuenta de
  `address`; la sesión nueva debe ser de esa cuenta. Sin `address`, o si nadie
  inicia sesión a tiempo, todo se detiene antes de importar. La sesión de
  Microsoft no se renueva así: si venció, se detiene y pide `login`.

### Lectura incremental

Sin `-Start` ni `-End`, `scan`, `import` y la tarea leen solo lo que cambió:

- **Outlook** guarda por carpeta el `deltaLink` de la
  [consulta delta de Graph](https://learn.microsoft.com/en-us/graph/api/message-delta?view=graph-rest-1.0).
  La primera sincronización lista la carpeta completa y descarta, sin abrirlos, los
  avisos anteriores al inicio. Los mensajes borrados o movidos se ignoran.
- **Gmail** guarda el `historyId` del buzón y luego pide solo lo añadido.
- **Inicio.** La primera vez, desde el 1 de enero del año local, igual para todos los
  buzones. No hay fecha de fin.
- **Fallos.** La posición de cada carpeta se guarda solo después de procesar todos
  sus avisos, así que un fallo repite esos cambios sin duplicar nada. Si Graph o
  Gmail rechazan una posición caducada, esa carpeta o ese buzón se sincroniza de
  nuevo desde cero.
- **Cola de revisión.** Como Graph y Gmail no vuelven a entregar un aviso, al final
  de cada ejecución se busca de nuevo cada aviso de la cola (mismo remitente y
  ±15 minutos, solo metadatos).
- Este modo no repite la comprobación de totales por carpeta: para demostrar la
  cobertura de un rango, usa el recorrido completo con fechas.

## Frases del banco leídas sin Ollama

Estas frases fijas se leen con reglas deterministas; el modelo no interviene.

| Frase del aviso | Resultado |
|---|---|
| «Pagaste $X en la tarjeta de credito *NNNN desde la cuenta *NNNN, el DD/MM/AAAA» | Si la tarjeta es de otro titular, transferencia pendiente entre titulares; si no está en ningún extracto, transferencia pendiente. Si es propia, pago de tarjeta decidido «No cuenta» (no es gasto: el gasto son las compras). La cuenta queda `Desconocida` |
| «Transferiste $X [por QR] desde tu cuenta *NNNN a la cuenta *NNNN, el …» | Transferencia pendiente a `cuenta *NNNN`, destino `tr:` con el número completo que escribe el aviso |
| «Transferiste $X a la llave @alias o número desde tu cuenta …» (Bre-B) | Destino `bb:@alias` o `bb:` con el número completo de la llave |
| «Pagaste $X por código QR desde tu cuenta *N a la llave K el DD/MM/AAAA a las HH:MM» | Transferencia pendiente «Pago QR a llave K» con la hora, destino `qr:` con la llave completa |
| «Retiraste $X de tu cuenta de inversión *XXXX …» | Destino `fd:XXXX` |
| «NOMBRE hizo un abono por $X a tu tarjeta de crédito terminada en *N» | Pago a tarjeta pendiente: «Abono de tercero» si pagó otra persona, «No cuenta» si fuiste tú |
| «transferiste $X a la llave K desde tu cuenta *N a NOMBRE» | Transferencia a NOMBRE con la llave y la hora |
| «Pagaste $X a NOMBRE desde tu producto *N el DD/MM/AAAA HH:MM:SS» | Compra pendiente a NOMBRE con la hora; confirma su categoría |
| «Bancolombia le informa Recarga de Tarjeta Civica por $X desde cta *N. DD/MM/AAAA HH:MM» | Compra pendiente «Recarga de Tarjeta Civica» desde «Cuenta de ahorros», con la hora. Con otra redacción («le informa Recarga … por $X»), si Ollama no devuelve nada, el aviso queda en revisión |
| «Transferiste COP $X a tu inversión P», «Adicionaste COP $X a tu plan P en Invesbot» o «… la inversión que programaste por COP $X a tu plan P en Invesbot» | Inversión pendiente «Invesbot P» con la fecha de llegada del aviso (no trae otra); si ese plan ya tiene una regla de destino («Aplicar también a pagos futuros a este destino»), la regla la decide |
| «Ya ingresamos los COP $X que transferiste…», «Retiramos COP $X y los agregamos a tu inversión…», «… tomaremos de tu cuenta de ahorros los COP $X que elegiste sumar…» y «Asegúrate de tener $X COP en tu producto origen» | Ningún movimiento: confirman, repiten o anuncian un aporte que ya llega en su propio aviso (el extracto muestra un solo débito) |
| «recibiste una transferencia de NOMBRE por $X» | Ingreso pendiente con el nombre de quien envía |

Las frases desde «NOMBRE hizo un abono» se reconocen aunque el correo las parta
en varias líneas (por ejemplo «…hizo» al final de una línea y «un abono por…» en
la siguiente). Ollama tomaba «Pagaste … desde tu cuenta» o «desde tu producto»
por un pago de tarjeta y no devolvía nada; por eso esas dos frases se leen sin él.
Con Invesbot tomaba aportes por ingresos y contaba como inversión las
confirmaciones del mismo aporte.

**Compras con tarjeta.** «Compraste $X en COMERCIO con tu T.Cred *NNNN» sí pasa por
Ollama, que propone la categoría y la cuenta. Si el aviso trae una sola frase así,
Ollama propone un solo movimiento y el monto coincide, la frase manda en dos cosas:
el movimiento es una compra aunque el comercio se llame «APORTE…» (si Ollama
lo lee como rechazado, promoción o verificación, queda pendiente con la nota de
[tipo por confirmar](#lo-que-el-modelo-cree-que-no-es-gasto)) y el comercio se toma siempre de la
frase. Vale también para «Compraste $X en COMERCIO, el DD/MM/AAAA… Esta compra esta
asociada a T.Cred *NNNN». Si algo no se cumple, el aviso sigue las reglas
normales y puede ir a la cola de revisión.

Las cuentas y las llaves Bre-B y QR de destino se guardan completas, como las
escribe el aviso y como en lo importado del panel anterior de un titular, para que un mismo
destino tenga la misma llave en avisos e importaciones. Si el aviso solo escribe
los últimos dígitos, se guardan esos. Una cuenta propia o de otro titular se
reconoce por los últimos 4 dígitos. Si la
frase no dice el destino o es ambigua, no se asigna; no se adivinan formatos. Al
modelo se le indica además que «transferiste» o «pagaste» nunca es ingreso y que
el comercio es el destinatario nombrado, no el banco.

## Validación de lo que propone Ollama

- **Tarjeta por sus dígitos.** Si el aviso nombra los últimos 4 dígitos de una
  sola tarjeta de crédito que ya conoces por tus extractos, esa es la cuenta del
  movimiento, diga lo que diga el modelo (no se aplica a ingresos). Si nombra dos
  tarjetas conocidas, ninguna, o los dígitos forman parte de un número más largo,
  queda la cuenta que propone el modelo. Solo cuentan tarjetas de tu configuración
  y dígitos que no se repiten entre dos tarjetas.
- **Comercio literal.** El comercio guardado es siempre texto del aviso. Si el
  modelo solo cambia mayúsculas, espacios o signos, se recupera la forma del
  aviso. En avisos sin comercio (por ejemplo, un retiro del fondo), se conserva el
  fragmento más largo de la descripción del modelo que sí aparece en el aviso
  (solo para tipos desconocido, inversión e ingreso; una compra exige el nombre
  completo).
- **Monto literal.** Un monto que solo difiere en espacios se recupera del aviso;
  otro número se rechaza. Un aviso sin ningún importe marcado (`$`, `COP`, `USD`)
  y sin monto válido se trata como informativo: no deja movimiento. Una plantilla
  sin rellenar («Adicionaste {{valorAdicion}}…») va a la cola.
- **Ingresos.** Un ingreso que el aviso no respalda con palabras de dinero
  recibido se convierte en desconocido.
- **Duplicados.** Un aviso con dos movimientos indistinguibles no se importa: va a la
  cola de revisión y el recorrido sigue.
- **Avisos demasiado largos.** La ventana del modelo es de 8192 tokens, contando
  las instrucciones. El agente le pide a Ollama que nunca recorte el texto: un
  aviso que no cabe no se le envía cortado (Ollama lo rechaza) y va a la cola de
  revisión con el motivo «El aviso es demasiado largo para el modelo local». El
  escaneo sigue con los demás avisos.
- El modelo no tiene terminal, disco, red ni herramientas; sus respuestas se
  validan y nunca se ejecutan.

## Auditoría

Cada cambio de un movimiento queda en la tabla `audit` de `close.sqlite3` con su
origen. Su columna `device` guarda el nombre del dispositivo emparejado desde el
que se hizo (con `-Red`), o queda vacía si se hizo en el equipo. Las
etiquetas principales:

| Etiqueta | Origen |
|---|---|
| `decision-local-user`, `decision-group-local-user` | Decisión tuya en el panel, de un movimiento o de un destino |
| `decision-rule`, `decision-group-rule` | Decisión de una regla por comercio o por destino |
| `rule-local-user`, `group-rule-local-user`, `group-rule-between-local-user`, `group-rule-delete-local-user` | Regla por comercio o por destino creada, marcada entre titulares o borrada |
| `decision-<clave>`, `group-rule-<clave>` | Decisiones importadas del panel anterior de un titular (con su clave de entonces) |
| `statement-import`, `statement-reclassify` | Movimiento importado de un extracto, o su tipo corregido |
| `statement-possible-duplicate` | Línea del extracto parecida a otra compra, marcadas las dos para revisarlas (con la otra compra) |
| `category-suggestions` | Sugerencias de categoría guardadas o recalculadas (solo el número) |
| `decision-statement-phrase` | Línea de extracto decidida por un texto fijo confirmado (ver «Conciliar extractos») |
| `destination-backfill` | Destino completado, o llave corta cambiada por la completa, al releer los avisos ya importados |
| `group-rule-key-backfill` | Regla de un destino pasada de la llave corta a la completa |
| `time-backfill` | Hora completada al releer los avisos ya importados |
| `qr-not-own-transfer` | Pago por QR que Ollama propuso como transferencia propia, vuelto transferencia |
| `tr-not-own-transfer` | Transferencia guardada como propia hacia una cuenta no registrada, vuelta transferencia |
| `card-from-statement` | Franquicia y número de la tarjeta de un movimiento tomados de su línea del extracto |
| `card-from-notice` | Número de la tarjeta de un movimiento importado antes de guardar las tarjetas, tomado de su aviso al releerlo |
| `card-account-backfill` | Tarjeta corregida por los dígitos del aviso al releer los avisos ya importados (con la anterior) |
| `payroll-deduction-income` | Ingreso espejo de una cuota descontada de la nómina |
| `decision-statement-member-abono` | Abono del extracto de tarjeta que pagó otro titular (con el pago) |
| `mailbox-complete-statement` | Movimiento del extracto unido al aviso que llegó después (con el mensaje) |
| `mailbox-complete-file-import` | Movimiento del archivo de un titular completado con su aviso (con el mensaje) |
| `mailbox-complete-previous` | Comercio, cuenta, hora y origen que tenía ese movimiento antes de completarlo |
| `mailbox-possible-duplicate` | Aviso igual a varios movimientos del archivo de su titular, dejado pendiente |
| `reprocess-replace-card-payments` | Pagos de tarjeta reemplazados por `-ReprocessEmpty` |
| `category-merge-local-user` | Categoría unida con `merge-category` |
| `scheduled-close` | Cierre de la tarea programada |
| `coverage`, `coverage-reconciled`, `coverage-reconcile-revoked` | Mes revisado a mano; mes conciliado automáticamente; conciliación retirada |
| `migrate-household` | Migración de una base anterior |

**Migración de bases anteriores.** Al abrir una base de una versión anterior, el
agente la copia a `close.sqlite3.backup-<fecha UTC>` antes de añadir columnas y
tablas. No cambia importes, decisiones ni auditoría.

**Copias de la base.** Cada vez que se abre la base se conservan solo las 3
copias `close.sqlite3.backup-<fecha UTC>` más recientes, sean de una migración o
hechas a mano antes de un cambio, porque contienen los movimientos reales. Otros
archivos de la carpeta nunca se tocan.

## Privacidad y límites

- `scan` lista remitente, asunto, fecha e identificador de los mensajes de las
  carpetas del alcance para verificar el recorrido. Solo abre el origen de los
  remitentes aprobados; los demás no se abren ni se envían a Ollama.
- `import -SaveCases` guarda el texto de los avisos que van a Ollama en
  `.local/MonthlyCloseAgent/eval/real/`, solo cuando lo pides. Borrar esa carpeta
  los elimina.
- No se guardan cuerpos de correo en la base ni en los registros. Se conservan los
  datos financieros, las decisiones y la auditoría hasta que los borres.
- Para borrar todos los datos del cierre: detén el panel, las lecturas y la tarea,
  y borra `close.sqlite3` (se pierden decisiones e histórico) y las sesiones. No
  afecta a facturas.
- El sistema no tiene acceso a una API bancaria: la única forma de confirmar que
  un mes está completo es compararlo con los extractos.

## Estado

**Verificado con datos reales**

- Evaluación del modelo con qwen2.5:7b (2026-12-09):
  - 27 casos sintéticos: 24 aprobados; comercio, tipo y cuenta 100 %, categoría
    87 %; los casos del lector fijo, todos aprobados. Los 3 fallos son de
    categoría.
  - 30 avisos reales capturados con `import -SaveCases` sobre la carpeta real y
    confirmados con tus decisiones del panel (monto, moneda, día, tipo y cuenta
    coincidían en todos; se tomó la categoría del panel en 15): 23 aprobados,
    todos los campos al 100 % salvo la categoría (77 %). Los 7 fallos son de
    categoría.
  - Tus reglas y decisiones por comercio suben la categoría de las compras de
    avisos de 46 % a 71 % en los casos reales.
  - Un aviso demasiado largo pasa a revisión como `length`.
  - Con qwen2.5:7b el orden y el énfasis de las reglas del prompt pesan: una
    reescritura completa empeoraba, así que se cambia de a una regla y se mide.
- Sesión vencida del Gmail del titular 2 (2026-12-23): `import` abrió el inicio de sesión
  de Google, la renovó y siguió con la lectura.
- Comparación de modelos (2026-12-09), con los mismos casos y antes de leer quien
  paga de la frase del banco: qwen2.5:7b (24/27 y 22/30) superó a gemma3:12b,
  qwen2.5:14b, qwen3.5:9b, llama3.1:8b, phi4:14b y qwen3.5:4b, y está entre los
  más rápidos; se mantiene.
- Configuración en `configuracion.yaml` y `secretos.yaml` (2026-12-07): las dos
  funcionalidades funcionan con los archivos reales, según la prueba del usuario.
- Lectura de Outlook (2026-11-14): 15 carpetas, 8303 filas de metadatos, 1716 de
  remitentes autorizados, totales coincidentes; importaciones de 2026 con Ollama.
- Lectura incremental (2026-11-16): primera sincronización de Outlook y Gmail en
  5 minutos sin duplicados y una segunda sin cambios en 44 s.
- Gmail del titular 2 (2026-11-16): inicio de sesión en modo Testing, recorrido de
  solo lectura (3 avisos cotejados en Gmail) y primera importación con un posible
  duplicado y una transferencia propia, ambos pendientes.
- Gmail del titular 2 desde el 1 de enero (2026-11-22): 609 avisos leídos con espera
  por la cuota de Google y barra de avance en los dos buzones; 422 movimientos del
  archivo completados con su aviso conservando sus decisiones, 7 posibles
  duplicados pendientes; la segunda ejecución solo leyó cambios.
- Invesbot (2026-11-23): cada débito «TRASLADO A FONDO DE INVERSION» de los extractos
  de ahorros corresponde a un solo aporte aunque lleguen dos o tres avisos; 20
  copias pasaron a «No cuenta» y 7 aportes quedaron como «Invesbot P».
- Extractos del banco de 2026: leídos sin errores; una segunda ejecución no
  importó nada. Extractos de Protección (2026-11-16): 10 de pensión voluntaria en
  los dos formatos y 2 de cesantías, encadenados sin diferencias mayores a $10.
- Pensión obligatoria del titular 2 (2026-11-22): 8 extractos trimestrales de 2025 y
  2026 leídos en solo lectura; el saldo inicial deducido de cada trimestre coincide
  con el saldo final del anterior con diferencias de hasta $1.
- Destinos de pagos ya importados, releyendo los avisos de todos los buzones:
  quedó guardado el destino de casi todos, con la llave completa, sin cambiar
  importes ni decisiones.
- Recuperación de avisos (2026-11-14/15): 9 ingresos y 8 gastos recuperados con
  `-ReprocessEmpty`, 9 pagos de tarjeta leídos, y la cola de 15 avisos quedó vacía
  (9 informativos, 2 inversiones y 4 movimientos recuperados, más 12
  transferencias a cuenta).
- Conciliación automática (2026-11-18), con `import` en la base real: enero a
  septiembre de 2026 quedaron conciliados. Octubre sigue parcial: faltan el extracto
  de noviembre de la Amex y el de ahorros del cuarto trimestre.
- Extractos del Gmail del titular 2 (2026-11-18): el lector de Gmail descargó en
  solo lectura los PDF de extractos desde diciembre de 2025 (ahorros, Fiducuenta,
  Mastercard, Visa y cesantías).
- Extractos por titular (2026-11-19), en solo lectura: 111
  extractos del titular 1 y 31 del titular 2, cada buzón con la contraseña de su
  titular, sin errores. El lector de ahorros solo leía la primera página de cada
  trimestre (33 líneas; se saltaban entre 88 y 151 por extracto). Corregido, los 20
  extractos de ahorros de los dos titulares cuadran con su resumen. Quedan sin
  movimiento conocido 206 líneas de ahorros del titular 1 y 365 del titular 2,
  sobre todo abonos diarios de intereses (123 y 153). La siguiente importación
  las deja pendientes y los meses conciliados con esas líneas vuelven a parcial.
- Abono a tarjeta partido en dos líneas (2026-11-19): un aviso real «…hizo⏎un
  abono por…» quedaba en cola porque el lector fijo no lo reconocía y Ollama lo
  proponía como préstamo. Leído de nuevo en solo lectura, ahora sale sin Ollama
  como un pago de tarjeta pendiente.
- Sugerencias de reglas con Ollama: probadas por el usuario en el panel con datos
  reales (2026-11-19); una regla sugerida, ajustada y aprobada.
- Sugerencias de categoría (2026-11-19), en solo lectura sobre la base real con
  `qwen2.5:7b`: 62 de 64 compras pendientes de extractos con sugerencia (9 por
  regla, 51 por decisiones anteriores, 2 por Ollama), frente a 30 solo con
  Ollama. En tres muestras de comercios ya decididos y ocultados del historial
  (148 en total), Ollama coincidió con tu categoría en 45 sin ejemplos (30 %),
  en 59-65 con 3 ejemplos por comercio (40-44 %) y en 71-75 con 5 (48-51 %), en
  varias corridas; acierta en cerca de la mitad de lo que responde, así que sus
  sugerencias hay que revisarlas. Falta decidir con las sugerencias desde
  el panel.
- Las pruebas (`pytest tests\monthly_close`) cubren reglas, importes, zona
  horaria, decisiones, lectores simulados de Graph y Gmail, el lanzador y el panel
  en Chromium (incluido un contraste mínimo de 4,5:1 en ambos temas).
- Lectura de avisos (2026-11-20), en solo lectura con 60 avisos recientes del
  titular 1 ya importados y decididos: 16 leídos con frase fija y 44 con Ollama
  (unos 49 s en total), ninguno detenido; importe, fecha y moneda iguales a lo
  guardado en los 60, y tipo en 58. La cuenta era el punto débil: Ollama nombraba
  otra tarjeta en unos 17 de 44 avisos (por ejemplo «Visa» para la Mastercard).
  Con la tarjeta por sus dígitos, la cuenta coincide con los dígitos del aviso en
  todos los que nombran una tarjeta conocida.
- Tarjeta por sus dígitos en avisos ya importados (2026-11-20): de 547 avisos del titular 1, 234
  movimientos de 2026 tenían otra tarjeta que la de sus dígitos (132 Amex que eran
  Mastercard, 51 Visa que eran Mastercard, 23 Mastercard que eran Amex…). En todos,
  los dígitos aparecían en la forma del banco («con tu T.Cred \*NNNN»). Corregidos
  con copia previa; comparado con la copia, solo cambió la cuenta de esos 234 y una
  segunda vista previa no propuso cambios. La tarjeta Visa no tiene dígitos
  conocidos en los extractos del titular 1, así que sus avisos siguen dependiendo de
  Ollama.

- Acceso desde otro dispositivo de la red de casa (2026-11-20): regla del
  firewall creada, red marcada como privada, entrada al panel con `serve -Red` y
  una decisión guardada desde el celular, con su nombre en la columna `device` de
  la auditoría.
  Revocado con `devices -Revoke`, el celular volvió a pedir un código al recargar.
- Cambios del panel de la versión 0.4.0 (2026-11-21), revisados por el usuario con
  datos reales:
  - Decisiones: tasa en la tarjeta de un destino con compras en dólares, reglas
    que proponen su decisión cuando solo falta la tasa, y Decisión sin los
    botones por titular.
  - Panel: vista en el celular, mensajes flotantes, aviso que se cierra, titular
    fijo junto a las pestañas y todo en COP sin selector de moneda.
  - Pestaña Mes: edición de un movimiento desde el detalle por categoría y
    «Extractos y saldos» por tipo de producto.
  - Pestaña Año: inversiones y créditos con detalle por producto, y los colores
    de «Ingresos y gastos».

- Importación con el lector de ahorros corregido (2026-11-25): importados los
  extractos de los dos titulares y decididos los pendientes que dejaron.
- Tarjeta nueva (2026-11-25): la Visa del titular 2 quedó registrada como tarjeta
  nueva al responder la pregunta del lector de extractos.
- Cola de revisión del titular 2 (2026-11-25): releída con las frases de pago por QR
  y de pago desde un producto; no queda nada pendiente.
- Avisos en USD (2026-11-25), según la base real: 220 movimientos de 2026, todos
  con decisión. Las 167 compras que cuentan (121 familiares y 46 personales)
  tienen su tasa y su valor en COP; los 9 sin tasa están excluidos y no suman al
  estimado.
- Primera ejecución real de la tarea programada (2026-11-30, 22:53): cerró 2026-11
  en unos 3 minutos con resultado 0 y sin ejecuciones perdidas. Leyó Outlook y el
  Gmail del titular 2 solo con cambios, 145 extractos y 3 créditos sin duplicados ni
  cambios inesperados, 8 informes de Invesbot sin contar aportes de nuevo, y escribió
  `last-close.txt` con 0 avisos sin extraer y 4 dudas abiertas para decidir en el panel.
- Informes de Invesbot (2026-11-25), con `import`: 8 informes mensuales de un plan del
  titular 1 (febrero a septiembre) leídos y cuadrados; un «No cuenta» pasó a Inversión
  con su auditoría y ningún movimiento se creó. El informe más reciente cuadra con lo
  registrado. Antes, sobre una copia de la base, una segunda ejecución no cambió nada.
- `import` con la comprobación DMARC (2026-12-11): 12 avisos nuevos y 155 extractos de
  Outlook y Gmail, todos con el remitente verificado; 1915 líneas de extracto coinciden
  con los avisos, sin movimientos importados del extracto, compras parecidas ni avisos
  en la cola.

**Verificado con pruebas sintéticas**

- Compras de tarjeta con referencias distintas se conservan, incluso cuando
  coinciden en fecha e importe; las filas repetidas y los extractos solapados no
  duplican la misma compra. Una fila con un importe ilegible omite el extracto.
- Un extracto que no se puede leer se omite, queda en la cola y los demás se importan.
- Un aviso o un extracto sin DMARC válido se importa marcado y pendiente.
- La conciliación interna, la validación de registros de créditos y el cálculo
  de cuotas de nómina no usan movimientos ni extractos de otro titular.
- Pagos iguales de distintos titulares o productos tienen IDs independientes.
  Los pagos históricos coincidentes conservan sus decisiones; dos IDs guardados
  para un mismo pago detienen la ejecución sin perder datos.
- Unir categorías actualiza las sugerencias guardadas sin cambiar decisiones,
  importes ni el origen de las sugerencias.
- Los extractos, pagos de créditos, informes de Invesbot y movimientos de archivo
  de un titular conservan los identificadores con que se guardaron y no se importan
  dos veces. Datos de un titular no declarado en `monthly_close.owners` detienen todo.
- Gasto por medio de pago (interruptor en Mes y Año) y número de la tarjeta de
  cada movimiento, tomado del aviso o del extracto.
- Un token de Google ausente o vacío no se entrega ni sobrescribe la sesión;
  los presupuestos inválidos de reintentos y capturas producen errores explícitos.

**Pendiente**

- Extractos omitidos, correos sin verificar, compras parecidas y lo que el modelo cree que
  no es gasto: la importación real del 2026-12-11 no trajo ninguno.
- Validar estos casos de compras, IDs históricos y aislamiento de créditos con
  datos reales; las pruebas sintéticas no modifican la base personal.
- Gasto por medio de pago y número de la tarjeta de cada movimiento: comprobarlos
  con los avisos y extractos reales.
- Titulares declarados en `monthly_close.owners` sobre la base real: verificados solo
  con pruebas sintéticas.
- Invesbot: el informe de octubre, que dirá si los avisos «tomaremos» de ese mes, hoy
  decididos como inversión, fueron el único registro del aporte, y los primeros
  informes del titular 2.
- Un `deltaLink` o un `historyId` caducados con datos reales.
- Cierre solo con Gmail (sin Outlook para el primer titular, incluido `pilot`): verificado
  solo con pruebas sintéticas; falta validarlo con datos reales.
- Cierre el día 2 del mes siguiente: verificado solo con pruebas; la primera
  ejecución real será la del 2 de enero de 2027, que cierra 2026-12.
- Pista de traslado entre titulares en un pendiente real: hoy no hay pendientes
  de esos tipos. Aplicada en solo lectura al historial (2026-12-06), la regla
  encuentra 20 de las 27 marcas puestas a mano y señala un solo movimiento sin
  marca, que es un traslado real decidido «No cuenta». En los datos reales, la
  parte que llega fue siempre un abono a tarjeta; un ingreso que nombra al otro
  titular solo está probado con pruebas sintéticas.

**Limitaciones conocidas**

- La sesión de Gmail en modo Testing dura 7 días: pasado ese plazo hay que volver
  a iniciar sesión. No se ha probado si pasar la app a producción lo evita.
- Las transferencias entre titulares no se marcan solas en los datos actuales
  (los avisos del titular 1 no traen la cuenta destino); se marcan a mano por
  destino, con la [pista de traslado](#cuentas-y-transferencias-entre-titulares)
  cuando el otro titular tiene el movimiento gemelo.
