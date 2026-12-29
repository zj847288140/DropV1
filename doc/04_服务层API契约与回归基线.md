# 服务层 API 契约与回归基线（Drop）

> 本文档依据**当前代码实现**整理，是 UI 层与后端服务之间的接口契约及修改代码时的回归基线。
> 目标：为后续维护与修改提供准确的方法签名、线程边界、回归场景与红线清单，避免改出新问题。
> 所有签名均按当前代码核对，行内 `文件:行` 为实现定位；修改对应方法后应同步更新本文。

---

## 一、契约总则

1. **单向依赖**：`ui/` → 服务层；服务层绝不 import `ui/`，绝不触碰任何 Tk 控件。UI 层通过 `application.py` 装配得到的服务实例调用后端。
2. **线程边界（铁律）**：所有服务方法**可在任意线程调用**，但**回调（`progress` 等）在工作线程触发**；UI 层必须把回调结果经 `_dispatch` + `_drain_ui`（`main_window.py:237,244`）投递回 Tk 主线程，**绝不允许在回调或后台线程中直接操作控件**（Win7 上 `event_generate/after` 会与主线程互等导致假死）。
3. **数据格式兼容**：`config.json` 17 键与 `data.db` schema 保持不变，老用户配置/数据库必须能被直接沿用（`ConfigService.load` 与 `FileRepository.initialize` 已含迁移逻辑，修改时需保留）。
4. **不改业务判定**：去重阈值、分类优先级、同步 stale 规则、搜索分流（精确 / 1~2 / ≥3 字符）、排序规则均需保持，UI 只负责呈现与交互。
5. **资源路径唯一来源**：`sys.frozen` / `_MEIPASS` 只在 `paths.py` 读取；其他模块一律从 `paths.py` 的 `APP_ROOT/RESOURCE_ROOT/ICON_ROOT/CONFIG_FILE/DATABASE_FILE` 取路径。

---

## 二、服务公开 API 清单

### 2.1 `ConfigService`（`app/config.py:198`）— 配置读写

构造：`ConfigService(config_file: Path = CONFIG_FILE)`（`:201`）。

| 方法 | 签名 | 返回 | 说明 |
|---|---|---|---|
| `load` | `load() -> AppConfig` | `AppConfig` | 归一化并兼容旧值；`rules_version` 升级；文件不存在或需迁移时自动 `save` |
| `save` | `save(config: AppConfig) -> None` | — | 覆写 `config.json`；同步全局 `_ACTIVE_RULES` |
| `default` | `default() -> AppConfig` | `AppConfig` | 默认工作区为 `APP_ROOT/"archive"` |
| `current_workspace` | `current_workspace(config) -> Workspace` | `Workspace` | — |
| `workspace_alias` | `workspace_alias(config, path) -> str` | `str` | — |
| `set_current_workspace` / `set_default_workspace` | `(config, path) -> AppConfig` | `AppConfig` | — |
| `add_workspace` / `remove_workspace` / `rename_workspace` / `fallback_workspace` | 见 `config.py:467-525` | `AppConfig` | 均返回新配置对象；`remove_workspace` 至少保留一个 |

模块函数：`workspace_key(value)->str`（`:101`）、`physical_private_dir(config)->str`（`:111`）、`normalize_rules(raw, allowed)->dict`（`:116`）、`normalize_category_dirs(raw)->dict`（`:133`）、`normalize_workspaces(raw, fallback_path)->list[Workspace]`（`:164`）、`default_workspace_path()->Path`（`:191`，有桌面返回 `~/Desktop/Drop`，否则 `APP_ROOT/"archive"`）。

### 2.2 `FileRepository`（`app/database.py:163`）— 数据库

构造：`FileRepository(db_file=DATABASE_FILE, root_provider=None, workspace_provider=None)`；`initialize()`（`:425`）建表/迁移/唯一索引；`close_thread_connection()`（`:235`）。

**查询（UI 主列表/导航直接调用）**

