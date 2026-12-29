"""轻量性能自监控：进程 CPU / 内存采样 + 后台任务自适应节流。

采样线程用事件等待（每 2 秒一次），不做忙轮询；压力判断按「占整机 CPU
的比例」计算，与任务管理器口径一致。界面只读快照，不跨线程碰控件。
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
from ctypes import wintypes
from pathlib import Path


class _FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", wintypes.DWORD),
        ("dwHighDateTime", wintypes.DWORD),
    ]


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def _filetime_value(value: _FILETIME) -> int:
    return (int(value.dwHighDateTime) << 32) | int(value.dwLowDateTime)


class PerformanceMonitor:
    """后台采样器；`background_delay()` 供回填任务自适应让出 CPU。"""

    INTERVAL = 1.0
    PRESSURE_CPU = 10.0

    def __init__(self, interval: float = INTERVAL) -> None:
        self._interval = max(0.5, float(interval))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._cpu = 0.0
        self._memory = 0.0
        self._peak_cpu = 0.0
        self._pressured = False
        self._high_samples = 0
        self._interactive_until = 0.0
        self._previous: tuple[float, int] | None = None
        self._cpu_reader = self._make_cpu_reader()
        self._memory_reader = self._make_memory_reader()
        # 可选诊断：设 SMARTDESK_PERF_LOG=1 写到 %TEMP%/smartdesk_perf.log，
        # 也可设成具体文件路径；未设置时完全不写盘。
        flag = os.environ.get("SMARTDESK_PERF_LOG", "")
        self._log_path: Path | None = None
        if flag:
            self._log_path = (
                Path(os.environ.get("TEMP", ".")) / "smartdesk_perf.log"
                if flag == "1" else Path(flag)
            )

    @staticmethod
    def _make_cpu_reader():
        if os.name != "nt":
            return lambda: time.process_time()

        try:
            kernel32 = ctypes.windll.kernel32
            kernel32.GetProcessTimes.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(_FILETIME), ctypes.POINTER(_FILETIME),
                ctypes.POINTER(_FILETIME), ctypes.POINTER(_FILETIME),
            ]
            kernel32.GetProcessTimes.restype = wintypes.BOOL
            handle = kernel32.GetCurrentProcess()

            def read() -> int:
                created = _FILETIME()
                exited = _FILETIME()
                kernel = _FILETIME()
                user = _FILETIME()
                if not kernel32.GetProcessTimes(
                    handle, ctypes.byref(created), ctypes.byref(exited),
                    ctypes.byref(kernel), ctypes.byref(user),
                ):
                    return 0
                return _filetime_value(kernel) + _filetime_value(user)

            return read
        except Exception:
            return lambda: time.process_time()

    @staticmethod
    def _make_memory_reader():
        if os.name == "nt":
            try:
                psapi = ctypes.windll.psapi
                psapi.GetProcessMemoryInfo.argtypes = [
                    wintypes.HANDLE,
                    ctypes.POINTER(_PROCESS_MEMORY_COUNTERS),
                    wintypes.DWORD,
                ]
                psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
                handle = ctypes.windll.kernel32.GetCurrentProcess()

                def read_windows() -> float:
                    counters = _PROCESS_MEMORY_COUNTERS()
                    counters.cb = ctypes.sizeof(counters)
                    if not psapi.GetProcessMemoryInfo(
                        handle, ctypes.byref(counters), counters.cb
                    ):
                        return 0.0
                    return counters.WorkingSetSize / (1024 * 1024)

                return read_windows
            except Exception:
                pass
        try:
            import resource

            def read_posix() -> float:
                return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024

            return read_posix
        except ImportError:
            return lambda: 0.0

    def start(self) -> None:
        if self._thread is not None:
            return
        self._previous = (time.perf_counter(), self._cpu_reader())
        self._thread = threading.Thread(
            target=self._loop, name="drop-perf", daemon=True
        )
        self._thread.start()

    def _loop(self) -> None:
        # wait() 本身是阻塞等待，不会像 while+sleep(0.01) 那样制造 CPU 噪声。
        while not self._stop.wait(self._interval):
            try:
                self.sample()
            except Exception:
                pass

    def sample(self) -> None:
        now = time.perf_counter()
        cpu_ticks = self._cpu_reader()
        memory = self._memory_reader()
        with self._lock:
            previous = self._previous
            if previous is not None and cpu_ticks and now > previous[0]:
                cores = max(1, os.cpu_count() or 1)
                elapsed = now - previous[0]
                delta = max(0, cpu_ticks - previous[1])
                # CPU 时间单位：Windows 为 100ns，POSIX 为秒。
                scale = 1e7 if os.name == "nt" else 1.0
                percent = 100.0 * delta / (elapsed * scale * cores)
                self._cpu = min(100.0, max(0.0, percent))
                self._peak_cpu = max(self._peak_cpu, self._cpu)
                if self._cpu >= self.PRESSURE_CPU:
                    self._high_samples += 1
                else:
                    self._high_samples = max(0, self._high_samples - 1)
                # 单次采样超阈值即视为繁忙，及时给回填降速（Win7 上 2 秒
                # 采样 + 连续两次确认会让 CPU 先飙到 25% 才反应，太迟）。
                self._pressured = self._high_samples >= 1
            self._memory = memory
            self._previous = (now, cpu_ticks)
        if self._log_path is not None:
            self.log_event("sample")

    def log_event(self, event: str, **fields: object) -> None:
        """诊断日志：记录 CPU/内存/交互保护与各后台阶段，默认关闭。"""
        path = self._log_path
        if path is None:
            return
        try:
            snap = self.snapshot()
            with self._lock:
                interactive = max(0.0, self._interactive_until - time.monotonic())
            extra = " ".join(f"{key}={value}" for key, value in fields.items())
            line = (
                f"{time.strftime('%H:%M:%S')} {event} "
                f"cpu={snap['cpu']:.1f}% mem={snap['memory']:.0f}MB "
                f"pressured={snap['pressured']} interactive={interactive:.1f}s "
                f"{extra}\n"
            )
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line)
        except Exception:
            pass

    def snapshot(self) -> dict[str, float | bool | str]:
        with self._lock:
            cpu = self._cpu
            memory = self._memory
            peak = self._peak_cpu
            pressured = self._pressured
        return {
            "cpu": cpu,
            "memory": memory,
            "peak": peak,
            "pressured": pressured,
            "health": "繁忙" if pressured else "流畅",
        }

    def mark_interactive(self, seconds: float = 1.5) -> None:
        """主线程标记用户正在输入/搜索/预览，期间后台回填彻底让路。"""
        until = time.monotonic() + seconds
        with self._lock:
            if until > self._interactive_until:
                self._interactive_until = until
        if self._log_path is not None:
            self.log_event("interactive", seconds=seconds)

    def interactive_busy(self) -> bool:
        with self._lock:
            return time.monotonic() < self._interactive_until

    def backfill_pace(self, is_win7: bool = False) -> float:
        """逐文件背压（秒）：把后台 worker 的 CPU 占空比硬性封顶。

        即使在归档/回填密集的库上，workers 处理完每个文件后都会按此休眠，
        从机制上杜绝「连续不断喂任务把 CPU 顶到 25%」的情况。
        """
        with self._lock:
            if time.monotonic() < self._interactive_until:
                return 2.5 if is_win7 else 1.0
            if self._pressured or self._cpu >= 12.0:
                return 1.5 if is_win7 else 0.6
            if self._cpu >= 6.0:
                return 0.9 if is_win7 else 0.35
            return 0.6 if is_win7 else 0.2

    def background_delay(self, is_win7: bool = False) -> float:
        """CPU 越高、用户越活跃，后台回填越慢；保证前台交互永远优先。

        Win7 上 Python 3.8 / SQLite 3.35 的正文提取与 FTS5 trigram 更新比
        Win10 慢数倍，同样的占空比会直接把界面拖垮，因此统一拉长休眠。
        """
        with self._lock:
            if time.monotonic() < self._interactive_until:
                return 2.0 if is_win7 else 1.0
            if self._pressured:
                return 2.0 if is_win7 else 1.0
            if self._cpu >= 8.0:
                return 1.5 if is_win7 else 0.75
            return 1.0 if is_win7 else 0.5

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
