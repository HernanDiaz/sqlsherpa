# AgentDB

Capa de acceso a bases de datos pensada para agentes de IA. El diseño está en
[DESIGN.md](DESIGN.md).

## El servidor MCP (MVP)

```powershell
$env:AGENTDB_DSN = "postgresql://usuario:clave@host:5432/basededatos"
.\.venv\Scripts\python.exe -m agentdb.server
```

Dos herramientas por defecto, y una tercera opcional:

| Herramienta | Qué hace |
|---|---|
| `find(intent, budget=600)` | Devuelve solo las tablas y columnas relevantes para la intención, con los identificadores tal como hay que escribirlos, claves, joins, filas aproximadas y valores frecuentes. Además localiza en qué columnas aparecen los valores literales de la intención ("Fresno", `K-9`, `'EUR'`). Si la intención nombra una tabla, la describe entera. |
| `query(sql, budget=300, dry_run=false)` | Ejecuta en solo lectura. Si el resultado cabe en unos 4.000 caracteres lo devuelve completo en JSON; si no, filas de muestra dentro del presupuesto y un resumen por columna. Con `AGENTDB_SAVED_RESULTS=1` además guarda el resultado completo como `rN`, consultable con `SELECT ... FROM rN` (sintaxis SQLite). Los errores sugieren los nombres correctos. |
| `note(about, text)` | Opcional (`AGENTDB_TOOLS=find,query,note`). Guarda un dato sobre una tabla o columna, que aparece en los siguientes `find`. Se guarda en memoria del proceso o, si se define, en el fichero JSON de `AGENTDB_NOTES`. |

`AGENTDB_TOOLS` elige las herramientas expuestas (por defecto `find,query`). Las notas de `AGENTDB_NOTES` (por ejemplo, escritas por quien administra la base) aparecen en `find` aunque `note` no esté expuesta. `AGENTDB_RESULT_FORMAT=compact` usa siempre la tabla compacta; `AGENTDB_FIND_STYLE=rows` es la variante de `find` con filas de ejemplo.
Cada herramienta ocupa contexto en todas las peticiones del agente: unos 120
tokens en el caso de `note`. En las pruebas, los agentes no la usaron por su
cuenta.

El catálogo se construye con metadatos (`information_schema`, `pg_catalog`,
`pg_stats`). Donde faltan claves foráneas declaradas, deduce joins por nombre
(`uuid` → `cards.uuid`, `setCode` → `sets.code`, `country_id` → `country.id`) y
solo los acepta si al menos el 95 % de una muestra de 300 valores existe en la
tabla destino; `find` los marca como `(inferred)`. `find` elige tablas de un
solo grupo unible por joins.

La búsqueda de valores lee filas: un recorrido por tabla candidata, solo en
tablas de hasta 300.000 filas y con un límite de 1,5 segundos. Los presupuestos
se miden en tokens aproximados (caracteres / 3,5).

Para medir sin modelo (y sin coste) si `find` muestra todas las tablas que usa
la consulta de referencia:

```powershell
.\.venv\Scripts\python.exe -m bench.coverage bench/tasks/bird_sample150.jsonl -v
```

| Fichero | Función |
|---|---|
| `agentdb/catalog.py` | Introspección y búsqueda de tablas por intención |
| `agentdb/render.py` | Formato compacto de `find` y de los resultados |
| `agentdb/results.py` | Resultados guardados (`rN`) en SQLite en memoria |
| `agentdb/values.py` | Localiza en qué columnas aparecen los valores literales |
| `agentdb/server.py` | Herramientas MCP y errores accionables |

## Benchmark

## Preparar el entorno

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
docker compose up -d --wait
.\.venv\Scripts\python.exe -m bench.setup_db fixture
```

## Comprobar el harness (sin modelo, sin coste)

```powershell
.\.venv\Scripts\python.exe -m bench.selfcheck
```

## Ejecutar un brazo (llama al modelo, tiene coste)

Requiere credenciales de Anthropic: `ANTHROPIC_API_KEY` en `.env` (ver `.env.example`).

```powershell
.\.venv\Scripts\python.exe -m bench.run --arm naive --db fixture --tasks bench/fixtures/tasks.jsonl
```

Sin clave de API, con la sesión del CLI de Claude Code (`claude auth login`):

```powershell
.\.venv\Scripts\python.exe -m bench.run --runner cli --model claude-haiku-5-5 --arm dbhub --db bird --tasks bench/tasks/bird_sample150.jsonl --limit 10
```

En modo `cli` el agente entrega la consulta en un bloque ```sql en vez de con
`submit_sql`, y Claude Code añade unos 900 tokens de contexto propio por
petición, iguales en todos los brazos.

Con OpenAI Codex CLI y su sesión (`codex login`), sin clave de API:

```powershell
.\.venv\Scripts\python.exe -m bench.run --runner codex --model gpt-5.6-luna --arm agentdb --db bird --tasks bench/tasks/bird_large.jsonl
```

En modo `codex` se desactivan el shell y las demás herramientas de Codex, se
ignora `~/.codex/config.toml` y sus instrucciones base se sustituyen por el
mismo prompt corto; el servidor MCP del brazo se pasa con `-c mcp_servers.arm.*`.
Codex no tiene límite de turnos (se corta a los 600 s) y no informa del coste.

Los resultados quedan en `bench/reports/<fecha>_<brazo>_<modo>/` (`results.jsonl` y `summary.json`).
Los brazos se definen en `bench/arms.toml`. Para comparar dos ejecuciones:

```powershell
.\.venv\Scripts\python.exe -m bench.compare bench/reports/<dir_a> bench/reports/<dir_b>
```

## Datos de BIRD

```powershell
.\.venv\Scripts\python.exe -m bench.setup_db bird data/minidev/minidev/MINIDEV_postgresql/BIRD_dev.sql
.\.venv\Scripts\python.exe -m bench.prepare_tasks
```

`prepare_tasks` descarta las referencias que fallan o devuelven vacío y genera
`bench/tasks/bird_sample150.jsonl` (muestra estratificada, semilla fija).

## Carga sobre la base y eficiencia de las consultas

```powershell
.\.venv\Scripts\python.exe -m bench.dbload bench/reports/<dir>
.\.venv\Scripts\python.exe -m bench.ves bench/reports/<dir> --iterations 10
```

`dbload` repite las llamadas a herramientas de una ejecución y mide con
`pg_stat_statements` lo que cuestan en Postgres. `ves` calcula el R-VES de BIRD
Mini-Dev de las consultas finales.

## Base sintética (esquema desconocido)

```powershell
.\.venv\Scripts\python.exe -m bench.synth.generate
.\.venv\Scripts\python.exe -m bench.synth.tasks
```

Crea la base `synth`: logística ficticia con 32 tablas, nombres abreviados y
joins sin declarar. Las tareas quedan en `bench/tasks/synth.jsonl` (51, de
ajuste) y `bench/tasks/synth_b.jsonl` (30, solo para confirmar). Se ejecutan con
`--db synth`.

## Estructura

| Fichero | Función |
|---|---|
| `bench/run.py` | Ejecuta tareas × repeticiones y resume las métricas |
| `bench/agent.py` | Bucle de agente, igual para todos los brazos |
| `bench/mcp_client.py` | Arranca el servidor MCP de cada brazo |
| `bench/evaluate.py` | Compara el resultado con el de referencia |
| `bench/setup_db.py` | Carga las bases de datos y crea el rol de solo lectura |
| `bench/naive_server.py` | Conector ingenuo, línea base controlada |
| `bench/selfcheck.py` | Prueba de extremo a extremo con un modelo simulado |
