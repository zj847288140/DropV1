"""分类规则可视化编辑器：左侧分类目录，右侧该目录包含的后缀。

- 目录左下角「添加目录」；选中目录右键可修改 / 删除，改名的目录会在保存设置时
  联动侧边栏与磁盘目录名，删除目录会提示其文件将被移入「其他」。
- 后缀区只保留「添加后缀」；选中后缀右键可修改 / 删除，删除时校验该目录下对应
  后缀的文件数并提示将移入「其他」。
- 右上角「输出后缀」输入后缀后，左侧只显示其所属目录。
所有改动先保存在组件内存中，由设置对话框在「保存」时统一落盘并同步磁盘。
"""
from __future__ import annotations

import re
import tkinter as tk
from tkinter import messagebox

import customtkinter as ctk

from ...config import (
    DEFAULT_CATEGORY_DIRS,
    DEFAULT_RULES,
    INVALID_DIR_CHARS,
    normalize_category_dirs,
    physical_private_dir,
)
from ...categories import CUSTOM_CATEGORY_PREFIX, custom_category_key
from .. import theme as ui_theme

_SUFFIX_SPLIT = re.compile(r"[,，;；\s]+")
_VALID_EXT = re.compile(r"^\.[a-z0-9][a-z0-9._+\-]*$")


