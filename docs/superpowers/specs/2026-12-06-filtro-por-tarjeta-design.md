# Filtro por tarjeta de crédito en el cierre mensual

## Intención

Ver y analizar el gasto de cada tarjeta de crédito por separado. Hoy cada movimiento solo
guarda la franquicia («Tarjeta de crédito Visa»), así que dos tarjetas de la misma
franquicia, o las de dos titulares, se mezclan. El usuario pidió guardar los últimos 4
dígitos de la tarjeta en cada movimiento para poder filtrar.

## Objetivos

- Cada movimiento hecho con una tarjeta de crédito guarda su franquicia y sus 4 dígitos.
- En el panel, un selector «Tarjeta» junto al de titular filtra **Mes** y **Año**: todo lo
  que esas pestañas calculan a partir de movimientos se recalcula solo con esa tarjeta.
  «Todas» deja el panel como hoy.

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

**Panel.**

- Selector «Tarjeta» con «Todas» y una opción por tarjeta con movimientos, en la vista del
  titular elegido. En **Hogar** cada opción lleva el nombre del titular. Se guarda en la URL
  como el titular.
- Con una tarjeta elegida, Mes y Año usan solo los movimientos con esa tarjeta. Un aviso
  bajo el selector dice que la vista está filtrada y cuántos movimientos con tarjeta de
  crédito no tienen número todavía en ese período.
- Lo que no son movimientos de la tarjeta (ingresos, balance, inversiones y créditos,
  extractos y saldos de otros productos) se oculta mientras hay una tarjeta elegida.
- Cambiar de titular a uno que no tiene esa tarjeta vuelve a «Todas».

## Lo que queda al constructor

- Ubicación y estilo exactos del selector, siguiendo el del titular y las reglas de texto
  del panel (español, mayúscula inicial).
- Cómo se ve la tarjeta en el detalle de cada movimiento.
- Qué tarjetas de «Extractos y saldos» se mantienen con el filtro (al menos la de la tarjeta
  elegida).

## Documentación

`docs/cierre-mensual.md` (El panel, Conciliar extractos, Estado) y la sección del cierre en
el `README.md` si cambia su alcance.
