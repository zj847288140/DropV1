"""操作系统版本检测与兼容策略。

Win7 上保留归档、检索、还原、右键菜单等核心能力；仅在必要时
提供文件选择回退与精简视觉提示。真正的可执行包仍需用 Python 3.9
构建（见 build_win7.bat），因为 Python 3.11 运行时本身不支持 Win7。
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass


@dataclass(frozen=True)
class OSCompat:
    label: str
    major: int
    minor: int
    build: int
    is_win7: bool
    is_win8: bool
    is_win10_plus: bool
    supports_dnd: bool = True
    supports_recycle_bin: bool = True
    supports_emoji: bool = True
    note: str = ""


def detect_os() -> OSCompat:
    if os.name != "nt":
        return OSCompat(
            label="非 Windows", major=0, minor=0, build=0,
            is_win7=False, is_win8=False, is_win10_plus=False,
            note="当前系统非 Windows，部分 Windows 特性不可用",
        )

    info = sys.getwindowsversion()
    major, minor, build = int(info.major), int(info.minor), int(info.build)
    is_win7 = (major, minor) <= (6, 1)
    is_win8 = (major, minor) in ((6, 2), (6, 3))
    is_win10_plus = major >= 10

    if is_win7:
        label = "Windows 7 兼容模式"
        note = "已启用兼容模式：拖拽区提供文件选择回退"
    elif is_win8:
        label = "Windows 8/8.1"
        note = ""
    else:
        label = "Windows 10/11"
        note = ""

    return OSCompat(
        label=label,
        major=major,
        minor=minor,
        build=build,
        is_win7=is_win7,
        is_win8=is_win8,
        is_win10_plus=is_win10_plus,
        supports_dnd=True,
        supports_recycle_bin=True,
        supports_emoji=not is_win7,
        note=note,
    )


CURRENT_OS = detect_os()