class RuleEditor(ctk.CTkFrame):
    """按分类目录查看并编辑后缀映射，支持目录与后缀的右键菜单操作。"""

    def __init__(
        self, master: ctk.CTk, config, on_changed=None, category_service=None
    ) -> None:
        super().__init__(master, fg_color="transparent")
        self._rules: dict[str, str] = dict(config.classify_rules)
        self._dirs: dict[str, str] = normalize_category_dirs(config.category_dirs)
        self._private_dir = physical_private_dir(config).strip().lower()
        self._categories: list[str] = [
            key for key in DEFAULT_CATEGORY_DIRS if key in self._dirs
        ] + [
            key
            for key in self._dirs
            if key.startswith(CUSTOM_CATEGORY_PREFIX)
        ]
        self._selected_category: str = self._categories[0]
        self._filter_ext = ""
        self._on_changed = on_changed
        self._category_service = category_service
        self._build()
        self._refresh_categories()
        self._refresh_suffixes()

    # ------------------------------------------------------------------ #
    # 对外接口
    # ------------------------------------------------------------------ #
    @property
    def rules(self) -> dict[str, str]:
        return dict(self._rules)

    @property
    def category_dirs(self) -> dict[str, str]:
        return normalize_category_dirs(self._dirs)

    def reset(self) -> None:
        """还原为默认分类规则（设置页「还原默认」调用）。"""
        self._rules = dict(DEFAULT_RULES)
        self._dirs = dict(DEFAULT_CATEGORY_DIRS)
        self._categories = list(DEFAULT_CATEGORY_DIRS)
        self._selected_category = self._categories[0]
        self._filter_ext = ""
        self._filter_var.set("")
        self._filter_hint.configure(text="")
        self._refresh_categories()
        self._refresh_suffixes()
        self._notify_changed()

    # ------------------------------------------------------------------ #
    # 界面构建
    # ------------------------------------------------------------------ #
    def _build(self) -> None:
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(
            header, text="分类目录与后缀",
            font=ui_theme.font(12, "bold"), text_color=ui_theme.c("TEXT"),
        ).pack(side="left")
        self._filter_var = ctk.StringVar()
        filter_entry = ui_theme.SolidEntry(
            header, textvariable=self._filter_var, width=132, height=28,
            placeholder_text="筛选后缀 如 .vs",
            placeholder_text_color=ui_theme.c("MUTED"),
            fg_color=ui_theme.c("SURFACE_2"), font=ui_theme.font(11),
            border_width=1, border_color=ui_theme.c("BORDER"),
        )
        filter_entry.pack(side="right")
        filter_entry.bind("<KeyRelease>", self._on_filter_changed)
        ctk.CTkLabel(
            header, text="输出后缀", font=ui_theme.font(11),
            text_color=ui_theme.c("MUTED"),
        ).pack(side="right", padx=(0, 6))
        self._filter_hint = ctk.CTkLabel(
            header, text="", font=ui_theme.font(11),
            text_color=ui_theme.c("MUTED"),
        )
        self._filter_hint.pack(side="right", padx=(0, 8))

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True)
        body.grid_columnconfigure(0, weight=0, minsize=180)
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(0, weight=1)

        left = ctk.CTkFrame(
            body, fg_color=ui_theme.c("SURFACE_2"), corner_radius=8
        )
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        left.grid_rowconfigure(0, weight=1)
        left.grid_columnconfigure(0, weight=1)
        self._cat_list = tk.Listbox(
            left,
            bg=ui_theme.c("SURFACE_2"), fg=ui_theme.c("TEXT"),
            selectbackground=ui_theme.c("SELECTED"),
            selectforeground=ui_theme.c("TEXT"),
            activestyle="none", relief="flat", bd=0, exportselection=False,
            font=ui_theme.tk_font_px(11), highlightthickness=0,
        )
        self._cat_list.grid(row=0, column=0, sticky="nsew", padx=4, pady=4)
        self._cat_list.bind("<<ListboxSelect>>", self._on_select_category)
        self._cat_list.bind("<Button-3>", self._show_category_menu)
        self._cat_list.bind("<Double-1>", lambda _e: self._edit_dir())

        self._cat_menu = tk.Menu(self, tearoff=0)
        ui_theme.style_menu(self._cat_menu)
        self._cat_menu.add_command(label="修改目录", command=self._edit_dir)
        self._cat_menu.add_command(label="删除目录", command=self._delete_dir)

        add_dir_bar = ctk.CTkFrame(left, fg_color="transparent")
        add_dir_bar.grid(row=1, column=0, sticky="ew", padx=6, pady=(0, 6))
        ui_theme.SolidButton(
            add_dir_bar, text="添加目录", width=96, height=30,
            command=self._add_dir,
            fg_color=ui_theme.c("ACCENT"), hover_color=ui_theme.c("ACCENT_HOVER"),
            text_color=ui_theme.c("BRAND_TEXT"), corner_radius=8,
            font=ui_theme.font(11),
        ).pack(side="left")

        right = ctk.CTkFrame(body, fg_color="transparent")
        right.grid(row=0, column=1, sticky="nsew")
        right.grid_rowconfigure(1, weight=1)
        right.grid_columnconfigure(0, weight=1)
        self._suffix_title = ctk.CTkLabel(
            right, text="", anchor="w", font=ui_theme.font(12, "bold"),
            text_color=ui_theme.c("TEXT"),
        )
        self._suffix_title.grid(row=0, column=0, sticky="ew", pady=(0, 6))

        suf_box = ctk.CTkFrame(
            right, fg_color=ui_theme.c("SURFACE_2"), corner_radius=8
        )
        suf_box.grid(row=1, column=0, sticky="nsew")
        suf_box.grid_rowconfigure(0, weight=1)
        suf_box.grid_columnconfigure(0, weight=1)
        self._suffix_list = tk.Listbox(
            suf_box,
            bg=ui_theme.c("SURFACE_2"), fg=ui_theme.c("TEXT"),
            selectbackground=ui_theme.c("SELECTED"),
            selectforeground=ui_theme.c("TEXT"),
            activestyle="none", relief="flat", bd=0, exportselection=False,
            font=ui_theme.tk_font_px(11), highlightthickness=0,
        )
        self._suffix_list.grid(row=0, column=0, sticky="nsew", padx=(4, 0), pady=4)
        suf_scroll = ctk.CTkScrollbar(
            suf_box, orientation="vertical", command=self._suffix_list.yview,
            width=12, fg_color=ui_theme.c("SCROLL_TRACK"),
            button_color=ui_theme.c("SCROLL_BTN"),
            button_hover_color=ui_theme.c("SCROLL_HOVER"), corner_radius=6,
        )
        suf_scroll.grid(row=0, column=1, sticky="ns", pady=4, padx=(0, 4))
        self._suffix_list.configure(yscrollcommand=suf_scroll.set)
        self._suffix_list.bind("<Double-1>", lambda _e: self._edit_suffix())
        self._suffix_list.bind("<Button-3>", self._show_suffix_menu)

        self._suffix_menu = tk.Menu(self, tearoff=0)
        ui_theme.style_menu(self._suffix_menu)
        self._suffix_menu.add_command(label="修改后缀", command=self._edit_suffix)
        self._suffix_menu.add_command(label="删除后缀", command=self._delete_suffix)

        actions = ctk.CTkFrame(right, fg_color="transparent")
        actions.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        ui_theme.SolidButton(
            actions, text="添加后缀", width=96, height=30,
            command=self._add_suffix,
            fg_color=ui_theme.c("ACCENT"), hover_color=ui_theme.c("ACCENT_HOVER"),
            text_color=ui_theme.c("BRAND_TEXT"), corner_radius=8,
            font=ui_theme.font(11),
        ).pack(side="left")

        ctk.CTkLabel(
            self,
            text="提示：目录 / 后缀选中后右键可修改或删除；添加可一次输入多个后缀（逗号/空格分隔）。"
                 "改动在保存设置后生效，并同步更新侧边栏、磁盘目录与文件分类。",
            font=ui_theme.font(11), text_color=ui_theme.c("MUTED"),
            justify="left", anchor="w", wraplength=560,
        ).pack(anchor="w", pady=(10, 0))

    # ------------------------------------------------------------------ #
    # 列表刷新与选择
    # ------------------------------------------------------------------ #
    def _suffixes_of(self, category: str) -> list[str]:
        return sorted(ext for ext, cat in self._rules.items() if cat == category)

    def _matched_suffixes(self) -> list[str]:
        """筛选词命中的后缀（子串匹配，如 .vs 命中 .vsd / .vsdx）。"""
        query = self._filter_ext
        if not query:
            return []
        return sorted(ext for ext in self._rules if query in ext)

    def _visible_suffixes(self, category: str) -> list[str]:
        if not self._filter_ext:
            return self._suffixes_of(category)
        owners = {self._rules[ext] for ext in self._matched_suffixes()}
        if category not in owners:
            return []
        return [ext for ext in self._matched_suffixes() if self._rules[ext] == category]

    def _visible_categories(self) -> list[str]:
        if not self._filter_ext:
            return list(self._categories)
        owners = {self._rules[ext] for ext in self._matched_suffixes()}
        return [cat for cat in self._categories if cat in owners]

    def _dir_label(self, category: str) -> str:
        return self._dirs.get(category, DEFAULT_CATEGORY_DIRS.get(category, category))

    def _refresh_categories(self) -> None:
        visible = self._visible_categories()
        if self._selected_category not in visible:
            self._selected_category = visible[0] if visible else ""
        self._cat_list.delete(0, "end")
        selected_index = 0
        for index, category in enumerate(visible):
            count = len(self._visible_suffixes(category))
            self._cat_list.insert("end", f"{self._dir_label(category)}  ({count})")
            if category == self._selected_category:
                selected_index = index
        self._cat_list.selection_clear(0, "end")
        if visible:
            self._cat_list.selection_set(selected_index)
            self._cat_list.see(selected_index)

    def _refresh_suffixes(self) -> None:
        category = self._selected_category
        suffixes = self._visible_suffixes(category) if category else []
        name = self._dir_label(category) if category else ""
        if self._filter_ext:
            self._suffix_title.configure(
                text=f"匹配「{name}」的后缀（{len(suffixes)} 个）"
            )
        else:
            self._suffix_title.configure(text=f"「{name}」包含的后缀（{len(suffixes)} 个）")
        self._suffix_list.delete(0, "end")
        for ext in suffixes:
            self._suffix_list.insert("end", ext)

    def _on_filter_changed(self, _event=None) -> None:
        query = self._filter_var.get().strip().lower()
        self._filter_ext = query
        if query:
            matched = self._matched_suffixes()
            self._filter_hint.configure(
                text=f"匹配 {len(matched)} 个" if matched else "无匹配"
            )
        else:
            self._filter_hint.configure(text="")
        self._refresh_categories()
        self._refresh_suffixes()

    def _on_select_category(self, _event=None) -> None:
        selection = self._cat_list.curselection()
        if not selection:
            return
        visible = self._visible_categories()
        index = int(selection[0])
        if index < len(visible):
            self._selected_category = visible[index]
            self._refresh_suffixes()

    def _selected_suffix(self) -> str | None:
        selection = self._suffix_list.curselection()
        if not selection:
            return None
        index = int(selection[0])
        suffixes = self._visible_suffixes(self._selected_category)
        return suffixes[index] if index < len(suffixes) else None

    def _show_category_menu(self, event) -> None:
        index = self._cat_list.nearest(event.y)
        visible = self._visible_categories()
        if 0 <= index < len(visible):
            self._cat_list.selection_clear(0, "end")
            self._cat_list.selection_set(index)
            self._selected_category = visible[index]
            self._refresh_suffixes()
            try:
                self._cat_menu.tk_popup(event.x_root, event.y_root)
            finally:
                self._cat_menu.grab_release()

    def _show_suffix_menu(self, event) -> None:
        index = self._suffix_list.nearest(event.y)
        suffixes = self._visible_suffixes(self._selected_category)
        if 0 <= index < len(suffixes):
            self._suffix_list.selection_clear(0, "end")
            self._suffix_list.selection_set(index)
            try:
                self._suffix_menu.tk_popup(event.x_root, event.y_root)
            finally:
                self._suffix_menu.grab_release()

    # ------------------------------------------------------------------ #
    # 目录增删改
    # ------------------------------------------------------------------ #
    @staticmethod
    def _clean_dir_name(raw: str) -> str:
        return INVALID_DIR_CHARS.sub("_", str(raw).strip()).strip(" .")

    def _dir_name_error(self, name: str, exclude: str | None = None) -> str | None:
        if not name:
            return "请输入目录名称。"
        if name.lower() == self._private_dir:
            return "该名称已被「私有目录」使用。"
        for category, value in self._dirs.items():
            if category != exclude and value.strip().lower() == name.lower():
                return f"目录名「{name}」已存在，不允许重复添加。"
        return None

    def _add_dir(self) -> None:
        dialog = ctk.CTkToplevel(self.winfo_toplevel())
        dialog.title("添加目录")
        dialog.transient(self.winfo_toplevel())
        dialog.resizable(False, False)
        dialog.configure(fg_color=ui_theme.c("BG"))
        dialog.grab_set()

        name_var = ctk.StringVar()
        ctk.CTkLabel(
            dialog, text="目录名称", font=ui_theme.font(12), anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=(ui_theme.PAD, 6), pady=ui_theme.PAD)
        name_entry = ui_theme.SolidEntry(
            dialog, textvariable=name_var, width=260, height=32,
            fg_color=ui_theme.c("SURFACE_2"), font=ui_theme.font(12),
        )
        name_entry.grid(
            row=0, column=1, sticky="ew", padx=(0, ui_theme.PAD), pady=ui_theme.PAD
        )

        def save() -> None:
            name = self._clean_dir_name(name_var.get())
            error = self._dir_name_error(name)
            if error:
                messagebox.showwarning("添加目录", error, parent=dialog)
                return
            key = custom_category_key(self._dirs)
            self._dirs[key] = name
            self._categories.append(key)
            self._selected_category = key
            self._filter_ext = ""
            self._filter_var.set("")
            self._filter_hint.configure(text="")
            dialog.grab_release()
            dialog.destroy()
            self._refresh_categories()
            self._refresh_suffixes()
            self._notify_changed()

        self._dialog_actions(dialog, save, row=1)
        self._center(dialog)
        dialog.after(50, lambda: self._focus(name_entry))

    def _edit_dir(self) -> None:
        category = self._selected_category
        if not category:
            messagebox.showinfo("修改目录", "请先在左侧选中一个目录。", parent=self)
            return
        old_name = self._dir_label(category)
        dialog = ctk.CTkToplevel(self.winfo_toplevel())
        dialog.title("修改目录")
        dialog.transient(self.winfo_toplevel())
        dialog.resizable(False, False)
        dialog.configure(fg_color=ui_theme.c("BG"))
        dialog.grab_set()

        name_var = ctk.StringVar(value=old_name)
        ctk.CTkLabel(
            dialog, text="目录名称", font=ui_theme.font(12), anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=(ui_theme.PAD, 6), pady=ui_theme.PAD)
        name_entry = ui_theme.SolidEntry(
            dialog, textvariable=name_var, width=260, height=32,
            fg_color=ui_theme.c("SURFACE_2"), font=ui_theme.font(12),
        )
        name_entry.grid(
            row=0, column=1, sticky="ew", padx=(0, ui_theme.PAD), pady=ui_theme.PAD
        )

        def save() -> None:
            name = self._clean_dir_name(name_var.get())
            error = self._dir_name_error(name, exclude=category)
            if error:
                messagebox.showwarning("修改目录", error, parent=dialog)
                return
            self._dirs[category] = name
            dialog.grab_release()
            dialog.destroy()
            self._refresh_categories()
            self._refresh_suffixes()
            self._notify_changed()

        self._dialog_actions(dialog, save, row=1)
        self._center(dialog)
        dialog.after(50, lambda: self._focus(name_entry))

    def _delete_dir(self) -> None:
        category = self._selected_category
        if not category:
            messagebox.showinfo("删除目录", "请先在左侧选中一个目录。", parent=self)
            return
        if category == "Others":
            messagebox.showwarning(
                "删除目录", "「其他」是默认兜底目录，不能删除。", parent=self
            )
            return
        name = self._dir_label(category)
        count = (
            self._category_service.dir_file_count(name)
            if self._category_service is not None else 0
        )
        if count:
            confirm = messagebox.askyesno(
                "删除目录",
                f"「{name}」目录中有 {count} 个文件。\n"
                "删除后，对应的后缀文件将被移动到「其他」目录。\n是否继续？",
                parent=self,
            )
        else:
            confirm = messagebox.askyesno(
                "删除目录", f"确定删除目录「{name}」吗？", parent=self
            )
        if not confirm:
            return
        for ext in [ext for ext, cat in self._rules.items() if cat == category]:
            del self._rules[ext]
        self._dirs.pop(category, None)
        self._categories = [cat for cat in self._categories if cat != category]
        self._selected_category = "Others" if "Others" in self._categories else (
            self._categories[0] if self._categories else ""
        )
        self._filter_ext = ""
        self._filter_var.set("")
        self._filter_hint.configure(text="")
        self._refresh_categories()
        self._refresh_suffixes()
        self._notify_changed()

    # ------------------------------------------------------------------ #
    # 后缀增删改
    # ------------------------------------------------------------------ #
    @staticmethod
    def _parse_exts(raw: str) -> list[str]:
        result: list[str] = []
        for token in _SUFFIX_SPLIT.split(raw.strip()):
            ext = token.strip().lower()
            if not ext:
                continue
            if not ext.startswith("."):
                ext = "." + ext
            result.append(ext)
        return result

    def _dir_labels(self) -> dict[str, str]:
        return {self._dir_label(cat): cat for cat in self._categories}

    def _add_suffix(self) -> None:
        self._open_suffix_dialog(None)

    def _edit_suffix(self) -> None:
        ext = self._selected_suffix()
        if ext is None:
            messagebox.showinfo("修改后缀", "请先在右侧选中一个后缀。", parent=self)
            return
        self._open_suffix_dialog(ext)

    def _open_suffix_dialog(self, old_ext: str | None) -> None:
        editing = old_ext is not None
        dialog = ctk.CTkToplevel(self.winfo_toplevel())
        dialog.title("修改后缀" if editing else "添加后缀")
        dialog.transient(self.winfo_toplevel())
        dialog.resizable(False, False)
        dialog.configure(fg_color=ui_theme.c("BG"))
        dialog.grab_set()

        ext_var = ctk.StringVar(value=old_ext or "")
        dir_labels = self._dir_labels()
        cat_var = ctk.StringVar(
            value=self._dir_label(
                self._rules.get(old_ext, self._selected_category)
                if editing else self._selected_category
            )
        )

        ctk.CTkLabel(
            dialog, text="后缀名", font=ui_theme.font(12), anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=(ui_theme.PAD, 6), pady=(ui_theme.PAD, 4))
        ext_entry = ui_theme.SolidEntry(
            dialog, textvariable=ext_var, width=280, height=32,
            fg_color=ui_theme.c("SURFACE_2"), font=ui_theme.font(12),
        )
        ext_entry.grid(
            row=0, column=1, sticky="ew", padx=(0, ui_theme.PAD), pady=(ui_theme.PAD, 4)
        )

        ctk.CTkLabel(
            dialog, text="所属目录", font=ui_theme.font(12), anchor="w",
        ).grid(row=1, column=0, sticky="w", padx=(ui_theme.PAD, 6), pady=(4, ui_theme.PAD))
        ui_theme.BorderedOptionMenu(
            dialog, variable=cat_var, values=list(dir_labels), width=280, height=32,
        ).grid(row=1, column=1, sticky="ew", padx=(0, ui_theme.PAD), pady=(4, ui_theme.PAD))

        def save() -> None:
            category = dir_labels.get(cat_var.get())
            if category is None:
                messagebox.showwarning("分类规则", "请选择所属目录。", parent=dialog)
                return
            exts = self._parse_exts(ext_var.get())
            if not exts:
                messagebox.showwarning("分类规则", "请输入后缀名，如 .py。", parent=dialog)
                return
            invalid = [ext for ext in exts if not _VALID_EXT.match(ext)]
            if invalid:
                messagebox.showerror(
                    "后缀格式错误",
                    "无效后缀：" + "、".join(invalid)
                    + "\n请以 . 开头，只含字母、数字或 . _ + -",
                    parent=dialog,
                )
                return
            if editing and len(exts) > 1:
                messagebox.showwarning("修改后缀", "修改时一次只能填写一个后缀。", parent=dialog)
                return
            duplicates = [
                ext for ext in exts
                if ext in self._rules and ext != old_ext
            ]
            if duplicates:
                messagebox.showerror(
                    "后缀已存在",
                    "以下后缀已存在，不允许重复添加：\n" + "、".join(duplicates),
                    parent=dialog,
                )
                return
            if editing and old_ext in self._rules:
                old_category = self._rules[old_ext]
                old_dir = self._dir_label(old_category)
                if category != old_category and self._category_service is not None:
                    count = self._category_service.suffix_file_count(old_dir, old_ext)
                    if count and not messagebox.askyesno(
                        "修改后缀",
                        f"「{old_dir}」中有 {count} 个 {old_ext} 文件，"
                        f"修改所属目录后将被移动到「{self._dir_label(category)}」。\n是否继续？",
                        parent=dialog,
                    ):
                        return
                del self._rules[old_ext]
            for ext in exts:
                self._rules[ext] = category
            self._selected_category = category
            self._filter_ext = ""
            self._filter_var.set("")
            self._filter_hint.configure(text="")
            dialog.grab_release()
            dialog.destroy()
            self._refresh_categories()
            self._refresh_suffixes()
            self._notify_changed()

        self._dialog_actions(dialog, save, row=2, colspan=2)
        self._center(dialog)
        dialog.after(50, lambda: self._focus(ext_entry))

    def _delete_suffix(self) -> None:
        ext = self._selected_suffix()
        if ext is None:
            messagebox.showinfo("删除后缀", "请先在右侧选中一个后缀。", parent=self)
            return
        dir_name = self._dir_label(self._selected_category)
        count = (
            self._category_service.suffix_file_count(dir_name, ext)
            if self._category_service is not None else 0
        )
        if count:
            confirm = messagebox.askyesno(
                "删除后缀",
                f"「{dir_name}」目录中有 {count} 个 {ext} 文件。\n"
                "删除该后缀后，这些文件将被移动到「其他」目录。\n是否继续？",
                parent=self,
            )
        else:
            confirm = messagebox.askyesno(
                "删除后缀", f"确定从「{dir_name}」中删除后缀 {ext} 吗？", parent=self
            )
        if not confirm:
            return
        self._rules.pop(ext, None)
        self._refresh_categories()
        self._refresh_suffixes()
        self._notify_changed()

    # ------------------------------------------------------------------ #
    # 辅助
    # ------------------------------------------------------------------ #
    def _dialog_actions(self, dialog, save, row: int, colspan: int = 2) -> None:
        actions = ctk.CTkFrame(dialog, fg_color="transparent")
        actions.grid(
            row=row, column=0, columnspan=colspan, sticky="ew",
            padx=ui_theme.PAD, pady=(0, ui_theme.PAD),
        )
        ui_theme.SolidButton(
            actions, text="保存", width=96, height=32, command=save,
            fg_color=ui_theme.c("ACCENT"), hover_color=ui_theme.c("ACCENT_HOVER"),
            text_color=ui_theme.c("BRAND_TEXT"), corner_radius=8,
        ).pack(side="right")
        ui_theme.SolidButton(
            actions, text="取消", width=80, height=32,
            command=lambda: (dialog.grab_release(), dialog.destroy()),
            fg_color=ui_theme.c("SURFACE_2"), hover_color=ui_theme.c("SURFACE_3"),
            text_color=ui_theme.c("TEXT"), corner_radius=8,
        ).pack(side="right", padx=(0, 8))

    def _center(self, dialog: ctk.CTkToplevel) -> None:
        dialog.update_idletasks()
        parent = self.winfo_toplevel()
        width, height = dialog.winfo_width(), dialog.winfo_height()
        x = parent.winfo_rootx() + max(0, (parent.winfo_width() - width) // 2)
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - height) // 2)
        x = min(max(0, x), max(0, dialog.winfo_screenwidth() - width))
        y = min(max(0, y), max(0, dialog.winfo_screenheight() - height))
        dialog.geometry(f"+{x}+{y}")

    @staticmethod
    def _focus(entry) -> None:
        try:
            entry.focus_set()
            entry.select_range(0, "end")
        except tk.TclError:
            pass

    def _notify_changed(self) -> None:
        if self._on_changed is not None:
            self._on_changed()
