# Evaluación del modelo del cierre mensual — diseño

Fecha: 2026-12-08. Alcance: cierre mensual (`src/monthly_close`).

## Intención

Medir cuánto acierta la extracción de movimientos de los avisos de correo
(lectores fijos + Ollama + validación) para poder cambiar el prompt de extracción
(`extraction.py`, `SYSTEM`) comparando números antes y después, en lugar de
cambiarlo a ciegas. El siguiente trabajo previsto es limpiar ese prompt, que
tiene reglas repetidas; esta herramienta es su red de seguridad.

## Objetivos

- Un comando del lanzador que pase un conjunto de casos por la extracción real
  (`monthly_close.extraction.extract` con el `OllamaJsonModel` real) y muestre el
  acierto por campo y por caso.
- Dos conjuntos de casos con el mismo formato:
  - **Sintéticos**, escritos a mano con datos inventados, versionados en
    `tests/monthly_close/model_cases/`. Reproducibles en cualquier equipo.
  - **Reales**, capturados de forma opcional durante un `import` real y guardados
    solo en `.local/MonthlyCloseAgent/eval/`. Nunca entran a Git.
- Resultados guardados para comparar dos corridas (antes y después de un cambio).

## No objetivos

- No ajusta el prompt automáticamente ni elige modelo.
- No es una puerta de calidad de `pytest` ni de CI: `pytest` no llama a Ollama.
- No cubre facturas ni la sugerencia de categorías por comercio.
- No cambia cómo `import` extrae, valida, decide o guarda movimientos.

## Anti-objetivos (sería un fracaso aunque funcione)

- Que texto real de un correo llegue a `tests/` o a Git, por cualquier vía.
- Capturar cuerpos de correo sin que la persona lo pida explícitamente en esa corrida.
- Que la evaluación escriba en `close.sqlite3` o cambie el estado del cierre.
- Que `pytest` se vuelva lento o dependa de Ollama, o que lea `.local/`.

## Restricciones

- Reglas de `AGENTS.md`: tests nunca leen `.local/`; minimizar lo retenido; la
  salida del modelo es texto no confiable; nada se ejecuta; Ollama solo local.
- Hoy el agente promete no guardar el cuerpo de los avisos. La captura es una
  excepción explícita y opcional: hay que documentarla (guía, privacidad) y debe
  poder borrarse a mano (borrar la carpeta `eval/` basta).
- El modelo corre con temperatura 0: una pasada por caso es suficiente.
- Windows PowerShell 5.1 para el lanzador; Python 3.12.

## Enfoques considerados

- **A. Comando de evaluación aparte (elegido).** Casos en JSON, un comando del
  lanzador que mide ambos conjuntos con la extracción real y da porcentajes;
  `pytest` solo valida el formato de los casos y la lógica del evaluador con un
  modelo falso.
- B. Pruebas de `pytest -m ollama`. Descartado: solo da pasa/falla, no
  porcentajes, y el conjunto real (en `.local/`) igual necesitaría otro comando.
- C. Como A pero con los casos reales en SQLite. Descartado: mezcla datos de
  evaluación con la contabilidad y son más difíciles de revisar y editar.

La persona eligió A y que se implemente con subagentes.

## Diseño

### Formato de un caso (JSON, un archivo por caso)

```json
{
  "id": "compra-tarjeta-usd",
  "origin": "synthetic",
  "note": "Compra en dólares con tarjeta de crédito",
  "mail": {"sender": "...", "subject": "...", "received": "2026-03-01T14:00:00Z", "body": "..."},
  "context": {
    "preferences": {"accounts": [], "excluded_accounts": [], "categories": [], "currency": "COP", "timezone": "America/Bogota"},
    "own_accounts": [], "known_credits": [], "card_accounts": {}, "other_cards": [], "own_cards": []
  },
  "expected": {
    "outcome": "events",
    "events": [{"merchant": "...", "amount_minor": 123456, "currency": "COP", "day": "2026-03-01",
                "kind": "purchase", "category": "Compras", "account": "Tarjeta A"}]
  }
}
```

- `outcome` es `events` (lista, puede ser vacía), `queued` con el campo
  (`merchant`, `amount_text`, `events`, `correction`, `length`) cuando lo
  correcto es que el aviso vaya a la cola de revisión, o `error` cuando lo
  correcto es que la extracción falle (por ejemplo, una moneda ambigua).
- `confirmed` (booleano): `true` en los sintéticos; en los reales empieza en
  `false` y la persona lo pasa a `true` al revisar el caso a mano.
- El contexto queda congelado en el caso, para que la evaluación no dependa de
  cómo evolucione la base. Los sintéticos pueden heredar un contexto común
  (`_context.json`) y sobrescribir solo lo que cambia.
- Los sintéticos usan remitentes `@example.test`, nombres y montos inventados.

### Evaluación

- Comando de Python `evaluate-model` en `monthly_close.main`; en el lanzador,
  `evaluate-model`, con Ollama iniciado como en `import`.
- Opción para elegir el conjunto: sintéticos, reales o ambos (por defecto ambos).
- Por caso: construir `Mail` y `Preferences` desde el caso, llamar a `extract`
  con el modelo real envuelto en un registrador que cuenta las llamadas, y
  capturar `EvidenceError` como resultado `queued`.