| 方法 | 关键参数 | 返回 | 备注 |
|---|---|---|---|
| `query_page` | `keyword, path_prefix, category, tag, limit=100, offset=0, sort_by="created_at", descending=True, search_content=True, include_dirs=False, workspace="", direct_children=False, extensions=(), count=True, progress_check=None` | `(list[FileRecord], int)` | `count=False` 首页跳 COUNT 返回 `total=-1`；`progress_check` 每 2000 步回调，返回真值中止查询（`:1165-1242`） |
| `query` | 同 `query_page`（无 `count/progress_check`） | `list[FileRecord]` | `:1244` |
| `count` | `keyword, path_prefix, category, tag, search_content, include_dirs, workspace, extensions` | `int` | `:1266` |
| `extensions` | `workspace, keyword, path_prefix, category, tag, search_content, include_dirs, direct_children` | `list[str]` | 小写无点后缀，供类型筛选候选（`:1134`） |
| `categories` / `tags` | `workspace=""` | `list[str]` | `:1104,1118` |
| `all` | `workspace=""` | `list[FileRecord]` | `:1092` |
| `paths_under` / `has_path` | `(path)` | `set[str]` / `bool` | `:1372,1360` |
| `search` | `(keyword="", limit=100)` | `list[FileRecord]` | `:1280` |

**写入 / 维护（服务层内部与同步流程调用）**

`insert(record)->int`（`:542`）、`insert_many(records)->int`（`:602`）、`insert_drag_history(records)->int`（`:673`）、`insert_drag_details(batch_id, details, created_at)->int`（`:770`）、`update_many(updates)->int`（`:825`，允许字段 `filename, ext, file_size, is_dir, category, content, mtime, md5`）、`update_tags(id, tags)`（`:848`）、`update_category(id, cat)`（`:856`）、`update_category_for_path(path, cat)->int`（`:864`）、`update_content(id, content)`（`:927`，截断 `20000`）、`update_new_path(id, new_path)`（`:969`）、`delete(id)`（`:1083`）、`delete_many(ids)->int`（`:814`）、`relocate(old_path, new_path, include_children=True)->int`（`:979`）、`ensure_content_version(version, exts=None)->bool`（`:936`）、`pending_md5(limit=5000, max_size=200MB, after_id=0)`（`:877`）、`pending_content(excluded_exts, limit=500, after_id=0)`（`:895`）、`md5_for_file(path, size, mtime)->str`（`:1312`）、`set_file_md5(path, md5, size, mtime)`（`:1332`）、`set_file_md5_many(updates)`（`:1338`）、`drag_history(limit=500, workspace="")`（`:706`）、`drag_details(batch_id, limit=2000)`（`:794`）、`clear_drag_history()->int`（`:806`）、`has_drag_history(batch_id)->bool`（`:742`）、`update_drag_history_note(batch_id, original_path, status, note)->int`（`:753`）。

### 2.3 `ArchiveService`（`app/archiver.py:243`）— 拖拽归档

构造：`ArchiveService(config_provider, repository)`（`config_provider=self.config_service.load`，按需取内存快照）。

| 方法 | 签名 | 返回 | 回调/取消 |
|---|---|---|---|
| `archive` | `archive(dropped_paths, progress=None, cancel_event=None, batch_id="") -> ArchiveReport` | `ArchiveReport` | `progress(done, total, detail)` 在工作线程调用；`cancel_event: threading.Event` 文件边界中止 |
| `confirm_delete` | `confirm_delete(report) -> tuple[int, list[tuple[str, str]]]` | `(删除数, 失败列表)` | 删除前重校验大小 + MD5 |
| `set_tags` | `set_tags(record_ids: Iterable[int], tags: str) -> None` | — | — |

模块函数：`normalize_dropped(raw)->str`（`:207`）、`safe_folder_name(name)->str`（`:225`）、`normalize_tags(tags)->str`（`:231`）。`year_month_for_file/folder`（`:52,62`）属遗留策略分支。

### 2.4 `LibraryService`（`app/library.py:39`）— 索引/目录/同步

构造：`LibraryService(config_provider, repository)`。

| 方法 | 签名 | 返回 | 备注 |
|---|---|---|---|
| `list_dir` | `list_dir(path, file_limit=200) -> (list[TreeNode], int)` | `(节点, 隐藏数)` | 按目录导航首层（`:73`） |
| `tree_nodes` | `tree_nodes() -> list[TreeNode]` | `list[TreeNode]` | `:52` |
| `index_dir` / `index_tree` | `index_dir(path, workspace="")->int`；`index_tree(path, progress=None, with_digest=False)->int` | `int` | 空目录自愈/子树补索引（`:107,159`） |
| `backfill_md5` | `backfill_md5(limit=5000, delay=None, per_file=False) -> int` | `int` | `delay()` 逐文件背压，Win7 传 `per_file=True`（`:244`） |
| `sync` | `sync(progress=None) -> SyncResult` | `SyncResult(added, removed, updated)` | 双向比对磁盘/DB，先 `CategoryService.reclassify`（`:300`） |

