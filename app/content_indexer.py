"""分层后台内容提取：纯文本、结构化文档、未知格式兜底与黑名单。"""
from __future__ import annotations

import queue
import re
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

# 结构化文档解析库很重（openpyxl/pptx/docx/PyPDF2 合计约 2 秒导入），
# 只在真正遇到对应后缀时才加载一次，避免拖慢启动；首次使用仍在后台线程，
# 不阻塞界面。
_DOC_LIBS: dict[str, object | None] = {}


def _legacy_windows() -> bool:
    """Win7/更早系统 CPU 余量小，后台提取线程数要更保守。"""
    try:
        version = sys.getwindowsversion()
        return (int(version.major), int(version.minor)) <= (6, 1)
    except Exception:
        return False


def _doc_lib(name: str, module: str, attribute: str | None = None):
    if name not in _DOC_LIBS:
        try:
            imported = __import__(module, fromlist=[attribute or ""])
            _DOC_LIBS[name] = getattr(imported, attribute) if attribute else imported
        except ImportError:
            _DOC_LIBS[name] = None
    return _DOC_LIBS[name]

from .database import MAX_CONTENT_CHARS, FileRecord, FileRepository

TEXT_LIMIT = MAX_CONTENT_CHARS
UNKNOWN_LIMIT = 3000
UNKNOWN_HEAD_BYTES = 8 * 1024
MAX_FILE_SIZE = 50 * 1024 * 1024

# 第一层：纯文本与代码。覆盖常见脚本/配置/源码后缀，避免正文提取遗漏
# （此前仅 12 种后缀进入索引，.sh/.pl/.ts/无后缀脚本里的 shebang 全部搜不到）。
TEXT_EXTS = {
    # 纯文本 / 标记 / 数据
    ".txt", ".text", ".md", ".markdown", ".rst", ".log", ".csv", ".tsv",
    ".json", ".jsonl", ".ndjson", ".xml", ".yaml", ".yml", ".toml",
    ".ini", ".cfg", ".conf", ".properties", ".gitignore", ".gitattributes",
    ".sql", ".svg", ".patch", ".diff",
    # 脚本 / 源码
    ".py", ".pyw", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue",
    ".java", ".kt", ".kts", ".scala", ".groovy", ".c", ".h", ".cpp",
    ".cc", ".cxx", ".hpp", ".hh", ".hxx", ".cs", ".go", ".rs", ".php",
    ".rb", ".sh", ".bash", ".zsh", ".fish", ".ps1", ".bat", ".cmd",
    ".pl", ".pm", ".lua", ".swift", ".m", ".mm", ".dart", ".r", ".jl",
    ".hs", ".erl", ".clj", ".ex", ".exs", ".f90", ".f95", ".vb",
    ".vbs", ".asm", ".cmake", ".mk", ".gradle", ".tf", ".proto",
    # 网页
    ".html", ".htm", ".css", ".scss", ".sass", ".less",
}
# 第二层：结构化文档
DOC_EXTS = {".docx", ".xlsx", ".xls", ".pptx", ".pdf"}
SUPPORTED_EXTS = TEXT_EXTS | DOC_EXTS

# 第四层：明显的多媒体 / 安装包，直接跳过
BLACKLIST_EXTS = {
    ".exe", ".dll", ".iso", ".zip", ".rar", ".7z", ".tar", ".gz", ".bin",
    ".msi", ".dmg", ".mp4", ".mp3", ".avi", ".mkv", ".mov", ".wav", ".flac",
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".psd",
}

FAILED_TEXT = "[加密/损坏]"
LEGACY_FAILED_TEXTS = ("[提取失败]", FAILED_TEXT)


def _clean(text: str) -> str:
    """清理换行符与多余空格，保留单个空格分隔。"""
    return re.sub(r"\s+", " ", text).strip()


def is_indexable(record: FileRecord) -> bool:
    """目录与黑名单格式不进入后台队列。"""
    if record.is_dir or record.id is None:
        return False
    return record.ext.lower() not in BLACKLIST_EXTS


def _extract_plain(path: Path) -> str:
    try:
        if path.stat().st_size > MAX_FILE_SIZE:
            return FAILED_TEXT
        raw = path.read_bytes()[:MAX_FILE_SIZE]
        for encoding in ("utf-8", "gbk"):
            try:
                return _clean(raw.decode(encoding))[:TEXT_LIMIT]
            except UnicodeDecodeError:
                continue
        return _clean(raw.decode("utf-8", errors="ignore"))[:TEXT_LIMIT]
    except Exception:
        return FAILED_TEXT


def _extract_docx(path: Path) -> str:
    document_class = _doc_lib("docx", "docx", "Document")
    if document_class is None:
        return FAILED_TEXT
    try:
        document = document_class(str(path))
        parts = [paragraph.text for paragraph in document.paragraphs]
        for table in document.tables:
            for row in table.rows:
                parts.extend(cell.text for cell in row.cells)
        return _clean(" ".join(parts))[:TEXT_LIMIT]
    except Exception:
        return FAILED_TEXT


