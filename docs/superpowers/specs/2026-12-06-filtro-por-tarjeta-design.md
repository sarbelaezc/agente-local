# Filtro por tarjeta de crédito en el cierre mensual

## Intención

Ver y analizar el gasto de cada tarjeta de crédito por separado. Hoy cada movimiento solo
guarda la franquicia («Tarjeta de crédito Visa»), así que dos tarjetas de la misma
franquicia, o las de dos titulares, se mezclan. El usuario pidió guardar los últimos 4
dígitos de la tarjeta en cada movimiento para poder filtrar.

## Objetivos

- Cada movimiento hecho con una tarjeta de crédito guarda su franquicia y sus 4 dígitos.
- En el panel, las tarjetas de gasto por categoría de **Mes** y **Año** cambian entre
  «Categoría» y «Medio de pago», sin un filtro general nuevo ni fichas nuevas: el panel no
  gana ruido.

## No objetivos

- No cambia ninguna decisión, importe, categoría ni regla.
- No filtra la pestaña **Decisión**.
- No vuelve a leer los buzones para completar dígitos de avisos ya importados.
- No guarda dígitos de tarjetas débito ni de cuentas.

## Anti-objetivos

- Que el filtro adivine la tarjeta: un movimiento sin evidencia queda sin tarjeta.
- Que Ollama decida la tarjeta.

## Enfoques considerados

1. **Extractos + avisos desde ahora (elegido).** Cada conciliación ya empareja cada línea
   de extracto de tarjeta con su movimiento; ahora además guarda la tarjeta. Los avisos
   nuevos la toman de su propio texto («con tu T.Cred \*NNNN»), sin el modelo. Las compras
   ya importadas posteriores al último corte se completan cuando llega el siguiente extracto.
2. **Lo anterior más releer todos los avisos desde enero.** Descartado: recorre otra vez
   los buzones completos y exige un modo de lectura nuevo, para unas semanas de compras que
   el siguiente extracto completa solo.
3. **Solo releer avisos.** Descartado: pierde las compras que solo trae el extracto.

## Diseño

**Datos.** Dos columnas nuevas en `transactions`: `card_product` (`TARJETA_VISA`,
`TARJETA_MASTERCARD`, `TARJETA_AMEX` o vacío si no se sabe) y `card_suffix` (4 dígitos).

**Fuentes, por prioridad:**

1. **Aviso.** Si el texto del aviso nombra exactamente un número «T.Cred… \*NNNN» y el
   movimiento no es un ingreso, se guarda ese número. La franquicia sale de los extractos
   del titular si ese número aparece en ellos.
2. **Extracto.** En cada conciliación, cada línea de un extracto de tarjeta (Visa, Master,
   Amex) emparejada con un movimiento, o importada por faltar, le da su producto y número.
   Solo completa movimientos sin número: nunca reemplaza el que dio el aviso. Si los
   reemplazara, un emparejamiento por valor y fecha podría pisar la evidencia literal.
   Cada cambio queda en la auditoría (`card-from-statement`).

**Tarjeta con número nuevo.** El panel junta los números que `card_series` ya une (las
respuestas de «Tarjetas con número nuevo») en una sola opción, que muestra los dos números
(«Visa \*1111 / \*2222»).

**Panel.** El usuario descartó un filtro general como el de titular: quiere flexibilidad
sin ruido. Por eso el cambio vive dentro de las tarjetas que ya muestran el gasto por
categoría.

- **Interruptor «Categoría | Medio de pago»** en el encabezado de «Gasto por categoría»
  (Mes) y de «Categorías del año» (Año). Es una sola elección que comparten las dos
  pestañas y «Totales mensuales por categoría», y se guarda en la URL. Por defecto,
  «Categoría»: el panel se ve como hoy.
- **Medio de pago** agrupa el mismo gasto (personal + familiar decidido) por:
  cada tarjeta de crédito («Visa \*1234»; en **Hogar** con la etiqueta del titular), luego
  «Cuenta de ahorros» y los demás medios por su cuenta, y al final «Sin identificar» (sin
  tarjeta ni cuenta conocida). Así se ve cuánto falta por identificar.
- **Profundizar en un medio.** Tocar un medio en la dona o en la lista lo abre dentro de la
  misma tarjeta: muestra las categorías de ese medio, con «Todos los medios» para volver.
  En Año, abrir un medio hace que «Totales mensuales» muestre por mes solo las categorías
  de ese medio. Tocar una categoría ya abierta en Mes lleva a «Detalle por categoría» como
  hoy.
- **Columnas del año en medio de pago.** Sin un medio abierto, las columnas apilan los
  medios por mes en vez de las categorías.
- La ficha «Cuentas de pago» de Mes se elimina: queda cubierta por el interruptor.
- El detalle de cada movimiento muestra su tarjeta («Visa \*1234») cuando la tiene.

## Lo que queda al constructor

- Estilo del interruptor, siguiendo los controles del panel y las reglas de texto
  (español, mayúscula inicial).
- Colores de los medios: distinguibles y estables entre Mes y Año.

## Documentación

`docs/cierre-mensual.md` (El panel, Conciliar extractos, Estado) y la sección del cierre en
el `README.md` si cambia su alcance.
