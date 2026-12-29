"""便携版路径解析。

本模块是全项目唯一读取 ``sys.frozen`` 的地方。源码运行与 PyInstaller
单文件运行都从这里取路径，其他模块不关心自己是否已被打包。
"""
from __future__ import annotations

import sys
from pathlib import Path


def app_root() -> Path:
    """返回软件根目录，即 config.json / data.db 的存放位置。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def resource_root() -> Path:
    """返回只读资源根目录（ico 等）。打包后位于 PyInstaller 临时目录。"""
    meipass = getattr(sys, "_MEIPASS", None)
    return Path(meipass) if meipass else Path(__file__).resolve().parents[1]


APP_ROOT = app_root()
RESOURCE_ROOT = resource_root()
ICON_ROOT = RESOURCE_ROOT / "assets" / "icons"
CONFIG_FILE = APP_ROOT / "config.json"
DATABASE_FILE = APP_ROOT / "data.db"