### 2.5 `CategoryService`（`app/category_service.py:20`）— 分类规则联动

构造：`CategoryService(config_provider, repository)`。

| 方法 | 签名 | 返回 |
|---|---|---|
| `reclassify` | `reclassify(config, progress=None) -> int` | 重分类数（`:78`） |
| `apply_changes` | `apply_changes(old_config, new_config) -> int` | 改动数（目录改名/删除/后缀规则同步磁盘与索引，`:121`） |
| `dir_file_count` / `suffix_file_count` | `(dir_name)->int` / `(dir_name, ext)->int` | 受影响文件数（`:32,47`） |

模块函数（`categories.py`）：`configure_categories(rules=None, category_dirs=None)`（`:252`）、`category_for(name, ext="", is_dir=False, rules=None)->str`（`:312`）、`custom_category_key(existing)->str`（`:299`）、`is_custom_category(category)->bool`（`:308`）、`category_label/icon/color/dir_name`（`:325-337`）。

### 2.6 `FileService`（`app/file_service.py:146`）— 文件操作

构造：`FileService(config_provider, repository)`。

| 方法 | 签名 | 作用 |
|---|---|---|
| `open_file` / `reveal` / `extract_archive` | `(path: str) -> None` | 打开 / 定位 / 系统解压（`:155,195,160`） |
| `copy_file` / `copy_files` / `copy_path` | `(path | paths: str | list[str]) -> None` | Win32 剪贴板（`:205,210,216`） |
| `set_tags` | `(record: FileRecord, tags: str) -> None` | 更新标签（`:219`） |
| `delete` | `(record: FileRecord) -> None` | 送回收站并删索引（`:223`） |
| `change_category` | `(record, category, folder_name=None) -> str` | 移动并改分类（`:235`） |
| `restore` | `(record: FileRecord) -> str` | 按 `original_path` 还原，返回目标路径（`:263`） |

### 2.7 `ClipboardService`（`app/clipboard_service.py:25`）— 内存剪贴板/批量

构造：`ClipboardService()`；`MAX_WORKERS = 8`（`:16`）。

| 方法 | 签名 | 返回 |
|---|---|---|
| `copy` / `cut` / `clear` / `count` | `(paths: list[str])` / `()->int` | —（`:35,42,49,31`） |
| `paste` | `paste(target_dir, workers=MAX_WORKERS)` | `(pasted, failures, relocations)`（`:52`） |
| 模块 `move_into` | `move_into(paths, target_dir, workers=MAX_WORKERS)` | `(moved, failures, relocations)`（`:132`） |
| 模块 `delete_paths` | `delete_paths(paths, workers=MAX_WORKERS)` | `(count, failures)`（`:165`） |
| 模块 `rename_path` | `rename_path(path, new_name) -> str` | 实际路径（`:186`） |

### 2.8 `ContentIndexer` / `PerformanceMonitor` / 初始化整理

- `ContentIndexer(repository, workers=4, pace=None)`（`content_indexer.py:273`；Win7 自动 `workers=1`，`:286`；单文件上限 `MAX_FILE_SIZE=50MB`，正文截断 `20000`）：`submit(records)->int`（`:336`）、`submit_pending(limit=500)->int`（`:350`）、`wait_idle()`（`:379`）、`shutdown()`（`:383`）；模块 `extract_text(path)->str`（`:244`）、`is_indexable(record)->bool`（`:82`）。
- `PerformanceMonitor(interval=1.0)`（`performance.py:42`；`INTERVAL=1.0`、`PRESSURE_CPU=10.0`）：`start/stop`、`snapshot()->{cpu,memory,peak,pressured,health}`（`:203`）、`mark_interactive(seconds=1.5)`（`:217`）、`interactive_busy()`（`:226`）、`backfill_pace(is_win7=False)->float`（`:230`）、`background_delay(is_win7=False)->float`（`:245`）、`log_event(event, **fields)`（`:182`）。诊断日志由环境变量 `SMARTDESK_PERF_LOG` 控制（未设置不写盘）。
- `initializer.py`：`scan_workspace(config)->ScanPlan`（`:222`）、`scan_directory(source_dir, config)->ScanPlan`（`:345`）、`execute_plan(plan, config, repository, progress=None)->ExecuteResult`（`:466`）、`latest_batch_log(workspace="")->Path | None`（`:584`）、`restore_batch(log_path, repository, progress=None)->(restored, failures)`（`:606`）；`dedupe_service.py`：`file_md5`（`:15`）、`group_by_hash(paths, min_size=1)`（`:30`）、`choose_keeper(members, category_dirs)`（`:57`）。

