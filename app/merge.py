"""合并式移动：同名目录递归合并，同名文件按 MD5 去重。

拖拽/归档只保证一件事：同一个目录里同样的文件只存在一份。
- 目标不存在同名目录 -> 整体剪切过去（同盘 rename，毫秒级）。
- 目标已存在同名目录 -> 逐层合并：同名子目录继续递归，同名文件比 MD5。
  完全一致 -> 删除源文件（只留一份）；内容不同 -> 改名保留，绝不覆盖。
- 任何一步失败都不会删除源，交回失败说明由界面提示用户。
"""
from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
import shutil
import stat
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

CHUNK_SIZE = 1024 * 1024
TEMP_SUFFIX = ".dropmoving"
# 超大文件不做 MD5：宁可改名保留，也不让一次拖拽卡住几分钟
MAX_DIGEST_SIZE = 200 * 1024 * 1024
# 大文件先用首尾采样快速排除不同内容，避免无谓的全文件 MD5
QUICK_SAMPLE_SIZE = 1024 * 1024
QUICK_DIGEST_MIN_SIZE = 32 * 1024 * 1024

_DIGEST_POOL: ThreadPoolExecutor | None = None


def _digest_pool() -> ThreadPoolExecutor:
    """共享摘要线程池：源文件与目标文件可以同时读盘，缩短批量去重时间。"""
    global _DIGEST_POOL
    if _DIGEST_POOL is None:
        _DIGEST_POOL = ThreadPoolExecutor(
            max_workers=8, thread_name_prefix='dedup-hash'
        )
    return _DIGEST_POOL


class MergeCancelled(Exception):
    """用户在文件边界中止；未完成文件保持原位，不产生半截文件。"""


def file_digest(path: Path, cancel_event=None) -> str:
    """分块计算 MD5；每个分块都检查中止，避免大文件期间完全无响应。"""
    digest = hashlib.md5()
    with path.open("rb") as handle:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise MergeCancelled()
            chunk = handle.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def quick_signature(path: Path, size: int, mtime: float, cancel_event=None) -> str:
    """大文件快速指纹：大小 + 首尾各 1MB（不依赖修改时间）。"""
    digest = hashlib.md5()
    digest.update(f"{size}:".encode("ascii"))
    with path.open("rb") as handle:
        head = handle.read(QUICK_SAMPLE_SIZE)
        if cancel_event is not None and cancel_event.is_set():
            raise MergeCancelled()
        digest.update(head)
        if size > QUICK_SAMPLE_SIZE * 2:
            handle.seek(-QUICK_SAMPLE_SIZE, os.SEEK_END)
            tail = handle.read(QUICK_SAMPLE_SIZE)
            if cancel_event is not None and cancel_event.is_set():
                raise MergeCancelled()
            digest.update(tail)
    return digest.hexdigest()


def _quick_equal(left: Path, right: Path, cancel_event=None) -> bool:
    """快速排除明显不同的大文件；一致时才继续做完整 MD5。"""
    try:
        left_stat = left.stat()
        right_stat = right.stat()
        if left_stat.st_size != right_stat.st_size:
            return False
        if left_stat.st_size < QUICK_DIGEST_MIN_SIZE:
            return True
        return quick_signature(
            left, left_stat.st_size, left_stat.st_mtime, cancel_event
        ) == quick_signature(
            right, right_stat.st_size, right_stat.st_mtime, cancel_event
        )
    except OSError:
        return False


