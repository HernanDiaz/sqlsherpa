# SQLSherpa — diseño del MVP y del benchmark

> El proyecto se llamó **AgentDB** durante el desarrollo y pasó a llamarse
> SQLSherpa al publicarse (2027-01-01), porque el nombre ya estaba en uso. Este
> documento es el diario de diseño y conserva el nombre antiguo; el paquete
> `agentdb`, las variables `AGENTDB_*` y los brazos `agentdb*` son hoy
> `sqlsherpa`, `SQLSHERPA_*` y `sqlsherpa*`.

Estado: borrador inicial (2026-12-22). Nada implementado todavía.

## 1. Tesis a validar

Un agente que consulta datos relacionales a través de AgentDB resuelve las
mismas tareas con **al menos 2 veces menos tokens** (objetivo: 3 veces) que con
un conector MCP genérico, **sin perder aciertos**.

Si el benchmark no lo demuestra, el proyecto se replantea antes de construir
nada más.

## 2. Qué es el MVP

Un servidor MCP que se coloca delante de un Postgres existente. No almacena
los datos de negocio ni exige permisos de escritura en la base de datos.

```
Agente ──MCP──> AgentDB (gateway) ──solo lectura──> Postgres del cliente
                  ├─ catálogo (SQLite local)
                  └─ resultados guardados (DuckDB embebido)
```

### Principios

1. **Pocas herramientas.** Tres, con definiciones que sumen menos de 600 tokens.
   Los conectores actuales gastan miles antes de la primera consulta.
2. **Toda respuesta tiene presupuesto de tokens.** El agente lo fija; el
   servidor nunca lo supera.
3. **Los resultados se quedan en el servidor.** El agente recibe forma, muestra
   y un identificador con el que seguir consultando.
4. **SQL sigue siendo el lenguaje.** Los modelos ya lo dominan.
5. **Los errores dicen cómo arreglarlos.**

### Herramientas

**`find(intent, budget=300)`** — descubre esquema por intención.

Devuelve solo las tablas y columnas relevantes, con tipos, claves, rutas de
join y valores de ejemplo en columnas de baja cardinalidad, más las notas
guardadas sobre esos objetos.

```
find("ventas por cliente y país")

orders(id pk, customer_id fk>customers.id, total numeric, status text, created_at ts) ~1.2M filas
  status: 'P' 61% · 'C' 30% · 'X' 9%     nota: 'X' = cancelado
customers(id pk, name text, country char(2)) ~48k filas
join: orders.customer_id = customers.id
```

**`query(sql, budget=400, dry_run=false)`** — ejecuta en solo lectura.

```
r3 · 1.842 filas · 4 columnas · mostrando 20
customer_id|name|country|total
17|Acme|ES|10432.50
…
resumen: total mín 3,20 · máx 98.211 · media 2.140 | country 12 valores (ES 41 %, FR 22 %)
siguiente: SELECT … FROM r3
```

- El resultado completo queda guardado como `r3`; el agente lo filtra, agrega
  o pagina con otro `query` sobre `r3`, sin traerlo al contexto.
- `dry_run` valida nombres y devuelve filas y coste estimados sin ejecutar.
- Error típico: `columna "cliente" no existe en orders. Parecidas: customer_id.`

**`note(about, text)`** — guarda lo aprendido sobre una tabla o columna
("status 'X' = cancelado"). Aparece en futuros `find`, también en otras sesiones.

### Componentes internos

| Componente | Decisión para el MVP | Motivo |
|---|---|---|
| Lenguaje | Python 3.12, SDK oficial de MCP | `sqlglot` (análisis de SQL multi-dialecto) y el harness del benchmark están en Python |
| Catálogo | Introspección de `information_schema`, `pg_stats` y comentarios; guardado en SQLite local | No requiere escribir en la BD del cliente; `pg_stats` da valores frecuentes sin consultar las tablas |
| Búsqueda en catálogo | Léxica (BM25 sobre nombres, comentarios y notas) más expansión por claves foráneas | Sin dependencias externas; añadir embeddings solo si el benchmark muestra que falla la recuperación |
| Resultados guardados | DuckDB embebido; límite de 1 M de filas por resultado | No necesita privilegio TEMP en el cliente; las consultas sobre `rN` no vuelven a tocar la BD |
| Validación y errores | `sqlglot` para resolver nombres contra el catálogo antes de ejecutar | Sugerencias de corrección sin ida y vuelta a la BD |
| Seguridad | Rol de solo lectura, `statement_timeout`, rechazo si el coste estimado supera un umbral | Mínimo razonable sin escrituras |
| Conteo de tokens | Aproximación local en el servidor; conteo real del proveedor en el benchmark | El servidor no debe depender de una API externa |

Limitación aceptada: una consulta sobre `rN` no puede mezclar tablas de la BD.

### Fuera del MVP

Escrituras, otros motores (Oracle, SQL Server), autenticación multiusuario,
interfaz web, embeddings, capa de métricas.

## 3. Benchmark

### Conjuntos de tareas

| Conjunto | Qué mide | Cómo se construye |
|---|---|---|
| **A. Esquema pequeño** | Que no empeoramos el caso fácil | BIRD Mini-Dev en Postgres (verificar que la versión Postgres sigue disponible) |
| **B. Esquema ancho** | Descubrimiento de esquema | Las mismas preguntas, con todas las BD de BIRD fusionadas en una sola (decenas de tablas distractoras) |
| **C. Resultados grandes** | Presupuesto y resultados guardados | 30-40 tareas propias cuya respuesta exige explorar resultados de miles de filas |

Muestra: unas 150 preguntas de A/B estratificadas por dificultad, más el conjunto C.

Comprobado el 2026-12-22: BIRD Mini-Dev sigue publicado para Postgres (500
preguntas, licencia CC BY-SA 4.0) y su volcado carga las 11 bases de datos en
**una sola** base de datos `BIRD`. Es decir, el conjunto B (esquema ancho) es
el formato nativo; el conjunto A exigirá limitar el esquema visible por tarea.

El agente entrega su respuesta con una herramienta `submit_sql` propia del
harness, igual en todos los brazos; el harness ejecuta esa consulta y compara
el resultado con el de referencia.

### Brazos

1. **Línea base:** conector MCP genérico de Postgres (el más usado en el momento de medir).
2. **AgentDB completo.**
3. **Ablaciones:** AgentDB sin `find` (con volcado de esquema) y AgentDB sin
   presupuesto. Dicen qué pieza aporta el ahorro.

Mismo bucle de agente, mismo modelo, mismo prompt de sistema, máximo 15 pasos,
3 repeticiones por tarea. Repetir con un segundo modelo más pequeño.

### Métricas

- **Principal: tokens por tarea resuelta** = tokens totales (entrada + salida,
  incluidas las definiciones de herramientas) / tareas correctas.
- Tasa de acierto (el resultado coincide con el de la consulta de referencia).
- Pasos por tarea, consultas fallidas, latencia, coste en dinero.
- Los tokens se informan sin caché de prompts; el coste con caché, aparte.

### Criterio de decisión

| Resultado en el conjunto B | Decisión |
|---|---|
| ≥ 3 veces menos tokens, acierto igual o mejor | Seguir; publicar el benchmark |
| Entre 2 y 3 veces | Seguir; revisar con las ablaciones qué mejorar |
| < 2 veces, o el acierto baja más de 1 punto | Parar y replantear |

En el conjunto A basta con no empeorar.

### Línea base medida (2026-12-22)

150 tareas de BIRD Mini-Dev (muestra estratificada, `bench/tasks/bird_sample150.jsonl`),
Claude Haiku 5.5 con esfuerzo `medium`, ejecutado con el CLI de Claude Code
(`--runner cli`), 1 repetición.

| Métrica | naive (esquema + JSON) | DBHub |
|---|---|---|
| Acierto | 64 % (96/150) | 69 % (104/150) |
| Tokens por tarea | 29.571 | 24.990 |
| Tokens por tarea resuelta | 46.205 | 36.044 |
| Entrada / salida por tarea | 28.757 / 813 | 23.820 / 1.169 |
| Tokens de resultados de herramientas por tarea (aprox.) | 5.600 | 4.300 |
| Pasos medios | 3,5 | 5,6 |

Lecturas:

- **El objetivo pasa a ser unos 8.000 tokens por tarea** (3 veces menos que
  DBHub, el mejor de los dos) con al menos un 69 % de acierto.
- **Los resultados de las consultas no son el gasto principal en BIRD:** son
  menos del 20 % de los tokens y ninguna respuesta se recortó. El grueso es
  contexto que se reenvía en cada paso. La palanca principal es **reducir
  pasos**, no comprimir resultados. El conjunto C (resultados grandes) sigue
  siendo necesario para probar el presupuesto de tokens.
- **Unos 900 tokens por petición los añade Claude Code** en modo CLI (en torno
  al 20 % del total con 5,6 pasos). En modo API no existen; habrá que repetir
  la medición final con la API.