### 2.9 关键数据结构（UI 消费字段）

| 结构 | 位置 | 主要字段 |
|---|---|---|
| `FileRecord` | `database.py:121` | `id, original_path, new_path, filename, ext, file_size, created_at, tags, is_dir, category, content, md5, workspace, mtime, snippet, hit_start, hit_end` |
| `DragRecord` | `database.py:142` | `id, batch_id, filename, original_path, new_path, is_dir, file_size, status, note, md5, created_at, workspace` |
| `AppConfig` / `Workspace` | `config.py:54,48` | 见 `02_技术方案与数据流.md` 第四节 17 键；`Workspace(alias, path)` |
| `ArchiveItem` | `archiver.py:130` | `original_path, new_path, filename, ext, file_size, is_dir, record_id, md5, mtime, moved, deduped, renamed, cleaned, source_removed, deduped_files, pending_delete, residuals, notes, failures, problems`；属性 `id` 返回 `record_id` |
| `ArchiveReport` | `archiver.py:186` | `archived(list[ArchiveItem]), ignored, failures, problems, skipped_folders, skipped_projects, deduped, renamed, cleaned, deduped_files, pending_delete, source_kept, notes, batch_id, progress_details, cancelled, cancelled_names` |
| `ArchiveProblem` | `archiver.py:175` | `name, location, kind, reason, retained=True` |
| `MergeReport` | `merge.py:326` | `target, target_digest, moved, moved_dirs, deduped, renamed, cleaned, source_removed, deduped_files, pending_delete, residuals, source_kept, failures, notes, problems, relocations`；属性 `changed` |
| `TreeNode` / `NavSelection` / `SyncResult` | `library.py:18,26,32` | `TreeNode(path, label, parent, is_dir)`；`NavSelection(kind, value)`；`SyncResult(added, removed, updated)` |
| `ScanPlan` / `ExecuteResult` / `ScanItem` | `initializer.py:92,119,75` | `items, skipped, duplicate_groups, compliant` / `entries, failures, successes, log_path` / `source, target, kind, category, is_project, action, md5` |
| `Snippet` | `snippet.py:8` | `text, hit_start, hit_end` |

---

## 三、线程 → UI 通信契约

| 场景 | 当前实现 | 约束 |
|---|---|---|
| 主窗口后台回调 | `MainWindow._ui_queue` + `_dispatch(fn, args)`（`main_window.py:187,237`）+ `_drain_ui` 自适应 `after` 轮询（忙 60/120ms、闲 1000/2000ms，`:244-277`） | 任意工作线程只 `_ui_queue.put`，仅主线程 `_schedule_drain`；回调内不碰 Tk 控件 |
| 快捷搜索 | `QuickSearch` 30ms drain + `_search_seq` 序号（`quick_search.py:461-500,368`） | 过期结果按序号丢弃；后台 `_query_pool(max_workers=1)`（`:79`） |
| 内容预览 | `MatchWindow._preview_queue` + 30ms `_poll_preview` + `_preview_seq`（`match_window.py:704,1095-1112`） | 单 `drop-preview` 线程 + 70ms 防抖；过期结果按序号丢弃 |
| 托盘 / 热键 | `TrayService._queue_action` + `_poll_hotkey` 200ms（`tray_service.py:126,156-170`） | `_pending_actions` 入队；模态设置窗口期间 `suspend()` 丢弃 `_on_show_search` |
| 查询中止 | `_query_pool` + `_query_seq` + `query_page(progress_check=...)`（`main_window.py:191,2038`） | `progress_check` 传 `lambda: seq != cur`，过期查询由 SQLite 进度回调中止 |
| 归档进度 | `archive(progress=...)` → `_dispatch`（`archiver.py:258`、`main_window.py:237`） | `progress(done, total, detail)` 在工作线程触发；明细/进度/中止只读 |

---

## 四、回归基线清单（修改前后必须等价）

> 现有自动化测试仅 `test_search_perf.py` 6 项（见 `02_技术方案与数据流.md` 第六节）；下列行为为手动/脚本回归基线，改动对应模块后应逐条复验。

### 4.1 归档与去重（最高优先级）

