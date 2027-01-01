"""Formato compacto de las respuestas, ajustado a un presupuesto de tokens.

Los tokens se estiman como caracteres / 3,5 (aproximación; el servidor no
llama a ningún tokenizador externo).
"""
import math
from datetime import date, datetime
from decimal import Decimal

from .catalog import Catalog, Column, quote_ident, quote_table

CHARS_PER_TOKEN = 3.5
TEXT_TYPES = {"text", "varchar", "char", "character varying"}


def chars_for(budget_tokens: int) -> int:
    return int(budget_tokens * CHARS_PER_TOKEN)


# ---------- find ----------

def _short(value: str, limit: int = 30) -> str:
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _plain_line(col: Column) -> str:
    parts = [f"  {quote_ident(col.name)} {col.type}"]
    if col.pk:
        parts.append("pk")
    if col.fk:
        rt, rc = col.fk.rsplit(".", 1)
        parts.append(f"-> {quote_table(rt)}.{quote_ident(rc)}")
    return " ".join(parts)


def _column_line(col: Column, rows: int, show_nulls: bool = True) -> str:
    parts = [f"  {quote_ident(col.name)} {col.type}"]
    if col.pk:
        parts.append("pk")
    if col.fk:
        rt, rc = col.fk.rsplit(".", 1)
        parts.append(f"-> {quote_table(rt)}.{quote_ident(rc)}")
    few_values = col.n_distinct is not None and col.n_distinct <= 50 and col.common
    if few_values and not col.pk:
        shown = ", ".join(f"'{_short(v)}' {f:.0%}" for v, f in col.common[:5])
        more = int(col.n_distinct) - min(5, len(col.common))
        parts.append(f"values: {shown}" + (f" (+{more} more)" if more > 0 else ""))
    elif col.bounds and col.type not in TEXT_TYPES:
        parts.append(f"range {_short(col.bounds[0], 20)}..{_short(col.bounds[1], 20)}")
    elif col.common and col.type in TEXT_TYPES and not col.pk and not col.fk:
        parts.append("e.g. " + ", ".join(f"'{_short(v, 24)}'" for v, _ in col.common[:2]))
    if show_nulls and col.null_frac and col.null_frac >= 0.3:
        parts.append(f"nulls {col.null_frac:.0%}")
    return " ".join(parts)


def _compact_line(col: Column) -> str:
    parts = [f"  {quote_ident(col.name)} {col.type}"]
    if col.pk:
        parts.append("pk")
    if col.fk:
        rt, rc = col.fk.rsplit(".", 1)
        parts.append(f"-> {quote_table(rt)}.{quote_ident(rc)}")
    elif col.common and not col.pk:
        parts.append("e.g. " + ", ".join(f"'{_short(v, 18)}'" for v, _ in col.common[:2]))
    elif col.bounds:
        parts.append(f"{_short(col.bounds[0], 12)}..{_short(col.bounds[1], 12)}")
    return " ".join(parts)


def _content_line(rows: list[tuple[str, ...]], limit: int = 400) -> str:
    """Todas las filas de una tabla diminuta: 'CNX'=Cancelled; 'DLV'=Delivered."""
    def one(r: tuple[str, ...]) -> str:
        return f"'{r[0]}'=" + ",".join(r[1:]) if len(r) > 1 else f"'{r[0]}'"
    text = "; ".join(one(r) for r in rows)
    if len(text) > limit:
        text = text[:limit].rsplit("; ", 1)[0] + "; ..."
    return f"  all rows: {text}"