- **Los fallos son casi todos de semántica, no de formato:** de 46 fallos de
  DBHub, 22 dan valores distintos con las mismas dimensiones, 14 un número de
  filas distinto, 7 un número de columnas distinto y 3 un resultado vacío.
  Los valores de ejemplo y las notas de `find` atacan justo esto.
- **Diez tareas engañaban:** la prueba de 10 tareas daba ventaja a naive; con
  150 la ventaja es de DBHub en tokens y en acierto.

### Resultados de AgentDB

Mismas 150 tareas, mismo modelo y mismo modo que la línea base.

| Versión | Acierto | Tokens por tarea | Tokens por tarea resuelta | Pasos | Frente a DBHub |
|---|---|---|---|---|---|
| DBHub (línea base) | 69 % | 24.990 | 36.044 | 5,6 | 1,00 |
| AgentDB v1 | 68 % | 11.059 | 16.263 | 3,7 | 0,44 (2,3 veces menos) |
| AgentDB v2 | 69 % | 10.510 | 15.306 | 3,7 | 0,42 (2,4 veces menos) |

v1 (`find`, `query`, `note`) cae en la franja "entre 2 y 3 veces" del criterio
de decisión: seguir y mejorar. Desglose de v1:

- Pasos casi en el mínimo: 77 tareas en 3 pasos (buscar, consultar, responder)
  y 55 en 4.
- Unos 2.800 tokens de entrada por petición, la mitad contexto fijo (Claude
  Code ~900, definiciones de herramientas ~385, pregunta). Los resultados de
  herramientas son solo ~700 tokens por tarea.
- Los fallos siguen siendo de semántica de los datos.

v2 ataca ambas cosas: respuestas en texto plano en vez de JSON escapado,
descripciones más cortas, `find` con presupuesto de 600, y búsqueda de los
valores literales de la intención en las columnas de texto.

Resultado de v2: 5 % menos de tokens que v1 y una tarea más resuelta. La
búsqueda de valores resuelve casos concretos (la tarea 77, que necesitaba
`'K-9'` en `schools.gsserved`) pero no mueve el acierto global.

Contexto fijo por petición, medido con una petición mínima en modo CLI:

| Brazo | Tokens fijos por petición | De ellos, definiciones de herramientas |
|---|---|---|
| Sin herramientas (solo Claude Code + prompt) | 735 | 0 |
| naive (2 herramientas) | 1.270 | 535 |
| DBHub (2 herramientas) | 1.617 | 882 |
| AgentDB (3 herramientas) | 1.552 | 817 |
| AgentDB sin `note` (2 herramientas) | 1.431 | 696 |

Claude Code envuelve cada herramienta MCP con su propio texto, así que cada
herramienta cuesta bastante más que su descripción. En v2 el contexto fijo es
el 58 % de los 2.668 tokens de entrada por petición. De ese fijo, AgentDB solo
controla las definiciones; los 735 tokens base desaparecen en modo API.

Advertencia de método: la búsqueda de `find` se ajustó mirando estas 150
tareas. Fuera de la muestra cubre todas las tablas necesarias en el 55 % de
las tareas frente al 61 % dentro. La medición definitiva debe hacerse con
tareas no vistas.

### Medición en tareas no vistas (2026-12-22)

151 tareas de BIRD Mini-Dev disjuntas de la muestra de ajuste
(`bench/tasks/bird_holdout150.jsonl`, misma estratificación: 45 simple,
75 moderate, 31 challenging). Nada de AgentDB se ajustó mirando estas tareas.
Haiku 5.5, esfuerzo medio, modo CLI, una repetición.

| Brazo | Acierto | Tokens/tarea | Tokens/tarea resuelta | Pasos | Coste | Ratio tokens vs DBHub |
|---|---|---|---|---|---|---|
| DBHub | 64 % (96) | 24.989 | 39.306 | 5,4 | 0,34 $ | 1,00 |
| AgentDB | 61 % (92) | 11.029 | 18.101 | 3,8 | 0,15 $ | 0,44 |
| AgentDB sin `note` | 56 % (84) | 10.711 | 19.254 | 3,8 | 0,15 $ | 0,43 |

Por dificultad (resueltas / tokens por tarea):

| | DBHub | AgentDB | AgentDB sin `note` |
|---|---|---|---|
| simple (45) | 36 / 18.708 | 36 / 9.302 | 31 / 8.489 |
| moderate (75) | 43 / 27.458 | 42 / 11.853 | 39 / 11.654 |
| challenging (31) | 17 / 28.132 | 14 / 11.537 | 14 / 11.652 |

DBHub y AgentDB resuelven las mismas 87 tareas; 9 solo DBHub y 5 solo
AgentDB. Las herramientas de AgentDB devolvieron 372.000 caracteres frente a
2,4 millones de DBHub, con 417 llamadas frente a 661.

Lectura:

- **La reducción de tokens se mantiene fuera de la muestra**: 2,3x menos por
  tarea y 2,2x menos por tarea resuelta. Es casi la misma que en la muestra de
  ajuste (0,42), así que no es sobreajuste.
- **No llega al umbral de 3x** del criterio de decisión: el resultado cae en
  "seguir y mejorar". Parte del margen está fuera de AgentDB: en modo CLI cada
  petición carga unos 735 tokens de Claude Code iguales para todos los brazos.
  En modo API (pendiente, requiere clave) el ratio debería acercarse a 3x.
- **Acierto 3 puntos por debajo de DBHub** (4 tareas de 151). Con una sola
  repetición es compatible con ruido (9 frente a 5 tareas exclusivas), pero la
  pérdida se concentra en challenging (14 frente a 17): consultas con varias
  tablas, donde `find` aún no cubre todas las necesarias en el 45 % de los casos.
  No se cumple la condición "acierto no peor que −1 punto"; hay que confirmarlo
  con repeticiones antes de darlo por real.
- **Quitar `note` ahorró solo un 3 % de tokens** y el acierto cayó 5 puntos.
  `note` apenas se usa en tareas sueltas, así que la caída es probablemente
  variación entre ejecuciones; indica que el ruido de una repetición ronda los
  ±5 puntos. Conclusión práctica: el ahorro no compensa; se mantiene `note`.

Siguiente iteración, por orden de impacto esperado:

1. Medir en modo API (sin el contexto de Claude Code) y con 3 repeticiones
   para separar señal de ruido en el acierto.
2. Mejorar la cobertura de `find` en consultas de varias tablas (incluir el
   camino de joins completo cuando la intención menciona entidades de tablas
   distintas), validando solo con la muestra de ajuste y midiendo de nuevo en
   la no vista.
3. Probar un modelo más capaz (Sonnet u Opus): el ahorro relativo debería
   mantenerse y el acierto subir en ambos brazos.

### Iteración 3: cobertura de `find` (2026-12-23)

Cambios, ajustados solo con la muestra de ajuste:

- **Joins deducidos.** Varias bases de BIRD (y muchas reales) no declaran claves
  foráneas. Se deducen por nombre (misma columna clave, o singular de la tabla
  más su clave: `setCode` → `sets.code`) y se aceptan solo si el 95 % de una
  muestra de valores existe en el destino. Salen 16, ninguno entre bases distintas.
- **Un solo grupo unible.** `find` elige el grupo de tablas conectadas con más
  puntuación (no solo la mejor tabla) y no mezcla tablas de otros grupos. Añade
  vecinas directas con puntuación ≥ 25 % de la mejor.
- **Presupuesto repartido.** Primero se garantiza una forma mínima de cada tabla
  elegida y luego se amplían en orden de relevancia; una tabla ancha ya no
  expulsa a las demás.
- Los literales que son palabras de SQL de las pistas (`DIVIDE`, `IS NULL`) ya
  no se buscan como valores.

Cobertura sin modelo (`python -m bench.coverage`; tareas en que `find` muestra
todas las tablas de la consulta de referencia, intención = pregunta + pista):

| | Antes | Después | Caracteres medios de `find` |
|---|---|---|---|
| Muestra de ajuste | 56 % | 88 % | 1.698 → 1.551 |
| Muestra no vista | 52 % | 88 % | 1.714 → 1.521 |

Medición con modelo en las 151 tareas no vistas, **2 repeticiones por brazo**
(Haiku 5.5, CLI):

| Brazo | Acierto | Tokens/tarea | Tokens/tarea resuelta | Pasos | Coste (2 rep.) |
|---|---|---|---|---|---|
| DBHub | 61,6 % (96 + 90) | 25.549 | 41.483 | 5,4 | 0,69 $ |
| AgentDB v3 | 60,3 % (91 + 91) | 9.698 | 16.092 | 3,5 | 0,25 $ |
| Ratio AgentDB / DBHub | −1,3 puntos | **0,38 (2,6x)** | **0,39 (2,6x)** | 0,64 | 0,36 |

Por dificultad (DBHub / AgentDB): simple 79 % / 77 %, moderate 55 % / 55 %,
challenging 53 % / 48 %.

Lectura:

- AgentDB v3 gasta un 12 % menos que v2 en las mismas tareas, con el mismo
  acierto. La reducción frente a DBHub pasa de 2,3x a 2,6x.
