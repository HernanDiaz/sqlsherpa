"""Catálogo del esquema: introspección de Postgres y búsqueda por intención.

Todo sale de metadatos (information_schema, pg_catalog, pg_stats); no se lee
ninguna fila de las tablas del cliente para construirlo.
"""
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

import psycopg
from psycopg import sql as q

SAFE_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")
WORD = re.compile(r"[A-Za-z][a-z]*|[A-Z]+(?![a-z])|\d+")
STOP = {
    "the", "a", "an", "of", "in", "on", "for", "to", "and", "or", "is", "are", "was", "were", "be",
    "what", "which", "who", "how", "many", "much", "list", "give", "show", "name", "names", "all",
    "with", "by", "from", "that", "their", "its", "his", "her", "as", "at", "it", "this", "than",
    "please", "find", "number", "count", "total", "average", "among", "between", "each", "per",
}


NUMERIC = {"int", "bigint", "smallint", "numeric", "real", "float8"}
GENERIC_COLUMNS = {"id", "name", "code", "type", "date", "description", "status", "title", "text",
                   "value", "year", "url", "comment", "notes"}
# Nombres que se repiten en muchas tablas con significados distintos: no son ambigüedad.
AMBIGUOUS_GENERIC = GENERIC_COLUMNS | {"time", "amount", "score", "point", "language", "nationality"}


def quote_ident(name: str) -> str:
    """El identificador tal como hay que escribirlo en SQL."""
    return name if SAFE_IDENT.match(name) else '"' + name.replace('"', '""') + '"'


# Nombre con el que se muestra cada tabla -> (esquema, relación). Las tablas del esquema
# por defecto se muestran sin esquema; las demás, como esquema.tabla.
_RELATIONS: dict[str, tuple[str, str]] = {}


def quote_table(name: str) -> str:
    """La tabla tal como hay que escribirla en SQL, con su esquema si no es el de por defecto."""
    schema, rel = _RELATIONS.get(name, ("", name))
    return quote_ident(rel) if name == rel else f"{quote_ident(schema)}.{quote_ident(rel)}"


def table_ident(name: str) -> q.Identifier:
    """Identificador de psycopg siempre cualificado, para las consultas internas."""
    schema, rel = _RELATIONS.get(name, ("", name))
    return q.Identifier(schema, rel) if schema else q.Identifier(rel)


def stem(word: str) -> str:
    for suffix in ("ing", "ed", "es", "er", "s"):
        if len(word) - len(suffix) >= 4 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def is_abbrev(tok: str, word: str) -> bool:
    """tok abrevia word: prefijo (cust -> customer) o letras en orden con la
    misma inicial (shp -> shipment, pmt -> payment). Solo abreviaturas de 3 a 5
    letras de palabras al menos 2 letras más largas."""
    if not (3 <= len(tok) <= 5) or len(word) < len(tok) + 2 or tok[0] != word[0] or tok.isdigit():
        return False
    if word.startswith(tok):
        return True
    it = iter(word)
    return all(ch in it for ch in tok)


def tokenize(text: str) -> list[str]:
    words = []
    for w in WORD.findall(text or ""):
        w = w.lower()
        if len(w) < 2 or w in STOP:
            continue
        if len(w) > 4 and w.endswith("ies"):
            w = w[:-3] + "y"
        elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        words.append(w)
    return words


@dataclass
class Column:
    name: str
    type: str
    nullable: bool
    pk: bool = False
    fk: str | None = None          # "tabla.columna" referenciada
    n_distinct: float | None = None
    null_frac: float | None = None
    common: list[tuple[str, float]] = field(default_factory=list)   # (valor, frecuencia)
    bounds: tuple[str, str] | None = None                              # (mín, máx) aproximados


@dataclass
class Table:
    name: str
    rows: int
    columns: list[Column]
    schema: str = ""
    kind: str = "table"            # table, view, materialized view, foreign table
    notes: list[str] = field(default_factory=list)
    content: list[tuple[str, ...]] = field(default_factory=list)   # todas las filas, solo tablas diminutas

    def column(self, name: str) -> Column | None:
        return next((c for c in self.columns if c.name == name), None)


