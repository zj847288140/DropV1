"""SQLite 元数据仓储（Repository 模式）。仅依赖 paths 模块。

所有列表查询都走 SQL 分页（LIMIT/OFFSET），不再把整表读进内存；
十万级文件时主界面只渲染当前页，避免内存膨胀与排序卡顿。
"""
from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .categories import CATEGORY_INFO, category_for
from .config import workspace_key
from .paths import DATABASE_FILE
from .snippet import build_snippet

SORT_FIELDS = {
    "filename": "filename",
    "path": "new_path",
    "size": "file_size",
    "tags": "tags",
    "category": "category",
    "created_at": "created_at",
    "mtime": "mtime",
    "ext": "ext",
}

# 类型筛选中「文件夹」的取值；ext 列只存文件扩展名，用该值单独标识目录。
DIR_TYPE_VALUE = "__dirs__"

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    original_path TEXT    NOT NULL,
    new_path      TEXT    NOT NULL,
    filename      TEXT    NOT NULL,
    ext           TEXT    NOT NULL,
    file_size     INTEGER NOT NULL,
    created_at    TEXT    NOT NULL,
    tags          TEXT    NOT NULL DEFAULT '',
    is_dir        INTEGER NOT NULL DEFAULT 0,
    category      TEXT    NOT NULL DEFAULT '',
    content       TEXT    NOT NULL DEFAULT '',
    md5           TEXT    NOT NULL DEFAULT '',
    workspace     TEXT    NOT NULL DEFAULT '',
    mtime         REAL    NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_files_filename ON files(filename);