def render_table(catalog: Catalog, name: str, matched: set[str], detail_all: bool, compact: bool = False,
                 list_others: bool = True, terse: bool = False, plain: bool = False) -> str:
    """plain: estadísticas solo en las columnas que pide la intención, sin % de nulos."""
    t = catalog.tables[name]

    def detailed(c: Column) -> str:
        if plain:
            return _column_line(c, t.rows, show_nulls=False) if c.name in matched else _plain_line(c)
        return _column_line(c, t.rows)

    lines = [f"view {quote_table(name)}" if t.kind == "view" else f"{t.kind} {quote_table(name)} (~{t.rows} rows)"]
    lines += [f"  note: {n}" for n in t.notes]
    if t.content:
        lines.append(_content_line(t.content))
    rest = []
    for c in t.columns:
        if compact:
            lines.append(detailed(c) if c.name in matched else (_plain_line(c) if plain else _compact_line(c)))
        elif detail_all or c.pk or c.fk or c.name in matched:
            lines.append(_compact_line(c) if terse else detailed(c))
        else:
            rest.append(quote_ident(c.name))
    if rest and not list_others:
        lines.append(f"  (+{len(rest)} more columns; name the table to see all)")
    elif rest:
        shown_rest = ", ".join(rest[:20]) + (f" (+{len(rest) - 20}; name the table to see all)" if len(rest) > 20 else "")
        lines.append(f"  other columns: {shown_rest}")
    return "\n".join(lines)


def render_find(catalog: Catalog, intent: str, budget: int, value_hits: dict | None = None,
                style: str = "stats", sampler=None) -> str:
    """style "stats": valores y nulos en todas las columnas detalladas.
    style "rows": estadísticas solo en las columnas pedidas, más filas de ejemplo
    de la tabla principal (sampler(tabla, columnas) -> filas)."""
    plain = style == "rows"
    ranked = catalog.search(intent)
    value_hits = {lit: hits for lit, hits in (value_hits or {}).items() if hits}
    if not ranked and not value_hits:
        names = ", ".join(sorted(quote_table(n) for n in catalog.tables))
        return f"No table matches. Tables: {names}"
    chosen = catalog.select(intent) if ranked else []
    # Una coincidencia exacta de un valor literal mete su tabla en la selección;
    # una parcial (p. ej. una palabra dentro de texto libre) solo cuenta si la tabla ya estaba.
    # Y solo si se puede unir con lo elegido.
    group = catalog.component(chosen[0]) if chosen else set(catalog.tables)
    value_hits = {lit: [h for h in hits if (h[2] == "exact" and h[0] in group) or h[0] in chosen]
                  for lit, hits in value_hits.items()}
    value_hits = {lit: hits for lit, hits in value_hits.items() if hits}
    value_cols: dict[str, set[str]] = {}
    for hits in value_hits.values():
        for table, col, _ in hits:
            value_cols.setdefault(table, set()).add(col)
            if table not in chosen and len(chosen) < 5:
                if chosen:
                    for mid in catalog.path(chosen[0], table):
                        if mid not in chosen:
                            chosen.append(mid)
                chosen.append(table)

    values_line = ""
    if value_hits:
        parts = []
        for lit, hits in value_hits.items():
            where = ", ".join(f"{quote_table(t)}.{quote_ident(c)}" + (" (partial)" if k == "partial" else "")
                              for t, c, k in hits)
            parts.append(f"'{lit}' in {where}")
        values_line = "\n\nvalues found: " + "; ".join(parts)
    sample_text = ""
    if plain and sampler and chosen:
        main = chosen[0]
        wanted = catalog.column_matches(main, intent) | value_cols.get(main, set())
        tcols = catalog.tables[main].columns
        cols = [c.name for c in tcols if c.pk or c.name in wanted][:8] or [c.name for c in tcols][:6]
        rows = sampler(main, cols)
        if rows:
            body = "\n".join("|".join(fmt_value(v)[:24] for v in r) for r in rows)
            sample_text = f"\n\nsample rows of {quote_table(main)}:\n" + "|".join(cols) + "\n" + body
    limit = chars_for(budget) - len(values_line) - len(sample_text)
    named = set(catalog.named_tables(intent))
    # Formas de cada tabla, de la más completa a la mínima. Primero se garantiza
    # la mínima para todas (en orden de relevancia) y luego se amplía mientras quepa.
    forms: dict[str, list[str]] = {}
    for name in chosen:
        matched = catalog.column_matches(name, intent) | value_cols.get(name, set())
        options = []
        if name in named or len(catalog.tables[name].columns) <= 12:
            options.append(render_table(catalog, name, matched, detail_all=True, plain=plain))
            if name in named:
                options.append(render_table(catalog, name, matched, detail_all=True, compact=True, plain=plain))
        options.append(render_table(catalog, name, matched, detail_all=False, plain=plain))
        options.append(render_table(catalog, name, matched, detail_all=False, list_others=False, plain=plain))
        options.append(render_table(catalog, name, matched, detail_all=False, list_others=False, terse=True, plain=plain))
        forms[name] = options
    kept, used, omitted = [], 0, []
    for name in chosen:
        size = len(forms[name][-1]) + 2
        if kept and used + size > limit:
            omitted.append(name)
            continue
        kept.append(name)
        used += size
    picked = {}
    for name in kept:
        used -= len(forms[name][-1]) + 2
        picked[name] = next((f for f in forms[name] if used + len(f) + 2 <= limit), forms[name][-1])
        used += len(picked[name]) + 2
    blocks = [picked[n] for n in kept]
    shown = [n for n in chosen if n not in omitted]
    joins = catalog.join_lines(shown)
    out = "\n\n".join(blocks)
    out += sample_text
    out += values_line
    if joins:
        out += "\n\njoins: " + "; ".join(joins)
    amb = catalog.ambiguities(intent, shown)
    if amb:
        parts = [" vs ".join(f"{quote_table(t)}.{quote_ident(c)}" for t, c in cols) for _, cols in amb]
        out += ("\n\nsame concept in several tables (values may differ; use the one the question means "
                "and say which you used): " + "; ".join(parts))
    others = [quote_table(n) for n, _ in ranked if n not in shown][:8]
    if omitted or others:
        out += "\n\nalso related: " + ", ".join(dict.fromkeys([quote_table(n) for n in omitted] + others))
    return out