def _singulars(table: str) -> set[str]:
    """Formas del nombre de tabla que pueden prefijar una columna: sets -> set, countries -> country."""
    t = table.lower()
    out = {t}
    if t.endswith("ies"):
        out.add(t[:-3] + "y")
    elif t.endswith("s") and not t.endswith("ss"):
        out.add(t[:-1])
    return out


def _values_included(conn, a: str, ac: str, b: str, bc: str) -> bool:
    """¿Están en b.bc al menos el 95 % de una muestra de valores distintos de a.ac?"""
    stmt = q.SQL("SELECT count(*), count(*) FILTER (WHERE EXISTS (SELECT 1 FROM {b} WHERE {b}.{bc} = s.v)) "
                 "FROM (SELECT DISTINCT {ac} AS v FROM {a} WHERE {ac} IS NOT NULL LIMIT 300) s").format(
        a=table_ident(a), ac=q.Identifier(ac), b=table_ident(b), bc=q.Identifier(bc))
    try:
        total, inside = conn.execute(stmt).fetchone()
    except psycopg.Error:
        return False
    return total > 0 and inside >= 0.95 * total


SMALL_ROWS, SMALL_COLS = 30, 4

# Variantes de una tabla base: copias históricas, de staging, de respaldo, por año o
# vistas resumen (orders_hist, orders_bak_2023, v_orders_summary).
VARIANT_SUFFIX = re.compile(r"_(?:hist|history|archive|arch|stg|staging|bak|backup|old|tmp|temp|copy|"
                            r"audit|daily|snapshot|summary|v\d+|\d{4})$", re.I)


def _families(names) -> dict[str, str]:
    """Tabla -> su tabla base, si es una variante de otra tabla del mismo esquema."""
    names = set(names)
    out = {}
    for name in names:
        schema, rel = (name.rsplit(".", 1) + [""])[:2] if "." in name else ("", name)
        prefix = schema + "." if "." in name else ""
        base = rel[2:] if rel.lower().startswith("v_") else rel
        while True:
            if prefix + base in names and prefix + base != name:
                out[name] = prefix + base
                break
            stripped = VARIANT_SUFFIX.sub("", base)
            if stripped == base or not stripped:
                break
            base = stripped
    return out


def _load_small_tables(dsn: str, tables: dict) -> None:
    """Contenido completo de las tablas de referencia diminutas (códigos y su
    significado): cuesta pocos caracteres y evita una consulta para leerlas."""
    # Solo tablas: una vista con 0 filas estimadas puede ser cara de leer.
    small = [t for t in tables.values()
             if t.kind == "table" and t.rows <= SMALL_ROWS and len(t.columns) <= SMALL_COLS]
    if not small:
        return
    try:
        with psycopg.connect(dsn, autocommit=True, options="-c statement_timeout=2000") as conn:
            for t in small:
                try:
                    stmt = q.SQL("SELECT * FROM {} LIMIT {}").format(table_ident(t.name), q.Literal(SMALL_ROWS + 1))
                    rows = conn.execute(stmt).fetchall()
                except psycopg.Error:
                    continue
                if 0 < len(rows) <= SMALL_ROWS:
                    t.content = [tuple("" if v is None else str(v) for v in r) for r in rows]
    except psycopg.Error:
        pass


def _parse_pg_array(text: str | None) -> list[str]:
    """Convierte la representación textual de un anyarray ('{a,"b c"}') en lista."""
    if not text or text[0] != "{":
        return []
    out, cur, quoted, escape = [], [], False, False
    for ch in text[1:-1]:
        if escape:
            cur.append(ch)
            escape = False
        elif ch == "\\":
            escape = True
        elif ch == '"':
            quoted = not quoted
        elif ch == "," and not quoted:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return out


