"""Drop 启动入口。"""
from app.dpi import enable_dpi_awareness

# 必须在创建任何窗口之前开启高 DPI 感知，否则 Windows 会位图拉伸导致界面/图标模糊
enable_dpi_awareness()

from app.config import ConfigService
from app.single_instance import acquire, focus_existing
from app.ui.theme import apply_theme


def main() -> None:
    if not acquire():
        focus_existing()
        return
    # 必须在导入主窗口等模块之前应用主题，否则那些模块会缓存旧的暗色常量。
    apply_theme(None, ConfigService().load().theme)
    from app.application import Application  # noqa: PLC0415

    Application().run()


if __name__ == "__main__":
    main()
