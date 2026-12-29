"""文件分类体系：物理目录名、图标与后缀映射。

物理目录只按大类存放；时间 / 标签等维度交给 SQLite 做逻辑聚合。
未匹配到的后缀统一归入 ``Others``，文件夹归入 ``Projects``。
"""
from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

CUSTOM_CATEGORY_PREFIX = "Custom_"
_CUSTOM_PALETTE = (
    "#5B8FF9", "#61DDAA", "#F6BD16", "#9270CA", "#36CFC9",
    "#FF85C0", "#FF9D4D", "#7262FD", "#B37FEB", "#5AD8A6",
)

CATEGORY_INFO: dict[str, dict[str, str]] = {
    "All": {"label": "全部文件", "icon": "📁", "abbr": "ALL", "color": "#8FA3BF"},
    "Documents": {"label": "文档", "icon": "📄", "abbr": "DOC", "color": "#5B8FF9"},
    "Spreadsheets": {"label": "表格", "icon": "📊", "abbr": "XLS", "color": "#61DDAA"},
    "Presentations": {"label": "演示", "icon": "📽️", "abbr": "PPT", "color": "#F6BD16"},
    "Ebooks": {"label": "电子书", "icon": "📚", "abbr": "BOK", "color": "#FFC53D"},
    "Code": {"label": "代码", "icon": "💻", "abbr": "DEV", "color": "#65789B"},
    "Config": {"label": "配置/数据", "icon": "🗄️", "abbr": "CFG", "color": "#36CFC9"},
    "Patches": {"label": "补丁", "icon": "🔧", "abbr": "DIF", "color": "#A0B4C0"},
    "Images": {"label": "图片", "icon": "🖼️", "abbr": "IMG", "color": "#9270CA"},
    "Videos": {"label": "视频", "icon": "🎬", "abbr": "VID", "color": "#FF85C0"},
    "Audio": {"label": "音频", "icon": "🎵", "abbr": "MP3", "color": "#FF9D4D"},
    "Diagrams": {"label": "图表/工程", "icon": "📐", "abbr": "DRW", "color": "#5AD8A6"},
    "Archives": {"label": "压缩包", "icon": "📦", "abbr": "ZIP", "color": "#7262FD"},
    "Installers": {"label": "安装包", "icon": "⚙️", "abbr": "EXE", "color": "#FF7A45"},
    "Fonts": {"label": "字体", "icon": "🔤", "abbr": "FNT", "color": "#B37FEB"},
    "Projects": {"label": "私有目录", "icon": "📁", "abbr": "PRJ", "color": "#6C82A6"},
    "Others": {"label": "其他", "icon": "📎", "abbr": "etc", "color": "#8C8C9E"},
}

_BUILTIN_CATEGORY_INFO: dict[str, dict[str, str]] = {
    key: dict(value) for key, value in CATEGORY_INFO.items()
}

# 默认后缀规则：覆盖日常 99% 以上常见格式，按大类分组便于维护。
EXT_TO_CATEGORY: dict[str, str] = {}

# 文档（文字处理、PDF、标记语言、邮件、排版、帮助）
for _ext in (
    ".doc", ".docx", ".docm", ".dot", ".dotx", ".dotm", ".pdf",
    ".txt", ".text", ".md", ".markdown", ".rtf", ".rtfd", ".wps",
    ".pages", ".odt", ".fodt", ".sxw", ".stw", ".sdw", ".abw",
    ".cwk", ".wp", ".wp5", ".wp6", ".wpd", ".wri", ".lwp",
    ".tex", ".latex", ".ltx", ".bib", ".bst", ".dvi", ".lyx",
    ".log", ".nfo", ".readme", ".rst", ".adoc", ".asciidoc", ".org",
    ".textile", ".texi", ".texinfo", ".sgml", ".dita", ".opml",
    ".fountain", ".scriv", ".eml", ".msg", ".emlx", ".mbox", ".pst",
    ".ost", ".vcf", ".ics", ".ical", ".ifb", ".xps", ".oxps", ".pub",
    ".qxp", ".pmd", ".indd", ".sla", ".fm", ".chm", ".hlp", ".man",
    ".one", ".onetoc2", ".onepkg", ".mht", ".mhtml", ".webarchive",
    ".gdoc", ".wpt", ".ps", ".eps",
):
    EXT_TO_CATEGORY[_ext] = "Documents"