def _extract_xlsx(path: Path) -> str:
    workbook_loader = _doc_lib("xlsx", "openpyxl", "load_workbook")
    if workbook_loader is None:
        return FAILED_TEXT
    try:
        workbook = workbook_loader(path, read_only=True, data_only=True)
        try:
            parts: list[str] = []
            for sheet in workbook.worksheets:
                for row in sheet.iter_rows(values_only=True):
                    parts.extend(str(value) for value in row if value is not None)
        finally:
            workbook.close()
        return _clean(" ".join(parts))[:TEXT_LIMIT]
    except Exception:
        return FAILED_TEXT


def _extract_xls(path: Path) -> str:
    xlrd_module = _doc_lib("xls", "xlrd")
    if xlrd_module is None:
        return FAILED_TEXT
    try:
        workbook = xlrd_module.open_workbook(str(path))
        parts: list[str] = []
        for sheet in workbook.sheets():
            for row_index in range(sheet.nrows):
                parts.extend(
                    str(sheet.cell_value(row_index, column))
                    for column in range(sheet.ncols)
                )
        return _clean(" ".join(parts))[:TEXT_LIMIT]
    except Exception:
        return FAILED_TEXT


def _extract_pptx(path: Path) -> str:
    presentation_class = _doc_lib("pptx", "pptx", "Presentation")
    if presentation_class is None:
        return FAILED_TEXT
    try:
        presentation = presentation_class(str(path))
        parts: list[str] = []
        for slide in presentation.slides:
            for shape in slide.shapes:
                if shape.has_text_frame:
                    parts.append(shape.text_frame.text)
                if getattr(shape, "has_table", False):
                    for row in shape.table.rows:
                        parts.extend(cell.text for cell in row.cells)
        return _clean(" ".join(parts))[:TEXT_LIMIT]
    except Exception:
        return FAILED_TEXT


def _extract_pdf(path: Path) -> str:
    pdf_reader = _doc_lib("pdf", "PyPDF2", "PdfReader")
    if pdf_reader is None:
        return FAILED_TEXT
    try:
        reader = pdf_reader(str(path))
        if reader.is_encrypted:
            try:
                if not reader.decrypt(""):
                    return FAILED_TEXT
            except Exception:
                return FAILED_TEXT
        parts: list[str] = []
        for page in reader.pages:
            try:
                parts.append(page.extract_text() or "")
            except Exception:
                continue
        return _clean(" ".join(parts))[:TEXT_LIMIT]
    except Exception:
        return FAILED_TEXT


def _extract_unknown(path: Path) -> str:
    """第三层兜底：只读文件头，提取可见字符串；二进制快速跳过。

    性能关键点：绝不使用 chardet。它对 100KB 做纯 Python 编码检测的耗时
    高达数百毫秒/文件，后台队列里几十个未知格式文件就会把 CPU 吃满，界面
    直接卡死。这里只用固定编码解码 + 控制字符比例判断，单文件控制在毫秒级。
    """
    try:
        # 只需文件头一小段即可判断是否为文本；避免读取解码 100KB 的开销
        with path.open("rb") as handle:
            head = handle.read(UNKNOWN_HEAD_BYTES)
        if not head:
            return ""
        # 二进制快速判定：出现 NUL 或控制字符比例过高，直接跳过
        sample = head[:8192]
        if b"\x00" in sample:
            return ""
        control = sum(
            1 for byte in sample if byte < 32 and byte not in (9, 10, 13)
        )
        if control / max(1, len(sample)) > 0.05:
            return ""
        # 固定编码解码，不做统计式检测
        try:
            text = head.decode("utf-8")
        except UnicodeDecodeError:
            try:
                text = head.decode("gbk")
            except UnicodeDecodeError:
                text = head.decode("utf-8", errors="ignore")
        runs = re.findall(r"[\x20-\x7E\u4e00-\u9FFF]{4,}", text)
        visible = _clean(" ".join(runs))
        if len(visible) < 4:
            return ""
        # shebang 脚本含大量 / 与 . 等符号，字母数字占比天然偏低，直接放行
        if visible.startswith("#!"):
            return visible[:UNKNOWN_LIMIT]
        if len(visible) / max(1, len(text)) < 0.15:
            return ""
        meaningful = sum(1 for char in visible if char.isalnum())
        if meaningful / len(visible) < 0.5:
            return ""
        return visible[:UNKNOWN_LIMIT]
    except Exception:
        return ""