| 编号 | 场景 | 输入 | 预期结果 | 定位 |
|---|---|---|---|---|
| A1 | 散装文件按后缀分类 | 若干 `.docx/.py/.jpg` + 未知后缀 | 分别进入 `category_dirs` 对应目录；未知进 `Others`；写 `files` + `drag_history` | `archiver.py:726,955` |
| A2 | 目录整体进私有目录 | 含子目录的项目文件夹 | 整体位于 `private_dir_physical`，不拆解；`DEPENDENCY_DIRS={node_modules,.venv,__pycache__}` 剪枝 | `archiver.py:35,925`、`merge.py:944` |
| A3 | 同名同内容判重 | 目标已存在且 size 相同 + 快速签名/MD5 一致 | `kind="dedup"`，源路径进 `pending_delete`，**不立即删源** | `archiver.py:762,810`、`merge.py:80` |
| A4 | 同名不同内容改名 | 目标存在但内容不同 | `_unique_planned` 生成 `stem_1.ext` 等唯一名，不覆盖 | `archiver.py:853` |
| A5 | 两段删除确认 | `confirm_delete(report)` 含 `pending_delete` | 再次校验大小 + MD5，一致才删并回填历史；仓库变化则保留源 | `archiver.py:559`、`merge.py:909` |
| A6 | 取消安全中止 | 归档中置位 `cancel_event` | 未完成文件保持原位、无半截文件，`report.cancelled=True`、`source_kept=True` | `archiver.py:400,670`、`merge.py:44` |
| A7 | 超大文件跳过摘要 | `size > 200MB` | `DigestCache.digest` 返回 `""`，判重走改名不卡死 | `merge.py:26,267` |

### 4.2 分类规则与同步

| 编号 | 场景 | 预期结果 | 定位 |
|---|---|---|---|
| B1 | 目录改名/删名后保存设置 | 物理目录改名 / 内容移入 `Others`，`relocate` 迁移路径前缀，`reclassify` 按新规则重分类 | `category_service.py:121`、`settings_dialog.py:352` |
| B2 | 后缀规则变更 | 磁盘文件移动 + `files.category` 与 FTS 同步 | `category_service.py:78` |
| B3 | `rules_version` 升级 | 默认后缀补齐，用户增删改保留 | `config.py:272` |
| B4 | `sync` 双向比对 | 缺失补录、mtime 变更重算 MD5 并清 content、磁盘已删与失效路径清索引（FTS 联动） | `library.py:300` |
| B5 | 私有目录改名 | 仅改导航显示名，物理目录与已索引绝对路径不变 | `config.py:111`、`settings_dialog.py:154` |

### 4.3 搜索 / 筛选 / 排序

| 编号 | 场景 | 预期结果 | 定位 |
|---|---|---|---|
| C1 | 1~2 字符关键词 | `LIKE '%x%'`，按范围匹配 filename/tags/content | `database.py:340` |
| C2 | ≥3 字符关键词 | 走 `files_fts MATCH` trigram（仅文件名时限定 `filename:/tags:`） | `database.py:330` |
| C3 | 精确 `"..."` 关键词 | `filename = ? COLLATE NOCASE OR tags = ? COLLATE NOCASE` | `database.py:321` |
| C4 | 组合条件 | 关键词 + workspace + category + tag + extensions + direct_children 正确交集 | `database.py:266` |
| C5 | 排序 | `direct_children=True` 时 `is_dir DESC` 置顶；默认 `mtime DESC`；`id` 次级稳定 | `database.py:367` |
| C6 | 分页与过期中止 | `count=False` 首页 `total=-1`、`LIMIT page+1`；`progress_check` 中止旧查询 | `database.py:1165`、`test_search_perf.py:95,111` |
| C7 | 后缀筛选候选 | `extensions()` 返回当前范围真实小写无点后缀 | `database.py:1134` |

### 4.4 文件操作与初始化

| 编号 | 场景 | 预期结果 | 定位 |
|---|---|---|---|
| D1 | 删除/还原/改分类/标签 | `FileService` 各动作与 `files` 表一致 | `file_service.py:155-277` |
| D2 | 剪贴板复制/剪切/粘贴/重命名 | 冲突追加 `_1`、`relocations` 正确 | `clipboard_service.py:52,132,186` |
| D3 | 初始化扫描只读 | `scan_workspace` 不移动任何文件，`ScanPlan.compliant` 正确 | `initializer.py:222` |
| D4 | 初始化执行与还原 | `execute_plan` 去重副本先备份再删、写 `init_batches/` 日志；`restore_batch` 逆移并删索引、日志改 `.restored.json` | `initializer.py:466,606` |
| D5 | FTS 触发器一致性 | insert/update/delete 后 `files_fts` 行数与内容同步；二次启动不 rebuild | `database.py:75,517`、`test_search_perf.py:14` |