# 表格
for _ext in (
    ".xls", ".xlsx", ".xlsm", ".xlsb", ".xlt", ".xltx", ".xltm",
    ".xlam", ".xla", ".xlw", ".csv", ".tsv", ".et", ".numbers",
    ".ods", ".ots", ".fods", ".sxc", ".stc", ".sdc", ".dif", ".prn",
    ".wks", ".123", ".wk1", ".wq1", ".qpw", ".wb1", ".wb2", ".gnumeric",
    ".gsheet",
):
    EXT_TO_CATEGORY[_ext] = "Spreadsheets"

# 演示
for _ext in (
    ".ppt", ".pptx", ".pptm", ".pps", ".ppsx", ".ppsm", ".pot", ".potx",
    ".potm", ".ppam", ".ppa", ".dps", ".key", ".odp", ".otp", ".fodp",
    ".sxi", ".sti", ".sdd", ".gslides",
):
    EXT_TO_CATEGORY[_ext] = "Presentations"

# 电子书 / 漫画
for _ext in (
    ".epub", ".mobi", ".azw", ".azw3", ".azw4", ".kfx", ".kf8",
    ".djvu", ".fb2", ".ibooks", ".lit", ".lrf", ".lrx", ".prc", ".pdb",
    ".tpz", ".tr2", ".tr3", ".xeb", ".htmlz", ".snb", ".pml", ".tcr",
    ".opf", ".cbz", ".cbr", ".cb7", ".cbt",
):
    EXT_TO_CATEGORY[_ext] = "Ebooks"

# 代码 / 脚本 / Web / 标记语言
for _ext in (
    ".py", ".pyw", ".pyx", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx",
    ".java", ".c", ".cpp", ".cxx", ".cc", ".cs", ".go", ".rs", ".php",
    ".php3", ".php4", ".php5", ".phps", ".phtml", ".rb", ".sh", ".bash",
    ".zsh", ".fish", ".ksh", ".csh", ".tcsh", ".bat", ".cmd", ".ps1",
    ".psm1", ".psd1", ".vbs", ".vbe", ".wsf", ".wsh", ".ahk", ".au3",
    ".pl", ".pm", ".t", ".lua", ".raku", ".p6", ".tcl", ".tk", ".awk",
    ".sed", ".applescript", ".scpt", ".html", ".htm", ".xhtml", ".shtml",
    ".shtm", ".asp", ".aspx", ".jsp", ".jspx", ".cfm", ".cfc", ".css",
    ".scss", ".sass", ".less", ".styl", ".coffee", ".vue", ".svelte",
    ".dart", ".elm", ".clj", ".cljs", ".cljc", ".edn", ".lisp", ".lsp",
    ".el", ".scm", ".ss", ".rkt", ".ml", ".mli", ".fs", ".fsx", ".fsi",
    ".ex", ".exs", ".erl", ".hrl", ".nim", ".zig", ".cr", ".jl", ".kt",
    ".kts", ".scala", ".sc", ".groovy", ".gvy", ".d", ".di", ".ada",
    ".adb", ".ads", ".vb", ".bas", ".pas", ".pp", ".dpr", ".dfm",
    ".f", ".f77", ".f90", ".f95", ".f03", ".for", ".ftn", ".asm", ".s",
    ".nasm", ".masm",     ".sol", ".vy", ".r", ".rmd", ".m", ".swift",
    ".m4", ".cmake", ".mk", ".mak", ".make", ".gradle", ".tf", ".tfvars",
    ".hcl", ".nix", ".ejs", ".hbs", ".handlebars", ".pug", ".jade",
    ".twig", ".njk", ".mustache", ".liquid", ".erb", ".haml", ".slim",
    ".in", ".spec", ".ebuild", ".h", ".hpp", ".hh", ".hxx", ".ipp",
    ".nsi", ".nsh", ".iss",
):
    EXT_TO_CATEGORY[_ext] = "Code"