- La diferencia de acierto se reduce a 1,3 puntos, en el límite del criterio
  (−1 punto). El ruido entre repeticiones es de ±4 tareas en DBHub (96 y 90)
  y 0 en AgentDB (91 y 91).
- Mejor cobertura no subió el acierto: con Haiku el techo está en interpretar
  la pregunta. En las 5 tareas que DBHub resolvió y AgentDB falló dos veces,
  AgentDB tenía las tablas correctas; falló por columnas de más, `COUNT DISTINCT`
  frente a `COUNT` o una columna equivalente pero distinta a la de referencia.
- Decisión: sigue en "seguir y mejorar" (2,6x < 3x). El margen que falta está
  sobre todo en el contexto fijo (en CLI, 735 tokens de Claude Code por petición
  que AgentDB no controla) y en el número de pasos (3,5; el mínimo es 2).

Siguiente:

1. Modo API con clave (mide el ahorro sin el contexto de Claude Code).
2. Reducir pasos: que `find` devuelva ya la consulta lista para validar
   (`dry_run`) o una muestra de filas de las tablas elegidas, para que el
   agente no necesite una exploración extra.
3. Modelo más capaz para separar los fallos de interpretación de los de esquema.

### Con Sonnet 5.5 (2026-12-23)

Mismas 151 tareas no vistas, AgentDB v3, una repetición, CLI:

| Brazo | Acierto | Tokens/tarea | Tokens/tarea resuelta | Pasos | Coste |
|---|---|---|---|---|---|
| DBHub | 69 % (104) | 17.372 | 25.223 | 4,2 | 4,24 $ |
| AgentDB | 63 % (95) | 7.278 | 11.568 | 3,1 | 1,77 $ |
| Ratio | −6 puntos | 0,42 (2,4x) | 0,46 (2,2x) | 0,74 | 0,42 |

Por dificultad (DBHub / AgentDB): simple 39 / 38, moderate 48 / 41,
challenging 17 / 16.

**Todas las tareas que resuelve AgentDB las resuelve también DBHub (95), y DBHub
resuelve 9 más.** Un 9 a 0 no es ruido (prueba de signos, p ≈ 0,004). Con Sonnet
AgentDB incumple el criterio de acierto, aunque el ahorro de tokens se mantiene.

En las 9 tareas AgentDB tenía las tablas correctas. Falla por cómo interpreta
la pregunta frente a la referencia de BIRD:

- Devuelve otra columna equivalente: `name` en vez de `id`, `player_api_id` en
  vez de `id`, o `diagnosis` de `examination` en vez de `patient`.
- "Mejora" la consulta: `SUM(...)` donde la referencia devuelve la fila tal
  cual, `AND manacost IS NOT NULL`, `COUNT(DISTINCT id)` en vez de contar filas,
  o `GROUP BY` con orden por importe en vez de `DISTINCT` ordenado por nombre.
- No trata los empates igual (`ORDER BY ... LIMIT 1` frente a `= (SELECT MAX ...)`).

Hipótesis, sin verificar: con DBHub el agente explora más (4,2 pasos) y ve filas
reales antes de responder. Con AgentDB responde tras `find` y una consulta, y
los resúmenes de `find` (porcentaje de nulos, valores frecuentes, joins
destacados) le empujan a reinterpretar la pregunta. Con Haiku la diferencia era
de 1,3 puntos; un modelo más capaz parece aprovechar más la exploración que
AgentDB le ahorra.

Siguiente, para decidir:

1. Ablación en `find`: quitar los porcentajes de nulos y valores frecuentes de
   las columnas no pedidas, y añadir 3 filas de ejemplo de la tabla principal.
   Medir con Sonnet en las mismas tareas.
2. Repetir Sonnet en AgentDB para confirmar la brecha con una segunda repetición.
3. Revisar el criterio: parte de lo que BIRD cuenta como fallo son respuestas
   razonables. Una evaluación más tolerante (por ejemplo, aceptar columnas
   extra) cambiaría las dos cifras, pero debe aplicarse por igual a todos los brazos.

### Iteración 4: diagnóstico de la brecha con Sonnet (2026-12-23)

**Ablación de `find`** (`agentdb_rows`: sin estadísticas en columnas no pedidas,
sin % de nulos, 3 filas de ejemplo): 63 %, igual que v3 (95 y 95 resueltas;
4 exclusivas cada una). Hipótesis descartada. En 8 tareas el servidor MCP no
conectó a tiempo y se repitieron. El arranque se aceleró validando los joins
deducidos con una sola conexión.

**Aislar la causa.** Las 8 tareas que DBHub resolvía y AgentDB nunca, con 2
repeticiones por variante y traza de llamadas (`trace` en `results.jsonl`):

| Variante | Aciertos / 16 |
|---|---|
| DBHub | 14 |
| AgentDB v3 (resultados compactos) | 2 |
| AgentDB solo `query`, sin `find` | 3 |
| AgentDB con resultados en tabla Markdown | 5 |
| AgentDB con resultados en JSON completo | 8 |

`find` no era la causa. El formato de los resultados sí lo era. Con el formato compacto (`r1: 2 rows x 1 cols`)
Sonnet tiende a reelaborar la respuesta: suma las filas, cambia `id` por `name`
o añade filtros. Con JSON completo, como DBHub, devuelve el resultado tal cual
más a menudo.

Efecto secundario observado: en una prueba en la que el servidor MCP no arrancó,
Sonnet respondió sin herramientas y acertó 9 de 16. BIRD es público y es
probable que el modelo lo conozca; afecta a todos los brazos por igual, pero
limita lo que BIRD puede decir sobre la exploración del esquema.

**Criterio tolerante** (`python -m bench.rescore`): vuelve a ejecutar las
consultas y acepta columnas de más. Cambia poco: Sonnet DBHub 68,9 → 70,9 %,
AgentDB v3 62,9 → 64,9 %. Con Haiku, AgentDB v3 (63,9 %) queda por delante de
DBHub (62,9 % de media en 2 ejecuciones).

**Cambio adoptado:** `query` devuelve las filas completas en JSON si caben en
4.000 caracteres; si no, el resumen compacto con `rN` de antes. Se puede volver
al formato anterior con `AGENTDB_RESULT_FORMAT=compact`.

Resultado con Sonnet 5.5 en las 151 tareas no vistas:

| Brazo | Acierto | Tokens/tarea | Tokens/tarea resuelta | Pasos | Coste |
|---|---|---|---|---|---|
| DBHub (1 rep.) | 68,9 % | 17.372 | 25.223 | 4,2 | 4,24 $ |
| AgentDB v3, compacto (1 rep.) | 62,9 % | 7.278 | 11.568 | 3,1 | 1,77 $ |
| **AgentDB v4, JSON (2 rep.)** | **65,6 %** (99 + 99) | **7.489** | **11.422** | 3,1 | 1,59–1,77 $ |
| Ratio v4 / DBHub | −3,3 puntos | 0,43 (2,3x) | 0,45 (2,2x) | 0,74 | 0,40 |

Las dos repeticiones de v4 resuelven 99 tareas cada una. En la segunda, DBHub
resuelve 5 que AgentDB no y AgentDB ninguna que DBHub no. Con criterio tolerante,
67,5 % frente a 70,9 %. Pasar a JSON cuesta un 3 % más de tokens por tarea y
recupera la mitad de la brecha.

Siguiente:

1. Las 5 tareas restantes: mirar sus trazas para ver si queda una causa en las
   herramientas o si son interpretación.
2. Comprobar que el formato JSON no empeora a Haiku.
3. Conjunto C (resultados grandes), donde el formato compacto con `rN` debería
   dar la mayor ventaja y aún no se ha medido.

### Iteración 5: nombres exactos y comprobación con Haiku (2026-12-23)

En 2 de las 5 tareas restantes (36 y 1175) la intención incluía un nombre
exacto de columna (`NumGE1500`, `HGB`) o de tabla (`laboratory`), y `find`
devolvía tablas de otra base. Ahora una palabra de la intención que coincide
con el nombre de una tabla, o con una columna no genérica presente en 1 o 2
tablas, suma a esas tablas. Cobertura en la muestra de ajuste: 88 → 89 %.

| Ejecución (151 tareas no vistas) | Acierto | Tolerante | Tokens/tarea | Tokens/resuelta |
|---|---|---|---|---|
| Sonnet, AgentDB v5 (1 rep.) | 64,2 % (97) | 66,2 % | 7.335 | 11.418 |
| Sonnet, AgentDB v4 (2 rep.) | 65,6 % (99 + 99) | 67,5 % | 7.489 | 11.422 |
| Sonnet, DBHub (1 rep.) | 68,9 % (104) | 70,9 % | 17.372 | 25.223 |
| Haiku, AgentDB v5 (2 rep.) | 59,6 % (180/302) | 62,3 % | 9.295 | 15.596 |
| Haiku, AgentDB v3 (2 rep.) | 60,3 % (91 + 91) | 63,9 % | 9.698 | 16.093 |
| Haiku, DBHub (2 rep.) | 61,6 % (96 + 90) | 62,9 % | 25.549 | 41.483 |

