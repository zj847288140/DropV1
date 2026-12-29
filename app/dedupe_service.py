"""文件去重服务。

职责单一：计算文件 MD5 并按内容分组，供初始化整理识别重复文件。
不依赖界面、不移动文件、不修改数据库。
"""
from __future__ import annotations

import hashlib
from collections import defaultdict
from pathlib import Path

CHUNK_SIZE = 1024 * 1024


def file_md5(path: str | Path, chunk_size: int = CHUNK_SIZE) -> str:
    """计算文件 MD5；读取失败时返回空串。"""
    digest = hashlib.md5()
    try:
        with Path(path).open("rb") as handle:
            while True:
                chunk = handle.read(chunk_size)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def group_by_hash(
    paths: list[str], min_size: int = 1
) -> dict[tuple[str, str], list[str]]:
    """按「同名 + 同 MD5」分组，只返回出现两次以上的组。

    仅凭 MD5 判定会把不同文件名的文件误判为重复；这里要求文件名（忽略
    大小写）一致且内容一致才算副本。来自不同目录的同名同内容文件归集到
    同一分类目录后本来就会冲突，因此同样按重复处理。
    键为 (文件名键, MD5)。
    """
    buckets: dict[tuple[str, str], list[str]] = defaultdict(list)
    for value in paths:
        path = Path(value)
        try:
            if not path.is_file() or path.stat().st_size < min_size:
                continue
        except OSError:
            continue
        checksum = file_md5(path)
        if checksum:
            key = (path.name.casefold(), checksum)
            buckets[key].append(str(path))
    return {
        key: members for key, members in buckets.items() if len(members) > 1
    }


def choose_keeper(members: list[str], category_dirs: list[str]) -> str:
    """选择保留哪一份：已在正确分类目录中的优先，其次路径最短者。"""
    normalized = [str(Path(item)) for item in members]
    category_keys = [str(Path(directory)).lower() for directory in category_dirs]

    def score(path: str) -> tuple:
        lower = path.lower()
        in_category = any(key in lower for key in category_keys)
        depth = len(Path(path).parts)
        return (0 if in_category else 1, depth, lower)

    return sorted(normalized, key=score)[0]