# 配置 / 数据 / 数据库
for _ext in (
    ".json", ".jsonc", ".json5", ".hjson", ".jsonl", ".ndjson", ".ldjson",
    ".xml", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".config",
    ".properties", ".prop", ".env", ".rc", ".settings", ".prefs", ".plist",
    ".reg", ".inf", ".desktop", ".service", ".socket", ".timer", ".mount",

    ".unit", ".cson", ".ron", ".dhall", ".bzl", ".bazel", ".editorconfig",
    ".gitignore", ".gitattributes", ".gitmodules", ".npmrc", ".yarnrc",
    ".babelrc", ".eslintrc", ".prettierrc", ".htaccess", ".htpasswd",
    ".sql", ".psql", ".plsql", ".tsql", ".ddl", ".db", ".db3", ".s3db",
    ".sl3", ".sqlite", ".sqlite2", ".sqlite3", ".db-wal", ".db-shm",
    ".mdb", ".accdb", ".accdt", ".accdr", ".odb", ".dbf", ".edb", ".ndf",
    ".ldf", ".frm", ".ibd", ".myd", ".myi", ".sdi", ".dump",
    ".dat", ".bak", ".tmp", ".temp", ".cache", ".lock", ".pid",
    ".pack", ".bundle", ".parquet", ".avro", ".orc", ".arrow",
    ".feather", ".hdf5", ".h5", ".nc", ".cdf", ".mat", ".sav", ".dta",
    ".sas7bdat", ".rds", ".rda", ".npy", ".npz", ".pkl", ".pickle",
    ".joblib", ".pb", ".onnx", ".tflite", ".pt", ".pth", ".ckpt",
    ".safetensors", ".bson", ".cbor", ".msgpack", ".geojson", ".topojson",
    ".kml", ".kmz", ".gpx", ".osm", ".shx", ".prj", ".gpkg",
    ".mbtiles", ".wkt",     ".pem", ".crt", ".cer", ".csr", ".p12",
    ".pfx", ".p7s", ".p7m", ".cert", ".der",
):
    EXT_TO_CATEGORY[_ext] = "Config"

# 补丁 / 差异 / 签名
for _ext in (
    ".diff", ".patch", ".rej", ".orig", ".asc", ".sig", ".gpg", ".pgp",
    ".delta", ".uddif", ".darcspatch",
):
    EXT_TO_CATEGORY[_ext] = "Patches"

# 图片 / 照片 / RAW / 矢量 / 设计
for _ext in (
    ".jpg", ".jpeg", ".jpe", ".jfif", ".pjpeg", ".png", ".gif", ".webp",
    ".avif", ".jxl", ".heic", ".heif", ".hif", ".apng", ".bmp", ".dib",
    ".ico", ".icns", ".cur", ".ani", ".tif", ".tiff", ".svg", ".svgz",
    ".psd", ".ai", ".ait", ".sketch", ".fig", ".xd", ".cdr", ".cmx",
    ".afdesign", ".afphoto", ".afpub", ".clip", ".cpt", ".xcf", ".kra",
    ".ora", ".pdn", ".tga", ".targa", ".dds", ".pcx", ".pict", ".pct",
    ".pic", ".ras", ".sgi", ".rgb", ".rgba", ".mpo", ".jps", ".j2k",
    ".jp2", ".j2c", ".jpf", ".jpx", ".jpm", ".exr", ".hdr", ".dcm",
    ".dicom", ".fits", ".fit", ".fts", ".pgm", ".pbm", ".ppm", ".pnm",
    ".wbmp", ".emf", ".wmf", ".cgm", ".wpg", ".pm6",
    ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2",
    ".dng", ".orf", ".rw2", ".raf", ".pef", ".srw", ".x3f", ".3fr",
    ".fff", ".iiq", ".rwl", ".mrw", ".mef", ".mos", ".raw", ".rwz",
    ".dcr", ".erf", ".k25", ".kdc",
):
    EXT_TO_CATEGORY[_ext] = "Images"

# 视频 / 字幕 / 动画
for _ext in (
    ".mp4", ".mkv", ".avi", ".mov", ".qt", ".webm", ".wmv", ".flv",
    ".m4v", ".3gp", ".3g2", ".mpg", ".mpeg", ".mpe", ".mpv", ".m2v",
    ".m2ts", ".mts", ".vob", ".ogv", ".asf", ".rm", ".rmvb",
    ".swf", ".f4v", ".mxf", ".roq", ".nsv", ".divx", ".xvid", ".amv",
    ".wtv", ".dvr-ms", ".bik", ".smk", ".mk3d", ".hevc", ".h264",
    ".h265", ".av1", ".y4m", ".yuv", ".m1v", ".tod", ".tvc",
    ".srt", ".vtt", ".ass", ".ssa", ".sub", ".idx", ".sup", ".smi",
    ".sami", ".ttml", ".dfxp", ".sbv", ".m3u8", ".mpls", ".ifo",
    ".vro", ".m2t", ".tp", ".trp", ".fli", ".flc", ".gifv",
):
    EXT_TO_CATEGORY[_ext] = "Videos"