# ---------- query ----------

def fmt_value(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return str(v)
        return f"{v:.6g}"
    if isinstance(v, Decimal):
        return f"{float(v):.6g}" if abs(v.as_tuple().exponent) > 6 else str(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    text = str(v).replace("\n", " ").replace("|", "/")
    return text if len(text) <= 60 else text[:59] + "…"


def _summary(names: list[str], rows: list[tuple]) -> str:
    parts = []
    for i, name in enumerate(names):
        values = [r[i] for r in rows if r[i] is not None]
        nulls = len(rows) - len(values)
        numeric = [float(v) for v in values if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool)]
        if values and len(numeric) == len(values):
            parts.append(f"{name}: min {fmt_value(min(numeric))}, max {fmt_value(max(numeric))}, "
                         f"mean {fmt_value(sum(numeric) / len(numeric))}")
        else:
            distinct = {}
            for v in values:
                key = fmt_value(v)
                distinct[key] = distinct.get(key, 0) + 1
            top = sorted(distinct.items(), key=lambda kv: -kv[1])[:3]
            parts.append(f"{name}: {len(distinct)} distinct" +
                         (" (top " + ", ".join(f"{k} ×{n}" for k, n in top) + ")" if top else ""))
        if nulls:
            parts[-1] += f", {nulls} null"
    return "summary: " + " | ".join(parts)


def render_result(ref: str | None, names: list[str], rows: list[tuple], budget: int, capped: bool) -> str:
    """Tabla compacta dentro del presupuesto y, si no caben todas las filas, un resumen
    por columna. Con ref (resultados guardados activados), cómo volver a consultarlo."""
    limit = chars_for(budget)
    total = len(rows)
    head = f"{ref + ': ' if ref else ''}{total}{'+' if capped else ''} rows x {len(names)} cols"
    lines = ["|".join(names)]
    used = len(head) + len(lines[0])
    shown = 0
    for r in rows:
        line = "|".join(fmt_value(v) for v in r)
        if used + len(line) > limit:
            break
        lines.append(line)
        used += len(line) + 1
        shown += 1
    out = head + (f" (showing {shown})" if shown < total else "") + "\n" + "\n".join(lines)
    if shown < total:
        summary = _summary(names, rows)
        if capped:
            # Solo se leyeron las primeras filas: el resumen no describe el resultado entero.
            summary = summary.replace("summary:", f"summary of the first {total} rows (use SQL aggregates for exact totals):", 1)
        out += "\n" + summary
        if ref:
            out += f"\nFull result kept as {ref}: query it with SELECT ... FROM {ref} (SQLite syntax)."
    return out
