from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))

from models import QueryRecord

STARTER_RECIPES = (
    (
        "list-internal-methods",
        "List all non-test internal methods with file and line numbers",
        "methods,inventory,symbols",
        "any",
        """@main def main(): Unit = {
  cpg.method.isExternal(false).l
    .filterNot(m => m.name.startsWith("<") || m.filename.contains("_test."))
    .sortBy(m => (m.filename, m.lineNumber.getOrElse(0)))
    .foreach(m => println(s"${m.filename}:${m.lineNumber.getOrElse(0)} ${m.fullName}"))
}""",
    ),
    (
        "trace-callers-callees",
        "Trace callers and callees for functions matching a keyword",
        "callgraph,callers,callees,hotpaths",
        "any",
        """@main def main(): Unit = {
  val pattern = "(?i).*process.*"
  cpg.method.isExternal(false).name(pattern).l.foreach { m =>
    val callers = m.caller.isExternal(false).name.distinct.l.mkString(", ")
    val callees = m.callee.name.filterNot(_.startsWith("<")).distinct.l.mkString(", ")
    println(s"${m.fullName} | callers=[$callers] | callees=[$callees]")
  }
}""",
    ),
    (
        "find-http-handlers",
        "Find HTTP handlers, route registrations, and server entrypoints",
        "http,routes,handlers,api,entrypoints",
        "any",
        """@main def main(): Unit = {
  cpg.call.name("(?i)(Handle|HandleFunc|Get|Post|Put|Delete|Patch|Route|Listen).*").l
    .foreach(c => println(s"${c.file.name.headOption.getOrElse("?")}:${c.lineNumber.getOrElse(0)} -> ${c.code.replace("\\n", " ")}"))
}""",
    ),
    (
        "locate-database-sinks",
        "Locate database queries, SQL calls, and persistence sinks",
        "database,sql,sinks,storage,persistence",
        "any",
        """@main def main(): Unit = {
  cpg.call.l.filter { c =>
    val full = c.methodFullName.toLowerCase
    val name = c.name.toLowerCase
    full.contains("sql") || full.contains("pgx") || name.matches(".*(query|exec|insert|update|delete|commit).*")
  }.foreach(c => println(s"${c.file.name.headOption.getOrElse("?")}:${c.lineNumber.getOrElse(0)} in ${c.method.name} -> ${c.methodFullName}"))
}""",
    ),
)


