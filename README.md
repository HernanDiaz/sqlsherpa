# SQLSherpa

An [MCP](https://modelcontextprotocol.io) server that lets an AI agent query a
PostgreSQL database using **less than half the tokens** of a generic connector,
at similar accuracy. The agent still writes the SQL; SQLSherpa gives it just the
context it needs to write it correctly, and runs it read-only.

*English · [Español](README.es.md)*

## Why

An agent querying a database through a generic connector typically lists the
tables, describes several of them, gets a column name wrong, and receives results
as JSON with every row spelled out. All of that lands in its context and is paid
for again on every following request.

SQLSherpa shrinks that context:

- **`find`** searches by intent ("sales by region in 2024") and returns only the
  relevant tables, with identifiers exactly as they must be written, keys, joins
  (including undeclared ones, verified on a sample), ranges, frequent values and
  which columns contain the literal values in the question ("Fresno", `'EUR'`).
  If the same concept appears in several tables, it says so.
- **`query`** runs in a read-only transaction with a timeout. Small results come
  back in full; large ones are summarized within a budget. Errors suggest the
  correct name.

## Results

Held-out sample of BIRD Mini-Dev on PostgreSQL (151 questions, 11 databases,
75 tables). Same agent, same prompt, same model; only the connector changes.

| Model (agent) | SQLSherpa accuracy | DBHub accuracy | SQLSherpa tokens/task | DBHub tokens/task | Ratio |
|---|---|---|---|---|---|
| Claude Sonnet 5.5 (Claude Code) | 61.6–63.6% | 68.9% | ≈7,300 | ≈17,000 | 0.43 |
| Claude Fable 5.2 (Claude Code) | 73.5% | 69.5% | 4,820 | 13,233 | 0.36 |
| Claude Opus 5.5 (Claude Code) | 76.2% | 77.5% | 7,146 | 15,843 | 0.45 |
| gpt-5.6-luna (OpenAI Codex CLI) | 58.9% | 55.0% | 21,104 | 50,636 | 0.42 |

- With the stronger models the accuracy gap disappears or reverses; the token
  savings hold for every model.
- With 545 tables in 11 schemas (BIRD plus 470 distractor tables), Sonnet 5.5 is
  equally accurate with both connectors (64.2% and 64.9%), but DBHub rises to
  24,119 tokens per task while SQLSherpa stays at 7,376 (ratio 0.31).
- Accuracy is BIRD execution accuracy (same result as the reference query).
  Reviewing the failures by hand, about half are errors in the reference itself
  and about 40% are ambiguous questions; clear agent errors are few.
- Codex tokens are not comparable with Claude's (different tokenizer and about
  5,000 fixed tokens per request).
- Methodology, per-set results, database load (R-VES, `pg_stat_statements`) and
  everything that was tried and did not work: [DESIGN.md](DESIGN.md) (in Spanish).