# 音频 / 音乐 / 播放列表
for _ext in (
    ".mp3", ".wav", ".flac", ".aac", ".m4a", ".m4b", ".m4r", ".ogg",
    ".oga", ".opus", ".wma", ".aiff", ".aif", ".aifc", ".ac3", ".eac3",
    ".dts", ".amr", ".ape", ".mp2", ".mp1", ".mka", ".spx", ".ra",
    ".ram", ".mid", ".midi", ".kar", ".rmi", ".mod", ".s3m", ".xm",
    ".it", ".wv", ".wvc", ".tta", ".tak", ".ofr", ".ofs", ".mpc",
    ".dsf", ".dff", ".caf", ".au", ".snd", ".voc", ".vox", ".gsm",
    ".adp", ".pcm", ".sid", ".nsf", ".spc", ".vgm", ".m3u", ".pls",
    ".xspf", ".asx", ".wpl", ".adts", ".awb", ".qcp", ".dct",
    ".dss", ".msv",
):
    EXT_TO_CATEGORY[_ext] = "Audio"

# 图表 / 工程 / CAD / 3D / 地图
for _ext in (
    ".vsdx", ".vsd", ".vss", ".vst", ".vssx", ".vstx", ".drawio", ".dio",
    ".mm", ".xmind", ".emmx", ".mmap", ".mind", ".cmap", ".dia",
    ".graphml", ".gv", ".puml", ".plantuml", ".mermaid", ".mmd",
    ".dwg", ".dxf", ".dgn", ".step", ".stp", ".stl", ".iges", ".igs",
    ".sldprt", ".sldasm", ".slddrw", ".ipt", ".iam", ".idw", ".prt",
    ".drw", ".catpart", ".catproduct", ".cgr", ".3dm", ".skp",
    ".scad", ".fcstd", ".f3d", ".blend", ".obj", ".fbx", ".3ds", ".max",
    ".dae", ".gltf", ".glb", ".ply", ".off", ".3mf", ".x_t", ".x_b",
    ".sat", ".sab", ".usd", ".usda", ".usdc", ".usdz", ".abc", ".vdb",
    ".gcode", ".amf", ".shp", ".sbn", ".sbx", ".e00", ".mif",
    ".tab", ".map", ".gml", ".qgz", ".qgs", ".mxd", ".aprx", ".ovr",
    ".tfw", ".jgw", ".pgw", ".wld", ".aig", ".bil", ".bip", ".bsq",
    ".grd", ".grib", ".grib2", ".dem", ".hgt", ".las", ".laz",
):
    EXT_TO_CATEGORY[_ext] = "Diagrams"

# 压缩包 / 镜像 / 分卷
for _ext in (
    ".zip", ".zipx", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2",
    ".tbz", ".tbz2", ".xz", ".txz", ".lz", ".lzma", ".lzo", ".lz4",
    ".z", ".zst", ".tzst", ".br", ".sz", ".arc", ".arj", ".cab", ".cpio",
    ".xar", ".sit", ".sitx", ".hqx", ".uue", ".uu", ".xxe", ".b64",
    ".ace", ".alz", ".zoo", ".lzh", ".lha", ".ar", ".a", ".pak",
    ".iso", ".img", ".dmg", ".vhd", ".vhdx", ".vmdk", ".vdi", ".qcow2",
    ".ova", ".ovf", ".wim", ".esd", ".swm", ".squashfs", ".cso", ".mdf",
    ".mds", ".nrg", ".ccd", ".cue",
):
    EXT_TO_CATEGORY[_ext] = "Archives"

# 安装包 / 可执行 / 程序
for _ext in (
    ".exe", ".msi", ".msix", ".appx", ".appxbundle", ".msixbundle",
    ".msp", ".mst", ".msu", ".apk", ".aab", ".apks", ".xapk", ".ipa",
    ".app", ".pkg", ".deb", ".udeb", ".rpm", ".srpm", ".ipk", ".opk",
    ".run", ".snap", ".flatpak", ".appimage", ".jar", ".war", ".ear",
    ".xpi", ".crx", ".com", ".scr", ".pif", ".dll", ".ocx", ".sys",
    ".drv", ".cpl", ".efi", ".rom", ".hex", ".fw", ".trx", ".swu",
    ".bin", ".rpk", ".hap",
):
    EXT_TO_CATEGORY[_ext] = "Installers"