---

## 五、Win7 / 历史坑红线清单（禁止重蹈）

| # | 红线 | 原因与现状对策 | 定位 |
|---|---|---|---|
| R1 | 后台线程绝不直接碰 UI 控件 | Win7 上 `event_generate/after` 与主线程互等假死；必须 `_dispatch` + `_drain_ui` 单边投递 | `main_window.py:212,237,244` |
| R2 | 启动不做 FTS5 全表 rebuild | trigram 重建在 Win7 大库为分钟级；仅 `fts_version` 升级时 rebuild 一次 | `database.py:517-525`、`test_search_perf.py:14` |
| R3 | SQL 占位符数量恒定 | Win7 SQLite 参数上限 999；`pending_content` 用游标 `id > ?` 而非 `NOT IN` 罗列 | `database.py:895-925` |
| R4 | 1~2 字符短词不优先走 content 全扫 | 前导 LIKE 扫 content 占检索耗时高；如需优化仅改匹配范围、保持 C1 语义 | `database.py:340-353` |
| R5 | 托盘恢复/交互期后台让路 | Win7 Python3.8/SQLite 旧版回填易顶满单核；`mark_interactive` + 逐文件背压 + `backfill` 单协调线程 | `application.py:193-236`、`main_window.py:1894` |
| R6 | 预览窗吸附须用可见外框 | Win7 Aero 有 7px 不可见边框，用 `DWMWA_EXTENDED_FRAME_BOUNDS` 而非 `GetWindowRect`；定位仍走 Tk geometry | `match_window.py:589-667,641` |
| R7 | 图标延迟预热 + 缓存上限 | Win7 SVG 栅格化较慢；`icon-warm` 延后 2.5s/4s 预热、按 CPU 让路、`_RENDERED`/`_ctk`/`type_name` FIFO 淘汰 | `application.py:161-186`、`icons.py:151,232,247` |
| R8 | 换肤慎做全树递归重着色 | `_recolor` 遍历全控件树开销大；启动时 `refresh_theme(recolor=False)` 规避一轮 | `theme.py:548-597`、`application.py:115` |
| R9 | 归档进度不预扫描文件夹 | 大目录预扫描极慢；目录走 `unknown_total` 不确定进度 | `archiver.py:336-356` |
| R10 | 删除源码前二次校验 | `_verify_cleanup` / `delete_confirmed` 确认仓库有同内容才删，绝不盲删 | `merge.py:481-537,909` |
| R11 | 主题必须在导入 UI 模块前应用 | 否则 `theme.py` 模块级颜色常量缓存旧值（暗色常量串味） | `main.py:16-18` |
| R12 | 单文件打包资源经 `_MEIPASS` 读取 | `icon.ico`、`assets/icons` 由 `--add-data` 打入；`config.json`/`data.db` 必须放 `APP_ROOT` 可写目录，不可写进只读 `_MEIPASS` | `paths.py:12-29`、`build.bat:20-22` |
| R13 | 预览命中标黄与定位主链 | 说明条不标黄、正文与文件名/路径标黄、±120 兜底、上限 100、自动滚动首处命中；不得破坏 | `match_window.py:871,1050,1067,1329` |

---

## 六、修改代码前检查清单

1. **先定位再改**：按本文 `文件:行` 找到实现，确认该行为是否在其他模块被复用（如 `workspace_key`、`normalize_dropped`、`_build_where`、`confirm_delete`）。
2. **保持单向依赖**：服务层不 import `ui/`；新增后端能力在对应服务模块暴露方法，UI 只调用。
3. **守住线程边界**：新增后台任务一律走 `_dispatch` 回主线程；新增轮询/序号机制防止过期结果覆盖。
4. **守住数据兼容**：改 `SCHEMA` 需补 `initialize()` 迁移与版本号；改 `config.json` 需补 `ConfigService.load/save` 归一化，保证老配置可读。
5. **同步更新文档**：改动功能、API 签名、色板、快捷键或交互规则后，同步修订 `01~04` 对应条目与行号，并复跑 `test_search_perf.py` 与第四节相关回归基线。