Con Sonnet, las 4 ejecuciones de AgentDB dan 95, 99, 99 y 97 tareas. La
diferencia entre v4 y v5 es ruido: v5 gana 2 tareas y pierde 4, y 2 de esas 4
sí se resolvieron en otras ejecuciones. Con Haiku, el formato JSON no empeora
el resultado de forma apreciable (−0,7 puntos, dentro de la variación entre
repeticiones) y los tokens bajan un 4 %.

Las tareas 36 y 1175 siguen fallando, pero ya no por `find`: las trazas muestran
que el agente encuentra las tablas y columnas correctas. Fallan por
interpretación, en casos en que la referencia de BIRD es discutible:

- **36:** el agente filtra `rtype = 'S'` (solo escuelas, no distritos), que es
  correcto según la pregunta. La referencia no filtra.
- **1175:** la pista dice "Examination Date", pero la referencia usa la fecha
  del análisis de laboratorio.
- **72 y 1169:** `SUM` frente a una fila, y `COUNT(DISTINCT)` frente a contar
  filas.

DBHub acierta en esos casos tras explorar más (4,2 pasos frente a 3,0). Las 8
tareas que solo resuelve DBHub son ahora todas de interpretación.

**Segunda ejecución de DBHub con Sonnet:** resuelve otra vez 104 (68,9 %; 70,9 %
con el criterio tolerante), con 16.863 tokens por tarea. La brecha es estable:
104 frente a una media de 97,5 en las 4 ejecuciones de AgentDB, unos 4 puntos.
Solo 4 tareas las resuelve DBHub siempre y AgentDB casi nunca (72, 344, 1169 y
1175). El resto de la diferencia se reparte entre tareas que a veces resuelve
cada brazo. Todas son ambigüedades de la referencia: en la 344, "list all the
cards" se espera como `id` y AgentDB devuelve `name`. No se ajusta la herramienta
a esas particularidades de BIRD; la medida que falta es el conjunto C.

### Conjunto C: resultados grandes (2026-12-23)

Son las 31 tareas válidas de BIRD cuya referencia devuelve 100 filas o más
(entre 103 y 29.936), en `bench/tasks/bird_large.jsonl`; las genera
`prepare_tasks`. Pueden coincidir con tareas de las muestras. Se midió con
Sonnet 5.5, 2 repeticiones (62 ejecuciones por brazo):

| Brazo | Acierto | Tolerante | Tokens/tarea | Tokens/resuelta | Pasos | Caracteres devueltos/tarea | Coste |
|---|---|---|---|---|---|---|---|
| Ingenuo | 75,8 % (47) | 79,0 % | 22.169 | 29.244 | 2,7 | 22.682 | 2,05 $ |
| DBHub | 77,4 % (48) | 79,0 % | 17.001 | 21.960 | 4,3 | 13.748 | 1,51 $ |
| **AgentDB** | 75,8 % (47) | 79,0 % | **7.411** | **9.777** | 2,9 | **2.518** | **0,64 $** |

- **Acierto:** es el mismo en los tres brazos. DBHub y AgentDB resuelven 46
  tareas en común, 2 solo DBHub y 1 solo AgentDB.
- **Resúmenes compactos:** AgentDB devolvió 35 resultados como resumen compacto
  con `rN`, porque no cabían en el JSON de 4.000 caracteres, y el acierto no
  bajó.
- **Tamaño de lo devuelto:** como máximo 6.126 caracteres de herramientas en una
  tarea. DBHub supera los 20.000 caracteres en 17 de 62 ejecuciones, y el
  ingenuo en 28.
- **Tokens:** AgentDB gasta 0,44 de los de DBHub por tarea y 0,33 de los del
  ingenuo.

La ventaja relativa frente a DBHub es la misma que en las tareas normales
(0,43). Los resultados grandes no la amplían, porque el agente pocas veces
necesita leer todas las filas: entrega la consulta y no su resultado. Las
herramientas de AgentDB sí mantienen acotado el peor caso.

**Dónde quedan los tokens** (Sonnet, 151 tareas no vistas). Una tarea resuelta
en 2 pasos cuesta unos 3.700 tokens de entrada con cualquiera de los dos
brazos. Unos 1.700 por petición son fijos: el contexto de Claude Code más las
definiciones de las herramientas. Con el mismo número de pasos, AgentDB y DBHub
gastan casi lo mismo (3 pasos: 6.441 frente a 6.077 de mediana). El ahorro de
AgentDB viene de necesitar menos pasos (3,0 frente a 4,1; el 80 % de sus tareas
terminan en 3) y de que el peor caso queda acotado. Reducir aún más la salida de
`find` apenas cambiaría el total; lo que queda es el coste fijo por petición. De
ese coste, la herramienta `note` supone unos 120 tokens; se puede quitar con
`AGENTDB_TOOLS=find,query` si no se usan notas.

**Estado.** En BIRD, AgentDB gasta entre 2,3 y 2,7 veces menos tokens que DBHub:
- Con Haiku, el acierto es igual.
- Con Sonnet, AgentDB queda unos 4 puntos por debajo en el conjunto general
  (por ambigüedades de la referencia) e igual en el conjunto C.

Para seguir mejorando hace falta otro tipo de prueba:
- Un esquema que el modelo no conozca (BIRD es público).
- Tareas de varias consultas en las que las notas y los resultados guardados
  aporten valor.
- La medición por API con clave propia, para tener la cuenta exacta de tokens.

### Esquema no conocido: base sintética `synth` (2026-12-23)

BIRD es público y el modelo probablemente lo conoce. Para medir sin ese sesgo
se generó una base de logística de una empresa ficticia
(`python -m bench.synth.generate`; datos deterministas, semilla fija):

- 32 tablas y unas 770.000 filas.
- Nombres abreviados de estilo heredado (`shp_hdr`, `itm`, `cust`, `pmt`) y una
  columna con mayúsculas (`"IsActive"`).
- Códigos que se explican en tablas de referencia (`stat_cd` → `shp_stat`,
  `reason_cd` → `rsn_ref`, regiones).
- La mayoría de los joins sin declarar.
- Tablas de distracción: una copia antigua y desfasada de los envíos
  (`shp_hdr_bak_2023`), auditoría (150.000 filas), turnos y KPIs diarios.

Hay 51 tareas (`python -m bench.synth.tasks`): 12 simples, 18 moderadas y 21
difíciles. Las preguntas usan el lenguaje del negocio ("products",
"shipments"), no los nombres de las tablas, y dicen qué columnas devolver, para
que haya una sola interpretación. El script comprueba que ninguna referencia
devuelve vacío ni tiene empates en un `LIMIT`. Se escribieron antes de ejecutar
ningún brazo.

**Cobertura de `find` sin modelo: 37 %** (19 de 51), frente al 89 % en BIRD. La
búsqueda es léxica: "products" no se parece a `itm`, "shipments" a `shp_hdr` ni
"employee" a `emp`. En BIRD los nombres de tabla y columna son casi palabras de
la pregunta, y eso ocultaba esta debilidad.

**Línea base con Sonnet 5.5** (2 repeticiones, 102 ejecuciones por brazo,
AgentDB sin cambios):

| Brazo | Acierto | Tokens/tarea | Tokens/resuelta | Pasos | Caracteres devueltos/tarea | Coste |
|---|---|---|---|---|---|---|
| DBHub | 96,1 % (98) | 15.924 | 16.574 | 5,2 | 8.022 | 1,99 $ |
| AgentDB v5 | 96,1 % (98) | 8.806 | 9.166 | 4,0 | 1.547 | 0,97 $ |

- **Acierto:** sin ambigüedades en la referencia, los dos brazos aciertan lo
  mismo. Los fallos son de interpretación: "work as supervisors" entendido como
  empleados actuales, o "delivered by" como un filtro de estado.
- **Tokens:** el ahorro de AgentDB es menor que en BIRD (0,55 frente a 0,43),
  porque `find` no encuentra las tablas a la primera. Hace 1,8 llamadas a
  `find` por tarea, frente a una en BIRD.

**Cambios en `find` (v6):** se probaron sobre una copia, sin tocar el código
mientras se medía la línea base.

- **Abreviaturas:** una palabra de la intención coincide con un nombre
  abreviado si este es su prefijo (`cust` → customer) o si sus letras aparecen
  en orden con la misma inicial (`shp` → shipment, `pmt` → payment), en
  abreviaturas de 3 a 5 letras. Puntúa menos que una coincidencia exacta.
- **Joins deducidos:**
  - La clave primaria gana a las columnas que solo son únicas: `inv.shp_id` →
    `shp_hdr`, aunque `cust_feedback.shp_id` también sea única.
  - Un nombre específico (5 letras o más, apuntando a una clave primaria) puede
    unir grupos que ya tienen joins declarados.
  - Prefijo de rol: `orig_site_id` → `site_mst.site_id`.
  - Las columnas de una clave compuesta también pueden apuntar a otra tabla
    (tablas puente como `stk_lvl`).