# 字体
for _ext in (
    ".ttf", ".otf", ".woff", ".woff2", ".eot", ".fon", ".fnt", ".otc",
    ".ttc", ".pfb", ".pfa", ".afm", ".pfm", ".bdf", ".pcf", ".psf",
    ".sfd", ".ufo", ".dfont", ".suit",
):
    EXT_TO_CATEGORY[_ext] = "Fonts"

del _ext


# 运行期生效的后缀规则；由 ConfigService.load / save 同步，默认与内置映射一致。
_ACTIVE_RULES: dict[str, str] = dict(EXT_TO_CATEGORY)


def configure_categories(
    rules: dict[str, str] | None = None,
    category_dirs: dict[str, str] | None = None,
) -> None:
    """把当前配置的分类目录与后缀规则同步到全局分类体系。

    内置分类的 label 跟随目录名更新（侧边栏、物理目录、下拉菜单共用同一口径），
    自定义分类以 ``Custom_N`` 作为稳定键动态注册，改名也不会丢失已有索引。
    """
    if category_dirs is not None:
        for key in list(CATEGORY_INFO):
            if key not in ("All", "Projects", "Others") and key not in category_dirs:
                del CATEGORY_INFO[key]
        custom_colors = 0
        for key, label in category_dirs.items():
            name = str(label).strip() or CATEGORY_INFO.get(key, {}).get("label", "")
            if not name:
                continue
            info = CATEGORY_INFO.get(key)
            if info is None and key in _BUILTIN_CATEGORY_INFO:
                CATEGORY_INFO[key] = dict(_BUILTIN_CATEGORY_INFO[key])
                info = CATEGORY_INFO[key]
            if info is None:
                if not str(key).startswith(CUSTOM_CATEGORY_PREFIX):
                    continue
                color = _CUSTOM_PALETTE[custom_colors % len(_CUSTOM_PALETTE)]
                custom_colors += 1
                CATEGORY_INFO[key] = {
                    "label": name, "icon": "📁",
                    "abbr": name[:3].upper(), "color": color,
                }
            else:
                info["label"] = name
                if str(key).startswith(CUSTOM_CATEGORY_PREFIX):
                    info["abbr"] = name[:3].upper()
                    color = _CUSTOM_PALETTE[custom_colors % len(_CUSTOM_PALETTE)]
                    custom_colors += 1
                    info["color"] = color
    if rules is not None:
        valid = set(CATEGORY_INFO) - {"All"}
        _ACTIVE_RULES.clear()
        for ext, category in rules.items():
            key = str(ext).strip().lower()
            if key and category in valid:
                _ACTIVE_RULES[key] = category


def custom_category_key(existing: Iterable[str]) -> str:
    """生成一个不与现有分类冲突的自定义分类键。"""
    used = set(existing) | set(CATEGORY_INFO)
    index = 1
    while f"{CUSTOM_CATEGORY_PREFIX}{index}" in used:
        index += 1
    return f"{CUSTOM_CATEGORY_PREFIX}{index}"


def is_custom_category(category: str) -> bool:
    return str(category).startswith(CUSTOM_CATEGORY_PREFIX)


def category_for(
    name: str, ext: str = "", is_dir: bool = False,
    rules: dict[str, str] | None = None,
) -> str:
    """按后缀推断分类；文件夹归入 Projects，未知 / 空后缀归入 Others。"""
    if is_dir:
        return "Projects"
    key = (ext or "").lower() or Path(name).suffix.lower()
    table = rules if rules is not None else _ACTIVE_RULES
    category = table.get(key, "Others")
    return category if category in CATEGORY_INFO and category != "All" else "Others"


def category_label(category: str) -> str:
    return CATEGORY_INFO.get(category, CATEGORY_INFO["Others"])["label"]


def category_icon(category: str) -> str:
    return CATEGORY_INFO.get(category, CATEGORY_INFO["Others"])["icon"]


def category_color(category: str) -> str:
    return CATEGORY_INFO.get(category, CATEGORY_INFO["Others"])["color"]


def category_dir_name(category: str) -> str:
    """物理目录名：统一使用当前生效的目录 label。"""
    return category_label(category)


# 旧分类名 -> 新分类名，用于升级已有配置 / 数据库
LEGACY_CATEGORY_MAP = {
    "Excel": "Spreadsheets",
    "PDF": "Documents",
    "Design": "Images",
    "Data": "Config",
    "Executables": "Installers",
    "Other": "Others",
}