def _clear_readonly(path: Path) -> None:
    """去掉只读属性：Windows 上只读文件/目录直接删除会报「拒绝访问」。"""
    try:
        mode = path.stat().st_mode
        if not mode & stat.S_IWRITE:
            os.chmod(str(path), mode | stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass


def clear_readonly_tree(path: Path) -> None:
    """递归去掉目录树里的只读属性，避免跨盘复制后清理源目录被拒绝。"""
    root = Path(path)
    if not root.exists():
        return
    _clear_readonly(root)
    for current, dirs, files in os.walk(root):
        for name in dirs + files:
            _clear_readonly(Path(current) / name)


def remove_file(path: Path) -> None:
    """删除单个文件：只读或瞬时占用先解锁，再重试多次。"""
    path = Path(path)
    for attempt in range(4):
        try:
            path.unlink()
            return
        except FileNotFoundError:
            return
        except OSError:
            if attempt == 3:
                raise
            _clear_readonly(path)
            _clear_readonly(path.parent)
            time.sleep(0.1 * (attempt + 1))


def remove_dir(path: Path) -> bool:
    """删除空目录：只读/瞬时占用重试，非空则原样保留。"""
    path = Path(path)
    for attempt in range(4):
        try:
            path.rmdir()
            return True
        except FileNotFoundError:
            return True
        except OSError as exc:
            # 非空目录是正常结果（去重文件按设计保留），不能当占用错误重试 sleep。
            code = getattr(exc, "winerror", None)
            errno = getattr(exc, "errno", None)
            if code == 145 or errno in (39, 17):
                return False
            _clear_readonly(path)
            _clear_readonly(path.parent)
            if attempt == 3:
                return False
            time.sleep(0.1 * (attempt + 1))


def remove_tree(path: Path, progress=None) -> bool:
    """单次遍历删除目录树：边清只读边删，避免先扫一遍再删一遍。"""
    target = Path(path)
    if not target.exists():
        return True
    failed = False
    removed = 0
    last_report = 0
    stack: list[tuple[Path, bool]] = [(target, False)]

    def note_file() -> None:
        nonlocal removed, last_report
        removed += 1
        if progress is not None and removed - last_report >= 500:
            last_report = removed
            progress(f"清理源文件：已删除 {removed} 个文件")

    while stack:
        current, processed = stack.pop()
        if processed:
            _clear_readonly(current)
            if not remove_dir(current):
                failed = True
            continue
        stack.append((current, True))
        try:
            with os.scandir(str(current)) as scan:
                entries = list(scan)
        except OSError:
            failed = True
            continue
        for entry in entries:
            child = Path(entry.path)
            try:
                if entry.is_symlink():
                    # Windows junction 用 rmdir 删链接，普通文件符号链接用 unlink。
                    if child.is_dir():
                        if not remove_dir(child):
                            failed = True
                    else:
                        _clear_readonly(child)
                        remove_file(child)
                        note_file()
                elif entry.is_dir(follow_symlinks=False):
                    stack.append((child, False))
                else:
                    _clear_readonly(child)
                    remove_file(child)
                    note_file()
            except OSError:
                failed = True
    if progress is not None:
        progress(f"清理源文件：共删除 {removed} 个文件")
    return not failed


def describe_error(exc: BaseException) -> str:
    """把系统错误翻成一句人话，界面里不再出现 WinError 原文和重复路径。"""
    code = getattr(exc, "winerror", None)
    if code is not None:
        return {
            2: "路径已不存在",
            3: "路径被其他程序占用，关闭后重试",
            5: "没有删除权限（文件只读或被系统锁定）",
            32: "文件正被其他程序占用，关闭后重试",
            112: "磁盘空间不足",
            206: "文件路径过长",
        }.get(code, f"系统拒绝该操作（错误码 {code}）")
    errno = getattr(exc, "errno", None)
    if errno in (13, 1):
        return "没有权限访问该文件"
    if errno == 2:
        return "路径已不存在"
    if isinstance(exc, PermissionError):
        return "没有权限访问该文件"
    return str(exc).strip() or exc.__class__.__name__


class DigestCache:
    """MD5 缓存：内存 LRU + 数据库摘要，避免同名判定时反复读盘。

    数据库里只信任「大小 + 修改时间」都对得上的摘要；文件一变就重新计算。
    """

    def __init__(self, repository=None, limit: int = 4096) -> None:
        self._repository = repository
        self._limit = max(64, int(limit))
        self._memory: OrderedDict = OrderedDict()
        self._pending: list[tuple[str, str, int, float]] = []
        self._flush_size = 512
        self._lock = threading.RLock()

    def remember(self, path: Path, value: str, size: int, mtime: float) -> None:
        """登记已知摘要，避免同一文件在归档和删除确认时重复读盘。"""
        if not value:
            return
        key = (os.path.normcase(str(path)), int(size), float(mtime))
        with self._lock:
            self._memory[key] = value
            self._memory.move_to_end(key)
            while len(self._memory) > self._limit:
                self._memory.popitem(last=False)

    def digest(self, path: Path, cancel_event=None) -> str:
        path = Path(path)
        try:
            stat_result = path.stat()
        except OSError:
            return ""
        if int(stat_result.st_size) > MAX_DIGEST_SIZE:
            return ""
        key = (
            os.path.normcase(str(path)),
            int(stat_result.st_size),
            float(stat_result.st_mtime),
        )
        with self._lock:
            cached = self._memory.get(key)
            if cached:
                self._memory.move_to_end(key)
                return cached
        value = ""
        if self._repository is not None:
            try:
                value = self._repository.md5_for_file(
                    str(path), stat_result.st_size, stat_result.st_mtime
                )
            except Exception:
                value = ""
        if not value:
            try:
                value = file_digest(path, cancel_event)
            except OSError:
                value = ""
            if value:
                self._queue_update(
                    str(path), value, stat_result.st_size, stat_result.st_mtime
                )
        if value:
            with self._lock:
                self._memory[key] = value
                self._memory.move_to_end(key)
                while len(self._memory) > self._limit:
                    self._memory.popitem(last=False)
        return value

    def _queue_update(self, path: str, value: str, size: int, mtime: float) -> None:
        """摘要写库改为攒批，避免每个文件一次 SQLite 提交拖慢去重。"""
        with self._lock:
            self._pending.append((path, value, int(size), float(mtime)))
            should_flush = len(self._pending) >= self._flush_size
        if should_flush:
            self.flush()

    def flush(self) -> None:
        """把攒下的摘要一次性写库；失败不影响归档结果。"""
        with self._lock:
            if not self._pending:
                return
            pending, self._pending = self._pending, []
        if self._repository is None:
            return
        try:
            self._repository.set_file_md5_many(pending)
        except Exception:
            pass


@dataclass
class MergeReport:
    target: str = ""
    # 同名文件比对时已算出的摘要，供归档记录直接复用
    target_digest: str = ""
    moved: int = 0
    moved_dirs: int = 0
    deduped: int = 0
    renamed: int = 0
    # 校验后从源目录删除的残留文件数（仓库里确实已有同样内容）
    cleaned: int = 0
    # 源目录最终是否已被删除；False 表示仍有内容保留在原位置
    source_removed: bool = False
    # (源文件, 仓库中已存在的同名同内容文件)，供结果弹窗展示
    deduped_files: list[tuple[str, str]] = field(default_factory=list)
    # 已确认存在于仓库、但源文件仍保留、等待用户确认删除的 (源文件, 仓库文件)
    pending_delete: list[tuple[str, str]] = field(default_factory=list)
    # 未能在仓库中确认、因此保留在原位置的源文件
    residuals: list[str] = field(default_factory=list)
    # 用户在确认框中选择保留源文件（不再自动删除）
    source_kept: bool = False
    failures: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # (名称, 源位置, 原因)，比 failures 更适合直接上表格
    problems: list[tuple[str, str, str]] = field(default_factory=list)
    # (旧路径, 新路径, 是否是目录)，供数据库改写索引
    relocations: list[tuple[str, str, bool]] = field(default_factory=list)

    @property
    def changed(self) -> int:
        return self.moved + self.moved_dirs + self.deduped + self.renamed + self.cleaned

    def summary(self) -> str:
        parts = []
        if self.moved or self.moved_dirs:
            parts.append(f"移动 {self.moved + self.moved_dirs} 项")
        if self.deduped:
            parts.append(f"去重 {self.deduped} 项")
        if self.cleaned:
            parts.append(f"校验清理 {self.cleaned} 项")
        if self.renamed:
            parts.append(f"改名保留 {self.renamed} 项")
        if self.failures:
            parts.append(f"失败 {len(self.failures)} 项")
        return "，".join(parts) or "没有需要移动的内容"


def unique_path(target: Path, *, is_dir: bool) -> Path:
    """生成不覆盖任何已有文件的目标路径：name_1.ext、name_2.ext ..."""
    if not target.exists():
        return target
    base, suffix = (target.name, "") if is_dir else (target.stem, target.suffix)
    index = 1
    while True:
        candidate = target.parent / f"{base}_{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def _norm(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _same_path(left: Path, right: Path) -> bool:
    return _norm(left) == _norm(right)


def _is_inside(child: Path, parent: Path) -> bool:
    """child 是否位于 parent 内部（含相等）。"""
    child_norm = _norm(child).rstrip("\\/") + "\\"
    parent_norm = _norm(parent).rstrip("\\/") + "\\"
    return child_norm == parent_norm or child_norm.startswith(parent_norm)


def _comparable_digest(path: Path, digest, cancel_event=None) -> str:
    """优先复用缓存摘要；哈希循环可被中止，避免大文件无响应。"""
    value = ""
    if digest is not None:
        try:
            value = digest(path, cancel_event=cancel_event)
        except TypeError:
            value = digest(path)
    if value:
        return value
    return file_digest(path, cancel_event)


def _parallel_digests(left: Path, right: Path, digest, cancel_event=None):
    """同时计算一对文件的摘要；两个 I/O 不再串行等待。"""
    pool = _digest_pool()
    first = pool.submit(_comparable_digest, left, digest, cancel_event)
    second = pool.submit(_comparable_digest, right, digest, cancel_event)
    return first.result(), second.result()


def _candidate_sizes(
    parent: Path, cache: dict[str, dict[str, int]]
) -> dict[str, int]:
    """同一目标目录只列一次，避免残留文件逐个 stat 目录内容。"""
    key = os.path.normcase(str(parent))
    sizes = cache.get(key)
    if sizes is None:
        sizes = {}
        try:
            for entry in parent.iterdir():
                if not entry.is_file():
                    continue
                try:
                    sizes[entry.name] = entry.stat().st_size
                except OSError:
                    continue
        except OSError:
            pass
        cache[key] = sizes
    return sizes


def _match_existing(
    source: Path,
    expected: Path,
    digest,
    size_cache: dict[str, dict[str, int]],
    cancel_event=None,
) -> Path | None:
    """在目标目录中找与 source 内容完全一致的现存文件（同名或 name_N）。"""
    try:
        size = source.stat().st_size
    except OSError:
        return None
    try:
        source_digest = _comparable_digest(source, digest, cancel_event)
    except OSError:
        return None
    if not source_digest:
        return None
    parent = expected.parent
    sizes = _candidate_sizes(parent, size_cache)
    names = [expected.name]
    base, suffix = expected.stem, expected.suffix
    names.extend(f"{base}_{index}{suffix}" for index in range(1, 51))
    for name in names:
        if sizes.get(name) != size:
            continue
        candidate = parent / name
        if not _quick_equal(source, candidate, cancel_event):
            continue
        try:
            if _comparable_digest(candidate, digest, cancel_event) == source_digest:
                return candidate
        except OSError:
            continue
    return None


def _verify_cleanup(
    source: Path,
    destination: Path,
    report: MergeReport,
    defer: bool = False,
    digest=None,
    cancel_event=None,
) -> None:
    """源目录残留的安全清理：只有仓库里确认存在同样内容才删除源文件。

    任何无法确认的文件一律保留在原位置，并记入 residuals，绝不猜测删除。
    defer=True 时不删除，只登记到 pending_delete，等用户在界面上确认。
    """
    if not destination.is_dir():
        report.residuals.append(str(source))
        return
    pending = {os.path.normcase(src) for src, _ in report.pending_delete}
    size_cache: dict[str, dict[str, int]] = {}
    for current, dirs, names in reversed(list(_walk_tree(source))):
        for name in names:
            path = Path(current) / name
            if os.path.normcase(str(path)) in pending:
                continue
            try:
                relative = path.relative_to(source)
            except ValueError:
                report.residuals.append(str(path))
                continue
            existing = _match_existing(
                path, destination / relative, digest, size_cache, cancel_event
            )
            if existing is None:
                report.residuals.append(str(path))
                continue
            if defer:
                report.pending_delete.append((str(path), str(existing)))
                report.deduped_files.append((str(path), str(existing)))
                continue
            try:
                remove_file(path)
            except OSError:
                report.residuals.append(str(path))
                continue
            report.cleaned += 1
            report.deduped_files.append((str(path), str(existing)))
        for name in dirs:
            remove_dir(Path(current) / name)
    if defer:
        return
    try:
        source.rmdir()
    except OSError:
        if not report.residuals:
            report.residuals.append(str(source))
    else:
        report.source_removed = True


def _move_file(source: Path, destination: Path, parent_ready: bool = False) -> None:
    """移动单个文件；跨盘先复制并校验，确认目标可读后才删除源文件。"""
    if not parent_ready:
        destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(str(source), str(destination))
        return
    except OSError:
        pass
    temp = destination.with_name(destination.name + TEMP_SUFFIX)
    try:
        shutil.copy2(str(source), str(temp))
        if not temp.is_file():
            raise OSError(f"复制失败：{source.name}")
        os.replace(str(temp), str(destination))
        if not destination.is_file():
            raise OSError(f"目标文件缺失：{destination.name}")
        if destination.stat().st_size != source.stat().st_size:
            raise OSError(f"复制校验失败：{source.name}")
    except OSError:
        try:
            temp.unlink()
        except OSError:
            pass
        raise
    remove_file(source)


def _walk_tree(root: Path, cancel_event=None, progress=None):
    """跟随 Windows junction 的目录遍历；用分支内访问集避免循环。

    大目录统计阶段需要持续上报扫描量并响应取消，否则看门狗会误判无进展。
    """
    active: set[tuple] = set()

    def visit(current: Path):
        if cancel_event is not None and cancel_event.is_set():
            return
        try:
            info = current.stat()
            key = (info.st_dev, info.st_ino)
        except OSError:
            return
        if key in active:
            return
        active.add(key)
        try:
            dirs: list[str] = []
            files: list[str] = []
            try:
                with os.scandir(str(current)) as scan:
                    scanned = 0
                    for entry in scan:
                        if cancel_event is not None and cancel_event.is_set():
                            return
                        scanned += 1
                        if progress is not None and scanned % 5000 == 0:
                            progress(scanned)
                        try:
                            if entry.is_dir(follow_symlinks=True):
                                dirs.append(entry.name)
                            else:
                                files.append(entry.name)
                        except OSError:
                            continue
            except OSError:
                return
            yield str(current), dirs, files
            for name in dirs:
                if cancel_event is not None and cancel_event.is_set():
                    return
                yield from visit(current / name)
        finally:
            active.discard(key)

    yield from visit(Path(root))


def count_tree_files(path: Path, progress=None, cancel_event=None) -> int:
    """统计目录内文件数（跟随 junction），供进度条使用该口径。

    大目录会持续回调 progress，并在取消后立即停止扫描；不会让看门狗
    在“准备归档”阶段误判无进展。
    """
    count = 0
    seen = 0
    last_report = 0

    def scan_tick(scanned: int) -> None:
        if progress is not None:
            progress(count + scanned, 0, f"正在统计目录：已读取 {count + scanned} 项")

    for _current, _dirs, names in _walk_tree(path, cancel_event, scan_tick):
        seen += 1
        count += len(names)
        if progress is not None and (
            seen % 500 == 0 or count - last_report >= 2000
        ):
            last_report = count
            progress(
                count, 0,
                f"正在统计目录：已读取 {seen} 个文件夹，发现 {count} 个文件",
            )
    if progress is not None:
        progress(count, 0, f"正在统计目录：共 {count} 个文件")
    return max(1, count)


def _copy_tree_progress(
    source: Path,
    target: Path,
    progress: Callable[..., None] | None,
    cancel_event=None,
) -> None:
    """跨盘并行复制；复制成功后才替换目标，中止只清理临时目录。"""
    target.mkdir(parents=True, exist_ok=True)
    workers = max(4, min(16, (os.cpu_count() or 4) * 2))
    batch_size = workers * 64
    copied = 0
    last_report = 0

    def copy_one(src_file: Path, dst_file: Path) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise MergeCancelled()
        # copy2 保留时间戳与属性；复制失败会抛异常，整批临时目录随后删除。
        shutil.copy2(str(src_file), str(dst_file))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = []

        def flush() -> None:
            nonlocal copied, last_report
            if not pending:
                return
            for future in pending:
                future.result()
            copied += len(pending)
            pending.clear()
            if progress is not None and copied - last_report >= batch_size:
                last_report = copied
                progress(f"复制：已复制 {copied} 个文件")

        for current, dirs, files in _walk_tree(source, cancel_event):
            if cancel_event is not None and cancel_event.is_set():
                raise MergeCancelled()
            relative = Path(current).relative_to(source)
            destination = target / relative
            destination.mkdir(parents=True, exist_ok=True)
            for name in dirs:
                (destination / name).mkdir(parents=True, exist_ok=True)
            for name in files:
                if cancel_event is not None and cancel_event.is_set():
                    raise MergeCancelled()
                pending.append(pool.submit(
                    copy_one, Path(current) / name, destination / name
                ))
                if len(pending) >= batch_size:
                    flush()
        flush()
    if progress is not None:
        progress(f"复制：共 {copied} 个文件")


def _move_dir(
    source: Path,
    destination: Path,
    progress: Callable[..., None] | None = None,
    cancel_event=None,
) -> None:
    """移动整个目录；跨盘先逐文件复制到临时目录，校验后原子替换。"""
    if cancel_event is not None and cancel_event.is_set():
        raise MergeCancelled()
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        has_children = any(source.iterdir())
    except OSError:
        has_children = True
    try:
        os.rename(str(source), str(destination))
    except OSError:
        # 只读属性不影响读取；复制完成后统一由 remove_tree 清理源，
        # 不再为解锁先扫一遍几十万文件。
        temp = destination.with_name(destination.name + TEMP_SUFFIX)
        if temp.exists():
            remove_tree(temp)
        try:
            _copy_tree_progress(source, temp, progress, cancel_event)
            if not temp.is_dir() or (has_children and not any(temp.iterdir())):
                raise OSError(f"复制结果不完整：{source.name}")
            os.replace(str(temp), str(destination))
            if not destination.is_dir() or (has_children and not any(destination.iterdir())):
                raise OSError(f"目标目录为空，已保留源目录：{source.name}")
        except (OSError, MergeCancelled):
            remove_tree(temp)
            raise
        # 目标已提交，清理必须完成到底；这里只上报进度，不再响应取消，
        # 否则会留下“目标已复制成功、源却删了一半”的模糊状态。
        if not remove_tree(source, progress):
            raise OSError(f"源目录清理失败，已保留源目录内容：{source.name}")
        return
    if progress:
        progress(f"整体移动：{source.name}")
    if not destination.is_dir() or (has_children and not any(destination.iterdir())):
        raise OSError(f"目标目录为空，已保留源目录：{source.name}")


def _merge_file(
    source: Path,
    target_dir: Path,
    report: MergeReport,
    digest,
    defer: bool = False,
    progress: Callable[..., None] | None = None,
    cancel_event=None,
) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise MergeCancelled()

    def report_action(action: str) -> None:
        if progress:
            progress(f"{action}：{source.name}")

    destination = target_dir / source.name
    if not destination.exists():
        report_action("移动")
        _move_file(source, destination)
        report.moved += 1
        report.relocations.append((str(source), str(destination), False))
        return
    if destination.is_dir():
        renamed = unique_path(destination, is_dir=False)
        report_action("改名")
        _move_file(source, renamed)
        report.renamed += 1
        report.notes.append(f"同名目录占用，文件另存为：{renamed.name}")
        report.relocations.append((str(source), str(renamed), False))
        return
    same = False
    if digest is not None:
        try:
            # 大文件先用首尾采样排除不同内容，明显不同就不做全文件 MD5
            if _quick_equal(source, destination, cancel_event):
                source_digest, target_digest = _parallel_digests(
                    source, destination, digest, cancel_event
                )
                if source_digest and source_digest == target_digest:
                    same = True
                    report.target_digest = source_digest
        except OSError as exc:
            reason = f"无法读取并校验（{describe_error(exc)}）"
            report_action("校验失败")
            report.failures.append(f"{source.name}：{reason}")
            report.problems.append((source.name, str(source), reason))
            return
    if same:
        # 同名且内容完全一致：仓库里已存在，源文件默认删除；defer 时等用户确认
        report_action("去重")
        if defer:
            report.pending_delete.append((str(source), str(destination)))
            report.deduped += 1
            report.deduped_files.append((str(source), str(destination)))
            report.notes.append(f"已确认存在，待确认删除源文件：{source.name}")
            return
        try:
            remove_file(source)
        except OSError as exc:
            reason = describe_error(exc)
            report.failures.append(f"{source.name}：{reason}")
            report.problems.append((source.name, str(source), reason))
            return
        report.deduped += 1
        report.deduped_files.append((str(source), str(destination)))
        report.notes.append(f"已跳过重复文件：{source.name}")
        return
    renamed = unique_path(destination, is_dir=False)
    report_action("改名")
    _move_file(source, renamed)
    report.renamed += 1
    report.notes.append(f"同名但内容不同，另存为：{renamed.name}")
    report.relocations.append((str(source), str(renamed), False))


def _real_key(path: Path) -> tuple | None:
    try:
        info = path.stat()
        return (info.st_dev, info.st_ino)
    except OSError:
        return None


def _count_tree_files(path: Path) -> int:
    return count_tree_files(path)


def _merge_dir(
    source: Path,
    destination: Path,
    report: MergeReport,
    digest,
    defer: bool = False,
    progress: Callable[..., None] | None = None,
    cancel_event=None,
    visited: set[tuple] | None = None,
) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise MergeCancelled()
    if visited is None:
        visited = set()
    key = _real_key(source)
    if key is not None and key in visited:
        return
    if key is not None:
        visited.add(key)
    try:
        if not destination.exists():
            _move_dir(source, destination, progress, cancel_event)
            report.moved_dirs += 1
            report.relocations.append((str(source), str(destination), True))
            return
        if not destination.is_dir():
            renamed = unique_path(destination, is_dir=True)
            _move_dir(source, renamed, progress, cancel_event)
            report.moved_dirs += 1
            report.renamed += 1
            report.notes.append(f"同名文件占用，目录另存为：{renamed.name}")
            report.relocations.append((str(source), str(renamed), True))
            return
        try:
            children = sorted(source.iterdir(), key=lambda item: item.name.lower())
        except OSError as exc:
            reason = f"无法读取目录（{describe_error(exc)}）"
            report.failures.append(f"{source.name}：{reason}")
            report.problems.append((source.name, str(source), reason))
            return
        for child in children:
            try:
                if child.is_dir():
                    _merge_dir(
                        child, destination / child.name, report, digest, defer,
                        progress, cancel_event, visited,
                    )
                else:
                    _merge_file(
                        child, destination, report, digest, defer, progress, cancel_event
                    )
            except MergeCancelled:
                raise
            except OSError as exc:
                reason = describe_error(exc)
                report.failures.append(f"{child.name}：{reason}")
                report.problems.append((child.name, str(child), reason))
        # 残留内容统一由顶层 _verify_cleanup 核对，核对通过才会删除源目录
        remove_dir(source)
    finally:
        if key is not None:
            visited.discard(key)


def _same_content(left: Path, right: Path, digest=None, cancel_event=None) -> bool:
    try:
        if not _quick_equal(left, right, cancel_event):
            return False
        left_digest, right_digest = _parallel_digests(
            left, right, digest, cancel_event
        )
        return left_digest == right_digest
    except OSError:
        return False


def delete_confirmed(
    pairs: list[tuple[str, str]],
    root: str | Path | None = None,
    digest=None,
) -> tuple[int, list[tuple[str, str]]]:
    """用户确认后删除已核实存在的源文件，并清理因此变空的源目录。

    删除前重新校验大小 + MD5，仓库文件若有变化则保留源文件，绝不盲删。
    返回 (删除数量, [(源文件绝对路径, 原因)])，原因已是可直接展示的中文。
    """
    deleted = 0
    failures: list[tuple[str, str]] = []
    for source, target in pairs:
        src = Path(source)
        if not src.exists():
            continue
        if not _same_content(src, Path(target), digest):
            failures.append((str(src), "仓库中的文件与源文件不一致，已保留源文件"))
            continue
        try:
            remove_file(src)
        except OSError as exc:
            failures.append((str(src), describe_error(exc)))
            continue
        deleted += 1
    if root:
        base = Path(root)
        if base.is_dir():
            for current, dirs, _ in os.walk(base, topdown=False):
                for name in dirs:
                    remove_dir(Path(current) / name)
            remove_dir(base)
    return deleted, failures


def merge_move(
    source,
    target_dir,
    digest=None,
    report: MergeReport | None = None,
    defer_delete: bool = False,
    progress: Callable[..., None] | None = None,
    cancel_event=None,
) -> MergeReport:
    """把 source 合并移动到 target_dir，保证同名文件只保留一份。

    digest 为可调用对象（如 DigestCache().digest）；不传时同名文件一律改名保留，
    绝不删除任何内容。defer_delete=True 时，已确认存在于仓库的源文件先保留，
    登记到 pending_delete，等用户确认后再调用 delete_confirmed 删除。
    progress 每处理一个文件回调一次；整目录 rename 时补一次，便于 UI 显示进度。
    """
    if cancel_event is not None and cancel_event.is_set():
        raise MergeCancelled()
    source = Path(source)
    target_dir = Path(target_dir)
    report = report or MergeReport()
    ticks = 0

    def tick(name: str, count: int = 1) -> None:
        nonlocal ticks
        amount = max(1, int(count))
        ticks += amount
        if progress:
            progress(name, amount)

    def finish() -> MergeReport:
        if ticks == 0 and progress:
            progress(f"整体移动：{source.name}")
        return report

    if not source.exists():
        report.failures.append(f"路径不存在：{source}")
        return finish()
    if not target_dir.is_dir():
        report.failures.append(f"目标目录不存在：{target_dir}")
        return finish()
    if source.is_dir():
        destination = target_dir / source.name
        if _same_path(source, destination):
            report.notes.append("源目录与目标位置相同，未做任何改动")
            report.target = str(destination)
            return finish()
        if _is_inside(target_dir, source):
            report.failures.append("不能把目录移动到它自己的子目录中")
            return finish()
        report.target = str(destination)
        _merge_dir(source, destination, report, digest, defer_delete, tick, cancel_event)
        if source.exists():
            _verify_cleanup(source, destination, report, defer_delete, digest, cancel_event)
        if source.exists():
            if defer_delete:
                if report.residuals:
                    report.failures.append(
                        f"{source.name}：{len(report.residuals)} 项内容未能在仓库中确认，"
                        "源文件已保留"
                    )
            elif report.residuals:
                report.failures.append(
                    f"{source.name}：{len(report.residuals)} 项内容未能在仓库中确认，"
                    "源文件已全部保留"
                )
            else:
                report.failures.append(f"{source.name}：源目录清理失败，已保留")
        else:
            report.source_removed = True
        return finish()
    report.target = str(target_dir / source.name)
    _merge_file(source, target_dir, report, digest, defer_delete, tick, cancel_event)
    if report.moved or report.renamed:
        moved = report.relocations[-1][1] if report.relocations else report.target
        report.target = moved
    return finish()