class Catalog:
    def __init__(self, tables: dict[str, Table], dsn: str | None = None):
        self.tables = tables
        self.joins: list[tuple[str, str, str, str]] = []   # (tabla, col, tabla_ref, col_ref)
        for t in tables.values():
            for c in t.columns:
                if c.fk:
                    rt, rc = c.fk.rsplit(".", 1)
                    self.joins.append((t.name, c.name, rt, rc))
        self.inferred: set[tuple[str, str, str, str]] = set()
        self._infer_joins(dsn)
        self._build_index()

    def _infer_joins(self, dsn: str | None) -> None:
        """Joins sin clave foránea declarada, deducidos por nombre.

        Una columna apunta a la clave (o columna única) de otra tabla si se llama
        igual (uuid, CustomerID) o si es el singular de la tabla más la clave
        (setCode -> sets.code, country_id -> country.id). Tipos compatibles.
        No une dos grupos de tablas que ya tienen joins declarados entre sí, y con
        conexión comprueba que casi todos los valores de la columna existen en la otra.
        """
        def family(dtype: str) -> str:
            return "text" if dtype in ("text", "varchar", "char") else "num" if dtype in NUMERIC else dtype

        def compact(name: str) -> str:
            return re.sub(r"[^a-z0-9]", "", name.lower())

        # Índices para no comparar cada columna con cada clave (con cientos de tablas
        # serían millones de comparaciones): solo se evalúan las candidatas posibles.
        targets = []
        for t in self.tables.values():
            for c in t.columns:
                unique = c.pk or (t.rows > 0 and c.n_distinct is not None and c.n_distinct >= 0.95 * t.rows)
                if unique and sum(x.pk for x in t.columns) <= 1:
                    targets.append((t.name, c))
        by_name, by_pk_name, by_form = defaultdict(list), defaultdict(list), defaultdict(list)
        for i, (rt, rc) in enumerate(targets):
            by_name[rc.name.lower()].append(i)
            if rc.pk and len(compact(rc.name)) >= 5:
                by_pk_name[rc.name.lower()].append(i)
            rel = _RELATIONS.get(rt, ("", rt))[1]
            for f in _singulars(rel):
                by_form[compact(f) + compact(rc.name)].append(i)
        linked = {frozenset((a, b)) for a, _, b, _ in self.joins}
        declared = {t: frozenset(self.component(t)) for t in self.tables}
        found = []
        for t in self.tables.values():
            npk = sum(x.pk for x in t.columns)
            for c in t.columns:
                if c.fk:
                    continue
                # Una columna que es por sí sola la clave no apunta a otra tabla; una parte
                # de una clave compuesta (tabla puente como stk_lvl) sí puede.
                own_key = c.pk and npk == 1
                low, comp = c.name.lower(), compact(c.name)
                cand = set(by_name.get(low, [])) | set(by_form.get(comp, []))
                for k, ch in enumerate(low):
                    if ch == "_":
                        cand.update(by_pk_name.get(low[k + 1:], []))
                if not cand:
                    continue
                # Primero las tablas del mismo esquema: una coincidencia en otro esquema
                # no debe tapar la buena (public.match.league_id -> sports.league).
                ordered = sorted(cand)
                same_schema = [i for i in ordered if self.tables[targets[i][0]].schema == t.schema]
                for group in (same_schema, [i for i in ordered if i not in same_schema]):
                    same_matches, table_matches = [], []
                    for i in group:
                        rt, rc = targets[i]
                        if rt == t.name or family(rc.type) != family(c.type):
                            continue
                        keylike = rc.pk or re.search(r"(id|code|key|uuid|ref|no)$", compact(rc.name))
                        separate = (declared[t.name] != declared[rt]
                                    and len(declared[t.name]) > 1 and len(declared[rt]) > 1)
                        # Un nombre específico (itm_id, cust_no) puede unir grupos separados;
                        # uno corto o genérico (id, code) no, porque coincide por azar entre bases distintas.
                        specific = len(comp) >= 5 and rc.pk
                        if (low == rc.name.lower() and comp not in GENERIC_COLUMNS
                                and keylike and not own_key and (specific or not separate)):
                            same_matches.append((rt, rc.name, rc.pk))
                        # Prefijo de rol delante de la clave: orig_site_id -> site_mst.site_id.
                        elif (rc.pk and len(compact(rc.name)) >= 5 and not own_key
                                and low.endswith("_" + rc.name.lower())):
                            table_matches.append((rt, rc.name, True))
                        # El nombre de la tabla dentro de la columna es indicio fuerte: puede unir grupos separados.
                        elif i in by_form.get(comp, ()) and not own_key:
                            table_matches.append((rt, rc.name, rc.pk))
                    if same_matches or table_matches:
                        break
                # Si alguna coincidencia es la clave primaria, las columnas solo únicas no compiten.
                if any(pk for _, _, pk in same_matches):
                    same_matches = [m for m in same_matches if m[2]]
                matches = [(rt, rc) for rt, rc, _ in (same_matches or table_matches)]
                if 1 <= len(matches) <= 2:
                    for rt, rc in matches:
                        if frozenset((t.name, rt)) not in linked:
                            found.append((t.name, c.name, rt, rc))
        if dsn and found:
            try:
                with psycopg.connect(dsn, autocommit=True, options="-c statement_timeout=3000") as conn:
                    found = [j for j in found if _values_included(conn, *j)]
            except psycopg.Error:
                found = []
        for j in found:
            self.joins.append(j)
            self.inferred.add(j)

    # ---------- carga ----------

    @classmethod
    def load(cls, dsn: str, schemas: list[str] | None = None) -> "Catalog":
        """schemas: esquemas a leer; por defecto todos los que el usuario puede usar,
        salvo los del sistema. Incluye tablas, tablas particionadas (no sus
        particiones), vistas, vistas materializadas y tablas externas."""
        with psycopg.connect(dsn, autocommit=True) as conn:
            path = conn.execute("SELECT current_schemas(false)").fetchone()[0] or []
            if not schemas:
                schemas = [r[0] for r in conn.execute(
                    "SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg\\_%' "
                    "AND nspname <> 'information_schema' AND has_schema_privilege(oid, 'USAGE') "
                    "ORDER BY nspname").fetchall()]
            cols = conn.execute(
                """
                SELECT n.nspname, c.relname, c.relkind,
                       CASE WHEN c.relkind = 'p' THEN (SELECT COALESCE(sum(GREATEST(p.reltuples, 0)), 0)
                                                       FROM pg_inherits i JOIN pg_class p ON p.oid = i.inhrelid
                                                       WHERE i.inhparent = c.oid)
                            ELSE GREATEST(c.reltuples, 0) END::bigint,
                       a.attname, format_type(a.atttypid, NULL), NOT a.attnotnull
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
                WHERE n.nspname = ANY(%s) AND c.relkind IN ('r', 'p', 'v', 'm', 'f') AND NOT c.relispartition
                  AND has_table_privilege(c.oid, 'SELECT')
                ORDER BY n.nspname, c.relname, a.attnum
                """, (schemas,)).fetchall()
            keys = conn.execute(
                """
                SELECT c.contype, n.nspname, rel.relname, a.attname, fn.nspname, frel.relname, fa.attname
                FROM pg_constraint c
                JOIN pg_namespace n ON n.oid = c.connamespace
                JOIN pg_class rel ON rel.oid = c.conrelid
                CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(attnum, i)
                JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum
                LEFT JOIN pg_class frel ON frel.oid = c.confrelid
                LEFT JOIN pg_namespace fn ON fn.oid = frel.relnamespace
                LEFT JOIN pg_attribute fa ON fa.attrelid = c.confrelid AND fa.attnum = c.confkey[k.i]
                WHERE n.nspname = ANY(%s) AND c.contype IN ('p', 'f')
                """, (schemas,)).fetchall()
            stats = conn.execute(
                "SELECT schemaname, tablename, attname, n_distinct, null_frac, most_common_vals::text, "
                "most_common_freqs, histogram_bounds::text FROM pg_stats WHERE schemaname = ANY(%s) "
                "ORDER BY inherited", (schemas,)).fetchall()

        # Esquema por defecto: el primero de search_path que se ha leído (o el único).
        loaded = list(dict.fromkeys(r[0] for r in cols))
        default = next((sc for sc in path if sc in loaded), loaded[0] if len(loaded) == 1 else None)

        def display(schema: str, rel: str) -> str:
            return rel if schema == default else f"{schema}.{rel}"

        kinds = {"r": "table", "p": "table", "v": "view", "m": "materialized view", "f": "foreign table"}
        tables: dict[str, Table] = {}
        _RELATIONS.clear()
        for schema, rel, relkind, nrows, cname, dtype, nullable in cols:
            name = display(schema, rel)
            if name not in tables:
                tables[name] = Table(name, int(nrows), [], schema=schema, kind=kinds[relkind])
                _RELATIONS[name] = (schema, rel)
            tables[name].columns.append(Column(cname, _short_type(dtype), nullable))
        for kind, schema, rel, cname, rschema, rtable, rcol in keys:
            table = tables.get(display(schema, rel))
            col = table and table.column(cname)
            if not col:
                continue
            if kind == "p":
                col.pk = True
            elif rtable and display(rschema, rtable) in tables:
                col.fk = f"{display(rschema, rtable)}.{rcol}"
        for schema, rel, cname, n_distinct, null_frac, mcv, freqs, hist in stats:
            tname = display(schema, rel)
            col = tables.get(tname) and tables[tname].column(cname)
            if not col:
                continue
            col.null_frac = null_frac
            # n_distinct negativo = fracción de las filas.
            n = tables[tname].rows
            col.n_distinct = n_distinct if n_distinct >= 0 else -n_distinct * n
            values = _parse_pg_array(mcv)
            col.common = list(zip(values, freqs or []))
            bounds = _parse_pg_array(hist)
            if bounds:
                col.bounds = (bounds[0], bounds[-1])
        _load_small_tables(dsn, tables)
        return cls(tables, dsn)

    # ---------- notas ----------

    def add_note(self, about: str, text: str) -> str:
        parts = [p.strip().strip('"') for p in about.split(".")]
        table = None
        for k in range(len(parts), 0, -1):   # 'sales.orders.status', 'orders.status', 'orders'
            name = self.resolve(".".join(parts[:k]))
            if name:
                table = self.tables[name]
                break
        if not table:
            return None
        line = f"{about}: {text}" if "." in about else text
        if line not in table.notes:
            table.notes.append(line)
            self._build_index()
        return table.name

    # ---------- búsqueda ----------

    def _build_index(self) -> None:
        """Índice BM25 de tablas: nombre (peso 3), columnas (2), valores frecuentes (1) y notas (2)."""
        self._docs: dict[str, Counter] = {}
        self._col_terms: dict[tuple[str, str], set[str]] = {}
        self._compact: dict[str, list[str]] = {}
        self._ident: dict[str, tuple[set[str], set[str]]] = {}
        for t in self.tables.values():
            tf: Counter = Counter()
            for w in tokenize(t.name):
                tf[w] += 3
            for c in t.columns:
                terms = set(tokenize(c.name))
                for w in terms:
                    tf[w] += 2
                for value, _ in c.common[:10]:
                    vt = set(tokenize(value)) | ({value.lower()} if len(value) <= 20 else set())
                    terms |= vt
                    for w in vt:
                        tf[w] += 1
                self._col_terms[(t.name, c.name)] = terms
            self._compact[t.name] = [re.sub(r"[^a-z0-9]", "", c.name.lower()) for c in t.columns]
            self._ident[t.name] = (set(tokenize(t.name)), {w for c in t.columns for w in tokenize(c.name)})
            for note in t.notes:
                for w in tokenize(note):
                    tf[w] += 2
            for row in t.content:
                for w in {w for v in row for w in tokenize(v)}:
                    tf[w] += 1
            self._docs[t.name] = tf
        # La especificidad (idf) de una palabra se cuenta por familias de tablas, no por
        # tablas: orders, orders_hist y orders_bak_2023 no hacen que "orders" sea más común.
        self._family = _families(self.tables)
        groups: dict[str, set[str]] = defaultdict(set)
        for name, tf in self._docs.items():
            groups[self._family.get(name, name)].update(tf.keys())
        df: Counter = Counter()
        for words in groups.values():
            df.update(words)
        n = len(groups) or 1
        self._idf = {w: math.log(1 + (n - d + 0.5) / (d + 0.5)) for w, d in df.items()}
        self._avg_len = sum(sum(tf.values()) for tf in self._docs.values()) / n

    def search(self, intent: str) -> list[tuple[str, float]]:
        terms = tokenize(intent)
        raw = [t.lower() for t in re.findall(r"'([^']{1,40})'", intent or "")]
        terms += raw
        k1, b = 1.2, 0.75
        scores = {}
        for name, tf in self._docs.items():
            length = sum(tf.values())
            s = 0.0
            for w in dict.fromkeys(terms):   # orden fijo: la suma de decimales depende del orden
                f = tf.get(w, 0)
                if f:
                    s += self._idf[w] * f * (k1 + 1) / (f + k1 * (1 - b + b * length / self._avg_len))
            # Nombres sin separadores (avgscrwrite): la raíz de la palabra dentro del nombre.
            for w in dict.fromkeys(stem(t) for t in terms if len(t) >= 5):
                if any(w in c and w != c for c in self._compact.get(name, [])) and not tf.get(w):
                    s += 0.6 * self._idf.get(w, math.log(1 + len(self._docs)))
            s += self._abbrev_score(name, terms)
            if s > 0:
                scores[name] = s
        # Identificadores exactos: una columna poco común (NumGE1500, HGB) o el nombre
        # de una tabla escritos tal cual en la intención son indicios muy fuertes.
        for table, bonus in self._exact_hits(intent).items():
            scores[table] = scores.get(table, 0.0) + bonus
        ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
        if not ranked:
            return ranked
        # Las tablas que no se pueden unir con el grupo más probable pesan la mitad.
        # El grupo se elige sumando las puntuaciones de sus tablas, no solo por la mejor.
        totals: dict[frozenset, float] = {}
        for n, sc in ranked[:10]:
            key = frozenset(self.component(n))
            totals[key] = totals.get(key, 0.0) + sc
        component = max(totals, key=totals.get)
        ranked = [(n, s if n in component else s * 0.5) for n, s in ranked]
        return sorted(ranked, key=lambda kv: (-kv[1], kv[0]))

    def _abbrev_tokens(self, table: str, term: str) -> tuple[bool, bool]:
        """(en el nombre de la tabla, en alguna columna) si una abreviatura de term, o una
        palabra con la misma raíz (returned / returns), aparece ahí."""
        if len(term) < 4 or term in self._docs.get(table, {}):
            return False, False
        tname, cols = self._ident.get(table, (set(), set()))
        root = stem(term) if len(term) >= 5 else None

        # La raíz común solo cuenta en el nombre de la tabla: en columnas metía ruido
        # ("playing" -> player_1 ... player_11 de match).
        same_root = any(root is not None and len(w) >= 4 and stem(w) == root for w in tname)
        return same_root or any(is_abbrev(w, term) for w in tname), any(is_abbrev(w, term) for w in cols)

    def _abbrev_score(self, table: str, terms: list[str]) -> float:
        """Nombres abreviados de estilo heredado (shp_hdr, itm, cust_no): la palabra
        completa de la intención puntúa en la tabla, con menos peso que una coincidencia."""
        s = 0.0
        full = math.log(1 + len(self._docs))
        for w in dict.fromkeys(terms):
            in_name, in_cols = self._abbrev_tokens(table, w)
            if in_name:
                s += 0.8 * full
            elif in_cols:
                s += 0.3 * full
        return s

    def _exact_hits(self, intent: str) -> dict[str, float]:
        words = {w.lower() for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", intent or "") if len(w) >= 3}
        if not hasattr(self, "_col_owners"):
            owners: dict[str, set[str]] = defaultdict(set)
            for t in self.tables.values():
                for c in t.columns:
                    owners[c.name.lower()].add(t.name)
            self._col_owners = owners
        # Al menos lo que vale una palabra que solo aparece en una tabla (≈4 con 75 tablas):
        # con un bonus fijo, en una base grande el nombre exacto pesaba menos que una palabra suelta.
        n = len(set(self._family.get(t, t) for t in self.tables))
        bonus = max(4.0, math.log(1 + (n - 0.5) / 1.5))
        out: dict[str, float] = defaultdict(float)
        for w in sorted(words):
            # Un nombre sin esquema puede coincidir con tablas de varios esquemas: cuentan todas.
            for named in self.tables_named(w):
                out[named] += bonus
            tables = self._col_owners.get(w, set())
            if 1 <= len(tables) <= 2 and w not in GENERIC_COLUMNS:
                for t in sorted(tables):
                    out[t] += bonus
        return out

    def intent_terms(self, intent: str) -> list[str]:
        terms = tokenize(intent) + [t.lower() for t in re.findall(r"'([^']{1,40})'", intent or "")]
        return list(dict.fromkeys(terms))

    def named_tables(self, intent: str) -> list[str]:
        """Tablas que la intención nombra literalmente, en orden de aparición."""
        words = re.findall(r'"([^"]+)"|([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)', intent or "")
        out = []
        for quoted, plain in words:
            name = self.resolve(quoted or plain.lower())
            if name and name not in out:
                out.append(name)
        return out

    def tables_named(self, name: str) -> list[str]:
        """Todas las tablas que se llaman así, con o sin esquema."""
        self.resolve(name)   # construye el índice por relación
        return list(dict.fromkeys(([name] if name in self.tables else []) + self._by_rel.get(name.lower(), [])))

    def resolve(self, name: str) -> str | None:
        """Nombre mostrado de una tabla a partir de como la escribe el agente:
        'orders', 'sales.orders' o la relación sin esquema si no es ambigua."""
        if not hasattr(self, "_by_rel"):
            by_rel: dict[str, list[str]] = defaultdict(list)
            for t in self.tables:
                by_rel[_RELATIONS.get(t, ("", t))[1].lower()].append(t)
            self._by_rel = by_rel
        if name in self.tables:
            return name
        found = self._by_rel.get(name.lower(), [])
        return found[0] if len(found) == 1 else None

    def hits(self, table: str, terms: list[str]) -> set[str]:
        """Términos de la intención que aparecen en la tabla (nombre, columnas, valores o notas)."""
        tf = self._docs.get(table, {})
        compact = self._compact.get(table, [])
        out = set()
        for t in terms:
            if tf.get(t) or (len(t) >= 5 and any(stem(t) in c for c in compact)) or any(self._abbrev_tokens(table, t)):
                out.add(t)
        return out

    def weight(self, term: str) -> float:
        return self._idf.get(term, self._idf.get(stem(term), 1.0))

    def path(self, a: str, b: str, max_len: int = 3) -> list[str]:
        """Tablas intermedias del camino más corto por claves foráneas entre a y b."""
        prev, todo = {a: None}, [a]
        while todo:
            nxt = []
            for t in todo:
                for nb in sorted(self.neighbors(t)):
                    if nb not in prev:
                        prev[nb] = t
                        nxt.append(nb)
            if b in prev:
                break
            todo = nxt
        if b not in prev:
            return []
        out, cur = [], prev[b]
        while cur and cur != a:
            out.append(cur)
            cur = prev[cur]
        return out[::-1] if len(out) < max_len else []

    def select(self, intent: str, max_tables: int = 4) -> list[str]:
        """Tablas que cubren la intención, todas del mismo grupo unible.

        Empieza por la mejor según la búsqueda; añade las que nombra la intención,
        las que aportan términos nuevos y las vecinas por join con algún término;
        al final, las intermedias para poder unirlas.
        """
        ranked = self.search(intent)
        if not ranked:
            return []
        terms = self.intent_terms(intent)
        top_name, top_score = ranked[0]
        component = self.component(top_name)
        score = dict(ranked)
        chosen = [top_name]
        for n in self.named_tables(intent):
            if n not in chosen and n in component and len(chosen) < max_tables:
                chosen.append(n)
        covered = set().union(*(self.hits(t, terms) for t in chosen))

        def gain(n: str) -> float:
            g = sum(self.weight(t) for t in sorted(self.hits(n, terms) - covered))
            return g + score.get(n, 0.0) / top_score

        candidates = [n for n, _ in ranked[1:12] if n in component]
        while len(chosen) < max_tables:
            pool = [n for n in candidates if n not in chosen]
            best = max(pool, key=gain, default=None)
            if not best or gain(best) < 1.2:
                break
            chosen.append(best)
            covered |= self.hits(best, terms)
        # Vecinas directas con algún término de la intención (la tabla de idiomas de cards, etc.).
        for t in list(chosen):
            for nb in sorted(self.neighbors(t), key=lambda n: (-score.get(n, 0.0), n)):
                if len(chosen) >= max_tables + 1:
                    break
                if nb not in chosen and score.get(nb, 0.0) >= 0.25 * top_score:
                    chosen.append(nb)
        # Tablas intermedias para que lo elegido se pueda unir.
        for t in list(chosen[1:]):
            for mid in self.path(chosen[0], t):
                if mid not in chosen:
                    chosen.append(mid)
        return chosen

    def component(self, table: str) -> set[str]:
        seen, todo = {table}, [table]
        while todo:
            for nb in self.neighbors(todo.pop()):
                if nb not in seen:
                    seen.add(nb)
                    todo.append(nb)
        return seen

    def column_matches(self, table: str, intent: str) -> set[str]:
        terms = set(tokenize(intent)) | {t.lower() for t in re.findall(r"'([^']{1,40})'", intent or "")}
        stems = {stem(t) for t in terms if len(t) >= 5}
        out = set()
        for (t, c), ct in self._col_terms.items():
            if t != table:
                continue
            compact = re.sub(r"[^a-z0-9]", "", c.lower())
            if (ct & terms or any(w in compact for w in stems)
                    or any(is_abbrev(tok, w) for tok in tokenize(c) for w in terms if len(w) >= 4)):
                out.add(c)
        return out

    def ambiguities(self, intent: str, tables: list[str], limit: int = 3) -> list[tuple[str, list[tuple[str, str]]]]:
        """Conceptos de la intención que están en columnas de varias tablas mostradas
        (p. ej. diagnosis en patient y en examination). No cuenta las claves de join,
        que son el mismo dato, ni nombres genéricos como date o type, que en cada
        tabla significan otra cosa."""
        terms = [t for t in tokenize(intent) if len(t) >= 4 and not t.isdigit()]
        phrases = [(t, False) for t in terms] + [(a + b, True) for a, b in zip(terms, terms[1:])]
        keys = {(a, ac) for a, ac, _, _ in self.joins} | {(b, bc) for _, _, b, bc in self.joins}
        out, seen = [], set()
        for p, bigram in phrases:
            root = stem(p) if len(p) >= 5 else p
            cols = []
            for t in tables:
                for c in self.tables[t].columns:
                    comp = re.sub(r"[^a-z0-9]", "", c.name.lower())
                    if c.pk or c.fk or (t, c.name) in keys or comp.endswith("id"):
                        continue
                    single = not bigram and p not in AMBIGUOUS_GENERIC and comp in (p, root, p + "s")
                    if single or (bigram and p in comp):
                        cols.append((t, c.name))
            if len({t for t, _ in cols}) >= 2 and frozenset(cols) not in seen:
                seen.add(frozenset(cols))
                out.append((p, cols))
        return out[:limit]

    def neighbors(self, table: str) -> set[str]:
        out = set()
        for a, _, b, _ in self.joins:
            if a == table:
                out.add(b)
            elif b == table:
                out.add(a)
        out.discard(table)
        return out

    def join_lines(self, tables: list[str]) -> list[str]:
        chosen = set(tables)
        lines = []
        for a, ac, b, bc in self.joins:
            if a in chosen and b in chosen:
                guess = " (inferred)" if (a, ac, b, bc) in self.inferred else ""
                lines.append(f"{quote_table(a)}.{quote_ident(ac)} = {quote_table(b)}.{quote_ident(bc)}{guess}")
        return sorted(set(lines))

    def all_identifiers(self) -> dict[str, list[str]]:
        return {t.name: [c.name for c in t.columns] for t in self.tables.values()}


def _short_type(dtype: str) -> str:
    if dtype.endswith("[]"):
        return _short_type(dtype[:-2]) + "[]"
    return {
        "character varying": "varchar", "timestamp without time zone": "timestamp",
        "timestamp with time zone": "timestamptz", "double precision": "float8",
        "character": "char", "boolean": "bool", "integer": "int",
    }.get(dtype, dtype)
