"""归档领域服务：拖拽路径 -> 防冲突移动 -> 写入索引。

只依赖 config / database 的抽象结果，不感知任何 UI 组件。配置通过
``config_provider`` 按需获取，设置页保存后下一次拖拽立即生效。
"""
from __future__ import annotations

import os
import re
import shutil
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import unquote, urlparse

from .categories import CATEGORY_INFO, category_dir_name
from .config import AppConfig, physical_private_dir
from .database import DragRecord, FileRecord, FileRepository
from .merge import (
    DigestCache,
    MergeCancelled,
    _move_file,
    _quick_equal,
    count_tree_files,
    delete_confirmed,
    describe_error,
    merge_move,
    unique_path,  # 兼容 file_service / main_window 的既有导入
)

IGNORED_EXTENSIONS = {".lnk"}
# 文件夹整体搬到私有目录，但内部依赖缓存目录不落地，避免归档体积膨胀
DEPENDENCY_DIRS = {"node_modules", ".venv", "__pycache__"}
INVALID_FOLDER_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_timestamp(timestamp: float | None, fallback: datetime) -> datetime:
    """读取失败、非法或未来时间统一回退到拖入时间。"""
    if timestamp is None or not isinstance(timestamp, (int, float)) or timestamp <= 0:
        return fallback
    try:
        value = datetime.fromtimestamp(timestamp)
    except (OSError, ValueError, OverflowError):
        return fallback
    if value > datetime.now() + timedelta(days=1):
        return fallback
    return value


def year_month_for_file(path: Path, strategy: str, drag_time: datetime) -> str:
    if strategy == "by_file_time":
        try:
            timestamp = path.stat().st_ctime
        except (OSError, ValueError):
            timestamp = None
        return safe_timestamp(timestamp, drag_time).strftime("%Y-%m")
    return drag_time.strftime("%Y-%m")


def year_month_for_folder(path: Path, strategy: str, drag_time: datetime) -> str:
    """文件夹不拆解；只读取文件夹自身时间，绝不遍历内部文件。"""
    if strategy != "by_file_time":
        return drag_time.strftime("%Y-%m")
    try:
        timestamp = path.stat().st_mtime
    except OSError:
        timestamp = None
    return safe_timestamp(timestamp, drag_time).strftime("%Y-%m")


def _prune_dependency_dirs(target: Path) -> None:
    for current, dirs, _ in os.walk(target, topdown=False):
        for name in dirs:
            if name in DEPENDENCY_DIRS:
                shutil.rmtree(Path(current) / name, ignore_errors=True)


def _move_tree_tolerant(source: Path, target: Path, failures: list[str]) -> None:
    """逐项搬移；被占用的文件记录失败后继续，不让整个文件夹失败。

    依赖缓存目录也必须一起搬走，否则源目录会残留文件、看上去像“没拖成功”。
    """
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        failures.append(f"{target.name}：无法创建目录 {exc}")
        return
    try:
        children = sorted(source.iterdir(), key=lambda item: item.name.lower())
    except OSError as exc:
        failures.append(f"{source.name}：无法读取 {exc}")
        return
    for child in children:
        destination = target / child.name
        if child.is_dir():
            _move_tree_tolerant(child, destination, failures)
        else:
            try:
                shutil.move(str(child), str(destination))
            except OSError as exc:
                failures.append(f"{child.name}：{exc}")
    try:
        source.rmdir()
    except OSError:
        pass


def move_project_folder(source: Path, target: Path) -> list[str]:
    """整体搬移文件夹；同盘优先 rename，失败时逐文件搬移并跳过占用文件。

    返回失败说明列表（空列表表示全部成功）。只要源目录还有残留就一定报错，
    调用方可以据此提示用户，避免出现“两边都有/两边都没有”的模糊状态。
    """
    try:
        os.rename(str(source), str(target))
    except OSError:
        failures: list[str] = []
        _move_tree_tolerant(source, target, failures)
        _prune_dependency_dirs(target)
        if source.exists():
            failures.append(f"{source.name}：仍有内容未能移动，源目录已保留")
        return failures
    _prune_dependency_dirs(target)
    return []