def extract_text(path: Path) -> str:
    """文本/文档按白名单提取，其余非黑名单格式走可见文本兜底，尽量不遗漏。"""
    try:
        if not path.is_file():
            return ""
        ext = path.suffix.lower()
        if ext in BLACKLIST_EXTS:
            return ""
        if path.stat().st_size > MAX_FILE_SIZE:
            return FAILED_TEXT
        if ext in TEXT_EXTS:
            return _extract_plain(path)
        if ext == ".docx":
            return _extract_docx(path)
        if ext == ".xlsx":
            return _extract_xlsx(path)
        if ext == ".xls":
            return _extract_xls(path)
        if ext == ".pptx":
            return _extract_pptx(path)
        if ext == ".pdf":
            return _extract_pdf(path)
        # 未知/无后缀格式：嗅探可见字符串，乱码直接跳过。保证改过后缀的
        # 文本、脚本类文件也能被内容搜索命中。
        return _extract_unknown(path)
    except Exception:
        return FAILED_TEXT


class ContentIndexer:
    """threading + Queue 后台工作池；数据库写入加锁串行化。"""

    def __init__(
        self,
        repository: FileRepository,
        workers: int = 4,
        pace: Callable[[], float] | None = None,
    ) -> None:
        self._repository = repository
        self._pace = pace
        # Win7 上单 worker 即可：回填本就是后台慢活，多 worker 只会并行
        # 争抢 CPU/磁盘把界面拖垮（实测 4 worker 占空比 20%+）。
        if _legacy_windows():
            workers = 1
        self._tasks: queue.Queue = queue.Queue()
        self._write_lock = threading.Lock()
        self._submit_lock = threading.RLock()
        self._submitted: set[int] = set()
        self._pending_cursor: int = 0
        # 内存缓冲池：一次扫描取一大批 pending，之后按节流节奏逐条喂，
        # 避免每提交 12 条就全表扫描一遍 27MB 的 content 列。
        self._pending_pool: list[tuple[int, str]] = []
        self._workers: list[threading.Thread] = []
        for index in range(max(1, workers)):
            worker = threading.Thread(
                target=self._worker_loop, name=f"content-indexer-{index}", daemon=True
            )
            worker.start()
            self._workers.append(worker)

    def _worker_loop(self) -> None:
        while True:
            task = self._tasks.get()
            try:
                if task is None:
                    return
                record_id, path = task
                try:
                    text = extract_text(Path(path))
                except Exception:
                    text = FAILED_TEXT
                try:
                    with self._write_lock:
                        self._repository.update_content(record_id, text)
                    # 正文已落库，记录不会再被判为 pending；及时回收去重集合，
                    # 避免十万级文件长跑时 set 无限增长。
                    with self._submit_lock:
                        self._submitted.discard(record_id)
                except Exception:
                    pass
                # 逐文件背压：即使一批提交了很多任务，worker 也不会全速连跑，
                # 从根上把后台 CPU 占空比封顶（Win7 上这是 25% 持续占用的主因）。
                if self._pace is not None:
                    try:
                        delay = self._pace()
                        if delay > 0:
                            time.sleep(delay)
                    except Exception:
                        pass
            finally:
                self._tasks.task_done()

    def submit(self, records: list[FileRecord]) -> int:
        count = 0
        for record in records:
            if not is_indexable(record):
                continue
            # 去重必须在入队前原子完成，避免后台回填与主线程归档同时提交同一条
            with self._submit_lock:
                if record.id in self._submitted:
                    continue
                self._submitted.add(record.id)
            self._tasks.put((record.id, record.new_path))
            count += 1
        return count

    def submit_pending(self, limit: int = 500) -> int:
        # 用 id 游标单调向后推进 + 内存缓冲池：一次扫描取一大批 pending，
        # 之后按节流节奏逐条入队，避免每批都全表扫描 content 列。
        # 参数数量恒定，不会随文件增多撑爆 SQLite 参数上限。
        # 加锁保护游标，避免启动回填与同步回填两个后台线程并发推进同一游标。
        with self._submit_lock:
            count = 0
            while count < limit:
                if not self._pending_pool:
                    records = self._repository.pending_content(
                        BLACKLIST_EXTS, max(200, limit), after_id=self._pending_cursor
                    )
                    if not records:
                        self._pending_cursor = 0
                        return count
                    self._pending_cursor = int(records[-1].id or 0)
                    self._pending_pool = [
                        (int(r.id), r.new_path) for r in records if r.id is not None
                    ]
                    if not self._pending_pool:
                        return count
                record_id, path = self._pending_pool.pop(0)
                if record_id in self._submitted:
                    continue
                self._submitted.add(record_id)
                self._tasks.put((record_id, path))
                count += 1
            return count

    def wait_idle(self) -> None:
        """等待当前队列中的任务全部处理完，用于回填分批限速。"""
        self._tasks.join()

    def shutdown(self) -> None:
        for _ in self._workers:
            self._tasks.put(None)
