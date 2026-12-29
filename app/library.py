"""归档库管理：读取目录树并同步外部文件变化。"""
from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .categories import category_for
from .category_service import CategoryService
from .config import AppConfig, workspace_key
from .database import FileRecord, FileRepository
from .merge import DigestCache, file_digest


@dataclass
class TreeNode:
    path: str
    label: str
    parent: str = ""
    is_dir: bool = True


@dataclass(frozen=True)
class NavSelection:
    kind: str = "all"
    value: str = ""


@dataclass
class SyncResult:
    added: int = 0
    removed: int = 0
    updated: int = 0


class LibraryService:
    def __init__(
        self,
        config_provider: Callable[[], AppConfig],
        repository: FileRepository,
    ) -> None:
        self._config_provider = config_provider
        self._repository = repository
        self._md5_cursor = 0

    def root(self) -> Path:
        return Path(self._config_provider().archive_dir).expanduser()

    def tree_nodes(self) -> list[TreeNode]:
        """按实际目录结构返回 年-月 / 分类 节点。"""
        root = self.root()
        if not root.is_dir():
            return []
        nodes: list[TreeNode] = []
        months = sorted(
            (path for path in root.iterdir() if path.is_dir()),
            key=lambda path: path.name,
            reverse=True,
        )
        for month in months:
            nodes.append(TreeNode(path=str(month), label=month.name))
            categories = sorted(
                (path for path in month.iterdir() if path.is_dir()),
                key=lambda path: path.name,
            )
            for category in categories:
                nodes.append(TreeNode(path=str(category), label=f"  {category.name}"))
        return nodes

    def list_dir(
        self, path: str, file_limit: int = 200
    ) -> tuple[list[TreeNode], int]:
        """只读取一层子项（os.scandir），供左侧目录树按需懒加载。

        返回 (节点列表, 被省略的文件数)。绝不递归遍历，避免十万级目录初始化卡死。
        """
        dirs: list[str] = []
        files: list[str] = []
        try:
            with os.scandir(path) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            dirs.append(entry.name)
                        else:
                            files.append(entry.name)
                    except OSError:
                        continue
        except OSError:
            return [], 0
        dirs.sort(key=str.lower)
        files.sort(key=str.lower)
        hidden = max(0, len(files) - max(0, file_limit))
        nodes = [
            TreeNode(path=os.path.join(path, name), label=name, parent=path, is_dir=True)
            for name in dirs
        ]
        nodes.extend(
            TreeNode(path=os.path.join(path, name), label=name, parent=path, is_dir=False)
            for name in files[: max(0, file_limit)]
        )
        return nodes, hidden

    def index_dir(self, path: str, workspace: str = "") -> int:
        """只补当前目录的直接子项索引，供右侧列表首次打开时自愈。

        只读一层（os.scandir），返回新插入条数；已有记录的路径一律跳过。
        """
        root = Path(path)
        if not root.is_dir():
            return 0
        config = self._config_provider()
        workspace = workspace or workspace_key(
            config.current_workspace_path or config.archive_dir
        )
        known = self._repository.paths_under(path)
        now = datetime.now().isoformat(timespec="seconds")
        records: list[FileRecord] = []
        try:
            with os.scandir(root) as entries:
                for entry in entries:
                    if os.path.normcase(entry.path) in known:
                        continue
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                        stat = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    ext = "" if is_dir else Path(entry.name).suffix.lower()
                    md5 = ""
                    if not is_dir:
                        try:
                            md5 = file_digest(Path(entry.path))
                        except OSError:
                            md5 = ""
                    records.append(
                        FileRecord(
                            new_path=entry.path,
                            filename=entry.name,
                            ext=ext,
                            file_size=0 if is_dir else stat.st_size,
                            created_at=now,
                            is_dir=is_dir,
                            md5=md5,
                            category=category_for(entry.name, ext, is_dir),
                            workspace=workspace,
                            mtime=0.0 if is_dir else stat.st_mtime,
                        )
                    )
        except OSError:
            return 0
        if not records:
            return 0
        return self._repository.insert_many(records)

    def index_tree(
        self,
        path: str,
        progress: Callable[[int, str], None] | None = None,
        with_digest: bool = False,
    ) -> int:
        """只给指定子树补索引（移动/合并后调用），右侧列表立刻能显示内部文件。

        只插入数据库中不存在的路径，不触碰已有记录的标签/分类/摘要。
        默认不计算 MD5：大目录拖入时只做 stat 级索引，摘要交由后台按需补齐。
        """
        root = Path(path)
        if not root.is_dir():
            return 0
        config = self._config_provider()
        workspace = workspace_key(
            config.current_workspace_path or config.archive_dir
        )
        known = self._repository.paths_under(path)
        now = datetime.now().isoformat(timespec="seconds")
        pending: list[FileRecord] = []
        inserted = 0

        def flush() -> None:
            nonlocal inserted, pending
            if pending:
                inserted += self._repository.insert_many(pending)
                pending = []

        for current, dirs, files in os.walk(root, onerror=lambda _error: None):
            dirs.sort(key=str.lower)
            files.sort(key=str.lower)
            for name in dirs:
                item = Path(current) / name
                if os.path.normcase(str(item)) in known:
                    continue
                pending.append(
                    FileRecord(
                        new_path=str(item),
                        filename=name,
                        ext="",
                        file_size=0,
                        created_at=now,
                        is_dir=True,
                        category=category_for(name, "", True),
                        workspace=workspace,
                    )
                )
                if len(pending) >= 500:
                    flush()
            for name in files:
                item = Path(current) / name
                if os.path.normcase(str(item)) in known:
                    continue
                try:
                    stat = item.stat()
                except OSError:
                    continue
                ext = item.suffix.lower()
                md5 = ""
                if with_digest:
                    try:
                        md5 = file_digest(item)
                    except OSError:
                        pass
                pending.append(
                    FileRecord(
                        new_path=str(item),
                        filename=name,
                        ext=ext,
                        file_size=stat.st_size,
                        created_at=now,
                        category=category_for(name, ext, False),
                        md5=md5,
                        workspace=workspace,
                        mtime=stat.st_mtime,
                    )
                )
                if len(pending) >= 500:
                    flush()
            if progress is not None:
                progress(inserted + len(pending), current)
        flush()
        return inserted

    def backfill_md5(
        self,
        limit: int = 5000,
        delay: Callable[[], float] | None = None,
        per_file: bool = False,
    ) -> int:
        """后台补齐旧记录的 MD5；delay 由性能监控给出，忙时自动降速。"""
        digest = DigestCache(self._repository)
        done = 0
        records = self._repository.pending_md5(limit, after_id=self._md5_cursor)
        if not records:
            self._md5_cursor = 0
            return 0
        for record in records:
            if record.id is None:
                continue
            # 先推进游标：即使这份文件读取失败，也不会在下一批反复命中同一条。
            self._md5_cursor = max(self._md5_cursor, int(record.id))
            digest.digest(Path(record.new_path))
            done += 1
            if delay is not None and (per_file or done % 5 == 0):
                time.sleep(delay())
        return done

    def categories(self) -> list[str]:
        """返回实际归档中出现过的分类目录，固定分类优先。"""
        fixed = ["Documents", "Excel", "Code", "Images", "Archives"]
        found: set[str] = set()
        root = self.root()
        if root.is_dir():
            for month in root.iterdir():
                if month.is_dir():
                    for category in month.iterdir():
                        if category.is_dir():
                            found.add(category.name)
        ordered = [name for name in fixed if name in found or name in fixed]
        ordered.extend(sorted(found - set(ordered)))
        return ordered

    @staticmethod
    def _collect_disk(
        disk: dict[str, tuple[Path, bool, int, float]],
        path: Path,
        is_dir: bool,
    ) -> None:
        try:
            stat = path.stat()
        except OSError:
            return
        disk[os.path.normcase(str(path))] = (
            path,
            is_dir,
            0 if is_dir else stat.st_size,
            stat.st_mtime,
        )

    def sync(
        self, progress: Callable[[int, int, str], None] | None = None
    ) -> SyncResult:
        """双向比对磁盘与数据库，保证当前工作区索引与目录结构完全一致。"""
        root = self.root()
        os.makedirs(root, exist_ok=True)
        config = self._config_provider()
        current_key = workspace_key(config.current_workspace_path or config.archive_dir)
        # 同步时先按当前最新的分类规则重分类，再对账磁盘与索引
        CategoryService(self._config_provider, self._repository).reclassify(config)

        # 磁盘侧：目录与文件全部纳入比对，并记录大小与修改时间
        disk: dict[str, tuple[Path, bool, int, float]] = {}
        for current, dirs, files in os.walk(root):
            for name in dirs:
                self._collect_disk(disk, Path(current) / name, True)
            for name in files:
                self._collect_disk(disk, Path(current) / name, False)
            if progress and len(disk) % 500 == 0:
                progress(len(disk), 0, Path(current).name)

        # 数据库侧：全量对账。当前工作区按路径比对，其他工作区只清理
        # 指向已不存在路径的失效记录，避免切换工作区后残留删不掉的幽灵记录。
        existing = {
            os.path.normcase(record.new_path): record
            for record in self._repository.all(current_key)
        }
        all_records = self._repository.all("")

        result = SyncResult()
        now = datetime.now().isoformat(timespec="seconds")
        pending: list[FileRecord] = []
        updates: list[tuple[int, dict[str, object]]] = []

        for key, (path, is_dir, size, mtime) in disk.items():
            record = existing.get(key)
            ext = "" if is_dir else path.suffix.lower()
            category = category_for(path.name, ext, is_dir)
            if record is None:
                md5 = ""
                if not is_dir:
                    try:
                        md5 = file_digest(path)
                    except OSError:
                        md5 = ""
                pending.append(
                    FileRecord(
                        original_path="",
                        new_path=str(path),
                        filename=path.name,
                        ext=ext,
                        file_size=0 if is_dir else size,
                        created_at=now,
                        is_dir=is_dir,
                        category=category,
                        md5=md5,
                        workspace=current_key,
                        mtime=mtime,
                    )
                )
                continue
            changes: dict[str, object] = {}
            if record.filename != path.name:
                changes["filename"] = path.name
            if record.ext != ext:
                changes["ext"] = ext
            expected_size = 0 if is_dir else size
            if record.file_size != expected_size:
                changes["file_size"] = expected_size
            if bool(record.is_dir) != is_dir:
                changes["is_dir"] = int(is_dir)
            if record.category != category:
                changes["category"] = category
            if abs(record.mtime - mtime) > 0.0001:
                changes["mtime"] = mtime
                # 内容变化：清空正文，后台索引器会重新提取；摘要同步刷新
                if not is_dir:
                    changes["content"] = ""
                    try:
                        changes["md5"] = file_digest(path)
                    except OSError:
                        changes["md5"] = ""
            if changes and record.id is not None:
                updates.append((record.id, changes))

        stale = [
            record.id
            for key, record in existing.items()
            if record.id is not None and key not in disk
        ]
        # 全量清理：任何工作区的记录，只要路径在磁盘上已不存在，都视为失效。
        # 这正是删除后出现“操作失败：路径”的根源——数据库残留了已删项。
        for record in all_records:
            if record.id is None or record.id in stale:
                continue
            if not os.path.exists(record.new_path):
                stale.append(record.id)

        result.added = self._repository.insert_many(pending)
        result.updated = self._repository.update_many(updates)
        result.removed = self._repository.delete_many(stale)
        if progress:
            progress(len(disk), len(disk), "同步完成")
        return result