- Cualquier otro fallo de la extracción de un caso (`ValueError`: cuenta no
  configurada, moneda sin evidencia, categoría no autorizada, duplicados…) se
  cuenta como resultado `error` de ese caso y la evaluación sigue con los demás.
  Decisión de la persona: la evaluación no escribe nada ni toca el buzón, y un
  prompt malo se nota justamente en esos errores. Los fallos de Ollama
  (`LocalModelError` distinto de `PromptTooLongError`, conexión) sí detienen la
  evaluación completa. La regla de detenerse ante cualquier fallo sigue igual
  para `import`; `AGENTS.md` lo aclara.
- Emparejar movimientos propuestos y esperados por monto y moneda (y luego por
  orden), y comparar comercio, monto, moneda, fecha, tipo, categoría y cuenta,
  más el número de movimientos y el resultado (`events` o `queued`).
- Informe en la terminal: acierto por campo y total, casos fallidos con el campo,
  lo esperado y lo obtenido, y tiempo total. Para casos reales, la terminal es
  local; el informe no imprime el cuerpo del aviso.
- El acierto por campo cuenta solo los casos que llegaron al modelo; los que
  resolvió un lector fijo se informan aparte (no miden el prompt).
- Tres grupos separados en el informe: sintéticos, reales confirmados (miden
  acierto) y reales sin confirmar (solo miden regresión contra la primera
  propuesta capturada).
- Resultado guardado en `.local/MonthlyCloseAgent/eval/resultados/<fecha>.json`
  (conjunto evaluado, modelo, hash del prompt `SYSTEM`, aciertos por campo,
  resultado por caso). Se compara con la corrida anterior **del mismo conjunto**
  y el informe muestra modelo y hash del prompt de ambas, para no confundir un
  cambio de modelo con uno de prompt; lista los casos que mejoraron o empeoraron.

### Captura de casos reales

- Parámetro explícito del `import` en el lanzador (y opción de `scan` en Python).
  Sin él, nada cambia respecto a hoy.
- Se captura todo aviso que llegó a Ollama (lo indica el registrador de
  llamadas), termine como termine: con movimientos, en la cola de revisión o con
  un fallo que detiene el `import` (se escribe antes de propagar el fallo). Se
  guarda con su contexto congelado (el mismo que recibió `extract`) y su titular,
  en `.local/MonthlyCloseAgent/eval/real/<id>.json`.
- Si ya existe un caso con ese `id`, no se reescribe: se conserva la primera
  propuesta del modelo. Los reintentos de la cola de revisión no lo duplican.
- `pilot` no captura.
- El correo se guarda como `Mail` (remitente, asunto, recepción, cuerpo) para
  reconstruir exactamente lo que recibió `extract`.
- **Lo esperado (decisión de la persona):** al capturar, lo esperado es el
  resultado de esa extracción (movimientos, `queued` con su campo, o `error`),
  con `confirmed: false`. Al evaluar, la categoría esperada de cada movimiento se
  toma de la base del cierre (solo lectura) si la persona la cambió en el panel.
  La persona confirma un caso editando su archivo (corrige lo esperado y pone
  `confirmed: true`); no hay pantalla nueva.

### Pruebas (`pytest`, sin Ollama)

- Cada caso sintético cumple el formato y su contexto produce `Preferences` válidas.
- El evaluador compara y puntúa bien con un modelo falso (aciertos, fallos por
  campo, `queued`, lector fijo).
- La captura escribe solo con el parámetro, solo avisos que llegaron al modelo, y
  en la carpeta de datos (temporal en las pruebas).
- La evaluación no escribe en la base del cierre.

### Documentación

- `docs/cierre-mensual.md`: guía de uso de la evaluación y de la captura, y en
  privacidad la excepción de la captura y cómo borrarla.
- `README.md`: fila del comando en la tabla del lanzador (usa Ollama: Sí).
- `docs/desarrollo.md`: módulo nuevo y carpeta `model_cases/` en el árbol.

## Decisiones tomadas

- Enfoque A, implementado con subagentes.
- Casos reales: referencia congelada + confirmación a mano (`confirmed`); el
  informe separa confirmados y sin confirmar. Motivo: el panel solo corrige
  decisión y categoría, así que sin confirmación lo esperado sería la propia
  respuesta del modelo.
- Otros fallos de extracción: resultado `error` del caso y la evaluación sigue.
- Captura, recapturas, `pilot`, totales y comparación entre corridas: como se
  describe arriba (propuestas del asistente aceptadas por la persona).

## Lo que queda al constructor

- Nombres exactos de módulos, opciones y parámetros del lanzador (en el estilo
  existente), y la estructura interna del evaluador.
- El conjunto sintético inicial: unos 25 casos que cubran compra con tarjeta,
  compra en USD, PSE, transferencia a una persona, ingreso por nómina y
  transferencia recibida con redacción no fija, inversión, pago de un crédito
  conocido, pago de tarjeta con redacción no fija (lo esperado es vacío),
  compra rechazada, promoción, código de verificación, aviso informativo sin
  monto, aviso con dos movimientos, y un aviso con mucho relleno legal; más
  algunos que resuelven los lectores fijos para comprobar que no llaman al modelo.
