"""配置模型与配置读写服务。仅依赖 paths 模块。"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from .categories import (
    CATEGORY_INFO,
    CUSTOM_CATEGORY_PREFIX,
    EXT_TO_CATEGORY,
    LEGACY_CATEGORY_MAP,
    configure_categories,
)
from .hotkey import normalize as normalize_hotkey
from .paths import APP_ROOT, CONFIG_FILE

CLASSIFY_STRATEGIES = ("by_drag_time", "by_file_time")
DEFAULT_STRATEGY = "by_drag_time"
THEME_NAMES = ("light", "dark")
DEFAULT_THEME = "light"
DEFAULT_SHORTCUTS = {"search": "alt+space"}
# 外观可选项
FONT_FAMILIES = ("宋体", "仿宋", "黑体", "楷体", "微软雅黑")
DEFAULT_FONT_FAMILY = "微软雅黑"
FONT_SIZES = (10, 11, 12, 13, 14)
DEFAULT_FONT_SIZE = 11
UI_DENSITIES = ("紧凑", "标准", "宽松")
DEFAULT_UI_DENSITY = "标准"
ACCENT_NAMES = ("品牌蓝", "青绿", "紫罗兰", "石墨")
DEFAULT_ACCENT = "石墨"
DEFAULT_PRIVATE_DIR = "私有目录"
DEFAULT_WORKSPACE_ALIAS = "默认工作区"
INVALID_DIR_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

DEFAULT_RULES: dict[str, str] = dict(EXT_TO_CATEGORY)
# 扩充默认后缀时递增此版本号：老配置会一次性补齐新增后缀，之后仍尊重用户自己的增删改。
DEFAULT_RULES_VERSION = 2
DEFAULT_CATEGORY_DIRS: dict[str, str] = {
    name: CATEGORY_INFO[name]["label"]
    for name in CATEGORY_INFO
    if name not in ("All", "Projects")
}


@dataclass
class Workspace:
    alias: str
    path: str


@dataclass
class AppConfig:
    """运行期配置快照。archive_dir 始终等于当前工作区路径。"""

    archive_dir: str
    workspaces: list[Workspace] = field(default_factory=list)
    current_workspace_path: str = ""
    default_workspace_path: str = ""
    classify_rules: dict[str, str] = field(
        default_factory=lambda: dict(DEFAULT_RULES)
    )
    classify_strategy: str = DEFAULT_STRATEGY
    theme: str = DEFAULT_THEME
    shortcuts: dict[str, str] = field(
        default_factory=lambda: dict(DEFAULT_SHORTCUTS)
    )
    # private_dir 是导航栏显示名；physical 是最初落盘的目录名，改名时不物理重命名，
    # 保证已有文件的绝对路径与数据库索引不受影响。
    private_dir: str = DEFAULT_PRIVATE_DIR
    private_dir_physical: str = ""
    category_dirs: dict[str, str] = field(
        default_factory=lambda: dict(DEFAULT_CATEGORY_DIRS)
    )
    # 外观设置
    font_family: str = DEFAULT_FONT_FAMILY
    font_size: int = DEFAULT_FONT_SIZE
    ui_density: str = DEFAULT_UI_DENSITY
    accent: str = DEFAULT_ACCENT
    # 选中文件后是否自动弹出预览窗
    auto_preview: bool = True


def _workspace_absolute(value: str) -> Path:
    path = Path(str(value).strip()).expanduser()
    return path if path.is_absolute() else APP_ROOT / path


def _workspace_relative(value: str) -> str:
    path = Path(str(value).strip()).expanduser()
    if not path.is_absolute():
        return str(path)
    try:
        return str(path.resolve().relative_to(APP_ROOT.resolve()))
    except (ValueError, OSError):
        return str(path)


def workspace_key(value: str) -> str:
    """统一 Windows 分隔符与大小写，作为逻辑隔离键。"""
    return os.path.normcase(str(_workspace_absolute(value))).replace("/", "\\")


def _private_dir_name(value: str) -> str:
    cleaned = INVALID_DIR_CHARS.sub("_", str(value).strip()).strip(" .")
    return cleaned or DEFAULT_PRIVATE_DIR


def physical_private_dir(config: AppConfig) -> str:
    """返回真正落盘的私有目录名；显示名改动不影响它。"""
    return _private_dir_name(config.private_dir_physical or config.private_dir)


def normalize_rules(
    raw: dict[str, str], allowed: set[str] | None = None
) -> dict[str, str]:
    """只保留当前生效的分类（内置 + 自定义），未知分类统一归入 Others。"""
    valid = (set(allowed) if allowed is not None else set(CATEGORY_INFO)) - {"All"}
    rules: dict[str, str] = {}
    for key, value in raw.items():
        ext = str(key).strip().lower()
        if not ext:
            continue
        if not ext.startswith("."):
            ext = "." + ext
        category = LEGACY_CATEGORY_MAP.get(str(value).strip(), str(value).strip())
        rules[ext] = category if category in valid else "Others"
    return rules


def normalize_category_dirs(raw: dict[str, str]) -> dict[str, str]:
    """归一化目录映射；缺省时取默认项，显式删除的分类不再补回。

    「其他」始终保留，作为删除目录 / 后缀时文件的兜底去向。
    """
    if not isinstance(raw, dict):
        return dict(DEFAULT_CATEGORY_DIRS)
    result: dict[str, str] = {}
    for key, value in raw.items():
        category = str(key).strip()
        if category not in DEFAULT_CATEGORY_DIRS and not category.startswith(
            CUSTOM_CATEGORY_PREFIX
        ):
            continue
        name = _private_dir_name(value)
        # 旧配置里用英文分类名当目录名：升级为对应的中文 label
        if name == category and category in DEFAULT_CATEGORY_DIRS:
            name = DEFAULT_CATEGORY_DIRS[category]
        result[category] = name or DEFAULT_CATEGORY_DIRS.get(
            category, CATEGORY_INFO.get(category, {}).get("label", "其他")
        )
    result.setdefault("Others", DEFAULT_CATEGORY_DIRS["Others"])
    used: set[str] = set()
    for category, name in list(result.items()):
        if name.lower() in used:
            name = f"{name}_{category}"
        used.add(name.lower())
        result[category] = name
    return result


def normalize_workspaces(raw, fallback_path: str) -> list[Workspace]:
    workspaces: list[Workspace] = []
    seen: set[str] = set()
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, Workspace):
                alias, path = item.alias, item.path
            elif isinstance(item, dict):
                alias, path = item.get("alias"), item.get("path")
            else:
                continue
            path = str(path or "").strip()
            if not path:
                continue
            key = workspace_key(path)
            if key in seen:
                continue
            seen.add(key)
            alias = str(alias or "").strip() or DEFAULT_WORKSPACE_ALIAS
            workspaces.append(Workspace(alias=alias, path=path))
    if not workspaces:
        workspaces.append(
            Workspace(alias=DEFAULT_WORKSPACE_ALIAS, path=_workspace_relative(fallback_path))
        )
    return workspaces


def default_workspace_path() -> Path:
    desktop = Path.home() / "Desktop"
    if desktop.is_dir():
        return desktop / "Drop"
    return APP_ROOT / "archive"


class ConfigService:
    """负责 config.json 的初始化、读取与工作区管理。"""

    def __init__(self, config_file: Path = CONFIG_FILE) -> None:
        self._file = config_file

    def default(self) -> AppConfig:
        path = APP_ROOT / "archive"
        return AppConfig(
            archive_dir=str(path),
            workspaces=[Workspace(alias=DEFAULT_WORKSPACE_ALIAS, path=str(path))],
            current_workspace_path=str(path),
            classify_rules=dict(DEFAULT_RULES),
            classify_strategy=DEFAULT_STRATEGY,
            private_dir=DEFAULT_PRIVATE_DIR,
            private_dir_physical=DEFAULT_PRIVATE_DIR,
            category_dirs=dict(DEFAULT_CATEGORY_DIRS),
        )

    def load(self) -> AppConfig:
        default = self.default()
        if not self._file.exists():
            self.save(default)
            return default

        try:
            payload = json.loads(self._file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}

        raw_archive = str(payload.get("archive_dir") or "").strip()
        if not raw_archive:
            archive_dir = default.archive_dir
        else:
            candidate = Path(raw_archive).expanduser()
            if not candidate.is_absolute():
                candidate = APP_ROOT / candidate
            # 旧机器遗留的绝对路径在新机器上不存在时，回退到软件目录下的 archive
            if candidate.is_absolute() and raw_archive.replace("/", "\\").startswith("\\") \
                    and not candidate.exists():
                archive_dir = default.archive_dir
            else:
                archive_dir = str(candidate)

        workspaces = normalize_workspaces(payload.get("workspaces"), archive_dir)
        raw_default = str(payload.get("default_workspace_path") or "").strip()
        if not raw_default:
            raw_default = str(payload.get("current_workspace_path") or archive_dir).strip()
        raw_current = str(payload.get("current_workspace_path") or raw_default).strip()
        current_key = workspace_key(raw_current)
        if not any(workspace_key(item.path) == current_key for item in workspaces):
            workspaces.append(
                Workspace(alias="导入的工作区", path=_workspace_relative(raw_current))
            )
        # 读取上次的当前工作区；启动回默认由应用层在启动时显式执行，
        # 避免运行期切换工作区后被 load() 反复覆盖。
        current_path = str(_workspace_absolute(raw_current))
        if not Path(current_path).is_dir() and not Path(raw_current).expanduser().is_absolute():
            try:
                Path(current_path).mkdir(parents=True, exist_ok=True)
            except OSError:
                pass

        category_dirs = normalize_category_dirs(payload.get("category_dirs"))
        configure_categories(category_dirs=category_dirs)
        raw_rules = payload.get("classify_rules")
        rules = normalize_rules(
            raw_rules if isinstance(raw_rules, dict) else default.classify_rules,
            set(category_dirs),
        )
        # 老配置升级：以最新默认规则为底，叠加用户已有规则（用户优先），
        # 一次性补齐新增后缀；版本号到顶后不再自动补回用户删除的后缀。
        try:
            rules_version = int(payload.get("rules_version") or 0)
        except (TypeError, ValueError):
            rules_version = 0
        if rules_version < DEFAULT_RULES_VERSION:
            merged = dict(DEFAULT_RULES)
            merged.update(rules)
            rules = normalize_rules(merged, set(category_dirs))
        configure_categories(rules, category_dirs)
        strategy = str(payload.get("classify_strategy") or DEFAULT_STRATEGY).strip()
        if strategy not in CLASSIFY_STRATEGIES:
            strategy = DEFAULT_STRATEGY
        theme = str(payload.get("theme") or DEFAULT_THEME).strip()
        # 兼容旧主题名（clean_light/geek_dark 等）归一到 light/dark
        _legacy_themes = {
            "clean_light": "light", "geek_dark": "dark",
            "eye_care": "dark", "cyber_purple": "dark",
        }
        theme = _legacy_themes.get(theme, theme)
        if theme not in THEME_NAMES:
            theme = DEFAULT_THEME
        shortcuts = dict(DEFAULT_SHORTCUTS)
        raw_shortcuts = payload.get("shortcuts")
        if isinstance(raw_shortcuts, dict):
            # 显式保存的空串表示「不启用全局快捷键」，不能回退默认值。
            shortcuts["search"] = normalize_hotkey(raw_shortcuts.get("search"))
        private_dir = _private_dir_name(
            payload.get("private_dir") or DEFAULT_PRIVATE_DIR
        )
        # 老配置没有该字段时，沿用当时的显示名作为落盘名，避免目录路径变化。
        private_dir_physical = _private_dir_name(
            payload.get("private_dir_physical") or private_dir
        )
        font_family = str(payload.get("font_family") or DEFAULT_FONT_FAMILY)
        # 旧版英文名映射到新的中文字体选项，保留用户原有选择
        _legacy_fonts = {
            "Microsoft YaHei UI": "微软雅黑",
            "Microsoft YaHei": "微软雅黑",
            "DengXian": "微软雅黑",
            "Segoe UI": "微软雅黑",
            "SimHei": "黑体",
            "SimSun": "宋体",
            "FangSong": "仿宋",
            "KaiTi": "楷体",
        }
        font_family = _legacy_fonts.get(font_family, font_family)
        if font_family not in FONT_FAMILIES:
            font_family = DEFAULT_FONT_FAMILY
        try:
            font_size = int(payload.get("font_size") or DEFAULT_FONT_SIZE)
        except (TypeError, ValueError):
            font_size = DEFAULT_FONT_SIZE
        if font_size not in FONT_SIZES:
            font_size = DEFAULT_FONT_SIZE
        ui_density = str(payload.get("ui_density") or DEFAULT_UI_DENSITY)
        if ui_density not in UI_DENSITIES:
            ui_density = DEFAULT_UI_DENSITY
        accent = str(payload.get("accent") or DEFAULT_ACCENT)
        if accent not in ACCENT_NAMES:
            accent = DEFAULT_ACCENT
        raw_auto_preview = payload.get("auto_preview")
        if isinstance(raw_auto_preview, bool):
            auto_preview = raw_auto_preview
        elif isinstance(raw_auto_preview, str):
            auto_preview = raw_auto_preview.strip().lower() in ("1", "true", "yes", "on")
        else:
            auto_preview = True
        loaded = AppConfig(
            archive_dir=current_path,
            workspaces=workspaces,
            current_workspace_path=_workspace_relative(current_path),
            default_workspace_path=_workspace_relative(_workspace_absolute(raw_default)),
            classify_rules=rules,
            classify_strategy=strategy,
            theme=theme,
            shortcuts=shortcuts,
            private_dir=private_dir,
            private_dir_physical=private_dir_physical,
            category_dirs=category_dirs,
            font_family=font_family,
            font_size=font_size,
            ui_density=ui_density,
            accent=accent,
            auto_preview=auto_preview,
        )
        if (
            payload.get("workspaces") != [
                {"alias": item.alias, "path": item.path} for item in workspaces
            ]
            or payload.get("current_workspace_path") != loaded.current_workspace_path
            or payload.get("private_dir") != private_dir
            or payload.get("private_dir_physical") != private_dir_physical
            or payload.get("category_dirs") != category_dirs
            or payload.get("auto_preview") != auto_preview
            or rules_version < DEFAULT_RULES_VERSION
        ):
            self.save(loaded)
        return loaded

    def save(self, config: AppConfig) -> None:
        if not config.archive_dir.strip():
            raise ValueError("当前工作区路径不能为空")
        category_dirs = normalize_category_dirs(config.category_dirs)
        configure_categories(category_dirs=category_dirs)
        rules = normalize_rules(config.classify_rules, set(category_dirs))
        configure_categories(rules, category_dirs)
        strategy = config.classify_strategy
        if strategy not in CLASSIFY_STRATEGIES:
            strategy = DEFAULT_STRATEGY
        workspaces = normalize_workspaces(config.workspaces, config.archive_dir)
        current = str(_workspace_absolute(config.current_workspace_path or config.archive_dir))
        current_key = workspace_key(current)
        if not any(workspace_key(item.path) == current_key for item in workspaces):
            workspaces.append(
                Workspace(alias=DEFAULT_WORKSPACE_ALIAS, path=_workspace_relative(current))
            )
        payload = {
            "archive_dir": _workspace_relative(current),
            "workspaces": [
                {"alias": item.alias, "path": _workspace_relative(item.path)}
                for item in workspaces
            ],
            "current_workspace_path": _workspace_relative(current),
            "default_workspace_path": _workspace_relative(
                _workspace_absolute(config.default_workspace_path or current)
            ),
            "classify_rules": rules,
            "rules_version": DEFAULT_RULES_VERSION,
            "classify_strategy": strategy,
            "theme": config.theme if config.theme in THEME_NAMES else DEFAULT_THEME,
            "shortcuts": {
                "search": normalize_hotkey(config.shortcuts.get("search"))
            },
            "private_dir": _private_dir_name(config.private_dir),
            "private_dir_physical": physical_private_dir(config),
            "category_dirs": category_dirs,
            "font_family": (
                config.font_family if config.font_family in FONT_FAMILIES
                else DEFAULT_FONT_FAMILY
            ),
            "font_size": (
                config.font_size if config.font_size in FONT_SIZES
                else DEFAULT_FONT_SIZE
            ),
            "ui_density": (
                config.ui_density if config.ui_density in UI_DENSITIES
                else DEFAULT_UI_DENSITY
            ),
            "accent": (
                config.accent if config.accent in ACCENT_NAMES else DEFAULT_ACCENT
            ),
            "auto_preview": bool(config.auto_preview),
        }
        self._file.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def current_workspace(self, config: AppConfig) -> Workspace:
        key = workspace_key(config.current_workspace_path or config.archive_dir)
        for item in config.workspaces:
            if workspace_key(item.path) == key:
                return item
        return Workspace(alias=DEFAULT_WORKSPACE_ALIAS, path=config.archive_dir)

    def workspace_alias(self, config: AppConfig, path: str) -> str:
        key = workspace_key(path)
        for item in config.workspaces:
            if workspace_key(item.path) == key:
                return item.alias
        return "未知工作区"

    def set_current_workspace(self, config: AppConfig, path: str) -> AppConfig:
        absolute = str(_workspace_absolute(path))
        key = workspace_key(absolute)
        workspaces = list(config.workspaces)
        if not any(workspace_key(item.path) == key for item in workspaces):
            workspaces.append(
                Workspace(alias=DEFAULT_WORKSPACE_ALIAS, path=_workspace_relative(absolute))
            )
        return replace(
            config,
            workspaces=workspaces,
            current_workspace_path=_workspace_relative(absolute),
            archive_dir=absolute,
        )

    def set_default_workspace(self, config: AppConfig, path: str) -> AppConfig:
        """设定默认工作区：下次启动时自动选中它，同时切换到该工作区。"""
        switched = self.set_current_workspace(config, path)
        return replace(
            switched,
            default_workspace_path=switched.current_workspace_path,
        )

    def add_workspace(self, config: AppConfig, alias: str, path: str) -> AppConfig:
        absolute = str(_workspace_absolute(path))
        key = workspace_key(absolute)
        workspaces = list(config.workspaces)
        for index, item in enumerate(workspaces):
            if workspace_key(item.path) == key:
                workspaces[index] = Workspace(
                    alias=str(alias).strip() or item.alias, path=item.path
                )
                break
        else:
            workspaces.append(
                Workspace(
                    alias=str(alias).strip() or DEFAULT_WORKSPACE_ALIAS,
                    path=_workspace_relative(absolute),
                )
            )
        return replace(config, workspaces=workspaces)

    def remove_workspace(self, config: AppConfig, path: str) -> AppConfig:
        if len(config.workspaces) <= 1:
            return config
        key = workspace_key(path)
        workspaces = [item for item in config.workspaces if workspace_key(item.path) != key]
        if not workspaces:
            return config
        updated = replace(config, workspaces=workspaces)
        if workspace_key(config.current_workspace_path) == key:
            updated = self.set_current_workspace(updated, workspaces[0].path)
        if workspace_key(config.default_workspace_path) == key:
            updated = replace(
                updated, default_workspace_path=updated.current_workspace_path
            )
        return updated

    def rename_workspace(self, config: AppConfig, path: str, alias: str) -> AppConfig:
        key = workspace_key(path)
        workspaces = [
            replace(item, alias=str(alias).strip() or item.alias)
            if workspace_key(item.path) == key else item
            for item in config.workspaces
        ]
        return replace(config, workspaces=workspaces)

    def fallback_workspace(self, config: AppConfig) -> AppConfig:
        path = default_workspace_path()
        os.makedirs(path, exist_ok=True)
        workspaces = list(config.workspaces)
        key = workspace_key(str(path))
        if not any(workspace_key(item.path) == key for item in workspaces):
            workspaces.append(
                Workspace(alias=DEFAULT_WORKSPACE_ALIAS, path=_workspace_relative(str(path)))
            )
        return replace(
            config,
            workspaces=workspaces,
            current_workspace_path=_workspace_relative(str(path)),
            archive_dir=str(path),
        )