[DBHub](https://github.com/bytebase/dbhub) is a popular generic MCP database
connector and was used as the baseline.

## Installation

Requires Python 3.11 or later.

```powershell
pip install git+https://github.com/HernanDiaz/sqlsherpa
```

Or without a permanent install, with [uv](https://docs.astral.sh/uv/):
`uvx --from git+https://github.com/HernanDiaz/sqlsherpa sqlsherpa`.

The server is configured with an environment variable:

```powershell
$env:SQLSHERPA_DSN = "postgresql://user:password@host:5432/database"
sqlsherpa
```

Use a **read-only** database role. SQLSherpa opens read-only transactions with a
timeout, but the real guarantee is a role without write privileges.

### Claude Code

```powershell
claude mcp add sqlsherpa --env SQLSHERPA_DSN=postgresql://user:password@host:5432/db -- sqlsherpa
```

### Claude Desktop

In `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "sqlsherpa": {
      "command": "sqlsherpa",
      "env": { "SQLSHERPA_DSN": "postgresql://user:password@host:5432/db" }
    }
  }
}
```

### OpenAI Codex CLI

```powershell
codex mcp add sqlsherpa --env SQLSHERPA_DSN=postgresql://user:password@host:5432/db -- sqlsherpa
```

## Tools

| Tool | What it does |
|---|---|
| `find(intent, budget=600)` | Returns only the tables and columns relevant to the intent, with identifiers exactly as they must be written, keys, joins, approximate row counts and frequent values. Finds which columns contain the literal values in the intent. If the intent names a table, describes it in full. |
| `query(sql, budget=300, dry_run=false)` | Runs read-only. If the result fits in about 4,000 characters it comes back in full as JSON; otherwise sample rows within the budget plus a per-column summary. `dry_run` validates the query and estimates rows without running it. |
| `note(about, text)` | Optional. Saves a fact about a table or column ("`status` 3 means cancelled") that shows up in later `find` results. |

Budgets are in approximate tokens (characters / 3.5).

### Environment variables

| Variable | Default | What it does |
|---|---|---|
| `SQLSHERPA_DSN` | (required) | PostgreSQL connection string |
| `SQLSHERPA_SCHEMAS` | all | Comma-separated schemas to read (e.g. `public,sales`). By default, every schema the role can use except system ones |
| `SQLSHERPA_TOOLS` | `find,query` | Exposed tools; add `note` to enable it |
| `SQLSHERPA_NOTES` | (in memory) | JSON file where notes are stored. Notes in this file appear in `find` even if `note` is not exposed, so whoever runs the database can document codes and pitfalls |
| `SQLSHERPA_TIMEOUT_MS` | `30000` | Timeout for each query |
| `SQLSHERPA_RESULT_FORMAT` | `json` | `compact` to always use the compact table |
| `SQLSHERPA_SAVED_RESULTS` | `0` | With `1`, saves each full result as `rN`, queryable later with `SELECT ... FROM rN` (SQLite syntax) |

## How it works

The catalog is built at startup from metadata only (`pg_catalog`, `pg_stats`).
It reads every schema the role has access to, including tables, partitioned
tables (once, not each partition), views, materialized views and foreign tables.
Tables in the default schema (the first in `search_path`, usually `public`) are
shown without a prefix and the rest as `schema.table`, which is how they must be
written in SQL. Where foreign keys are not declared, it infers joins from names
(`country_id` → `country.id`, `setCode` → `sets.code`) and accepts them only if
at least 95% of a sample of 300 values exists in the target table; `find` marks
them `(inferred)`. It prefers tables in the same schema.

Intent search uses BM25 over table names, column names and frequent values, with
abbreviation expansion; variants of a table (`orders_hist`, `orders_bak_2023`)
count as one when measuring how distinctive a word is. Literal values are looked
up first in `pg_stats` and, if needed, by reading rows within a total budget of
cells (about 1.5 million, ~1 s). Because the budget does not depend on the
clock, the same intent always gets the same answer.

| File | Role |
|---|---|
| `sqlsherpa/server.py` | MCP tools and actionable errors |
| `sqlsherpa/catalog.py` | Introspection, inferred joins and intent search |
| `sqlsherpa/render.py` | Compact formatting of `find` and of results |
| `sqlsherpa/values.py` | Finds which columns contain literal values |
| `sqlsherpa/results.py` | Saved results (`rN`) in in-memory SQLite |

## Limitations

- PostgreSQL only.
- The catalog is loaded at startup; restart the server if the schema changes.
- Tested with databases of up to 545 tables in 11 schemas; not with thousands.
- No connector guarantees correct answers: the agent can misread an ambiguous
  question. For critical uses, review the SQL it proposes.

## Tests

```powershell
docker compose up -d --wait
.\.venv\Scripts\python.exe -m pip install -e . pytest
.\.venv\Scripts\python.exe -m pytest
```

They create a `sherpa_test` database in the local Postgres with several schemas,
views, a partitioned table, a cross-schema foreign key and a table with the same
name in two schemas, and test the catalog and the tools (including that `query`
cannot write and that `find` is deterministic). They also run on GitHub Actions
on every push.

## Benchmark

Everything needed to reproduce the measurements is in `bench/`: a local Postgres
in Docker, the BIRD Mini-Dev data, a synthetic database with abbreviated names
and undeclared joins, a large database with hundreds of tables, and a harness
that runs the same agent with different connectors ("arms", defined in
`bench/arms.toml`) through the Anthropic API, Claude Code or Codex CLI. Code
comments and the design log are in Spanish.

### Set up

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
docker compose up -d --wait
.\.venv\Scripts\python.exe -m bench.setup_db fixture
```

### Check the harness (no model, no cost)

```powershell
.\.venv\Scripts\python.exe -m bench.selfcheck
```

### Run an arm (calls the model, costs money)

With the Anthropic API: `ANTHROPIC_API_KEY` in `.env` (see `.env.example`).

```powershell
.\.venv\Scripts\python.exe -m bench.run --arm naive --db fixture --tasks bench/fixtures/tasks.jsonl
```

Without an API key, with the Claude Code CLI session (`claude auth login`):

```powershell
.\.venv\Scripts\python.exe -m bench.run --runner cli --model claude-haiku-5-5 --arm dbhub --db bird --tasks bench/tasks/bird_sample150.jsonl --limit 10
```

In `cli` mode the agent returns the query in a ```sql block instead of calling
`submit_sql`, and Claude Code adds about 900 tokens of its own context per
request, the same for every arm.

With OpenAI Codex CLI and its session (`codex login`), without an API key:

```powershell
.\.venv\Scripts\python.exe -m bench.run --runner codex --model gpt-5.6-luna --arm sqlsherpa --db bird --tasks bench/tasks/bird_large.jsonl
```

In `codex` mode Codex's shell and other tools are disabled, `~/.codex/config.toml`
is ignored and its base instructions are replaced by the same short prompt; the
arm's MCP server is passed with `-c mcp_servers.arm.*`. Codex has no turn limit
(runs are cut at 600 s) and does not report cost.

Results go to `bench/reports/<date>_<arm>_<mode>/` (`results.jsonl` and
`summary.json`). To compare two runs:

```powershell
.\.venv\Scripts\python.exe -m bench.compare bench/reports/<dir_a> bench/reports/<dir_b>
```

### BIRD data

```powershell
.\.venv\Scripts\python.exe -m bench.setup_db bird data/minidev/minidev/MINIDEV_postgresql/BIRD_dev.sql
.\.venv\Scripts\python.exe -m bench.prepare_tasks
```

`prepare_tasks` drops reference queries that fail or return nothing and writes
`bench/tasks/bird_sample150.jsonl` (stratified sample, fixed seed).

### Database load and query efficiency

```powershell
.\.venv\Scripts\python.exe -m bench.dbload bench/reports/<dir>
.\.venv\Scripts\python.exe -m bench.ves bench/reports/<dir> --iterations 10
```

`dbload` replays the tool calls of a run and measures their cost in Postgres
with `pg_stat_statements`. `ves` computes BIRD Mini-Dev's R-VES for the final
queries.

### Synthetic database (unknown schema)

```powershell
.\.venv\Scripts\python.exe -m bench.synth.generate
.\.venv\Scripts\python.exe -m bench.synth.tasks
```

Creates the `synth` database: fictional logistics with 32 tables, abbreviated
names and undeclared joins. Tasks go to `bench/tasks/synth.jsonl` (51, for
tuning) and `bench/tasks/synth_b.jsonl` (30, confirmation only). Run with
`--db synth`.

### Large database (hundreds of tables, several schemas)

```powershell
.\.venv\Scripts\python.exe -m bench.scale
.\.venv\Scripts\python.exe -m bench.coverage bench/tasks/bird_holdout150.jsonl --db=bird_scale
```

Creates `bird_scale`: BIRD's 75 tables in `public` plus 470 distractor tables
and views in 10 schemas (`hr`, `finance`, `crm`, `support`, `education`...), with
history and staging tables and names that clash with BIRD's (`crm.customers`,
`support.posts`, `education.schools`). BIRD tasks run unchanged with
`--db bird_scale`.

### Benchmark layout

| File | Role |
|---|---|
| `bench/run.py` | Runs tasks × repetitions and summarizes the metrics |
| `bench/agent.py` | Agent loop, the same for every arm |
| `bench/mcp_client.py` | Starts each arm's MCP server |
| `bench/evaluate.py` | Compares the result with the reference |
| `bench/setup_db.py` | Loads the databases and creates the read-only role |
| `bench/naive_server.py` | Naive connector, a controlled baseline |
| `bench/selfcheck.py` | End-to-end test with a simulated model |

## License

[MIT](LICENSE). The files `bench/tasks/bird_*.jsonl` are derived from
[BIRD Mini-Dev](https://github.com/bird-bench/mini_dev) and distributed under its
license, CC BY-SA 4.0 (see [NOTICE](NOTICE)).