- **Resultado:** en `synth` los joins deducidos pasan de 23 a 36, todos
  correctos. En BIRD siguen siendo los mismos 16.

Cobertura de `find` sin modelo:

| Conjunto | v5 | v6 |
|---|---|---|
| synth (51) | 37 % | 76 % |
| BIRD, muestra de ajuste | 89 % | 89 % |
| BIRD, no vista | 89 % | 93 % |

En BIRD `find` devuelve un 1 % más de caracteres; en `synth`, un 37 % más
(muestra más tablas, ahora las correctas).

Los cambios se diseñaron mirando los fallos de `synth`. Por eso se escribió un
segundo conjunto de 30 tareas (`synth_b.jsonl`, ids 9101–9130) que solo sirve
para confirmar.

**Resultados de v6** (Sonnet 5.5, 2 repeticiones por brazo):

| Conjunto | Brazo | Acierto | Tokens/tarea | Pasos | `find` por tarea | Cobertura sin modelo | Coste |
|---|---|---|---|---|---|---|---|
| synth (ajuste) | DBHub | 96,1 % | 15.924 | 5,2 | — | — | 1,99 $ |
| synth (ajuste) | AgentDB v5 | 96,1 % | 8.806 | 4,0 | 1,8 | 37 % | 0,97 $ |
| synth (ajuste) | AgentDB v6 | 98,0 % | 7.522 | 3,25 | 1,2 | 76 % | 0,86 $ |
| synth_b (confirmación) | DBHub | 100 % | 15.744 | 4,75 | — | — | 1,07 $ |
| synth_b (confirmación) | AgentDB v5 | 96,7 % | 9.110 | 4,0 | 1,8 | 33 % | 0,54 $ |
| synth_b (confirmación) | **AgentDB v6** | **100 %** | **7.297** | 3,2 | 1,0 | 83 % | 0,50 $ |

En el conjunto de confirmación, v6 gasta un 20 % menos de tokens que v5 y
necesita casi siempre una sola llamada a `find`. Frente a DBHub gasta 0,46 de los
tokens con el mismo acierto. Es el mismo ratio que en BIRD (0,43), así que el
ahorro no dependía de que el modelo conociera el esquema.

La medición de v5 en `synth_b` se hizo con una copia del repositorio en el commit
anterior (`git worktree`), para no mezclar versiones.

### Memoria entre sesiones con `note` (2026-12-23)

Hasta ahora ningún agente había llamado a `note`. Para darle ocasión, se probó
la memoria entre sesiones con el brazo `agentdb_mem`:

- Notas persistentes en un fichero, con la opción `--notes` de `bench.run`.
- Una tarea detrás de otra, para que el fichero no se pise.
- Con fichero, la descripción de `note` pide guardar antes de responder lo que
  costó descubrir (el significado de un código, una tabla desfasada, un join
  poco obvio).

El protocolo: 51 tareas de `synth` para acumular notas y después 30 de
`synth_b` (2 repeticiones) usándolas.

| Intento | Llamadas a `note` | Acierto | Tokens/tarea |
|---|---|---|---|
| Solo la descripción de `note` (calentamiento, 51) | 0 | 96,1 % | — |
| Además, un recordatorio al final de cada `find` (calentamiento, 51) | 0 | 100 % | 7.741 |
| Ídem, en `synth_b` (60) | 0 | 100 % | 7.515 |

Sonnet no guardó ninguna nota en 162 tareas, ni con la descripción ni con el
recordatorio dentro de la salida de la herramienta. Con un sistema que pide una
sola consulta como respuesta, el modelo no usa una memoria voluntaria. Escribir
notas es trabajo para después y no le ayuda en la tarea actual.

Consecuencias:

- La memoria escrita por el agente no aporta nada en este uso. Si se quiere
  memoria, tendrá que ser automática (que el servidor aprenda de las consultas
  que funcionan) o pedida por la aplicación que integra al agente en su propio
  prompt.
- Las notas escritas por personas (un fichero `AGENTDB_NOTES` preparado por
  quien administra la base) siguen apareciendo en `find`, y eso no necesita la
  herramienta.
- Exponer `note` cuesta unos 120 tokens en cada petición.

**Sin `note`** (`agentdb_lean`, `synth_b`, 2 repeticiones): 100 % de acierto,
6.906 tokens por tarea frente a 7.297 con `note` (−5 %). La entrada baja 392
tokens por tarea, unos 120 por petición. **Decisión:** por defecto solo se
exponen `find` y `query` (`AGENTDB_TOOLS=find,query,note` para tener las tres).
Frente a DBHub en `synth_b`, 6.906 frente a 15.744: 0,44.

El recordatorio en `find` se retiró, porque no tuvo efecto.

### v7: tablas de referencia diminutas y Haiku en `synth` (2026-12-23)

`find` muestra enteras las tablas de hasta 30 filas y 4 columnas, y su contenido
cuenta en la búsqueda: `all rows: 'NEW'=New; ...; 'CNX'=Cancelled`. Así
"cancelled" encuentra `shp_stat`, y el agente no necesita otra consulta para
saber qué significa un código.

| Cobertura sin modelo | v6 | v7 |
|---|---|---|
| synth | 76 % | 86 % |
| synth_b | 83 % | 90 % |
| BIRD (ajuste / no vista) | 89 % / 91 % | 89 % / 91 % |

Las cifras de cobertura de BIRD varían unas 3 tareas entre ejecuciones: la
búsqueda de valores tiene un límite de tiempo. Para comparar versiones hay que
medirlas una detrás de otra y mirar las tareas que cambian.

Con modelo (2 repeticiones):

| Conjunto | Modelo | Brazo | Acierto | Tokens/tarea | Pasos |
|---|---|---|---|---|---|
| synth | Sonnet | AgentDB v7 | 95,1 % | 6.838 | 3,2 |
| synth_b | Sonnet | AgentDB v7 | 100 % | 6.681 | 3,1 |
| synth_b | Haiku | DBHub | 100 % | 22.758 | 5,9 |
| synth_b | Haiku | **AgentDB v7** | **100 %** | **7.264** | 3,1 |

- **Haiku:** con el esquema desconocido acierta todo con los dos brazos, y
  AgentDB gasta 0,32 de los tokens de DBHub (3,1 veces menos). DBHub con Haiku
  explora mucho más: 3,3 búsquedas de objetos por tarea.
- **Fallo nuevo de v7 en `synth` (tarea 9035):** "returned units" coincidió con
  el valor `'Returned'` de `shp_stat`, y la tabla `returns_rma` quedó fuera,
  porque "returned" no se relacionaba con "returns".
- **Corrección en v8:** una palabra con la misma raíz que una palabra del nombre
  de una tabla cuenta como coincidencia con ese nombre. Solo en nombres de
  tabla: aplicada también a columnas metía ruido ("playing" → las columnas
  `home_player_*` de `match`).

### v8: sin resultados guardados por defecto (2026-12-23)

En las 1.609 llamadas a `query` con traza, el servidor devolvió 153 resúmenes
con `rN` y el agente no volvió a consultar ninguno. Los resultados guardados
quedan desactivados por defecto (`AGENTDB_SAVED_RESULTS=1` los activa; brazo
`agentdb_saved`). Los resultados grandes siguen llegando como filas de muestra
dentro del presupuesto más un resumen por columna. La descripción de `query`
queda más corta y ya no menciona SQLite.

Resultados de v8 con Sonnet 5.5:

| Conjunto | Acierto | Tokens/tarea | Pasos | Antes (versión, acierto, tokens) |
|---|---|---|---|---|
| synth (2 rep.) | 96,1 % | 6.873 | 3,1 | v6: 98,0 %, 7.522 |
| synth_b (2 rep.) | 100 % | 6.541 | 3,0 | v6 con note: 100 %, 7.297 |
| BIRD no vista (1 rep.) | 61,6 % (93) | 7.187 | 3,2 | v4/v5: 95–99 resueltas, 7.335–7.489 |
| BIRD conjunto C (2 rep.) | 69,4 % (43) | 7.608 | 3,1 | v3: 75,8 % (47), 7.411 |

- **`synth_b`, el conjunto de confirmación:** v8 es la mejor versión. Acierta
  todo y gasta 0,42 de los tokens de DBHub (15.744).
- **BIRD:** el acierto queda en el extremo bajo de lo observado. Se revisaron
  una a una las tareas que cambian:
  - Muestra no vista: v8 pierde 6 tareas que antes salían al menos 3 de 4
    veces y gana 2.
  - Conjunto C: pierde 4 y gana 1.
  - Todas son de interpretación (`name` en vez de `id`, `COUNT(DISTINCT)`,
    "> 2" en vez de "≥ 2", `t.*`), con las tablas correctas a la vista.
  - En la 529, la respuesta nueva es más correcta que la de referencia.
  - No se ve una causa en las herramientas. Con una ejecución, ±3 tareas son
    ruido habitual en BIRD.
- **Resultados grandes sin `rN`:** el peor caso de caracteres devueltos sube un
  poco en el conjunto C (7.672 frente a 6.126 por tarea), dentro del presupuesto.