@dataclass
class ArchiveItem:
    original_path: str
    new_path: str
    filename: str
    ext: str
    file_size: int
    is_dir: bool
    record_id: int | None = None
    md5: str = ""
    mtime: float = 0.0
    moved: int = 0
    deduped: int = 0
    renamed: int = 0
    cleaned: int = 0
    source_removed: bool = False
    deduped_files: list[tuple[str, str]] = field(default_factory=list)
    pending_delete: list[tuple[str, str]] = field(default_factory=list)
    residuals: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    # (名称, 源位置, 原因)，直接用于结果表格，避免再解析字符串
    problems: list[tuple[str, str, str]] = field(default_factory=list)

    @property
    def id(self) -> int | None:
        """兼容按 FileRecord 消费的后台内容索引。"""
        return self.record_id


@dataclass
class _FilePlan:
    """批量文件移动的执行计划：目标路径在提交前已全部分配完毕。"""

    path: Path
    ext: str
    size: int
    mtime: float
    kind: str  # move / rename / dedup
    destination: Path | None = None
    existing: Path | None = None
    digest: str = ""
    note: str = ""


@dataclass
class ArchiveProblem:
    """一条需要用户处理的问题：名称、位置、类型、原因、源文件是否保留。"""

    name: str
    location: str
    kind: str
    reason: str
    retained: bool = True


@dataclass
class ArchiveReport:
    archived: list[ArchiveItem] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    problems: list[ArchiveProblem] = field(default_factory=list)
    skipped_folders: list[str] = field(default_factory=list)
    skipped_projects: list[str] = field(default_factory=list)
    deduped: int = 0
    renamed: int = 0
    cleaned: int = 0
    deduped_files: list[tuple[str, str]] = field(default_factory=list)
    pending_delete: list[tuple[str, str]] = field(default_factory=list)
    source_kept: bool = False
    notes: list[str] = field(default_factory=list)
    batch_id: str = ""
    progress_details: list[str] = field(default_factory=list)
    cancelled: bool = False
    cancelled_names: list[str] = field(default_factory=list)


def normalize_dropped(raw: str) -> str:
    """把拖放返回的字符串还原成 Windows 本地路径。

    tkdnd 会用 ``{...}`` 包裹含空格的路径，且多个路径用空格分隔；
    这里只处理单个路径，去掉外层包裹，避免 ``Path`` 判定失败。
    """
    value = raw.strip().strip('"')
    if value.startswith("{") and value.endswith("}"):
        value = value[1:-1]
    if value.startswith("file://"):
        parsed = urlparse(value)
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            return "\\\\" + parsed.netloc + unquote(parsed.path)
        path = unquote(parsed.path).lstrip("/")
        return path.rstrip("\\/") if len(path) > 3 else path
    return value.rstrip("\\/") if len(value) > 3 else value


def safe_folder_name(name: str) -> str:
    """防止规则中的非法字符或路径穿越破坏归档目录结构。"""
    cleaned = INVALID_FOLDER_CHARS.sub("_", name.strip()).strip(" .")
    return cleaned or "Others"


def normalize_tags(tags: str) -> str:
    """支持中英文逗号分隔，去重后以 ", " 存入数据库。"""
    parts = [part.strip() for part in re.split(r"[,，]", tags or "") if part.strip()]
    seen: set[str] = set()
    result: list[str] = []
    for part in parts:
        if part not in seen:
            seen.add(part)
            result.append(part)
    return ", ".join(result)


