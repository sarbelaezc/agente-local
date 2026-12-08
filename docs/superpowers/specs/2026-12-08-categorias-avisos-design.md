# Categoría de las compras de avisos con tus decisiones — diseño

Fecha: 2026-12-08. Alcance: cierre mensual (`src/monthly_close`).

## Intención

La evaluación de 28 avisos reales (2026-12-08) dio 46 % de acierto en la
categoría: el prompt de extracción elige la categoría solo con la lista de
nombres y casi siempre propone «Compras». Para las compras de extractos el
`import` ya propone la categoría con la cadena reglas → decisiones anteriores →
Ollama con ejemplos (`rule_suggestions.propose_statement_categories`). La persona
eligió aplicar esa misma cadena a las compras de los avisos (enfoque A).

## Objetivos

- En `import`, después de extraer un aviso, sus movimientos `purchase` reciben la
  categoría de esa cadena, igual que los extractos: la regla de la persona que
  coincida (la más larga), si no la categoría consistente de sus decisiones
  anteriores de ese comercio, y si no Ollama con hasta 5 ejemplos parecidos.
- La razón del movimiento dice de dónde vino la categoría, como en los extractos
  («Categoría sugerida por una de tus reglas / tus decisiones anteriores de este
  comercio / Ollama; confírmala al decidir.»), y se guarda la sugerencia para que
  el panel muestre su origen (`save_category_suggestions`).
- `evaluate-model` mide ese mismo camino, para comparar el 46 % con el nuevo.

## No objetivos

- No cambia el prompt de extracción ni la categoría de movimientos que no son
  `purchase` (ingresos, transferencias, inversiones, créditos…).
- No decide nada: el movimiento sigue pendiente; solo cambia la categoría propuesta.
- No cambia cómo las reglas deciden movimientos después del import.

## Anti-objetivos

- Que una falla de Ollama en este paso detenga el `import` o pierda el aviso:
  como en los extractos, se sigue con reglas e historial y la categoría del
  extractor queda en los demás.
- Que la evaluación de un caso real use la propia decisión de ese aviso como
  ejemplo (se respondería a sí mismo y el acierto saldría inflado).
- Que la evaluación escriba en `close.sqlite3`.

## Enfoques

- **A. Misma cadena que los extractos (elegido).** Reusa código probado; los
  comercios conocidos se resuelven sin modelo; el prompt de extracción no crece.
  Cuesta una llamada extra a Ollama solo por compras de comercios nuevos.
- B. Ejemplos dentro del prompt de extracción. Descartado: el prompt crece en cada
  aviso, mezcla dos tareas y no aprovecha que muchos comercios se resuelven sin modelo.

## Diseño

- `rule_suggestions` gana una función para los movimientos de un aviso, análoga a
  `propose_statement_categories` (misma agrupación por comercio, mismo texto de
  razón, misma tolerancia a `LocalModelError`), o se generaliza esa función si
  queda más simple; la de extractos mantiene su comportamiento.
- `main._walk`/`visit` la aplica a las propuestas del aviso antes de
  `store.import_message`, con el modelo del escaneo, y guarda las sugerencias.
  Un aviso que leyó un lector fijo también pasa por ella si tiene compras (así un
  «Pago a NOMBRE» o una recarga reciben su categoría por regla o historial).
- La captura de `-SaveCases` guarda lo esperado después de este paso (lo que
  realmente se importa).
- La historia de decisiones se lee una vez por escaneo (no por aviso).
- Evaluación: `run_case` aplica el mismo paso. Para casos reales, la historia sale
  de `close.sqlite3` en solo lectura **sin los movimientos del mismo aviso**
  (mismo `message_id` que el caso); las reglas se usan tal cual. Para sintéticos
  la historia está vacía (salvo que un caso declare reglas o ejemplos en su
  contexto). `RecordingModel` también registra `suggest_categories` para que
  `used_model` cuente ese camino.
- Si Ollama falla en este paso durante la evaluación, se detiene como cualquier
  falla de Ollama.

## Validación prevista

- Pruebas sin Ollama: reglas e historial resuelven sin llamar al modelo; comercio
  nuevo va al modelo con ejemplos; falla del modelo no detiene el import;
  movimientos no `purchase` no cambian; la evaluación excluye el propio aviso.
- Corrida real: `evaluate-model -Cases real` antes (46 % categoría) y después.

## Lo que queda al constructor

Nombres de funciones, cómo se pasa la historia al evaluador y cómo declara un
caso sintético reglas o ejemplos (si hace falta para cubrir el camino con ejemplos).