CREATE INDEX IF NOT EXISTS idx_files_path ON files(new_path);
CREATE INDEX IF NOT EXISTS idx_files_tags ON files(tags);
CREATE INDEX IF NOT EXISTS idx_files_category ON files(category);
CREATE INDEX IF NOT EXISTS idx_files_workspace ON files(workspace);
CREATE INDEX IF NOT EXISTS idx_files_created ON files(created_at);
CREATE INDEX IF NOT EXISTS idx_files_size ON files(file_size);
CREATE INDEX IF NOT EXISTS idx_files_ws_path ON files(workspace, new_path);
CREATE INDEX IF NOT EXISTS idx_files_ws_created ON files(workspace, created_at);
CREATE INDEX IF NOT EXISTS idx_files_ws_category ON files(workspace, category);
CREATE INDEX IF NOT EXISTS idx_files_path_md5 ON files(new_path, md5);
CREATE INDEX IF NOT EXISTS idx_files_md5_id ON files(md5, id);
CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(
    filename, tags, content,
    content='files',
    content_rowid='id',
    tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS files_ai AFTER INSERT ON files BEGIN
    INSERT INTO files_fts(rowid, filename, tags, content)
    VALUES (new.id, new.filename, new.tags, new.content);
END;
CREATE TRIGGER IF NOT EXISTS files_ad AFTER DELETE ON files BEGIN
    INSERT INTO files_fts(files_fts, rowid, filename, tags, content)
    VALUES ('delete', old.id, old.filename, old.tags, old.content);
END;
DROP TRIGGER IF EXISTS files_au;
CREATE TRIGGER files_au AFTER UPDATE OF filename, tags, content ON files BEGIN
    INSERT INTO files_fts(files_fts, rowid, filename, tags, content)
    VALUES ('delete', old.id, old.filename, old.tags, old.content);
    INSERT INTO files_fts(rowid, filename, tags, content)
    VALUES (new.id, new.filename, new.tags, new.content);
END;
CREATE TABLE IF NOT EXISTS drag_history (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id      TEXT    NOT NULL,
    filename      TEXT    NOT NULL,
    original_path TEXT    NOT NULL,
    new_path      TEXT    NOT NULL DEFAULT '',
    is_dir        INTEGER NOT NULL DEFAULT 0,
    file_size     INTEGER NOT NULL DEFAULT 0,
    status        TEXT    NOT NULL DEFAULT '',
    note          TEXT    NOT NULL DEFAULT '',
    md5           TEXT    NOT NULL DEFAULT '',
    created_at    TEXT    NOT NULL,
    workspace     TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_drag_history_batch ON drag_history(batch_id);
CREATE INDEX IF NOT EXISTS idx_drag_history_created ON drag_history(created_at);
CREATE INDEX IF NOT EXISTS idx_drag_history_ws ON drag_history(workspace);
CREATE TABLE IF NOT EXISTS drag_history_details (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id   TEXT    NOT NULL,
    step       INTEGER NOT NULL,
    detail     TEXT    NOT NULL,
    created_at TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_drag_details_batch ON drag_history_details(batch_id, step);
"""

MAX_CONTENT_CHARS = 20000
DEFAULT_PAGE_SIZE = 100


@dataclass
class FileRecord:
    id: int | None = None
    original_path: str = ""
    new_path: str = ""
    filename: str = ""
    ext: str = ""
    file_size: int = 0
    created_at: str = ""
    tags: str = ""
    is_dir: bool = False
    category: str = ""
    content: str = ""
    md5: str = ""
    workspace: str = ""
    mtime: float = 0.0
    snippet: str = ""
    hit_start: int = -1
    hit_end: int = -1


@dataclass
class DragRecord:
    """一次拖入的单条结果，用于拖拽区右键查看历史。"""

    id: int | None = None
    batch_id: str = ""
    filename: str = ""
    original_path: str = ""
    new_path: str = ""
    is_dir: bool = False
    file_size: int = 0
    status: str = ""
    note: str = ""
    md5: str = ""
    created_at: str = ""
    workspace: str = ""


class FileRepository:
    """把 SQL 细节封装在仓储层，上层只传递 FileRecord。"""

    def __init__(
        self,
        db_file: Path = DATABASE_FILE,
        root_provider: Callable[[], Path] | None = None,
        workspace_provider: Callable[[], str] | None = None,
    ) -> None:
        self._db_file = db_file
        self._root_provider = root_provider
        self._workspace_provider = workspace_provider
        self._local = threading.local()
        self._write_lock = threading.RLock()
        self._version = 0

    @contextmanager
    def _connection(self):
        yield self._connect()

    def _invalidate_cache(self) -> None:
        """数据变动后递增版本号，供上层感知（不再有整表内存缓存）。"""
        self._version += 1

    def _workspace_key(self) -> str:
        if self._workspace_provider is None:
            return ""
        return workspace_key(self._workspace_provider())

    def _root(self) -> Path:
        if self._root_provider is None:
            return Path()
        return Path(self._root_provider()).expanduser()

    def _store_path(self, value: str, root: Path | None = None) -> str:
        """写入时统一存绝对路径，保证「路径 + MD5」能唯一定位文件。

        旧库里的相对路径在 initialize 阶段迁移为绝对路径；目录外路径保持原样。
        """
        if not value:
            return value
        path = Path(value)
        if path.is_absolute():
            return str(path)
        base = root if root is not None else self._root()
        return str(base / path)

    def _display_path(self, value: str, root: Path | None = None) -> str:
        """读取时用当前归档根目录还原绝对路径；旧库绝对路径原样返回。"""
        if not self._root_provider or not value:
            return value
        path = Path(value)
        if path.is_absolute():
            return value
        base = root if root is not None else self._root()
        return str(base / path)

    def _connect(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self._db_file, check_same_thread=False, timeout=10)
            conn.row_factory = sqlite3.Row
            for pragma in (
                "PRAGMA busy_timeout = 8000",
                "PRAGMA cache_size = -32000",
                "PRAGMA temp_store = MEMORY",
                "PRAGMA synchronous = NORMAL",
            ):
                try:
                    conn.execute(pragma)
                except sqlite3.Error:
                    pass
            self._local.conn = conn
        return conn

    def close_thread_connection(self) -> None:
        """关闭当前线程的 SQLite 连接，供后台工作线程退出时调用。"""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            return
        try:
            conn.close()
        except sqlite3.Error:
            pass
        self._local.conn = None

    # ------------------------------------------------------------------
    # 查询条件构造
    # ------------------------------------------------------------------
    @staticmethod
    def _escape_like(value: str) -> str:
        """转义 LIKE 通配符，保证路径/关键词按字面量匹配。"""
        return (
            value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )

    def _stored_prefix(self, path_prefix: str, root: Path | None = None) -> str:
        if not path_prefix:
            return ""
        prefix_path = Path(path_prefix)
        if not prefix_path.is_absolute():
            prefix_path = Path(self._display_path(str(prefix_path), root))
        # 库内 new_path 统一存绝对路径，前缀同样按绝对形式匹配
        stored = self._store_path(str(prefix_path), root)
        return stored.rstrip("\\/").replace("/", "\\")

    def _build_where(
        self,
        keyword: str,
        path_prefix: str,
        category: str,
        tag: str,
        search_content: bool,
        include_dirs: bool,
        workspace: str,
        direct_children: bool = False,
        root: Path | None = None,
        extensions: tuple[str, ...] | list[str] = (),
    ) -> tuple[str, list[object]]:
        clauses: list[str] = []
        params: list[object] = []
        if direct_children:
            prefix = self._stored_prefix(path_prefix, root)
            if not prefix:
                return " WHERE 0", []
            clauses.append("new_path LIKE ? ESCAPE '\\'")
            params.append(self._escape_like(prefix) + "\\\\%")
            # 只取下一层：剩余部分不能再出现路径分隔符
            clauses.append("LENGTH(new_path) > ?")
            params.append(len(prefix) + 1)
            clauses.append("INSTR(SUBSTR(new_path, ?), '\\') = 0")
            params.append(len(prefix) + 2)
        elif not extensions:
            clauses.append("COALESCE(is_dir, 0) = ?")
            params.append(1 if include_dirs else 0)
        if extensions:
            # 类型筛选接管目录/文件的判定：勾选「文件夹」时允许目录，
            # 勾选扩展名时只保留对应文件；两者可同时勾选。
            exts = sorted({
                str(item).strip().lower().lstrip(".")
                for item in extensions
                if str(item).strip()
            })
            want_dirs = DIR_TYPE_VALUE in exts
            exts = [item for item in exts if item != DIR_TYPE_VALUE]
            if exts:
                placeholders = ", ".join("?" for _ in exts)
                expression = (
                    f"LTRIM(LOWER(COALESCE(ext, '')), '.') IN ({placeholders})"
                )
                params.extend(exts)
                if want_dirs:
                    expression = f"(COALESCE(is_dir, 0) = 1 OR {expression})"
                clauses.append(expression)
            elif want_dirs:
                clauses.append("COALESCE(is_dir, 0) = 1")
        if workspace:
            clauses.append("COALESCE(workspace, '') = ?")
            params.append(workspace)
        keyword = (keyword or "").strip()
        # 用双引号包裹表示精确匹配：走 filename 索引，不扫 FTS，也不做子串匹配。
        exact = len(keyword) >= 2 and keyword.startswith('"') and keyword.endswith('"')
        if exact:
            keyword = keyword[1:-1].strip()
        if keyword:
            if exact:
                clauses.append(
                    "(filename = ? COLLATE NOCASE OR tags = ? COLLATE NOCASE)"
                )
                params.extend([keyword, keyword])
            elif len(keyword) >= 3:
                # trigram 倒排索引：长度 >=3 的子串走索引，避免 LIKE '%x%' 全表扫描。
                quoted = '"' + keyword.replace('"', '""') + '"'
                match = quoted if search_content else (
                    f'filename:{quoted} OR tags:{quoted}'
                )
                clauses.append(
                    "id IN (SELECT rowid FROM files_fts WHERE files_fts MATCH ?)"
                )
                params.append(match)
            else:
                # trigram 无法索引不足 3 字符的词，短词仍用 LIKE。
                pattern = "%" + self._escape_like(keyword) + "%"
                if search_content:
                    clauses.append(
                        "(filename LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\' "
                        "OR COALESCE(content, '') LIKE ? ESCAPE '\\')"
                    )
                    params.extend([pattern, pattern, pattern])
                else:
                    clauses.append(
                        "(filename LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\')"
                    )
                    params.extend([pattern, pattern])
        if not direct_children and path_prefix:
            prefix = self._stored_prefix(path_prefix, root)
            clauses.append("new_path LIKE ? ESCAPE '\\'")
            params.append(self._escape_like(prefix) + "\\\\%")
        if not direct_children and category:
            # 分类按扩展名推断后存入 category 列，与文件所在目录名无关
            clauses.append("COALESCE(category, '') = ?")
            params.append(category)
        if tag:
            clauses.append("tags LIKE ? ESCAPE '\\'")
            params.append("%" + self._escape_like(tag.strip()) + "%")
        return " WHERE " + " AND ".join(clauses), params

    @staticmethod
    def _order_clause(
        column: str, descending: bool, direct_children: bool
    ) -> str:
        direction = "DESC" if descending else "ASC"
        if direct_children:
            # 浏览模式：目录恒在前。按名称/路径排序时目录也跟随用户选择的
            # 升降序（私有目录里可以直接把目录名倒序排）；其他字段仍按名称升序。
            if column in ("filename", "new_path"):
                return f"is_dir DESC, {column} COLLATE NOCASE {direction}, id {direction}"
            return (
                "is_dir DESC, "
                f"CASE WHEN is_dir = 1 THEN filename ELSE '' END COLLATE NOCASE ASC, "
                f"{column} {direction}, id {direction}"
            )
        return f"{column} {direction}, id {direction}"

    # ------------------------------------------------------------------
    # 建库与迁移
    # ------------------------------------------------------------------
    def _ensure_unique_path(self, conn: sqlite3.Connection) -> None:
        """同一工作区内一个绝对路径只保留一条记录，并建立唯一索引。"""
        try:
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_files_ws_path_unique "
                "ON files(workspace, new_path COLLATE NOCASE)"
            )
            conn.commit()
            return
        except sqlite3.IntegrityError:
            pass
        groups = conn.execute(
            "SELECT workspace, new_path AS p FROM files "
            "GROUP BY workspace, new_path COLLATE NOCASE HAVING COUNT(*) > 1"
        ).fetchall()
        for row in groups:
            ids = conn.execute(
                "SELECT id FROM files WHERE workspace = ? "
                "AND new_path = ? COLLATE NOCASE "
                "ORDER BY (md5 <> '') DESC, id DESC",
                (row["workspace"], row["p"]),
            ).fetchall()
            keep = ids[0][0]
            conn.execute(
                "DELETE FROM files WHERE workspace = ? "
                "AND new_path = ? COLLATE NOCASE AND id <> ?",
                (row["workspace"], row["p"], keep),
            )
        conn.commit()
        try:
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_files_ws_path_unique "
                "ON files(workspace, new_path COLLATE NOCASE)"
            )
            conn.commit()
        except sqlite3.IntegrityError:
            pass

    def initialize(self) -> None:
        with self._connection() as conn:
            try:
                conn.execute("PRAGMA journal_mode = WAL")
            except sqlite3.Error:
                pass
            conn.executescript(SCHEMA)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(files)")}
            if "original_path" not in columns:
                conn.execute(
                    "ALTER TABLE files ADD COLUMN original_path TEXT NOT NULL DEFAULT ''"
                )
            if "is_dir" not in columns:
                conn.execute(
                    "ALTER TABLE files ADD COLUMN is_dir INTEGER NOT NULL DEFAULT 0"
                )
            if "category" not in columns:
                conn.execute(
                    "ALTER TABLE files ADD COLUMN category TEXT NOT NULL DEFAULT ''"
                )
            if "content" not in columns:
                conn.execute(
                    "ALTER TABLE files ADD COLUMN content TEXT NOT NULL DEFAULT ''"
                )
            if "workspace" not in columns:
                conn.execute(
                    "ALTER TABLE files ADD COLUMN workspace TEXT NOT NULL DEFAULT ''"
                )
            if "mtime" not in columns:
                conn.execute(
                    "ALTER TABLE files ADD COLUMN mtime REAL NOT NULL DEFAULT 0"
                )
            if "md5" not in columns:
                conn.execute(
                    "ALTER TABLE files ADD COLUMN md5 TEXT NOT NULL DEFAULT ''"
                )
            conn.commit()
            current_workspace = self._workspace_key()
            if current_workspace:
                conn.execute(
                    "UPDATE files SET workspace = ? WHERE workspace = ''",
                    (current_workspace,),
                )
                conn.commit()
            meta = {
                row[0]: row[1] for row in conn.execute("SELECT key, value FROM meta")
            }
            # 旧库回填：空分类或旧分类名（Excel/PDF/Data 等）按新规则重算。
            # 用 meta 标记只做一次，避免每次启动都全表扫描。
            if meta.get("category_version") != "1":
                valid = tuple(CATEGORY_INFO)
                placeholders = ", ".join("?" for _ in valid)
                rows = conn.execute(
                    "SELECT id, filename, ext, is_dir, category FROM files "
                    "WHERE COALESCE(category, '') = '' "
                    f"OR category NOT IN ({placeholders})",
                    valid,
                ).fetchall()
                for row in rows:
                    conn.execute(
                        "UPDATE files SET category = ? WHERE id = ?",
                        (
                            category_for(
                                row["filename"], row["ext"], bool(row["is_dir"])
                            ),
                            row["id"],
                        ),
                    )
                conn.execute(
                    "INSERT OR REPLACE INTO meta (key, value) "
                    "VALUES ('category_version', '1')"
                )
                conn.commit()
            # 路径迁移：相对路径统一升级为绝对路径，路径 + MD5 才能唯一定位
            if self._root_provider is not None:
                root = self._root()
                migration_key = f"abs_path_version:{root}"
                if meta.get(migration_key) != "1":
                    rows = conn.execute("SELECT id, new_path FROM files").fetchall()
                    for row in rows:
                        stored = str(row["new_path"] or "")
                        if stored and not Path(stored).is_absolute():
                            conn.execute(
                                "UPDATE files SET new_path = ? WHERE id = ?",
                                (str(root / stored), row["id"]),
                            )
                    conn.execute(
                        "INSERT OR REPLACE INTO meta (key, value) VALUES (?, '1')",
                        (migration_key,),
                    )
                    conn.commit()
            self._ensure_unique_path(conn)
            # FTS5 索引：仅在旧库首次启用时重建一次（由 meta 版本标记控制）。
            # 绝不能在每次启动时做 COUNT(*) 对比后 rebuild：trigram 全表重建
            # 在 Win7/大库上是分钟级操作，会让启动后 CPU 长时间飙高、界面卡顿。
            if meta.get("fts_version") != "1":
                conn.execute("INSERT INTO files_fts(files_fts) VALUES('rebuild')")
                conn.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES ('fts_version', '1')"
                )
                conn.commit()
        self._invalidate_cache()

    @staticmethod
    def _category_of(record: FileRecord) -> str:
        return record.category or category_for(
            record.filename, record.ext, record.is_dir
        )

    def _workspace_of(self, record: FileRecord, current: str | None = None) -> str:
        if record.workspace:
            return workspace_key(record.workspace)
        return current if current is not None else self._workspace_key()

    # ------------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------------
    def insert(self, record: FileRecord) -> int:
        created_at = record.created_at or datetime.now().isoformat(timespec="seconds")
        root = self._root() if self._root_provider else None
        stored = self._store_path(record.new_path, root)
        values = (
            record.original_path,
            stored,
            record.filename,
            record.ext,
            record.file_size,
            created_at,
            record.tags,
            int(record.is_dir),
            self._category_of(record),
            record.content,
            record.md5,
            self._workspace_of(record),
            record.mtime,
        )
        with self._write_lock, self._connection() as conn:
            try:
                cursor = conn.execute(
                    """
                    INSERT INTO files
                        (original_path, new_path, filename, ext, file_size, created_at, tags, is_dir, category, content, md5, workspace, mtime)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    values,
                )
                record_id = int(cursor.lastrowid)
            except sqlite3.IntegrityError:
                # 同一路径（同工作区）已有记录：更新元数据，绝不产生重复行
                conn.execute(
                    "UPDATE files SET original_path = ?, filename = ?, ext = ?, "
                    "file_size = ?, md5 = ?, mtime = ?, category = ?, workspace = ? "
                    "WHERE new_path = ? COLLATE NOCASE AND workspace = ?",
                    (
                        record.original_path,
                        record.filename,
                        record.ext,
                        record.file_size,
                        record.md5,
                        record.mtime,
                        self._category_of(record),
                        self._workspace_of(record),
                        stored,
                        self._workspace_of(record),
                    ),
                )
                row = conn.execute(
                    "SELECT id FROM files WHERE new_path = ? COLLATE NOCASE "
                    "AND workspace = ? LIMIT 1",
                    (stored, self._workspace_of(record)),
                ).fetchone()
                record_id = int(row[0]) if row else 0
            conn.commit()
        record.id = record_id
        self._invalidate_cache()
        return record_id

    def insert_many(self, records: list[FileRecord]) -> int:
        """单事务批量写入，并把自增 id 回填到记录上，避免逐条提交。"""
        if not records:
            return 0
        now = datetime.now().isoformat(timespec="seconds")
        root = self._root() if self._root_provider else None
        current_workspace = self._workspace_key()
        rows: list[tuple] = []
        keys: list[tuple[str, str]] = []
        for record in records:
            stored = self._store_path(record.new_path, root)
            workspace = self._workspace_of(record, current_workspace)
            keys.append((workspace, stored))
            rows.append(
                (
                    record.original_path,
                    stored,
                    record.filename,
                    record.ext,
                    record.file_size,
                    record.created_at or now,
                    record.tags,
                    int(record.is_dir),
                    self._category_of(record),
                    record.content,
                    record.md5,
                    workspace,
                    record.mtime,
                )
            )
        with self._write_lock, self._connection() as conn:
            conn.executemany(
                """
                INSERT OR IGNORE INTO files
                    (original_path, new_path, filename, ext, file_size, created_at, tags, is_dir, category, content, md5, workspace, mtime)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            self._assign_record_ids(conn, records, keys)
            conn.commit()
        self._invalidate_cache()
        return len(rows)

    @staticmethod
    def _assign_record_ids(
        conn: sqlite3.Connection,
        records: list[FileRecord],
        keys: list[tuple[str, str]],
    ) -> None:
        """用一次批量查询回填 id；INSERT OR IGNORE 的重复路径也能拿到旧 id。"""
        found: dict[tuple[str, str], int] = {}
        for start in range(0, len(keys), 400):
            chunk = keys[start:start + 400]
            params: list[str] = []
            for workspace, stored in chunk:
                params.extend((workspace, stored))
            placeholders = ", ".join("(?, ?)" for _ in chunk)
            sql = (
                f"WITH keys(workspace, new_path) AS (VALUES {placeholders}) "
                "SELECT k.workspace, k.new_path, f.id FROM files f "
                "JOIN keys k ON f.workspace = k.workspace "
                "AND f.new_path = k.new_path COLLATE NOCASE"
            )
            for row in conn.execute(sql, params):
                found[
                    (str(row["workspace"]), str(row["new_path"]).casefold())
                ] = int(row["id"])
        for record, (workspace, stored) in zip(records, keys):
            record.id = found.get((workspace, stored.casefold()))

    def insert_drag_history(self, records: list[DragRecord]) -> int:
        """整批写入拖拽历史，失败不影响归档主流程。"""
        if not records:
            return 0
        rows = [
            (
                record.batch_id,
                record.filename,
                record.original_path,
                record.new_path,
                int(record.is_dir),
                int(record.file_size),
                record.status,
                record.note,
                record.md5,
                record.created_at,
                record.workspace,
            )
            for record in records
        ]
        with self._write_lock, self._connection() as conn:
            conn.executemany(
                """
                INSERT INTO drag_history
                    (batch_id, filename, original_path, new_path, is_dir,
                     file_size, status, note, md5, created_at, workspace)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            conn.commit()
        return len(rows)

    def drag_history(self, limit: int = 500, workspace: str = "") -> list[DragRecord]:
        """按时间倒序读取拖拽历史，供拖拽区右键查看。"""
        sql = (
            "SELECT id, batch_id, filename, original_path, new_path, is_dir, "
            "file_size, status, note, md5, created_at, workspace "
            "FROM drag_history"
        )
        params: list[object] = []
        if workspace:
            sql += " WHERE workspace = ?"
            params.append(workspace)
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(max(1, int(limit)))
        try:
            with self._connection() as conn:
                rows = conn.execute(sql, params).fetchall()
        except sqlite3.Error:
            return []
        return [
            DragRecord(
                id=int(row["id"]),
                batch_id=str(row["batch_id"]),
                filename=str(row["filename"]),
                original_path=str(row["original_path"]),
                new_path=str(row["new_path"]),
                is_dir=bool(row["is_dir"]),
                file_size=int(row["file_size"]),
                status=str(row["status"]),
                note=str(row["note"]),
                md5=str(row["md5"]),
                created_at=str(row["created_at"]),
                workspace=str(row["workspace"]),
            )
            for row in rows
        ]

    def has_drag_history(self, batch_id: str) -> bool:
        """该批次是否已有历史记录；异常收尾时避免重复插入兜底记录。"""
        try:
            with self._connection() as conn:
                return conn.execute(
                    "SELECT 1 FROM drag_history WHERE batch_id = ? LIMIT 1",
                    (batch_id,),
                ).fetchone() is not None
        except sqlite3.Error:
            return False

    def update_drag_history_note(
        self, batch_id: str, original_path: str, status: str, note: str
    ) -> int:
        """补充单条历史的状态与说明，不覆盖原有说明。"""
        if not batch_id or not original_path:
            return 0
        with self._write_lock, self._connection() as conn:
            cursor = conn.execute(
                "UPDATE drag_history SET status = ?, "
                "note = CASE WHEN note = '' OR note IS NULL THEN ? "
                "ELSE note || '；' || ? END "
                "WHERE batch_id = ? AND original_path = ?",
                (status, note, note, batch_id, original_path),
            )
            conn.commit()
        return int(cursor.rowcount)

    def insert_drag_details(
        self, batch_id: str, details: list[str], created_at: str
    ) -> int:
        """保存一次拖拽的逐文件进度明细，成功/失败/中止都调用。"""
        if not details:
            return 0
        rows = [
            (batch_id, index, text, created_at)
            for index, text in enumerate(details, start=1)
        ]
        with self._write_lock, self._connection() as conn:
            # 同一批次可能经历归档、确认删除两个阶段；后面写入时替换旧明细，
            # 保证历史里看到的是完整且无重复的最终结果。
            conn.execute(
                "DELETE FROM drag_history_details WHERE batch_id = ?", (batch_id,)
            )
            conn.executemany(
                "INSERT INTO drag_history_details (batch_id, step, detail, created_at) "
                "VALUES (?, ?, ?, ?)",
                rows,
            )
            conn.commit()
        return len(rows)

    def drag_details(self, batch_id: str, limit: int = 2000) -> list[tuple[int, str]]:
        try:
            with self._connection() as conn:
                rows = conn.execute(
                    "SELECT step, detail FROM drag_history_details "
                    "WHERE batch_id = ? ORDER BY step ASC LIMIT ?",
                    (batch_id, max(1, int(limit))),
                ).fetchall()
        except sqlite3.Error:
            return []
        return [(int(row["step"]), str(row["detail"])) for row in rows]

    def clear_drag_history(self) -> int:
        with self._write_lock, self._connection() as conn:
            count = int(conn.execute("SELECT COUNT(*) FROM drag_history").fetchone()[0])
            conn.execute("DELETE FROM drag_history")
            conn.execute("DELETE FROM drag_history_details")
            conn.commit()
        return count

    def delete_many(self, record_ids: list[int]) -> int:
        if not record_ids:
            return 0
        with self._write_lock, self._connection() as conn:
            conn.executemany(
                "DELETE FROM files WHERE id = ?", ((record_id,) for record_id in record_ids)
            )
            conn.commit()
        self._invalidate_cache()
        return len(record_ids)

    def update_many(self, updates: list[tuple[int, dict[str, object]]]) -> int:
        """按差异字段批量更新，供同步比对使用。"""
        if not updates:
            return 0
        allowed = {
            "filename", "ext", "file_size", "is_dir", "category", "content", "mtime", "md5"
        }
        with self._write_lock, self._connection() as conn:
            for record_id, changes in updates:
                fields = {
                    key: value for key, value in changes.items() if key in allowed
                }
                if not fields:
                    continue
                assignments = ", ".join(f"{key} = ?" for key in fields)
                conn.execute(
                    f"UPDATE files SET {assignments} WHERE id = ?",
                    (*fields.values(), record_id),
                )
            conn.commit()
        self._invalidate_cache()
        return len(updates)

    def update_tags(self, record_id: int, tags: str) -> None:
        with self._write_lock, self._connection() as conn:
            conn.execute(
                "UPDATE files SET tags = ? WHERE id = ?", (tags, record_id)
            )
            conn.commit()
        self._invalidate_cache()

    def update_category(self, record_id: int, category: str) -> None:
        with self._write_lock, self._connection() as conn:
            conn.execute(
                "UPDATE files SET category = ? WHERE id = ?", (category, record_id)
            )
            conn.commit()
        self._invalidate_cache()

    def update_category_for_path(self, path: str, category: str) -> int:
        """按精确路径更新分类（分类规则变更后重分类使用）。"""
        root = self._root() if self._root_provider else None
        stored = self._store_path(path, root)
        with self._write_lock, self._connection() as conn:
            cursor = conn.execute(
                "UPDATE files SET category = ? WHERE new_path = ?",
                (category, stored),
            )
            conn.commit()
        self._invalidate_cache()
        return int(cursor.rowcount)

    def pending_md5(
        self, limit: int = 5000, max_size: int = 200 * 1024 * 1024,
        after_id: int = 0,
    ) -> list[FileRecord]:
        """返回尚未记录 MD5 的文件，用 id 游标单调推进，避免每批重复排序。"""
        try:
            with self._connection() as conn:
                rows = conn.execute(
                    "SELECT * FROM files WHERE COALESCE(is_dir, 0) = 0 "
                    "AND md5 = '' AND id > ? AND file_size <= ? "
                    "ORDER BY id LIMIT ?",
                    (int(after_id), int(max_size), max(0, int(limit))),
                ).fetchall()
        except sqlite3.Error:
            return []
        root = self._root() if self._root_provider else None
        return [self._to_record(row, root=root) for row in rows]

    def pending_content(
        self,
        excluded_exts: set[str],
        limit: int = 500,
        after_id: int = 0,
    ) -> list[FileRecord]:
        """返回未提取/提取失败且不在黑名单中的文件，用于后台回填。

        使用单调递增的 id 游标分批取，而不是用 NOT IN 罗列已提交 ID：
        后者会随提交量增大生成上千个占位符，Win7 打包所用 SQLite 的参数
        上限常为 999，既会报错又会在拼 SQL 时持续吃内存，导致界面卡死。
        游标方案的参数数量恒定，且每批只向后推进，不会重复扫描同一批。
        """
        placeholders = ", ".join("?" for _ in excluded_exts)
        ext_clause = (
            f"LOWER(ext) NOT IN ({placeholders})" if placeholders else "1 = 1"
        )
        sql = (
            "SELECT * FROM files WHERE COALESCE(is_dir, 0) = 0 "
            "AND (COALESCE(content, '') = '' "
            "OR content IN ('[提取失败]', '[加密/损坏]')) "
            "AND " + ext_clause + " AND id > ? "
            "ORDER BY id LIMIT ?"
        )
        with self._connection() as conn:
            rows = conn.execute(
                sql,
                (*[ext.lower() for ext in excluded_exts], int(after_id), limit),
            ).fetchall()
        root = self._root() if self._root_provider else None
        return [self._to_record(row, root=root) for row in rows]

    def update_content(self, record_id: int, content: str) -> None:
        with self._write_lock, self._connection() as conn:
            conn.execute(
                "UPDATE files SET content = ? WHERE id = ?",
                (content[:MAX_CONTENT_CHARS], record_id),
            )
            conn.commit()
        # 正文不参与列表查询，FTS 索引由触发器同步，无需递增版本

    def ensure_content_version(
        self, version: str, exts: set[str] | None = None
    ) -> bool:
        """提取器升级后清空旧文本，让后台任务用新分层策略重建一次。"""
        with self._write_lock, self._connection() as conn:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = 'content_version'"
            ).fetchone()
            if row is not None and row[0] == version:
                return False
            sentinel = "content IN ('[提取失败]', '[加密/损坏]')"
            if exts:
                placeholders = ", ".join("?" for _ in exts)
                target = (
                    f"(LOWER(ext) IN ({placeholders}) OR {sentinel})"
                )
                params: list[str] = [ext.lower() for ext in exts]
            else:
                target = sentinel
                params = []
            conn.execute(
                "UPDATE files SET content = '' WHERE COALESCE(is_dir, 0) = 0 AND "
                + target,
                params,
            )
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('content_version', ?)",
                (version,),
            )
            conn.commit()
        self._invalidate_cache()
        return True

    def update_new_path(self, record_id: int, new_path: str) -> None:
        root = self._root() if self._root_provider else None
        with self._write_lock, self._connection() as conn:
            conn.execute(
                "UPDATE files SET new_path = ? WHERE id = ?",
                (self._store_path(new_path, root), record_id),
            )
            conn.commit()
        self._invalidate_cache()

    def relocate(
        self, old_path: str, new_path: str, include_children: bool = True
    ) -> int:
        """文件/文件夹移动后同步索引：自身路径与整棵子树的路径前缀一起替换。

        子树改走向 new_path 范围查询走索引，十万级文件下也是毫秒级扫描；
        单个文件移动传 include_children=False，跳过无意义的子树扫描。
        """
        root = self._root() if self._root_provider else None
        old_stored = self._store_path(old_path, root)
        new_stored = self._store_path(new_path, root)
        if not old_stored or old_stored == new_stored:
            return 0
        updated = 0
        with self._write_lock, self._connection() as conn:
            try:
                updated = self._relocate_fast(
                    conn, old_stored, new_stored, include_children
                )
                conn.commit()
            except sqlite3.IntegrityError:
                # 目标路径已有记录（例如重复拖拽）：保留目标行，删除旧行，避免唯一索引冲突
                conn.rollback()
                updated = self._relocate_rows(
                    conn, old_stored, new_stored, include_children
                )
                conn.commit()
        if updated:
            self._invalidate_cache()
        return updated

    def _relocate_fast(
        self,
        conn: sqlite3.Connection,
        old_stored: str,
        new_stored: str,
        include_children: bool,
    ) -> int:
        updated = 0
        cursor = conn.execute(
            "UPDATE files SET new_path = ? WHERE new_path = ?",
            (new_stored, old_stored),
        )
        updated += max(0, cursor.rowcount or 0)
        if include_children:
            low = old_stored + "\\"
            high = low + "\U0010ffff"
            cursor = conn.execute(
                "UPDATE files SET new_path = ? || SUBSTR(new_path, ?) "
                "WHERE new_path >= ? AND new_path < ?",
                (new_stored, len(old_stored) + 1, low, high),
            )
            updated += max(0, cursor.rowcount or 0)
            if not updated:
                # 大小写与磁盘记录不一致时退回不区分大小写的 LIKE 匹配
                cursor = conn.execute(
                    "UPDATE files SET new_path = ? || SUBSTR(new_path, ?) "
                    "WHERE new_path LIKE ? ESCAPE '\\'",
                    (
                        new_stored,
                        len(old_stored) + 1,
                        self._escape_like(old_stored) + "\\\\%",
                    ),
                )
                updated += max(0, cursor.rowcount or 0)
        return updated

    def _relocate_rows(
        self,
        conn: sqlite3.Connection,
        old_stored: str,
        new_stored: str,
        include_children: bool,
    ) -> int:
        """逐行迁移；目标路径已有记录时删除旧行，保证「路径 + MD5」唯一。"""
        sql = "SELECT id, new_path FROM files WHERE new_path = ?"
        params: list[object] = [old_stored]
        if include_children:
            low = old_stored + "\\"
            high = low + "\U0010ffff"
            sql = (
                "SELECT id, new_path FROM files WHERE new_path = ? "
                "OR (new_path >= ? AND new_path < ?)"
            )
            params.extend([low, high])
        rows = conn.execute(sql, params).fetchall()
        updated = 0
        for row in rows:
            suffix = str(row["new_path"])[len(old_stored):]
            candidate = new_stored + suffix
            exists = conn.execute(
                "SELECT 1 FROM files WHERE new_path = ? COLLATE NOCASE LIMIT 1",
                (candidate,),
            ).fetchone()
            if exists:
                conn.execute("DELETE FROM files WHERE id = ?", (row["id"],))
                continue
            conn.execute(
                "UPDATE files SET new_path = ? WHERE id = ?",
                (candidate, row["id"]),
            )
            updated += 1
        return updated

    def delete(self, record_id: int) -> None:
        with self._write_lock, self._connection() as conn:
            conn.execute("DELETE FROM files WHERE id = ?", (record_id,))
            conn.commit()
        self._invalidate_cache()

    # ------------------------------------------------------------------
    # 读取
    # ------------------------------------------------------------------
    def all(self, workspace: str = "") -> list[FileRecord]:
        """全量记录（仅同步比对等少数场景使用，列表渲染请走 query_page）。"""
        sql = "SELECT * FROM files"
        params: list[str] = []
        if workspace:
            sql += " WHERE COALESCE(workspace, '') = ?"
            params.append(workspace)
        with self._connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        root = self._root() if self._root_provider else None
        return [self._to_record(row, root=root) for row in rows]

    def categories(self, workspace: str = "") -> list[str]:
        """返回指定工作区中真实存在的分类。"""
        sql = (
            "SELECT DISTINCT category FROM files "
            "WHERE COALESCE(is_dir, 0) = 0 AND COALESCE(category, '') <> ''"
        )
        params: list[str] = []
        if workspace:
            sql += " AND COALESCE(workspace, '') = ?"
            params.append(workspace)
        with self._connection() as conn:
            found = {row[0] for row in conn.execute(sql, params)}
        return [name for name in CATEGORY_INFO if name != "All" and name in found]

    def tags(self, workspace: str = "") -> list[str]:
        """返回指定工作区已使用过的标签，供左侧标签云展示。"""
        sql = "SELECT tags FROM files WHERE COALESCE(tags, '') <> ''"
        params: list[str] = []
        if workspace:
            sql += " AND COALESCE(workspace, '') = ?"
            params.append(workspace)
        with self._connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        found: set[str] = set()
        for row in rows:
            found.update(
                part.strip() for part in str(row[0]).split(",") if part.strip()
            )
        return sorted(found)

    def extensions(
        self,
        workspace: str = "",
        keyword: str = "",
        path_prefix: str = "",
        category: str = "",
        tag: str = "",
        search_content: bool = True,
        include_dirs: bool = False,
        direct_children: bool = False,
    ) -> list[str]:
        """返回当前选中范围内真实存在过的扩展名（小写、不带点）。

        与 query_page 共用 _build_where，保证「类型」下拉里的后缀与
        当前选中的目录/分类/搜索条件联动，只列出确实存在的后缀。
        """
        root = self._root() if self._root_provider else None
        where, params = self._build_where(
            keyword, path_prefix, category, tag, search_content,
            include_dirs, workspace, direct_children, root,
        )
        sql = (
            "SELECT DISTINCT LOWER(COALESCE(ext, '')) FROM files"
            + where
            + " AND COALESCE(is_dir, 0) = 0 AND COALESCE(ext, '') <> ''"
            + " ORDER BY 1"
        )
        with self._connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return sorted({str(row[0]).strip().lstrip(".") for row in rows})

    def query_page(
        self,
        keyword: str = "",
        path_prefix: str = "",
        category: str = "",
        tag: str = "",
        limit: int = DEFAULT_PAGE_SIZE,
        offset: int = 0,
        sort_by: str = "created_at",
        descending: bool = True,
        search_content: bool = True,
        include_dirs: bool = False,
        workspace: str = "",
        direct_children: bool = False,
        extensions: tuple[str, ...] | list[str] = (),
        count: bool = True,
        progress_check: Callable[[], bool] | None = None,
    ) -> tuple[list[FileRecord], int]:
        """SQL 级分页：只取当前页数据。

        Win7 上短关键词（1~2 字符，中文搜索极常见）只能走 LIKE 全表扫描，
        COUNT(*) 会强制扫完整张表的 content（实测占单次查询 80% 以上耗时）。
        把 ``count=False`` 与 ``progress_check`` 配合起来：
          * 首页查询用 ``count=False``，多取一行判断是否还有下一页，
            ORDER BY + LIMIT 可命中索引提前终止，毫秒级返回；
          * 精确总数延后到用户停笔后单独查一次，且通过 SQLite
            progress handler 在关键词变化时立刻中止过期 SQL，
            避免旧查询堆积占满 CPU/磁盘把界面拖死。
        ``count=False`` 时 total 返回 -1（表示尚未统计）。
        """
        root = self._root() if self._root_provider else None
        where, params = self._build_where(
            keyword, path_prefix, category, tag, search_content,
            include_dirs, workspace, direct_children, root, extensions,
        )
        column = SORT_FIELDS.get(sort_by, "created_at")
        order = self._order_clause(column, descending, direct_children)
        page_size = max(0, int(limit))
        start = max(0, int(offset))
        rows: list[sqlite3.Row] = []
        total = -1
        with self._connection() as conn:
            if progress_check is not None:
                conn.set_progress_handler(
                    lambda: 1 if progress_check() else 0, 2000
                )
            try:
                if count:
                    total = int(
                        conn.execute(
                            f"SELECT COUNT(*) FROM files{where}", params
                        ).fetchone()[0]
                    )
                    if page_size and start < total:
                        rows = conn.execute(
                            f"SELECT * FROM files{where} ORDER BY {order} LIMIT ? OFFSET ?",
                            (*params, page_size, start),
                        ).fetchall()
                elif page_size:
                    rows = conn.execute(
                        f"SELECT * FROM files{where} ORDER BY {order} LIMIT ? OFFSET ?",
                        (*params, page_size + 1, start),
                    ).fetchall()
                    if len(rows) > page_size:
                        rows = rows[:page_size]
            finally:
                if progress_check is not None:
                    conn.set_progress_handler(None, 0)
        records = [self._to_record(row, with_content=True, root=root) for row in rows]
        needle = (keyword or "").strip()
        if needle and search_content:
            for record in records:
                snippet = build_snippet(record.content, needle)
                if snippet is not None:
                    record.snippet = snippet.text
                    record.hit_start = snippet.hit_start
                    record.hit_end = snippet.hit_end
        return records, total

    def query(
        self,
        keyword: str = "",
        path_prefix: str = "",
        category: str = "",
        tag: str = "",
        limit: int = DEFAULT_PAGE_SIZE,
        offset: int = 0,
        sort_by: str = "created_at",
        descending: bool = True,
        search_content: bool = True,
        include_dirs: bool = False,
        workspace: str = "",
        extensions: tuple[str, ...] | list[str] = (),
    ) -> list[FileRecord]:
        page, _ = self.query_page(
            keyword, path_prefix, category, tag, limit, offset,
            sort_by, descending, search_content, include_dirs, workspace,
            False, extensions,
        )
        return page

    def count(
        self, keyword: str = "", path_prefix: str = "", category: str = "",
        tag: str = "", search_content: bool = True, include_dirs: bool = False,
        workspace: str = "", extensions: tuple[str, ...] | list[str] = (),
    ) -> int:
        where, params = self._build_where(
            keyword, path_prefix, category, tag, search_content,
            include_dirs, workspace, False, None, extensions,
        )
        with self._connection() as conn:
            return int(
                conn.execute(f"SELECT COUNT(*) FROM files{where}", params).fetchone()[0]
            )

    def search(self, keyword: str = "", limit: int = 100) -> list[FileRecord]:
        return self.query(keyword=keyword, limit=limit)

    def _to_record(
        self,
        row: sqlite3.Row,
        *,
        with_content: bool = False,
        root: Path | None = None,
    ) -> FileRecord:
        keys = row.keys()
        return FileRecord(
            id=row["id"],
            original_path=row["original_path"],
            new_path=self._display_path(row["new_path"], root),
            filename=row["filename"],
            ext=row["ext"],
            file_size=row["file_size"],
            created_at=row["created_at"],
            tags=row["tags"],
            is_dir=bool(row["is_dir"]),
            category=row["category"]
            or category_for(row["filename"], row["ext"], bool(row["is_dir"])),
            content=row["content"] if with_content and "content" in keys else "",
            md5=row["md5"] if "md5" in keys else "",
            workspace=row["workspace"] if "workspace" in keys else "",
            mtime=row["mtime"] if "mtime" in keys else 0.0,
        )

    # ------------------------------------------------------------------
    # 摘要缓存：同名文件去重时避免重复计算 MD5
    # ------------------------------------------------------------------
    def md5_for_file(self, path: str, size: int, mtime: float) -> str:
        """返回入库过的 MD5；文件大小/修改时间变化时视为失效。"""
        stored = self._store_path(path)
        try:
            with self._connection() as conn:
                row = conn.execute(
                    "SELECT md5, file_size, mtime FROM files "
                    "WHERE new_path = ? LIMIT 1",
                    (stored,),
                ).fetchone()
        except sqlite3.Error:
            return ""
        if row is None or not row["md5"]:
            return ""
        if int(row["file_size"]) != int(size):
            return ""
        if abs(float(row["mtime"]) - float(mtime)) > 0.001:
            return ""
        return str(row["md5"])

    def set_file_md5(self, path: str, md5: str, size: int, mtime: float) -> None:
        """记录文件摘要，供后续同名去重直接复用。"""
        if not md5:
            return
        self.set_file_md5_many([(path, md5, size, mtime)])

    def set_file_md5_many(
        self, updates: list[tuple[str, str, int, float]]
    ) -> None:
        """批量记录摘要：一次事务提交，避免大批量去重时每文件一次磁盘提交。"""
        rows = [
            (md5, self._store_path(path), int(size), float(mtime))
            for path, md5, size, mtime in updates
            if md5
        ]
        if not rows:
            return
        try:
            with self._write_lock, self._connection() as conn:
                conn.executemany(
                    "UPDATE files SET md5 = ? WHERE new_path = ? "
                    "AND file_size = ? AND ABS(mtime - ?) < 0.001",
                    rows,
                )
                conn.commit()
        except sqlite3.Error:
            pass

    def has_path(self, path: str) -> bool:
        """索引里是否已有该路径的记录（合并/重复拖入时避免插入重复行）。"""
        stored = self._store_path(path)
        try:
            with self._connection() as conn:
                row = conn.execute(
                    "SELECT 1 FROM files WHERE new_path = ? LIMIT 1", (stored,)
                ).fetchone()
        except sqlite3.Error:
            return False
        return row is not None

    def paths_under(self, path: str) -> set[str]:
        """返回该目录（含自身）已入索引的绝对路径集合，用于移动后的增量建索引。"""
        root = self._root() if self._root_provider else None
        prefix = self._stored_prefix(path, root)
        if not prefix:
            return set()
        low = prefix + "\\"
        high = low + "\U0010ffff"
        try:
            with self._connection() as conn:
                rows = conn.execute(
                    "SELECT new_path FROM files WHERE new_path = ? "
                    "OR (new_path >= ? AND new_path < ?)",
                    (prefix, low, high),
                ).fetchall()
        except sqlite3.Error:
            return set()
        return {
            os.path.normcase(str(Path(self._display_path(row[0], root))))
            for row in rows
        }
