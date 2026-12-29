# Drop

Windows 桌面文件整理与归档工具：把拖入的文件、文件夹按后缀规则自动归类到工作区目录，建立 SQLite 全文索引，支持搜索、内容预览、标签、多工作区与托盘快捷访问。

- 技术栈：Python + CustomTkinter + tkinterdnd2 + Pillow，PyInstaller 打包为单文件便携程序
- 界面语言：中文
- 目标平台：Windows 10/11（另提供 Windows 7 兼容构建）

## 主要功能

- **拖拽归档**：散装文件按后缀规则进分类目录，文件夹整体归入私有目录（不拆解内部结构）；同名同内容经大小 + 快速签名 + MD5 判重，两段式确认后才删除源文件，并清理空目录
- **按类型 / 按目录导航**：动态分类、私有目录、目录树逐层加载、面包屑返回上级
- **全文搜索**：文件名 / 标签 / 正文内容检索，精确引号、`>=3` 字符走 FTS5 trigram、1~2 字符走 LIKE；与目录、分类、标签、后缀、工作区条件叠加
- **列表 / 卡片视图**：列宽拖拽与双击自适应、类型后缀多选筛选、框选、拖出到其他程序、卡片缩略图与悬停快捷删除
- **内容预览窗口**：图片直显、Office / PDF / 文本结构化排版、Excel 表格；命中词黄色高亮并自动滚动到首处，支持图钉固定、双击放大、贴主窗左右吸附，主窗全屏/半屏时占右半屏
- **标签云**：两列标签按钮，点击按标签过滤
- **多工作区**：以规范化路径逻辑隔离索引，支持切换、增删改、设为默认、初始化与还原
- **桌面整理**：只读扫描生成移动计划 → 预览确认 → 执行或一键还原，重复文件自动备份后去重
- **设置页**：常规、外观、工作区、分类规则 4 页；分类规则可视化编辑（默认 933 条后缀映射、17 个分类，支持自定义分类）
- **托盘 + 全局快捷键**：关闭/最小化收进托盘常驻，`Alt+Space` 唤出无边框快捷搜索（可在设置中修改），单实例互斥并唤起已有窗口

## 运行环境

| 构建 | 系统 | Python | 脚本 / spec |
|---|---|---|---|
| 常规版 | Windows 10/11 | 3.10+ | `build.bat` / `Drop.spec` → `dist/Drop.exe` |
| Win7 兼容版 | Windows 7 | 3.8 | `build_win7.bat` / `Drop_Win7.spec` → `dist/Drop_Win7.exe` |

Win7 构建优先使用仓库内 `.tools\python38\python.exe`，否则回退到系统的 `py -3.8`。

## 源码运行

```bash
python -m pip install -r requirements.txt
python main.py
```

## 打包

```bash
:: Windows 10/11
build.bat

:: Windows 7（需 Python 3.8）
build_win7.bat
```

脚本会先运行 `prepare_icon.py`：以 `dist/icon.ico`（缺失时回退根目录 `icon.ico`）生成多尺寸 `icon.ico`，并校验 `assets/icons/svg/` 下图标、写入 `assets/icons/manifest.json`，随后调用 PyInstaller 打包。

## 便携运行与数据

打包后的 `.exe` 为免安装单文件，将它与 `config.json`、`data.db` 放在同一目录即可运行，无需安装 Python 或依赖。

- 首次运行若缺少 `config.json`，会自动生成默认配置；`data.db` 会自动建表并按需迁移
- 以下为运行时用户数据，已加入 `.gitignore`，**不随仓库提交**：`config.json`、`data.db`、`archive/`、`init_batches/`、`thumbnails/`
- `config.example.json` 仅为历史示例，非运行必需

## 常用快捷键

| 按键 | 作用 |
|---|---|
| `Alt+Space` | 全局唤出快捷搜索（可自定义） |
| 快捷搜索内 `↑` / `↓` | 上下移动并联动预览 |
| 快捷搜索内 `Enter` / `Esc` | 打开选中文件 / 关闭 |
| 主窗口 `Ctrl+A` / `Ctrl+C` / `Ctrl+X` / `Ctrl+V` | 全选 / 复制 / 剪切 / 粘贴 |
| 主窗口 `Delete` / `Return` | 删除到回收站 / 打开选中项 |
| 主窗口 `↑` / `↓` | 切换文件并联动预览 |

## 目录结构

```
.
├── main.py                 启动入口
├── prepare_icon.py         生成应用图标与图标清单
├── requirements.txt        运行与构建依赖
├── build.bat / build_win7.bat
├── Drop.spec / Drop_Win7.spec
├── config.example.json     配置示例
├── icon.ico / assets/icons 应用与类型图标资源
├── app/
│   ├── application.py      服务装配层
│   ├── config.py           配置读写
│   ├── database.py         SQLite 仓储与全文索引
│   ├── archiver.py / merge.py   拖拽归档与合并移动
│   ├── library.py / initializer.py / dedupe_service.py  索引同步 / 初始化 / 去重
│   ├── categories.py / category_service.py              分类规则
│   ├── file_service.py / clipboard_service.py / content_indexer.py
│   ├── performance.py / hotkey.py / tray_service.py / single_instance.py
│   └── ui/                 CustomTkinter 界面层
├── doc/                    需求、技术方案、UI 规范、API 契约与回归基线
└── test_search_perf.py     搜索与提取性能测试
```

## 测试

```bash
python -m unittest test_search_perf.py -v
```

## 项目文档

- [功能需求清单](doc/01_功能需求清单.md)
- [技术方案与数据流](doc/02_技术方案与数据流.md)
- [UI 布局与交互规范](doc/03_UI布局与交互规范.md)
- [服务层 API 契约与回归基线](doc/04_服务层API契约与回归基线.md)

修改代码前请先阅读对应文档中的约束与红线清单，避免回归已有行为。
