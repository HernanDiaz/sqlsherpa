# SQLSherpa

Servidor [MCP](https://modelcontextprotocol.io) que permite a un agente de IA
consultar una base de datos PostgreSQL gastando **menos de la mitad de tokens**
que un conector genérico, con un acierto parecido. El agente sigue escribiendo
el SQL; SQLSherpa le da el contexto justo para escribirlo bien y lo ejecuta en
solo lectura.

> **In English.** SQLSherpa is an MCP server for PostgreSQL built for AI agents.
> Instead of dumping the whole schema and returning rows as verbose JSON, it
> exposes two tools: `find` (only the tables and columns relevant to the
> question, with keys, inferred joins, value statistics and where literal values
> occur) and `query` (read-only execution with results trimmed to a token
> budget). On the BIRD Mini-Dev benchmark it used 36–50 % of the tokens of
> [DBHub](https://github.com/bytebase/dbhub) with four models from two vendors,
> at similar accuracy. Docs are in Spanish; the design log is in
> [DESIGN.md](DESIGN.md).

## Por qué

Un agente que consulta una base de datos con un conector genérico suele pedir
la lista de tablas, describir varias, equivocarse con un nombre de columna y
recibir los resultados en JSON con cada fila repetida. Todo eso entra en su
contexto y se paga en cada petición siguiente.

SQLSherpa reduce ese contexto:

- **`find`** busca por intención ("ventas por región en 2024") y devuelve solo
  las tablas relevantes, con los identificadores tal como hay que escribirlos,
  claves, joins (también los no declarados, verificados con una muestra),
  rangos, valores frecuentes y en qué columnas aparecen los valores literales
  de la pregunta ("Fresno", `'EUR'`). Si detecta el mismo concepto en varias
  tablas, lo avisa.
- **`query`** ejecuta en una transacción de solo lectura con tiempo límite. Los
  resultados pequeños vuelven completos; los grandes, resumidos dentro de un
  presupuesto. Los errores sugieren el nombre correcto.

## Resultados

Muestra no vista de BIRD Mini-Dev en PostgreSQL (151 preguntas, 11 bases,
75 tablas). Mismo agente, mismo prompt y mismo modelo; solo cambia el conector.

| Modelo (agente) | SQLSherpa: acierto | DBHub: acierto | SQLSherpa: tokens/tarea | DBHub: tokens/tarea | Proporción |
|---|---|---|---|---|---|
| Claude Sonnet 5.5 (Claude Code) | 61,6–63,6 % | 68,9 % | ≈7.300 | ≈17.000 | 0,43 |
| Claude Fable 5.2 (Claude Code) | 73,5 % | 69,5 % | 4.820 | 13.233 | 0,36 |
| Claude Opus 5.5 (Claude Code) | 76,2 % | 77,5 % | 7.146 | 15.843 | 0,45 |
| gpt-5.6-luna (OpenAI Codex CLI) | 58,9 % | 55,0 % | 21.104 | 50.636 | 0,42 |

- Con los modelos más capaces la diferencia de acierto desaparece o se invierte;
  el ahorro de tokens se mantiene con todos.
- Con 545 tablas en 11 esquemas (BIRD más 470 tablas de distracción), Sonnet
  5.5 acierta lo mismo con los dos conectores (64,2 % y 64,9 %), pero DBHub pasa
  a gastar 24.119 tokens por tarea y SQLSherpa sigue en 7.376 (proporción 0,31).
- El acierto es el de ejecución de BIRD (mismo resultado que la consulta de
  referencia). Revisando a mano los fallos, cerca de la mitad son errores de la
  propia referencia y un 40 % preguntas ambiguas; los errores claros del agente
  son pocos.
- Los tokens de Codex no son comparables con los de Claude (otro tokenizador y
  unos 5.000 tokens fijos por petición).
- Metodología, resultados por conjunto, carga sobre la base (R-VES,
  `pg_stat_statements`) y todo lo que se probó y no funcionó: [DESIGN.md](DESIGN.md).

## Instalación

Requiere Python 3.11 o superior.

```powershell
pip install git+https://github.com/HernanDiaz/sqlsherpa
```

O sin instalar nada de forma permanente, con [uv](https://docs.astral.sh/uv/):
`uvx --from git+https://github.com/HernanDiaz/sqlsherpa sqlsherpa`.

El servidor se configura con una variable de entorno:

```powershell
$env:SQLSHERPA_DSN = "postgresql://usuario:clave@host:5432/basededatos"
sqlsherpa
```

Usa un rol de base de datos **de solo lectura**. SQLSherpa abre las
transacciones en modo solo lectura y con tiempo límite, pero la garantía de
verdad es que el rol no tenga permisos de escritura.

### Claude Code

```powershell
claude mcp add sqlsherpa --env SQLSHERPA_DSN=postgresql://usuario:clave@host:5432/base -- sqlsherpa
```

### Claude Desktop

En `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "sqlsherpa": {
      "command": "sqlsherpa",
      "env": { "SQLSHERPA_DSN": "postgresql://usuario:clave@host:5432/base" }
    }
  }
}
```

### OpenAI Codex CLI

```powershell
codex mcp add sqlsherpa --env SQLSHERPA_DSN=postgresql://usuario:clave@host:5432/base -- sqlsherpa
```

## Herramientas

| Herramienta | Qué hace |
|---|---|
| `find(intent, budget=600)` | Devuelve solo las tablas y columnas relevantes para la intención, con los identificadores tal como hay que escribirlos, claves, joins, filas aproximadas y valores frecuentes. Localiza en qué columnas aparecen los valores literales de la intención. Si la intención nombra una tabla, la describe entera. |
| `query(sql, budget=300, dry_run=false)` | Ejecuta en solo lectura. Si el resultado cabe en unos 4.000 caracteres lo devuelve completo en JSON; si no, filas de muestra dentro del presupuesto y un resumen por columna. `dry_run` valida la consulta y estima las filas sin ejecutarla. |
| `note(about, text)` | Opcional. Guarda un dato sobre una tabla o columna ("`status` 3 significa cancelado"), que aparece en los siguientes `find`. |

Los presupuestos se miden en tokens aproximados (caracteres / 3,5).

### Variables de entorno

| Variable | Por defecto | Qué hace |
|---|---|---|
| `SQLSHERPA_DSN` | (obligatoria) | Conexión a PostgreSQL |
| `SQLSHERPA_SCHEMAS` | todos | Esquemas que se leen, separados por comas (p. ej. `public,sales`). Por defecto, todos los que el rol puede usar salvo los del sistema |
| `SQLSHERPA_TOOLS` | `find,query` | Herramientas expuestas; añade `note` para activarla |
| `SQLSHERPA_NOTES` | (en memoria) | Fichero JSON donde guardar las notas. Las notas de este fichero aparecen en `find` aunque `note` no esté expuesta, así que sirve para que quien administra la base documente códigos y trampas |
| `SQLSHERPA_TIMEOUT_MS` | `30000` | Tiempo límite de cada consulta |
| `SQLSHERPA_RESULT_FORMAT` | `json` | `compact` para usar siempre la tabla compacta |
| `SQLSHERPA_SAVED_RESULTS` | `0` | Con `1`, guarda cada resultado completo como `rN`, consultable después con `SELECT ... FROM rN` (sintaxis SQLite) |

## Cómo funciona

El catálogo se construye al arrancar, solo con metadatos (`pg_catalog`,
`pg_stats`). Lee todos los esquemas a los que el rol tiene acceso, con tablas,
tablas particionadas (una vez, no cada partición), vistas, vistas materializadas
y tablas externas. Las tablas del esquema por defecto (el primero de
`search_path`, normalmente `public`) se muestran sin prefijo y las demás como
`esquema.tabla`, que es como hay que escribirlas en SQL. Donde faltan claves foráneas declaradas, deduce
joins por nombre (`country_id` → `country.id`, `setCode` → `sets.code`) y solo
los acepta si al menos el 95 % de una muestra de 300 valores existe en la tabla
destino; `find` los marca como `(inferred)`. Prefiere tablas del mismo esquema.

La búsqueda por intención usa BM25 sobre nombres de tablas y columnas, con
expansión de abreviaturas. La búsqueda de valores literales usa primero
`pg_stats` y, si hace falta, lee filas con un presupuesto total de tiempo.

| Fichero | Función |
|---|---|
| `sqlsherpa/server.py` | Herramientas MCP y errores accionables |
| `sqlsherpa/catalog.py` | Introspección, joins inferidos y búsqueda por intención |
| `sqlsherpa/render.py` | Formato compacto de `find` y de los resultados |
| `sqlsherpa/values.py` | Localiza en qué columnas aparecen los valores literales |
| `sqlsherpa/results.py` | Resultados guardados (`rN`) en SQLite en memoria |

## Limitaciones

- Solo PostgreSQL.
- El catálogo se carga al arrancar; si el esquema cambia, hay que reiniciar el servidor.
- Probado con bases de hasta 545 tablas en 11 esquemas; no con miles.
- Ningún conector garantiza respuestas correctas: el agente puede malinterpretar
  una pregunta ambigua. Para usos críticos, revisa el SQL que propone.

## Tests

```powershell
docker compose up -d --wait
.\.venv\Scripts\python.exe -m pip install -e . pytest
.\.venv\Scripts\python.exe -m pytest
```

Crean una base `sherpa_test` en el Postgres local con varios esquemas, vistas,
una tabla particionada, una clave foránea entre esquemas y una tabla con el mismo
nombre en dos esquemas, y prueban el catálogo y las herramientas (incluido que
`query` no puede escribir). Se ejecutan también en GitHub Actions en cada push.

## Benchmark

Todo lo necesario para reproducir las mediciones está en `bench/`: un Postgres
local en Docker, los datos de BIRD Mini-Dev, una base sintética con nombres
abreviados y joins sin declarar, y un harness que ejecuta el mismo agente con
distintos conectores ("brazos", definidos en `bench/arms.toml`) mediante la API
de Anthropic, Claude Code o Codex CLI.

### Preparar el entorno

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
docker compose up -d --wait
.\.venv\Scripts\python.exe -m bench.setup_db fixture
```

### Comprobar el harness (sin modelo, sin coste)

```powershell
.\.venv\Scripts\python.exe -m bench.selfcheck
```

### Ejecutar un brazo (llama al modelo, tiene coste)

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
.\.venv\Scripts\python.exe -m bench.run --runner codex --model gpt-5.6-luna --arm sqlsherpa --db bird --tasks bench/tasks/bird_large.jsonl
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

### Datos de BIRD

```powershell
.\.venv\Scripts\python.exe -m bench.setup_db bird data/minidev/minidev/MINIDEV_postgresql/BIRD_dev.sql
.\.venv\Scripts\python.exe -m bench.prepare_tasks
```

`prepare_tasks` descarta las referencias que fallan o devuelven vacío y genera
`bench/tasks/bird_sample150.jsonl` (muestra estratificada, semilla fija).

### Carga sobre la base y eficiencia de las consultas

```powershell
.\.venv\Scripts\python.exe -m bench.dbload bench/reports/<dir>
.\.venv\Scripts\python.exe -m bench.ves bench/reports/<dir> --iterations 10
```

`dbload` repite las llamadas a herramientas de una ejecución y mide con
`pg_stat_statements` lo que cuestan en Postgres. `ves` calcula el R-VES de BIRD
Mini-Dev de las consultas finales.

### Base sintética (esquema desconocido)

```powershell
.\.venv\Scripts\python.exe -m bench.synth.generate
.\.venv\Scripts\python.exe -m bench.synth.tasks
```

Crea la base `synth`: logística ficticia con 32 tablas, nombres abreviados y
joins sin declarar. Las tareas quedan en `bench/tasks/synth.jsonl` (51, de
ajuste) y `bench/tasks/synth_b.jsonl` (30, solo para confirmar). Se ejecutan con
`--db synth`.

### Base grande (cientos de tablas, varios esquemas)

```powershell
.\.venv\Scripts\python.exe -m bench.scale
.\.venv\Scripts\python.exe -m bench.coverage bench/tasks/bird_holdout150.jsonl --db=bird_scale
```

Crea `bird_scale`: las 75 tablas de BIRD en `public` más 470 tablas y vistas de
distracción en 10 esquemas (`hr`, `finance`, `crm`, `support`, `education`...),
con tablas históricas y de staging y nombres que coinciden con los de BIRD
(`crm.customers`, `support.posts`, `education.schools`). Las tareas de BIRD se
ejecutan sin cambios con `--db bird_scale`.

### Estructura del benchmark

| Fichero | Función |
|---|---|
| `bench/run.py` | Ejecuta tareas × repeticiones y resume las métricas |
| `bench/agent.py` | Bucle de agente, igual para todos los brazos |
| `bench/mcp_client.py` | Arranca el servidor MCP de cada brazo |
| `bench/evaluate.py` | Compara el resultado con el de referencia |
| `bench/setup_db.py` | Carga las bases de datos y crea el rol de solo lectura |
| `bench/naive_server.py` | Conector ingenuo, línea base controlada |
| `bench/selfcheck.py` | Prueba de extremo a extremo con un modelo simulado |

## Licencia

[MIT](LICENSE). Los ficheros `bench/tasks/bird_*.jsonl` derivan de
[BIRD Mini-Dev](https://github.com/bird-bench/mini_dev) y se distribuyen bajo
su licencia, CC BY-SA 4.0 (ver [NOTICE](NOTICE)).