Estado de AgentDB tras v8, con Sonnet:

| Prueba | Acierto | Tokens frente a DBHub |
|---|---|---|
| synth_b (esquema desconocido) | Igual (100 %) | 0,42 |
| BIRD no vista | 3–7 puntos por debajo, por ambigüedades de la referencia | ≈0,43 |

Con Haiku, en `synth_b`, el acierto es igual y gasta 0,32 de los tokens de DBHub.

### Carga sobre la base de datos (2026-12-24)

`python -m bench.dbload <informe>` repite contra la base, en orden, las
llamadas a herramientas que hicieron los agentes en una ejecución (su traza).
Mide con `pg_stat_statements` (activado en `docker-compose.yml`) solo lo que
hace el usuario de solo lectura de los conectores:

- sentencias;
- tiempo de ejecución en Postgres;
- filas;
- bloques leídos.

Mide también la latencia de cada herramienta y el arranque.

Primera medición (v8), por tarea:

| Conjunto | Brazo | Sentencias | Tiempo en Postgres | Bloques (de disco) | Latencia p95 de la exploración |
|---|---|---|---|---|---|
| synth_b | DBHub | 45,9 | 30 ms | 7.087 (0) | 336 ms (`search_objects`) |
| synth_b | AgentDB v8 | 3,0 | 50 ms | 558 (1) | 215 ms (`find`) |
| BIRD no vista | DBHub | 41,4 | 30 ms | 10.316 (1.942) | 582 ms |
| BIRD no vista | AgentDB v8 | 2,6 | 250 ms | 5.290 (4.148) | 2.039 ms |
| BIRD conjunto C | DBHub | 39,0 | 32 ms | 12.165 (2.323) | 576 ms |
| BIRD conjunto C | AgentDB v8 | 2,5 | 561 ms | 45.860 (35.942) | 1.648 ms |

- **DBHub:** explora el esquema con muchas consultas pequeñas al catálogo.
- **AgentDB:** hace pocas sentencias, pero `find` recorría tablas de hasta
  300.000 filas para localizar los valores literales, con 1,5 s por tabla.

**Cambios (v9):**

- **`find`:** un literal que ya está entre los valores frecuentes de `pg_stats`
  no se busca recorriendo la tabla. Los recorridos tienen un presupuesto total
  de 1 s por llamada.
