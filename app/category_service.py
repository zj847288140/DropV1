"""分类目录与后缀规则的磁盘 / 索引联动服务。

设置页保存的分类规则变更，统一经此服务同步到物理目录和 SQLite 索引：
- 目录改名：物理目录整体重命名，索引路径前缀随之迁移；
- 目录删除：目录内文件与子目录移入「其他」，索引路径与分类一并更新；
- 后缀增删改：按最新规则把顶层分类目录中的文件重分类到对应目录。
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from .archiver import safe_folder_name
from .categories import category_dir_name, category_for
from .config import AppConfig, physical_private_dir, workspace_key
from .merge import unique_path


class CategoryService:
    def __init__(self, config_provider, repository) -> None:
        self._config_provider = config_provider
        self._repository = repository

    def root(self) -> Path:
        return Path(self._config_provider().archive_dir).expanduser()

    def workspace(self) -> str:
        config = self._config_provider()
        return workspace_key(config.current_workspace_path or config.archive_dir)

    def dir_file_count(self, dir_name: str) -> int:
        """目录内文件数（含子目录）；磁盘与索引取较大值，确保删除提示不漏。"""
        folder = self.root() / safe_folder_name(dir_name)
        disk = 0
        if folder.is_dir():
            for _current, _dirs, files in os.walk(folder):
                disk += len(files)
        try:
            db = self._repository.count(
                path_prefix=str(folder), workspace=self.workspace()
            )
        except Exception:
            db = 0
        return max(disk, db)

    def suffix_file_count(self, dir_name: str, ext: str) -> int:
        """指定目录内某后缀的文件数；磁盘与索引取较大值。"""
        folder = self.root() / safe_folder_name(dir_name)
        key = str(ext).lower().lstrip(".")
        disk = 0
        if folder.is_dir():
            for _current, _dirs, files in os.walk(folder):
                disk += sum(
                    1 for name in files
                    if Path(name).suffix.lower().lstrip(".") == key
                )
        try:
            db = self._repository.count(
                path_prefix=str(folder), workspace=self.workspace(),
                extensions=(key,),
            )
        except Exception:
            db = 0
        return max(disk, db)

    def _folder_map(self, config: AppConfig) -> dict[str, str]:
        """分类 -> 实际落盘目录名，与 archiver 的规则保持一致。"""
        private_dir = safe_folder_name(physical_private_dir(config))
        result: dict[str, str] = {}
        for category, name in config.category_dirs.items():
            folder = safe_folder_name(name)
            if folder == private_dir:
                folder = safe_folder_name(category_dir_name(category))
            result[category] = folder
        return result

    def reclassify(self, config: AppConfig, progress=None) -> int:
        """按 config.classify_rules 将顶层分类目录中的文件移入对应目录。"""
        root = Path(config.archive_dir).expanduser()
        if not root.is_dir():
            return 0
        folders = self._folder_map(config)
        rules = dict(config.classify_rules)
        others_folder = folders.get("Others") or safe_folder_name(
            category_dir_name("Others")
        )
        active = sorted(set(folders.values()), key=lambda name: name.lower())
        moved = 0
        for folder_name in active:
            folder = root / folder_name
            if not folder.is_dir():
                continue
            try:
                children = list(folder.iterdir())
            except OSError:
                continue
            for path in children:
                if path.is_dir():
                    continue
                expected = category_for(
                    path.name, path.suffix.lower(), False, rules=rules
                )
                target_name = folders.get(expected) or others_folder
                if target_name == folder_name:
                    continue
                destination_dir = root / target_name
                try:
                    os.makedirs(destination_dir, exist_ok=True)
                    dest = unique_path(destination_dir / path.name, is_dir=False)
                    shutil.move(str(path), str(dest))
                except OSError:
                    continue
                self._repository.relocate(str(path), str(dest), include_children=False)
                self._repository.update_category_for_path(str(dest), expected)
                moved += 1
                if progress:
                    progress(path.name)
        return moved

    def apply_changes(self, old_config: AppConfig, new_config: AppConfig) -> int:
        """设置保存后执行目录改名 / 删除并按最新规则重分类，返回移动项数。"""
        root = Path(new_config.archive_dir).expanduser()
        os.makedirs(root, exist_ok=True)
        old_dirs = dict(old_config.category_dirs)
        new_dirs = dict(new_config.category_dirs)
        new_folders = self._folder_map(new_config)
        others_folder = new_folders.get("Others") or safe_folder_name(
            category_dir_name("Others")
        )
        others_dir = root / others_folder
        os.makedirs(others_dir, exist_ok=True)
        moved = 0

        # 1. 目录改名：物理目录与索引路径前缀一起迁移
        for category, old_name in old_dirs.items():
            new_name = new_dirs.get(category)
            if not new_name or new_name == old_name:
                continue
            old_path = root / safe_folder_name(old_name)
            new_path = root / safe_folder_name(new_name)
            if not old_path.is_dir() or old_path == new_path:
                continue
            if not new_path.exists():
                try:
                    old_path.rename(new_path)
                    self._repository.relocate(
                        str(old_path), str(new_path), include_children=True
                    )
                    moved += 1
                except OSError:
                    pass
            elif new_path.is_dir():
                # 目标目录已存在（历史残留）：逐项合并，不覆盖已有文件
                for child in list(old_path.iterdir()):
                    dest = unique_path(new_path / child.name, is_dir=child.is_dir())
                    try:
                        shutil.move(str(child), str(dest))
                    except OSError:
                        continue
                    self._repository.relocate(
                        str(child), str(dest), include_children=child.is_dir()
                    )
                    moved += 1
                try:
                    old_path.rmdir()
                except OSError:
                    pass

        # 2. 目录删除：内容全部移入「其他」，并清空目录
        for category, old_name in old_dirs.items():
            if category in new_dirs:
                continue
            old_path = root / safe_folder_name(old_name)
            if not old_path.is_dir() or old_path == others_dir:
                continue
            for child in list(old_path.iterdir()):
                dest = unique_path(others_dir / child.name, is_dir=child.is_dir())
                try:
                    shutil.move(str(child), str(dest))
                except OSError:
                    continue
                self._repository.relocate(
                    str(child), str(dest), include_children=child.is_dir()
                )
                if not child.is_dir():
                    self._repository.update_category_for_path(str(dest), "Others")
                moved += 1
            try:
                old_path.rmdir()
            except OSError:
                pass

        # 3. 后缀增删改引起的位置变化：按最新规则重分类
        moved += self.reclassify(new_config)
        return moved