def derive_base_name(intent: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", intent.strip().lower()).strip("-")
    trimmed = cleaned[:56].rstrip("-")
    return trimmed or "query"


def allocate_unique_name(conn: sqlite3.Connection, base_name: str) -> str:
    candidate = base_name
    suffix = 2
    while conn.execute("SELECT 1 FROM queries WHERE name = ?", (candidate,)).fetchone() is not None:
        candidate = f"{base_name[:56].rstrip('-')}-{suffix}"
        suffix += 1
    return candidate


def build_fts_match_expression(raw_query: str) -> str:
    tokens = re.findall(r"[a-zA-Z0-9_]+", raw_query.lower())
    filtered = [token for token in tokens if len(token) >= 2]
    if not filtered:
        return ""
    quoted_terms = [f'"{token}"*' for token in filtered[:12]]
    return " OR ".join(quoted_terms)


def row_to_query_record(row: sqlite3.Row, rank_score: float = 0.0) -> QueryRecord:
    return QueryRecord(
        record_id=int(row["id"]),
        name=str(row["name"]),
        intent=str(row["intent"]),
        tags=str(row["tags"]),
        language=str(row["language"]),
        repo_name=str(row["repo_name"]),
        script_source=str(row["script_source"]),
        is_inline=bool(row["is_inline"]),
        script_path=str(row["script_path"]),
        success=bool(row["success"]),
        output_preview=str(row["output_preview"]),
        execution_ms=int(row["execution_ms"]),
        use_count=int(row["use_count"]),
        created_at=str(row["created_at"]),
        last_used_at=str(row["last_used_at"]),
        rank_score=rank_score,
    )


class QueryLibrary:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize_schema()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.db_path), timeout=15)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                PRAGMA journal_mode=WAL;

                CREATE TABLE IF NOT EXISTS queries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    script_hash TEXT NOT NULL UNIQUE,
                    intent TEXT NOT NULL,
                    tags TEXT NOT NULL DEFAULT '',
                    language TEXT NOT NULL DEFAULT 'unknown',
                    repo_name TEXT NOT NULL DEFAULT '',
                    script_source TEXT NOT NULL,
                    is_inline INTEGER NOT NULL DEFAULT 1,
                    script_path TEXT NOT NULL DEFAULT '',
                    success INTEGER NOT NULL DEFAULT 1,
                    output_preview TEXT NOT NULL DEFAULT '',
                    execution_ms INTEGER NOT NULL DEFAULT 0,
                    use_count INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    last_used_at TEXT NOT NULL
                );
                """
            )
            self._migrate_name_column(conn)
            self._ensure_fts_schema(conn)
            count_row = conn.execute("SELECT COUNT(*) AS cnt FROM queries").fetchone()
            if count_row is not None and int(count_row["cnt"]) == 0:
                self._seed_starter_recipes(conn)

    def _migrate_name_column(self, conn: sqlite3.Connection) -> None:
        columns = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(queries)").fetchall()
        }
        if "name" not in columns:
            conn.execute("ALTER TABLE queries ADD COLUMN name TEXT NOT NULL DEFAULT ''")

        starter_names_by_source = {
            source.strip(): name for name, _, _, _, source in STARTER_RECIPES
        }
        unnamed_rows = conn.execute(
            "SELECT id, intent, script_source FROM queries WHERE name = '' ORDER BY id ASC"
        ).fetchall()
        for row in unnamed_rows:
            source_key = str(row["script_source"]).strip()
            preferred = (
                starter_names_by_source[source_key]
                if source_key in starter_names_by_source
                else derive_base_name(str(row["intent"]))
            )
            assigned_name = allocate_unique_name(conn, preferred)
            conn.execute(
                "UPDATE queries SET name = ? WHERE id = ?",
                (assigned_name, int(row["id"])),
            )

        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_queries_name ON queries(name)")

    def _ensure_fts_schema(self, conn: sqlite3.Connection) -> None:
        fts_columns = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(queries_fts)").fetchall()
        }
        expected_columns = {"name", "intent", "tags", "language", "script_source", "output_preview"}
        if fts_columns == expected_columns:
            return

        conn.executescript(
            """
            DROP TRIGGER IF EXISTS queries_ai;
            DROP TRIGGER IF EXISTS queries_ad;
            DROP TRIGGER IF EXISTS queries_au;
            DROP TABLE IF EXISTS queries_fts;

            CREATE VIRTUAL TABLE queries_fts USING fts5(
                name,
                intent,
                tags,
                language,
                script_source,
                output_preview,
                content='queries',
                content_rowid='id',
                tokenize='porter unicode61'
            );

            CREATE TRIGGER queries_ai AFTER INSERT ON queries BEGIN
                INSERT INTO queries_fts(rowid, name, intent, tags, language, script_source, output_preview)
                VALUES (new.id, new.name, new.intent, new.tags, new.language, new.script_source, new.output_preview);
            END;

            CREATE TRIGGER queries_ad AFTER DELETE ON queries BEGIN
                INSERT INTO queries_fts(queries_fts, rowid, name, intent, tags, language, script_source, output_preview)
                VALUES ('delete', old.id, old.name, old.intent, old.tags, old.language, old.script_source, old.output_preview);
            END;

            CREATE TRIGGER queries_au AFTER UPDATE ON queries BEGIN
                INSERT INTO queries_fts(queries_fts, rowid, name, intent, tags, language, script_source, output_preview)
                VALUES ('delete', old.id, old.name, old.intent, old.tags, old.language, old.script_source, old.output_preview);
                INSERT INTO queries_fts(rowid, name, intent, tags, language, script_source, output_preview)
                VALUES (new.id, new.name, new.intent, new.tags, new.language, new.script_source, new.output_preview);
            END;

            INSERT INTO queries_fts(queries_fts) VALUES('rebuild');
            """
        )

    def _seed_starter_recipes(self, conn: sqlite3.Connection) -> None:
        now = datetime.now(timezone.utc).isoformat()
        for name, intent, tags, language, source in STARTER_RECIPES:
            script_hash = hashlib.sha256(source.strip().encode("utf-8")).hexdigest()
            conn.execute(
                """
                INSERT OR IGNORE INTO queries (
                    name, script_hash, intent, tags, language, repo_name,
                    script_source, is_inline, script_path, success,
                    output_preview, execution_ms, use_count, created_at, last_used_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    name,
                    script_hash,
                    intent,
                    tags,
                    language,
                    "starter-template",
                    source,
                    1,
                    "",
                    1,
                    "Starter recipe ready to run against any CPG.",
                    0,
                    1,
                    now,
                    now,
                ),
            )

    def get_by_name(self, script_name: str) -> QueryRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM queries WHERE name = ?",
                (script_name,),
            ).fetchone()
            if row is None:
                return None
            return row_to_query_record(row)

    def record_execution(
        self,
        name: str,
        intent: str,
        tags: str,
        language: str,
        repo_name: str,
        script_source: str,
        is_inline: bool,
        script_path: str,
        success: bool,
        output_preview: str,
        execution_ms: int,
    ) -> QueryRecord:
        now = datetime.now(timezone.utc).isoformat()
        trimmed_preview = output_preview[:1500]
        script_hash = hashlib.sha256(script_source.strip().encode("utf-8")).hexdigest()

        with self._connect() as conn:
            existing_by_name = (
                conn.execute(
                    "SELECT id, script_hash FROM queries WHERE name = ?",
                    (name,),
                ).fetchone()
                if name
                else None
            )

            if existing_by_name is not None:
                record_id = int(existing_by_name["id"])
                hash_owner = conn.execute(
                    "SELECT id FROM queries WHERE script_hash = ? AND id != ?",
                    (script_hash, record_id),
                ).fetchone()
                if hash_owner is not None:
                    raise ValueError(
                        f"Script source is already saved under another record (id={int(hash_owner['id'])})"
                    )
                conn.execute(
                    """
                    UPDATE queries
                    SET intent = CASE WHEN ? != '' THEN ? ELSE intent END,
                        tags = CASE WHEN ? != '' THEN ? ELSE tags END,
                        language = ?,
                        repo_name = ?,
                        script_hash = ?,
                        script_source = ?,
                        success = ?,
                        output_preview = ?,
                        execution_ms = ?,
                        use_count = use_count + 1,
                        last_used_at = ?
                    WHERE id = ?
                    """,
                    (
                        intent.strip(),
                        intent.strip(),
                        tags.strip(),
                        tags.strip(),
                        language,
                        repo_name,
                        script_hash,
                        script_source,
                        1 if success else 0,
                        trimmed_preview,
                        execution_ms,
                        now,
                        record_id,
                    ),
                )
                updated_row = conn.execute(
                    "SELECT * FROM queries WHERE id = ?",
                    (record_id,),
                ).fetchone()
                return row_to_query_record(updated_row)

            existing_by_hash = conn.execute(
                "SELECT id FROM queries WHERE script_hash = ?",
                (script_hash,),
            ).fetchone()
            if existing_by_hash is not None:
                record_id = int(existing_by_hash["id"])
                conn.execute(
                    """
                    UPDATE queries
                    SET name = CASE WHEN ? != '' THEN ? ELSE name END,
                        tags = CASE WHEN ? != '' THEN ? ELSE tags END,
                        language = ?,
                        repo_name = ?,
                        success = ?,
                        output_preview = ?,
                        execution_ms = ?,
                        use_count = use_count + 1,
                        last_used_at = ?
                    WHERE id = ?
                    """,
                    (
                        name,
                        name,
                        tags.strip(),
                        tags.strip(),
                        language,
                        repo_name,
                        1 if success else 0,
                        trimmed_preview,
                        execution_ms,
                        now,
                        record_id,
                    ),
                )
                updated_row = conn.execute(
                    "SELECT * FROM queries WHERE id = ?",
                    (record_id,),
                ).fetchone()
                return row_to_query_record(updated_row)

            final_name = name if name else allocate_unique_name(conn, derive_base_name(intent))
            cursor = conn.execute(
                """
                INSERT INTO queries (
                    name, script_hash, intent, tags, language, repo_name,
                    script_source, is_inline, script_path, success,
                    output_preview, execution_ms, use_count, created_at, last_used_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    final_name,
                    script_hash,
                    intent.strip(),
                    tags.strip(),
                    language,
                    repo_name,
                    script_source,
                    1 if is_inline else 0,
                    script_path,
                    1 if success else 0,
                    trimmed_preview,
                    execution_ms,
                    now,
                    now,
                ),
            )
            inserted_row = conn.execute(
                "SELECT * FROM queries WHERE id = ?",
                (int(cursor.lastrowid),),
            ).fetchone()
            return row_to_query_record(inserted_row)

    def search(
        self,
        query: str,
        language: str = "",
        only_successful: bool = True,
        limit: int = 5,
    ) -> list[QueryRecord]:
        clamped_limit = max(1, min(limit, 25))
        fts_expression = build_fts_match_expression(query)
        rows: list[sqlite3.Row] = []

        with self._connect() as conn:
            if fts_expression:
                sql = """
                    SELECT q.*, bm25(queries_fts, 5.0, 4.0, 2.5, 1.0, 1.5, 0.5) AS rank_score
                    FROM queries_fts
                    JOIN queries q ON q.id = queries_fts.rowid
                    WHERE queries_fts MATCH ?
                """
                params: list[object] = [fts_expression]
                if only_successful:
                    sql += " AND q.success = 1"
                if language:
                    sql += " AND (q.language = ? OR q.language = 'any')"
                    params.append(language)
                sql += " ORDER BY rank_score ASC, q.use_count DESC, q.last_used_at DESC LIMIT ?"
                params.append(clamped_limit)
                rows = conn.execute(sql, params).fetchall()

            if not rows:
                fallback_sql = "SELECT q.*, 0.0 AS rank_score FROM queries q WHERE 1=1"
                fallback_params: list[object] = []
                if only_successful:
                    fallback_sql += " AND q.success = 1"
                if language:
                    fallback_sql += " AND (q.language = ? OR q.language = 'any')"
                    fallback_params.append(language)
                fallback_sql += " ORDER BY q.use_count DESC, q.last_used_at DESC LIMIT ?"
                fallback_params.append(clamped_limit)
                rows = conn.execute(fallback_sql, fallback_params).fetchall()

        records: list[QueryRecord] = []
        for row in rows:
            records.append(row_to_query_record(row, rank_score=float(row["rank_score"])))
        return records