- **`query`:** usa un cursor en el servidor y lee como mucho 10.000 filas. El
  resumen dice que describe solo esas filas ("use SQL aggregates for exact
  totals").
- **Descripción de `query`:** pide `LIMIT` cuando solo se quieren mirar filas.

Repitiendo exactamente las mismas llamadas:

| Conjunto | `find` en Postgres, antes → después | p95 de `find` | Tiempo en Postgres por tarea |
|---|---|---|---|
| synth_b | 2,5 s → 1,9 s | 215 → 193 ms | 50 → 42 ms |
| BIRD no vista | 34,6 s → 10,2 s | 2.039 → 1.029 ms | 250 → 94 ms |
| BIRD conjunto C | 20,0 s → 6,9 s | 1.648 → 880 ms | 561 → 365 ms |

La cobertura de `find` no cambia: synth 86 %, synth_b 90 %, BIRD 90 % y 91 %.

**`query` no añade carga.** Las mismas 57 consultas del conjunto C cuestan en
Postgres 15,6 s con AgentDB y 15,1 s con DBHub. El cursor en el servidor no
ahorra en ellas, porque son agregaciones u ordenaciones sobre tablas de un
millón de filas que Postgres ejecuta enteras de todos modos.

**Un efecto sobre el agente:** con AgentDB los agentes ponen menos `LIMIT`. Como
saben que el resultado llegará resumido, lanzan la consulta completa para
mirarla:

| Conjunto | Consultas con `LIMIT`, AgentDB v8 | DBHub |
|---|---|---|
| BIRD conjunto C | 5 % | 22 % |
| BIRD no vista | 17 % | 23 % |

Con la frase sobre `LIMIT` en la descripción (v9), la muestra no vista sube al
22 % y el conjunto C sigue en el 5 %. Por eso, en el conjunto C, AgentDB pone
más carga que DBHub (≈400 frente a 32 ms por tarea), aunque cada consulta cueste
lo mismo con los dos.

Resultados de v9 con Sonnet:

| Conjunto | Acierto | Tokens/tarea | Postgres por tarea |
|---|---|---|---|
| BIRD no vista | 63,6 % (96) | 7.367 | 110 ms |
| BIRD conjunto C | 66,1 % (41) | 8.088 | 426 ms |

En el conjunto C, AgentDB ha resuelto 47, 43 y 41 en tres versiones seguidas.
Las tareas perdidas (340 y 397, de 25.061 y 11.446 filas) reciben la misma
salida de `find` en todas las versiones. El agente decide desde su primera
consulta devolver `name` en vez de `id`, o filtrar `IS NOT NULL`, antes de ver
ningún resultado. Parece variación del modelo con 31 tareas, pero no se
descarta un efecto de la descripción de `query`.

**Conclusión:** ninguno de los dos conectores ralentiza Postgres de forma
apreciable. Son decenas o pocos cientos de milisegundos por tarea, frente a
varios segundos del modelo por paso. AgentDB envía 5–15 veces menos sentencias,
pero su búsqueda de valores lee datos reales y sus agentes acotan menos las
consultas grandes.

### Eficiencia de las consultas: R-VES de BIRD (2026-12-24)

`python -m bench.ves <informe>` reproduce el R-VES oficial de BIRD Mini-Dev
(`evaluation/evaluation_ves.py` de bird-bench/mini_dev):

1. Solo puntúan las consultas correctas por igualdad exacta de filas.
2. Se promedia tiempo_ref / tiempo_pred en ejecuciones repetidas (con conexión),
   sin los valores a más de 3 desviaciones.
3. Recompensa por tramos: 1,25 / 1 / 0,75 / 0,5 / 0,25.
4. R-VES = media de √recompensa × 100.

Diferencias con el original: 10 repeticiones en vez de 100, en serie.

| Conjunto | Brazo | R-VES | EX estricta | R-VES / EX | Ratio mediano de tiempo | Consultas correctas 2 veces más lentas |
|---|---|---|---|---|---|---|
| BIRD no vista | DBHub (2 ejecuciones) | 59,0 / 59,4 | 62,9 % / 62,9 % | 0,94 | 1,01 | 1 |
| BIRD no vista | AgentDB v8 | 53,5 | 56,3 % | 0,95 | 1,01 | 0 |
| BIRD no vista | AgentDB v9 | 55,7 | 58,9 % | 0,95 | 1,02 | 0 |
| BIRD conjunto C | DBHub | 71,1 | 77,4 % | 0,92 | 0,99 | 2 |
| BIRD conjunto C | AgentDB v8 / v9 | 64,8 / 61,8 | 69,4 % / 66,1 % | 0,93 | 1,00 | 0 |
| synth_b | DBHub | 94,0 | 100 % | 0,94 | 1,01 | 0 |
| synth_b | AgentDB v8 | 94,4 | 100 % | 0,94 | 1,01 | 0 |

- **Eficiencia de las consultas correctas:** es la misma con los dos
  conectores. El ratio mediano ronda 1,0 y R-VES / EX es 0,92–0,95 en todos los
  casos.
- **Consultas lentas:** AgentDB no produjo ninguna consulta correcta mucho más
  lenta que la referencia; DBHub produjo 3.
- **Diferencias de R-VES:** salen enteras de las diferencias de acierto.
- **Ruido de la medida:** cada ejecución incluye abrir la conexión, así que en
  consultas rápidas el ratio ronda 1 por ruido. Por eso el techo práctico es
  ≈94 y no 100.

Como referencia, el repositorio de Mini-Dev publica R-VES en PostgreSQL de
12–22 para modelos abiertos pequeños con un prompt de una sola consulta. No es
comparable directamente: aquí se junta todo en una base de 75 tablas, el agente
puede explorar, y se usan modelos actuales.

## 4. Orden de trabajo

1. **Harness y línea base.** Cargar BIRD en Postgres, bucle de agente, medir el
   conector genérico. Se hace primero: sin esos números no hay objetivo.
2. **`query`** con presupuesto y resultados guardados.
3. **`find`** con catálogo e introspección.
4. Errores accionables y **`note`**.
5. Ablaciones e informe.

```
agentdb/        servidor MCP (catalog.py, results.py, tools.py, server.py)
bench/          harness, carga de datos, tareas del conjunto C
bench/reports/  resultados por ejecución
```

## 5. Riesgos del diseño

- **La línea base puede ser ya eficiente en esquemas pequeños.** Por eso el
  criterio se aplica al conjunto B.
- **El conjunto B es sintético.** Fusionar BD no reproduce un esquema
  empresarial real; habrá que validar después con uno de verdad.
- **Las respuestas de referencia de BIRD tienen errores conocidos.** Afecta
  por igual a todos los brazos, pero añade ruido a la tasa de acierto.
- **`note` puede guardar conclusiones erróneas** que contaminen sesiones
  futuras. En el MVP las notas se muestran marcadas como tales y se pueden borrar.

### Clasificación de los fallos (2026-12-24)

Revisé a mano los 66 fallos de AgentDB v9: 55 de la muestra no vista y 11 del
conjunto C. Para cada uno comparé la pregunta, la pista (evidence), la consulta
de referencia, la del agente y los resultados de las dos. Es un criterio mío,
no una anotación independiente.

| Tipo | No vista | Conjunto C | Total |
|---|---|---|---|
| Referencia errónea: la consulta del agente responde mejor a la pregunta | 29 | 1 | 30 (45 %) |
| Pregunta ambigua: la del agente es una lectura razonable, pero distinta | 22 | 6 | 28 (42 %) |
| Error real del agente | 4 | 4 | 8 (12 %) |

- **Referencias erróneas.** Las más frecuentes son:
  - cuentan filas cuando la pregunta pide pacientes, clientes o pilotos
    (1080, 1169, 1256, 1302, 1490, 1525, 963);
  - tienen errores de precedencia de `OR` (234, 1265);
  - ordenan texto como si fuera número (879);
  - usan otra columna que la que nombra la pregunta (26, 710, 694);
  - devuelven algo distinto de lo pedido (129, 1322, 1482, 989).

  DBHub falla casi todas, porque no se pueden acertar sin repetir el error de
  la referencia.
- **Ambiguas (28):**
  - forma del resultado, 13: nombre o id, columnas de más, una fila por empate
    o todas, suma o filas sueltas, JOIN interno o externo;
  - definición de la métrica, 7: sobre qué se hace la media, filas o entidades;
  - qué columna o tabla, 8: `patient.diagnosis` o `examination.diagnosis`,
    `fundingtype` o `"Charter Funding Type"`, `"School Code"` o `cdscode`,
    `constructorresults` o `constructorstandings`.
- **Errores reales (8):**
  - duplicados por un JOIN (201);
  - `ORDER BY ... DESC` con `NULL` primero (726);
  - `MIN` sobre una columna de texto con cadenas vacías (930);
  - media sobre todos los años en vez de 2012 (1036);
  - filtros que nadie pidió (`IS NOT NULL` en 397 y 27);
  - preguntas malinterpretadas (83, 1011).

Contando como acierto las tareas con referencia errónea, la muestra no vista
pasaría del 63,6 % al 82,8 %. Los errores claros del agente son el 2,6 %. El
14,6 % restante son preguntas que admiten más de una respuesta. Ese es el
margen que puede reducir un sistema: preguntando, declarando la interpretación
o con definiciones certificadas.

### Aviso de ambigüedad en find (v10)

`find` añade una línea cuando un concepto de la intención aparece como columna
en dos o más de las tablas mostradas:

```
same concept in several tables (values may differ; use the one the question means and say which you used): examination.diagnosis vs patient.diagnosis
```

El aviso no cuenta:

- las claves de join, que son el mismo dato;
- las columnas que acaban en `id`;
- nombres genéricos que en cada tabla significan otra cosa (`date`, `time`,
  `type`, `text`, `amount`, `score`...).

Una primera versión saltaba en el 37 % de las búsquedas; esta salta en el
10 % de las de BIRD y en ninguna de `synth_b`.

Resultados con Sonnet, comparados con v9:

| Conjunto | v9 | v10 (con aviso) | Tokens/tarea v10 |
|---|---|---|---|
| BIRD no vista | 63,6 % (96) | 61,6 % (93) | 7.115 |
| BIRD conjunto C | 66,1 % | 64,5 % (20/31) | 7.720 |

**El aviso no cambia ninguna respuesta.** Saltó en 17 tareas de la muestra no
vista y en 1 del conjunto C. En las 18, el agente acertó o falló igual que en
v9. En las ambiguas (25, 1166, 1175, 1255) eligió las mismas columnas que
antes.

Las tareas que cambian entre v9 y v10 son otras, sin aviso, y salen en los dos
sentidos:

- ganadas: 1135, 1141, 1490 y 340;
- perdidas: 11, 397, 959, 1068, 1147, 1381 y 964.

Es la variación normal entre ejecuciones.

**Era lo esperable.** Cuando la pregunta no dice qué columna quiere, avisar no
le da al agente información para elegir mejor. Y en el benchmark no hay nadie a
quien preguntar. El aviso cuesta unos 40 tokens en el 10 % de las búsquedas.

Se queda activado por su valor en uso real: hace visible la ambigüedad para
que el agente pueda declarar qué ha supuesto. Esto no se ha medido, porque el
benchmark solo puntúa la consulta final, no el texto de la respuesta.

**Dato aparte, con Opus 5.5.** Por error, una ejecución de v10 se lanzó con
Opus 5.5 en vez de Sonnet. Sacó:

- 76,2 % (115) en la muestra no vista, con 6.600 tokens de entrada por tarea;
- 93,5 % (29/31) en el conjunto C.

Con Sonnet son 61–64 %. No hay ejecución de DBHub con Opus para comparar, pero
el modelo influye mucho más en el acierto que el conector.

### Fable 5.2 (2026-12-31)

AgentDB v10 y DBHub con `claude-fable-5-2`, ejecutado con Claude Code CLI y
esfuerzo medio:

| Conjunto | Brazo | Acierto | Estricta | Tokens/tarea | Pasos | Coste |
|---|---|---|---|---|---|---|
| BIRD no vista (151) | AgentDB | 73,5 % (111) | 104 | 4.820 | 2,28 | 5,92 $ |
| BIRD no vista (151) | DBHub | 69,5 % (105) | 94 | 13.233 | 3,52 | 15,04 $ |
| BIRD conjunto C (31) | AgentDB | 87,1 % (27) | 27 | 4.832 | 2,23 | 1,20 $ |
| BIRD conjunto C (31) | DBHub | 87,1 % (27) | 27 | 11.798 | 3,42 | 2,89 $ |

- **Tokens:** AgentDB gasta entre 0,36 y 0,41 de los tokens de DBHub y 0,40 del
  coste.
- **Acierto:** con Fable, AgentDB empata en el conjunto C y supera a DBHub en la
  muestra no vista. Son 8 tareas que solo resuelve AgentDB frente a 2 que solo
  resuelve DBHub. Con 10 tareas distintas, la diferencia apunta a favor pero no
  es concluyente (p ≈ 0,11 con la prueba binomial exacta).
- **Comparación con Sonnet:** con Sonnet, DBHub sacaba unos 5 puntos más que
  AgentDB en la muestra no vista. Con un modelo más capaz la diferencia
  desaparece. El resumen compacto de `find` basta para un modelo mejor, que
  necesita explorar menos.

### Opus 5.5: AgentDB frente a DBHub (2026-12-31)

AgentDB v10 (ejecución del 24) frente a DBHub (ejecución del 31), los dos con
`claude-opus-5-5`, Claude Code CLI y esfuerzo medio:

| Conjunto | Brazo | Acierto | Estricta | Tokens/tarea | Pasos | Coste |
|---|---|---|---|---|---|---|
| BIRD no vista (151) | AgentDB | 76,2 % (115) | 101 | 7.146 | 3,03 | 4,10 $ |
| BIRD no vista (151) | DBHub | 77,5 % (117) | 105 | 15.843 | 3,60 | 7,87 $ |
| BIRD conjunto C (31) | AgentDB | 93,5 % (29) | 29 | 7.643 | 2,94 | 0,95 $ |
| BIRD conjunto C (31) | DBHub | 93,5 % (29) | 29 | 15.362 | 3,58 | 1,63 $ |

- **Acierto prácticamente igual.** En la muestra no vista, DBHub resuelve 2
  tareas que AgentDB no; AgentDB no resuelve ninguna que DBHub no resuelva. En
  el conjunto C hay una tarea distinta en cada sentido.
- **Tokens y coste:** AgentDB gasta 0,45–0,50 de los tokens y 0,52–0,58 del
  coste de DBHub.

Resumen por modelo, muestra no vista de BIRD (acierto, tokens/tarea):

| Modelo | AgentDB | DBHub |
|---|---|---|
| Sonnet 5.5 | 61,6–63,6 %, ≈7.300 | 68,9 %, ≈17.000 |
| Fable 5.2 | 73,5 %, 4.820 | 69,5 %, 13.233 |
| Opus 5.5 | 76,2 %, 7.146 | 77,5 %, 15.843 |

Con los modelos más capaces la diferencia de acierto entre conectores
desaparece. AgentDB mantiene el ahorro de tokens con todos los modelos.

## OpenAI Codex (gpt-5.6-luna): AgentDB frente a DBHub

Para ver si el resultado depende de Claude, se añadió un tercer modo al banco,
`--runner codex` (`bench/codex_agent.py`): Codex CLI 0.150 en modo `exec --json`
con la sesión de ChatGPT del usuario. Se desactivan el shell y el resto de
herramientas propias, se ignora `~/.codex/config.toml`, las instrucciones base se
sustituyen por el mismo prompt corto del modo `cli` y el servidor MCP del brazo
se pasa con `-c mcp_servers.arm.*` (aprobación automática de herramientas).
Esfuerzo de razonamiento `medium`. Codex no informa de coste ni de número de
peticiones al modelo: `pasos` = llamadas a herramientas + 1.

Una primera tanda con 6 procesos a la vez se descartó: el plan de ChatGPT
respondió 429 en el 70 % de las tareas (guardada en `bench/reports/_codex_429/`).
Se repitió en serie (concurrencia 1, con reintento ante 429, que no hizo falta).

| Conjunto | Brazo | Acierto | Estricto | Tokens/tarea | Llamadas | Chars de resultados | s/tarea |
|---|---|---|---|---|---|---|---|
| Holdout (151) | AgentDB | **58,9 %** (89) | 77 | **21.104** | 2,38 | 3.360 | 21 |
| Holdout (151) | DBHub | 55,0 % (83) | 71 | 50.636 | 4,99 | 61.546 | 32 |
| Conjunto C (31) | AgentDB | **67,7 %** (21) | 21 | **24.442** | 2,61 | 6.680 | 22 |
| Conjunto C (31) | DBHub | 54,8 % (17) | 17 | 59.595 | 5,48 | 170.208 | 32 |

Informes: `20270101-102548_agentdb_codex`, `20270101-111905_dbhub_codex`,
`20270101-123858_agentdb_codex`, `20270101-125038_dbhub_codex`.

- Holdout: 10 tareas solo las resuelve AgentDB y 4 solo DBHub (p≈0,18);
  conjunto C: 4 frente a 0 (p≈0,13). Ninguna diferencia es significativa por
  sí sola, pero las dos van en la misma dirección.
- AgentDB usa 0,41 de los tokens de DBHub, la mitad de llamadas, y tarda un
  tercio menos. Los resultados de DBHub ocupan 18–25 veces más caracteres.
- Los tokens absolutos no son comparables con los de Claude: otro tokenizador
  y unos 5.000 tokens fijos de Codex por petición (sus instrucciones y
  herramientas internas, p. ej. `list_mcp_resources`), que pesan más en el brazo
  con más llamadas. El 70–76 % de la entrada se lee de caché.
- El acierto de gpt-5.6-luna queda por debajo de Sonnet 5.5, en parte porque
  el prompt corto sustituye al de Codex, que no está pensado para SQL; no se
  ajustó nada para Codex.

Conclusión: con un agente y un modelo de otro proveedor, AgentDB mantiene el
ahorro (≈60 % menos tokens) y además acierta algo más que DBHub.

## Varios esquemas, vistas y escala (2027-01-01)

**Varios esquemas.** El catálogo lee ahora todos los esquemas que el rol puede
usar (o los de `SQLSHERPA_SCHEMAS`) desde `pg_catalog`, en vez de solo `public`
desde `information_schema`. Incluye vistas, vistas materializadas, tablas
externas y tablas particionadas (una vez, con las filas de sus particiones; las
particiones no aparecen). Las tablas del esquema por defecto (el primero de
`search_path`) se muestran sin prefijo y las demás como `esquema.tabla`; las
consultas internas usan siempre el nombre cualificado. Un nombre sin esquema
que existe en varios esquemas puntúa en todas. Con un solo esquema el catálogo
es idéntico al anterior en `bird` y `synth` (comparado campo a campo).

**Tests.** `tests/` (pytest, 14 tests) crea `sherpa_test` con varios esquemas,
vista, vista materializada, tabla particionada, FK entre esquemas, join sin
declarar y la misma tabla en dos esquemas. Se ejecutan en GitHub Actions.

**Base grande.** `bench/scale.py` crea `bird_scale`: BIRD en `public` más 470
tablas y vistas de distracción en 10 esquemas (545 en total), con variantes
`_hist`, `_stg`, `_bak`... y nombres que chocan con los de BIRD
(`crm.customers`, `support.posts`, `education.schools`, `sports.league`).

Dos problemas que solo aparecieron a esta escala, corregidos:

- La deducción de joins comparaba cada columna con cada clave: 12,8 millones de
  comparaciones y 21,7 s de arranque. Con índices por nombre y por forma
  (`tabla` + `clave`) arranca en 2,4 s (BIRD: 1,1 s), con el mismo resultado.
- `public.match.league_id` coincidía con `sports.league.league_id` (clave
  primaria con el mismo nombre), que tapaba el join bueno `league.id` y luego no
  pasaba la comprobación de valores. Ahora se buscan primero candidatas del
  mismo esquema.

Cobertura de `find` sin modelo (todas las tablas de la referencia mostradas):

| Base | Holdout (151) | Conjunto C (31) | Caracteres de find |
|---|---|---|---|
| `bird` (75 tablas) | 90 % | 87 % | 1.526 |
| `bird_scale` (545) | 87 % | 87 % | 1.618 |

Las 7 tareas que pasan a fallar se deben sobre todo al cambio de pesos BM25
(palabras como *card* o *district* dejan de ser distintivas); solo en una `find`
muestra una tabla de distracción.

Agente (Claude Code, Sonnet 5.5, holdout, informes `20270101-141344_sqlsherpa_cli`
y `20270101-141343_dbhub_cli`):

| Base | Brazo | Acierto | Estricto | Tokens/tarea | Pasos | Chars de resultados | Coste |
|---|---|---|---|---|---|---|---|
| `bird` (75) | SQLSherpa | 61,6–63,6 % | | ≈7.300 | | | |
| `bird` (75) | DBHub | 68,9 % | | ≈17.000 | | | |
| `bird_scale` (545) | SQLSherpa | 64,2 % (97) | 90 | **7.376** | 3,10 | 1.907 | $1,88 |
| `bird_scale` (545) | DBHub | 64,9 % (98) | 90 | 24.119 | 4,93 | 14.760 | $5,31 |

- Con 7 veces más tablas SQLSherpa mantiene acierto y tokens; DBHub gasta un
  42 % más de tokens y pierde unos 4 puntos. La proporción de tokens pasa de
  0,43 a **0,31**.
- 4 tareas solo las resuelve SQLSherpa y 5 solo DBHub (p≈1): mismo acierto.
- Ninguno de los dos brazos usó una tabla de distracción en la consulta final.

## find determinista y cobertura a escala (2027-01-01)

**Determinismo.** La misma intención podía dar salidas distintas entre
ejecuciones (unas 120 líneas distintas de 2.700 en `synth`). Había dos causas:

- La búsqueda de valores tenía un presupuesto de 1 s de reloj: según la carga
  de la base se leían más o menos tablas. Ahora el presupuesto es de celdas
  (filas × columnas de texto × literales): 1,5 millones, calibrado en unas 1.400
  celdas/ms, es decir ~1 s como antes. Una tabla que no cabe se salta y se
  siguen leyendo las más pequeñas. El tiempo límite por sentencia sube de 1,5 s
  a 5 s y queda solo como protección ante una base lenta o cargada.
- Sumas de decimales recorriendo conjuntos (`set`), cuyo orden cambia con la
  semilla de hash de cada proceso, y ordenaciones sin desempate. Ahora se
  recorren en orden fijo y se desempata por nombre.

En serie, la salida de `find` en todas las tareas de `bird`, `synth` y
`bird_scale` es idéntica con semillas de hash distintas. Con 9 procesos a la
vez contra la misma base quedan 2 diferencias en ~6.000 líneas, por lecturas
que superan los 5 s. Hay un test que lo comprueba en tres procesos.

**Cobertura a escala.** En `bird_scale` la cobertura del holdout había bajado
del 90 al 87 %. Dos cambios:

- El idf se calcula por familias de tablas: `x`, `x_hist`, `x_bak_2023`,
  `v_x_summary`... del mismo esquema cuentan como un documento. Las copias no
  hacen que una palabra parezca menos distintiva.
- El bonus por escribir tal cual el nombre de una tabla o de una columna poco
  común era fijo (4,0), calibrado con 75 tablas. Con más tablas el idf crece y
  el bonus perdía peso frente a palabras sueltas (`cards` quedaba por debajo de
  `hero_power` en "How many cards have infinite power?"). Ahora es al menos el
  idf de una palabra que aparece en una sola familia (≈3,9 con 75 tablas, así
  que en BIRD sigue siendo 4,0).

Se probó también penalizar las variantes (×0,7 cuando existe la tabla base):
ganaba una tarea en `synth` y perdía otra en `synth_b`, así que se descartó.

| Cobertura de find | antes | ahora |
|---|---|---|
| `bird` holdout (151) | 136 | 136 |
| `bird` conjunto C (31) | 27 | 27 |
| `bird_scale` holdout (151) | 131 | **134** |
| `bird_scale` conjunto C (31) | 27 | 27 |
| `synth` (51) | 44 | 44 |
| `synth_b` (30) | 27 | **28** |

**README en inglés.** `README.md` pasa a estar en inglés (es lo que ve quien
llega al repositorio) y la versión en español queda en `README.es.md`.