class ArchiveService:
    def __init__(
        self,
        config_provider: Callable[[], AppConfig],
        repository: FileRepository,
    ) -> None:
        self._config_provider = config_provider
        self._repository = repository
        self._digest = DigestCache(repository)

    @staticmethod
    def _count_files(path: Path, progress=None, cancel_event=None) -> int:
        """与大目录合并使用同一口径统计，跟随 junction 并防止循环。"""
        return count_tree_files(path, progress=progress, cancel_event=cancel_event)

    def archive(
        self,
        dropped_paths: Iterable[str],
        progress: Callable[[int, int, str], None] | None = None,
        cancel_event=None,
        batch_id: str = "",
    ) -> ArchiveReport:
        config = self._config_provider()
        root = Path(config.archive_dir).expanduser()
        strategy = config.classify_strategy
        drag_time = datetime.now()
        rules = {
            str(ext).lower(): str(folder)
            for ext, folder in config.classify_rules.items()
        }
        private_dir = safe_folder_name(physical_private_dir(config))
        category_dirs = dict(config.category_dirs)
        os.makedirs(root, exist_ok=True)

        report = ArchiveReport()
        files: list[Path] = []
        folders: list[Path] = []
        batch_id = batch_id or (
            datetime.now().strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:8]
        )
        history_time = datetime.now().isoformat(timespec="seconds")
        report.batch_id = batch_id
        workspace = config.current_workspace_path or config.archive_dir
        history: list[DragRecord] = []

        def add_history(
            path: Path,
            status: str,
            note: str = "",
            new_path: str = "",
            is_dir: bool = False,
            size: int = 0,
            md5: str = "",
        ) -> None:
            history.append(
                DragRecord(
                    batch_id=batch_id,
                    filename=path.name or str(path),
                    original_path=str(path),
                    new_path=new_path,
                    is_dir=is_dir,
                    file_size=size,
                    status=status,
                    note=note,
                    md5=md5,
                    created_at=history_time,
                    workspace=workspace,
                )
            )

        # 明细先建好：失败原因在扫描输入项时就要能写进去，不能等归档结束才补。
        progress_details: list[str] = []
        report.progress_details = progress_details
        total_work = 0
        for raw in dropped_paths:
            path = Path(normalize_dropped(raw))
            if not path.exists():
                total_work += 1
                reason = "路径不存在，可能已被移动或删除"
                report.failures.append(f"路径不存在：{raw}")
                report.problems.append(
                    ArchiveProblem(
                        name=path.name or raw,
                        location=raw,
                        kind="",
                        reason=reason,
                        retained=False,
                    )
                )
                add_history(path, "失败", reason)
                progress_details.append(f"失败：{path.name or raw}：{reason}")
                continue
            if path.is_dir():
                # 不在拖入阶段预扫描目录：同盘 rename 本身就是秒级，
                # 跨盘则在复制时按文件上报进度，避免为统计多读一遍 60 万文件。
                folders.append(path)
                total_work += 1
            elif path.suffix.lower() in IGNORED_EXTENSIONS:
                total_work += 1
                report.ignored.append(path.name)
                add_history(path, "已忽略", "快捷方式未处理")
                progress_details.append(f"已忽略：{path.name}（快捷方式未处理）")
            else:
                files.append(path)
                total_work += 1

        units: list[tuple[Path, bool]] = [(path, True) for path in folders]
        units.extend((path, False) for path in files)
        total = len(units)
        # 含目录时内部文件数未知，界面走“动作进度”而不是假装一个 0% 的百分比。
        unknown_total = any(is_folder for _path, is_folder in units)

        def report_total() -> int:
            return 0 if unknown_total else total_work

        done = 0
        emitted = 0
        last_emitted = 0
        detail_stride = 2
        max_details = 5000

        def emit(detail: str) -> None:
            nonlocal emitted, last_emitted
            progress_details.append(detail)
            if len(progress_details) > max_details:
                del progress_details[:len(progress_details) - max_details]
            emitted += 1
            # 几十万文件时不能每个文件都回调界面；按批刷新仍能让看门狗保持活跃。
            if progress is not None and emitted - last_emitted >= detail_stride:
                last_emitted = emitted
                progress(done, report_total(), detail)

        def tick(detail: str, count: int = 1) -> None:
            """顶层项目完成：推进百分比。"""
            nonlocal done
            if total_work:
                done = min(done + max(1, int(count)), total_work)
            emit(detail)
            if progress is not None and done == total_work:
                progress(done, report_total(), detail)

        def detail_tick(detail: str, count: int = 1) -> None:
            """目录内部复制：只刷新明细，不推进顶层百分比。"""
            emit(detail)

        progress_details.append("准备归档")
        if progress:
            progress(0, report_total(), "准备归档")
        outcomes = self._archive_batch(
            units, root, rules, strategy, drag_time,
            private_dir=private_dir, category_dirs=category_dirs,
            tick=tick, detail_tick=detail_tick, cancel_event=cancel_event,
        )

        records: list[tuple[ArchiveItem, FileRecord]] = []
        for index, (path, is_folder) in enumerate(units, start=1):
            outcome = outcomes[index - 1]
            if isinstance(outcome, MergeCancelled):
                report.cancelled = True
                report.cancelled_names.append(path.name)
                add_history(
                    path, "已中止", "已中止，未处理文件保持原位",
                    is_dir=is_folder,
                )
                progress_details.append(f"已中止：{path.name}（未处理文件保持原位）")
                continue
            if isinstance(outcome, BaseException):
                reason = describe_error(outcome)
                report.failures.append(f"{path.name}：{reason}")
                report.problems.append(
                    ArchiveProblem(
                        name=path.name,
                        location=str(path),
                        kind="目录" if is_folder else "文件",
                        reason=reason,
                        retained=path.exists(),
                    )
                )
                add_history(path, "失败", reason, is_dir=is_folder)
                progress_details.append(f"失败：{path.name}：{reason}")
                continue
            try:
                item = outcome
                report.deduped += item.deduped
                report.renamed += item.renamed
                report.cleaned += item.cleaned
                report.deduped_files.extend(item.deduped_files)
                report.pending_delete.extend(item.pending_delete)
                report.notes.extend(item.notes)
                kind = "目录" if item.is_dir else "文件"
                failed_names: set[str] = set()
                for message in item.failures:
                    report.failures.append(f"{path.name}：{message}")
                    progress_details.append(f"失败：{path.name}：{message}")
                for name, location, reason in item.problems:
                    failed_names.add(name.casefold())
                    report.problems.append(
                        ArchiveProblem(
                            name=name,
                            location=location,
                            kind=kind,
                            reason=reason,
                            retained=Path(location).exists(),
                        )
                    )
                for residual in item.residuals:
                    if Path(residual).name.casefold() in failed_names:
                        continue
                    report.problems.append(
                        ArchiveProblem(
                            name=Path(residual).name,
                            location=residual,
                            kind="文件" if Path(residual).is_file() else kind,
                            reason="未能确认已在仓库中，已保留在原位置",
                            retained=True,
                        )
                    )
                records.append(
                    (
                        item,
                        FileRecord(
                            original_path=str(path),
                            new_path=item.new_path,
                            filename=item.filename,
                            ext=item.ext,
                            file_size=item.file_size,
                            created_at=datetime.now().isoformat(timespec="seconds"),
                            is_dir=item.is_dir,
                            md5=item.md5,
                            mtime=item.mtime,
                            workspace=workspace,
                        ),
                    )
                )
                report.archived.append(item)
                status = "已归档"
                if item.failures:
                    status = (
                        "部分完成"
                        if (item.moved or item.deduped or item.renamed or item.cleaned)
                        else "失败"
                    )
                note_parts = [
                    f"移动 {item.moved}", f"去重 {item.deduped}", f"改名 {item.renamed}"
                ]
                if item.residuals:
                    note_parts.append(f"残留 {len(item.residuals)}")
                note = " · ".join(note_parts)
                if item.notes:
                    note += "；" + "；".join(item.notes[:2])
                add_history(
                    path, status, note, item.new_path,
                    item.is_dir, item.file_size, item.md5,
                )
            except Exception as exc:  # 单项失败不影响同批次其他项
                reason = describe_error(exc)
                report.failures.append(f"{path.name}：{reason}")
                report.problems.append(
                    ArchiveProblem(
                        name=path.name,
                        location=str(path),
                        kind="目录" if is_folder else "文件",
                        reason=reason,
                        retained=path.exists(),
                    )
                )
                add_history(path, "失败", reason, is_dir=is_folder)
                progress_details.append(f"失败：{path.name}：{reason}")

        # 只有确实有项目因取消而未完成时才算“已中止”。跨盘提交后的源目录
        # 清理可能触发看门狗，但那时文件已经全部到位，不能误标成中止。
        if any(isinstance(outcome, MergeCancelled) for outcome in outcomes):
            report.cancelled = True
        if report.cancelled:
            report.source_kept = True
            report.notes.append("已中止：未处理的文件保持原位置，已处理文件不受影响")

        # 整批一次事务入库：重复路径由唯一索引忽略，id 回填供后台内容索引使用
        if records:
            self._repository.insert_many([record for _, record in records])
            for item, record in records:
                item.record_id = record.id
        if report.cancelled:
            progress_details.append(
                f"结果：已中止，完成 {len(report.archived)} 项，"
                f"未处理 {len(report.cancelled_names)} 项"
            )
        elif report.failures:
            progress_details.append(
                f"结果：处理完成，但有 {len(report.failures)} 项失败；失败项文件保持原位"
            )
        else:
            progress_details.append(f"结果：全部完成，共 {len(report.archived)} 项")
        if progress:
            progress(total_work, report_total(), "归档完成")

        if history:
            try:
                self._repository.insert_drag_history(history)
            except Exception:
                pass
        self._digest.flush()
        self._save_drag_details(batch_id, report.progress_details)
        return report

    def _save_drag_details(self, batch_id: str, details: list[str]) -> None:
        """明细写入失败也不能影响归档主流程。"""
        if not batch_id or not details:
            return
        try:
            self._repository.insert_drag_details(
                batch_id, list(details), datetime.now().isoformat(timespec="seconds")
            )
        except Exception:
            pass

    def confirm_delete(self, report: ArchiveReport) -> tuple[int, list[tuple[str, str]]]:
        """用户确认后删除已核实存在的源文件；源目录只有变空才会删除。"""
        details = report.progress_details
        pending_count = sum(len(item.pending_delete) for item in report.archived)
        details.append(f"开始清理源文件：待删除 {pending_count} 个")
        total = 0
        all_failures: list[tuple[str, str]] = []
        changed: list[tuple[ArchiveItem, int, list[tuple[str, str]]]] = []
        try:
            for item in report.archived:
                if not item.pending_delete:
                    continue
                root = item.original_path if item.is_dir else None
                deleted, failures = delete_confirmed(
                    item.pending_delete, root, digest=self._digest.digest
                )
                total += deleted
                item.cleaned += deleted
                report.cleaned += deleted
                details.append(
                    f"清理 {Path(item.original_path).name}：删除 {deleted} 个，"
                    f"失败 {len(failures)} 个"
                )
                for source, reason in failures:
                    all_failures.append((source, reason))
                    details.append(f"删除失败：{source}：{reason}")
                    name = Path(source).name
                    item.failures.append(f"{name}：{reason}")
                    report.failures.append(f"{name}：{reason}")
                    report.problems.append(
                        ArchiveProblem(
                            name=name,
                            location=source,
                            kind="文件",
                            reason=reason,
                            retained=Path(source).exists(),
                        )
                    )
                item.source_removed = bool(
                    item.is_dir and not Path(item.original_path).exists()
                )
                item.pending_delete = [
                    pair for pair in item.pending_delete if Path(pair[0]).exists()
                ]
                changed.append((item, deleted, list(failures)))
            report.pending_delete = [
                pair for pair in report.pending_delete if Path(pair[0]).exists()
            ]
        except Exception as exc:
            reason = describe_error(exc)
            details.append(f"结果：删除源文件异常终止：{reason}")
            for item in report.archived:
                if item.pending_delete:
                    self._apply_delete_history(
                        report.batch_id, item, 0, [(item.original_path, reason)]
                    )
            self._digest.flush()
            self._save_drag_details(report.batch_id, details)
            raise
        if all_failures:
            details.append(
                f"结果：源文件清理完成 {total} 个，失败 {len(all_failures)} 个；"
                "失败文件保持原位"
            )
        else:
            details.append(f"结果：源文件清理完成，共 {total} 个")
        for item, deleted, failures in changed:
            self._apply_delete_history(report.batch_id, item, deleted, failures)
        self._digest.flush()
        self._save_drag_details(report.batch_id, details)
        return total, all_failures

    def _apply_delete_history(
        self,
        batch_id: str,
        item: ArchiveItem,
        deleted: int,
        failures: list[tuple[str, str]],
    ) -> None:
        """把删除阶段结果补进历史，失败原因不丢失。"""
        if failures:
            status = "部分完成" if deleted else "删除失败"
            note = f"源文件删除失败 {len(failures)} 个：{failures[0][1]}"
        else:
            status = "已归档"
            note = f"源文件已清理 {deleted} 个"
        try:
            self._repository.update_drag_history_note(
                batch_id, item.original_path, status, note
            )
        except Exception:
            pass

    def _archive_batch(
        self,
        units: list[tuple[Path, bool]],
        root: Path,
        rules: dict[str, str],
        strategy: str,
        drag_time: datetime,
        private_dir: str,
        category_dirs: dict[str, str],
        tick: Callable[..., None] | None = None,
        detail_tick: Callable[..., None] | None = None,
        cancel_event=None,
    ) -> list[ArchiveItem | BaseException]:
        """目录按原逻辑合并；文件先规划目标再串行移动，结果保持原顺序。"""
        outcomes: list[ArchiveItem | BaseException] = [None] * len(units)  # type: ignore[list-item]
        for index, (path, is_folder) in enumerate(units):
            if not is_folder:
                continue
            if cancel_event is not None and cancel_event.is_set():
                outcomes[index] = MergeCancelled()
                if tick:
                    tick(f"已中止：{path.name}")
                continue
            try:
                outcomes[index] = self._archive_one(
                    path, root, rules, strategy, drag_time,
                    private_dir=private_dir, category_dirs=category_dirs,
                    is_folder=True, progress=detail_tick, cancel_event=cancel_event,
                )
            except MergeCancelled as exc:
                outcomes[index] = exc
            except Exception as exc:
                outcomes[index] = exc
            if tick:
                tick(f"完成目录：{path.name}")

        created_dirs: set[str] = set()
        reserved: dict[str, str] = {}
        existing_cache: dict[str, dict[str, tuple[bool, int, float]]] = {}
        plans: list[tuple[int, Path, _FilePlan]] = []
        for index, (path, is_folder) in enumerate(units):
            if is_folder:
                continue
            if cancel_event is not None and cancel_event.is_set():
                outcomes[index] = MergeCancelled()
                if tick:
                    tick(f"已中止：{path.name}")
                continue
            try:
                plan = self._plan_file(
                    path, root, rules, private_dir, category_dirs,
                    created_dirs, reserved, existing_cache, cancel_event,
                )
                plans.append((index, path, plan))
            except Exception as exc:
                outcomes[index] = exc

        actions = {"move": "移动", "rename": "改名", "dedup": "去重"}
        for index, path, plan in plans:
            if cancel_event is not None and cancel_event.is_set():
                outcomes[index] = MergeCancelled()
                if tick:
                    tick(f"已中止：{path.name}")
                continue
            try:
                outcomes[index] = self._execute_file_plan(plan)
                if tick:
                    tick(f"{actions.get(plan.kind, '处理')}：{path.name}")
            except MergeCancelled as exc:
                outcomes[index] = exc
            except Exception as exc:
                outcomes[index] = exc
        return outcomes

    def _plan_file(
        self,
        path: Path,
        root: Path,
        rules: dict[str, str],
        private_dir: str,
        category_dirs: dict[str, str],
        created_dirs: set[str],
        reserved: dict[str, str],
        existing_cache: dict[str, dict[str, tuple[bool, int, float]]],
        cancel_event=None,
    ) -> _FilePlan:
        """按原规则确定文件目标；同名冲突的摘要比对仍在此顺序完成。"""
        ext = path.suffix.lower()
        category = rules.get(ext, "Others")
        if category not in CATEGORY_INFO or category in ("All", "Projects"):
            category = "Others"
        folder_name = safe_folder_name(
            category_dirs.get(category) or category_dir_name(category)
        )
        if folder_name == private_dir:
            folder_name = category_dir_name(category)
        destination_dir = root / folder_name
        dir_key = os.path.normcase(str(destination_dir))
        if dir_key not in created_dirs:
            os.makedirs(destination_dir, exist_ok=True)
            created_dirs.add(dir_key)
        entries = self._existing_entries(destination_dir, existing_cache)

        stat_result = path.stat()
        size = stat_result.st_size
        mtime = stat_result.st_mtime
        destination = destination_dir / path.name
        norm = os.path.normcase(str(destination))
        name_key = os.path.normcase(path.name)

        def dedup(existing: Path, digest_value: str, target_mtime: float) -> _FilePlan:
            self._digest.remember(existing, digest_value, size, target_mtime)
            return _FilePlan(
                path=path, ext=ext, size=size, mtime=target_mtime,
                kind="dedup", existing=existing, digest=digest_value,
            )

        # 前一项已规划到同一路径：源文件还在，可直接复用它的摘要比对
        reserved_source = reserved.get(norm)
        if reserved_source is not None:
            reserved_path = Path(reserved_source)
            try:
                target_stat = reserved_path.stat()
            except OSError:
                target_stat = None
            if (
                target_stat is not None
                and target_stat.st_size == size
                and _quick_equal(path, reserved_path, cancel_event)
            ):
                source_digest = self._digest.digest(path, cancel_event)
                target_digest = self._digest.digest(reserved_path, cancel_event)
                if source_digest and source_digest == target_digest:
                    return dedup(reserved_path, target_digest, target_stat.st_mtime)
            target = self._unique_planned(destination, reserved, entries)
            reserved[os.path.normcase(str(target))] = str(path)
            return _FilePlan(
                path=path, ext=ext, size=size, mtime=mtime,
                kind="rename", destination=target,
                note=f"同名但内容不同，另存为：{target.name}",
            )

        entry = entries.get(name_key)
        if entry is None:
            reserved[norm] = str(path)
            return _FilePlan(
                path=path, ext=ext, size=size, mtime=mtime,
                kind="move", destination=destination,
            )
        target_is_dir, target_size, target_mtime = entry
        if target_is_dir:
            target = self._unique_planned(destination, reserved, entries)
            reserved[os.path.normcase(str(target))] = str(path)
            return _FilePlan(
                path=path, ext=ext, size=size, mtime=mtime,
                kind="rename", destination=target,
                note=f"同名目录占用，文件另存为：{target.name}",
            )
        if target_size == size and _quick_equal(path, destination, cancel_event):
            source_digest = self._digest.digest(path, cancel_event)
            target_digest = self._digest.digest(destination, cancel_event)
            if source_digest and source_digest == target_digest:
                return dedup(destination, target_digest, target_mtime)
        target = self._unique_planned(destination, reserved, entries)
        reserved[os.path.normcase(str(target))] = str(path)
        return _FilePlan(
            path=path, ext=ext, size=size, mtime=mtime,
            kind="rename", destination=target,
            note=f"同名但内容不同，另存为：{target.name}",
        )

    @staticmethod
    def _existing_entries(
        destination_dir: Path,
        cache: dict[str, dict[str, tuple[bool, int, float]]],
    ) -> dict[str, tuple[bool, int, float]]:
        """目标目录只列一次，后续同名判定不再逐文件 stat。"""
        key = os.path.normcase(str(destination_dir))
        entries = cache.get(key)
        if entries is None:
            entries = {}
            try:
                with os.scandir(str(destination_dir)) as scan:
                    for entry in scan:
                        try:
                            if entry.is_dir():
                                entries[os.path.normcase(entry.name)] = (True, 0, 0.0)
                            else:
                                stat_result = entry.stat()
                                entries[os.path.normcase(entry.name)] = (
                                    False,
                                    int(stat_result.st_size),
                                    float(stat_result.st_mtime),
                                )
                        except OSError:
                            continue
            except OSError:
                pass
            cache[key] = entries
        return entries

    @staticmethod
    def _unique_planned(
        target: Path,
        reserved: dict[str, str],
        entries: dict[str, tuple[bool, int, float]],
    ) -> Path:
        base, suffix = target.stem, target.suffix
        index = 1
        while True:
            candidate = target.parent / f"{base}_{index}{suffix}"
            key = os.path.normcase(str(candidate))
            if (
                os.path.normcase(candidate.name) not in entries
                and key not in reserved
            ):
                return candidate
            index += 1

    def _execute_file_plan(self, plan: _FilePlan) -> ArchiveItem:
        if plan.kind == "dedup":
            existing = str(plan.existing)
            return ArchiveItem(
                original_path=str(plan.path),
                new_path=existing,
                filename=Path(existing).name,
                ext=plan.ext,
                file_size=plan.size,
                is_dir=False,
                md5=plan.digest,
                mtime=plan.mtime,
                deduped=1,
                deduped_files=[(str(plan.path), existing)],
                pending_delete=[(str(plan.path), existing)],
                notes=[f"已确认存在，待确认删除源文件：{plan.path.name}"],
            )
        destination = plan.destination
        if destination is None:
            raise RuntimeError("未分配目标路径")
        _move_file(plan.path, destination, parent_ready=True)
        return ArchiveItem(
            original_path=str(plan.path),
            new_path=str(destination),
            filename=destination.name,
            ext=plan.ext,
            file_size=plan.size,
            is_dir=False,
            mtime=plan.mtime,
            moved=1 if plan.kind == "move" else 0,
            renamed=1 if plan.kind == "rename" else 0,
            notes=[plan.note] if plan.note else [],
        )

    def set_tags(self, record_ids: Iterable[int], tags: str) -> None:
        normalized = normalize_tags(tags)
        for record_id in record_ids:
            self._repository.update_tags(record_id, normalized)

    def _archive_one(
        self,
        path: Path,
        root: Path,
        rules: dict[str, str],
        strategy: str,
        drag_time: datetime,
        private_dir: str,
        category_dirs: dict[str, str],
        is_folder: bool | None = None,
        progress: Callable[..., None] | None = None,
        cancel_event=None,
    ) -> ArchiveItem:
        folder_mode = path.is_dir() if is_folder is None else is_folder

        if folder_mode:
            # 文件夹整体进私有目录，不拆解内部结构；同名目录递归合并、同名文件去重
            destination_dir = root / private_dir
            os.makedirs(destination_dir, exist_ok=True)
            merge = merge_move(
                path, destination_dir, digest=self._digest.digest, defer_delete=True,
                progress=progress, cancel_event=cancel_event,
            )
            if not merge.changed and merge.failures:
                raise OSError("；".join(merge.failures[:3]))
            return ArchiveItem(
                original_path=str(path),
                new_path=merge.target,
                filename=Path(merge.target).name,
                ext="",
                file_size=0,
                is_dir=True,
                moved=merge.moved + merge.moved_dirs,
                deduped=merge.deduped,
                renamed=merge.renamed,
                cleaned=merge.cleaned,
                source_removed=merge.source_removed,
                deduped_files=merge.deduped_files,
                pending_delete=merge.pending_delete,
                residuals=merge.residuals,
                notes=merge.notes,
                failures=merge.failures,
                problems=merge.problems,
            )

        # 散装文件按配置的后缀规则进 [归档目录]/[可配置分类目录名]/
        ext = path.suffix.lower()
        category = rules.get(ext, "Others")
        if category not in CATEGORY_INFO or category in ("All", "Projects"):
            category = "Others"
        folder_name = safe_folder_name(
            category_dirs.get(category) or category_dir_name(category)
        )
        if folder_name == private_dir:
            folder_name = category_dir_name(category)
        destination_dir = root / folder_name
        os.makedirs(destination_dir, exist_ok=True)
        size = path.stat().st_size
        merge = merge_move(
            path, destination_dir, digest=self._digest.digest, defer_delete=True,
            progress=progress, cancel_event=cancel_event,
        )
        if not merge.changed and merge.failures:
            raise OSError("；".join(merge.failures[:3]))
        target = Path(merge.target)
        # 只有同名冲突比对时才算过摘要；普通新文件不为了写索引多读一遍磁盘
        md5 = merge.target_digest
        mtime = 0.0
        if target.is_file():
            try:
                stat_result = target.stat()
                mtime = stat_result.st_mtime
                if md5:
                    self._digest.remember(target, md5, stat_result.st_size, mtime)
            except OSError:
                mtime = 0.0
        return ArchiveItem(
            original_path=str(path),
            new_path=str(target),
            filename=target.name,
            ext=ext,
            file_size=size,
            is_dir=False,
            md5=md5,
            mtime=mtime,
            moved=merge.moved,
            deduped=merge.deduped,
            renamed=merge.renamed,
            deduped_files=merge.deduped_files,
            pending_delete=merge.pending_delete,
            notes=merge.notes,
            failures=merge.failures,
            problems=merge.problems,
        )
