# -*- coding: utf-8 -*-
"""QQ 群聊提示词收集器 —— 图形界面（CustomTkinter，默认暗色护眼）。

用法：
  双击 exe / python main.py      打开小窗
  python main.py --selftest      命令行自检：只打印检测到的 QQ 安装/数据目录/账号
"""
from __future__ import annotations

import ctypes
import json
import queue
import re
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
import calendar
from datetime import date
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox

import customtkinter as ctk

import engine
import updater

# ---------------------------------------------------------------- 配色（light, dark）
C_BG = ("#f1f3f6", "#131519")
C_CARD = ("#ffffff", "#1b1e24")
C_BORDER = ("#e2e6ec", "#282d36")
C_FIELD = ("#f4f6f9", "#232730")
C_FIELD_BR = ("#d5dbe4", "#343b47")
C_FG = ("#1f2329", "#e6e8ec")
C_SUB = ("#6b7280", "#8e97a5")
C_ACCENT = ("#3f7ee0", "#5b9cf5")
C_ACCENT_H = ("#356fc9", "#73acf8")
C_BTN = ("#e7eaf0", "#262b33")
C_BTN_H = ("#dce1e9", "#303643")
C_LOG = ("#f7f8fa", "#16181c")
FONT = "Microsoft YaHei UI"


def resource_path(name: str) -> str:
    """打包后取内置资源（_MEIPASS），源码运行时取脚本同目录。"""
    base = getattr(sys, "_MEIPASS", None) or str(Path(__file__).resolve().parent)
    return str(Path(base) / name)


def apply_titlebar(root: tk.Misc, dark: bool):
    """Win10/11：让系统标题栏跟着变暗/变亮（失败就算了）。"""
    try:
        root.update_idletasks()
        frame = root.wm_frame()
        hwnd = int(frame, 16) if frame else 0
        if not hwnd:
            return
        val = ctypes.c_int(1 if dark else 0)
        dwm = ctypes.windll.dwmapi
        for attr in (20, 19):  # Win11=20，旧版=19
            if dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val), ctypes.sizeof(val)) == 0:
                break
    except Exception:
        pass


def _small_btn(parent, text: str, cmd, width: int = 70):
    return ctk.CTkButton(
        parent, text=text, command=cmd, width=width, height=32, corner_radius=8,
        fg_color=C_BTN, hover_color=C_BTN_H, text_color=C_FG,
        border_width=0, font=(FONT, 12),
    )


# ---------------------------------------------------------------- 选群聊（勾选列表）
class GroupDialog(ctk.CTkToplevel):
    """群聊多选：检查框列表 + 搜索过滤。"""

    def __init__(self, parent, groups: list[dict], selected_ids: set[int]):
        super().__init__(parent)
        self.title("选择要监听的群聊")
        self.geometry("520x640")
        self.minsize(440, 520)
        self.configure(fg_color=C_BG)
        self.result = None
        self.groups = sorted(groups, key=lambda g: (g["name"], g["id"]))
        self.rows = []

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=(14, 8))
        self.search_var = tk.StringVar()
        self.search_entry = ctk.CTkEntry(
            top, textvariable=self.search_var, placeholder_text="搜索群名 / 群号…",
            height=34, corner_radius=8, fg_color=C_FIELD, border_color=C_FIELD_BR,
            border_width=1, text_color=C_FG, font=(FONT, 12),
        )
        self.search_entry.pack(side="left", fill="x", expand=True)
        self.count_lbl = ctk.CTkLabel(top, text="", font=(FONT, 12), text_color=C_SUB)
        self.count_lbl.pack(side="left", padx=(10, 0))
        self.search_var.trace_add("write", lambda *a: self._apply_filter())

        self.scroll = ctk.CTkScrollableFrame(
            self, fg_color=C_CARD, border_width=1, border_color=C_BORDER,
            corner_radius=12, scrollbar_button_color=C_BTN,
            scrollbar_button_hover_color=C_BTN_H,
        )
        self.scroll.pack(fill="both", expand=True, padx=16, pady=(0, 10))
        self.scroll.grid_columnconfigure(0, weight=1)

        for g in self.groups:
            var = tk.BooleanVar(value=(g["id"] in selected_ids))
            cb = ctk.CTkCheckBox(
                self.scroll, text=f'{g["name"]}  ({g["id"]})', variable=var,
                command=self._update_count, checkbox_width=18, checkbox_height=18,
                corner_radius=5, border_width=2, border_color=C_SUB,
                fg_color=C_ACCENT, hover_color=C_ACCENT_H, checkmark_color="#ffffff",
                text_color=C_FG, font=(FONT, 12),
            )
            hay = f'{g["name"]} {g["id"]}'.lower()
            self.rows.append((g, cb, var, hay))

        bot = ctk.CTkFrame(self, fg_color="transparent")
        bot.pack(fill="x", padx=16, pady=(0, 14))
        _small_btn(bot, "全选", self._all, 64).pack(side="left")
        _small_btn(bot, "清空", self._none, 64).pack(side="left", padx=6)
        ctk.CTkButton(
            bot, text="确定", command=self._ok, width=80, height=32, corner_radius=8,
            fg_color=C_ACCENT, hover_color=C_ACCENT_H, text_color="#ffffff", font=(FONT, 12, "bold"),
        ).pack(side="right")
        _small_btn(bot, "取消", self._cancel, 64).pack(side="right", padx=6)

        self._apply_filter()
        self.transient(parent)
        self.grab_set()
        try:
            parent.update_idletasks()
            self.geometry("+%d+%d" % (parent.winfo_rootx() + 90, parent.winfo_rooty() + 40))
        except Exception:
            pass
        self.protocol("WM_DELETE_WINDOW", self._cancel)

    def _apply_filter(self):
        q = self.search_var.get().strip().lower()
        r = 0
        for g, cb, var, hay in self.rows:
            if not q or q in hay:
                cb.grid(row=r, column=0, sticky="w", padx=10, pady=4)
                r += 1
            else:
                cb.grid_remove()
        self._update_count()

    def _update_count(self):
        n = sum(1 for _, _, v, _ in self.rows if v.get())
        self.count_lbl.configure(text=f"已选 {n} 个")

    def _all(self):
        for _, _, v, _ in self.rows:
            v.set(True)
        self._update_count()

    def _none(self):
        for _, _, v, _ in self.rows:
            v.set(False)
        self._update_count()

    def _ok(self):
        self.result = [{"id": g["id"], "name": g["name"]}
                       for g, _, v, _ in self.rows if v.get()]
        self.destroy()

    def _cancel(self):
        self.result = None
        self.destroy()


# ---------------------------------------------------------------- 起始日期日历
class DatePickerDialog(ctk.CTkToplevel):
    """小日历：选起始日期（YYYY-MM-DD）；清空=不限日期。"""

    def __init__(self, parent, current: str):
        super().__init__(parent)
        self.title("选择起始日期")
        self.configure(fg_color=C_BG)
        self.resizable(False, False)
        self.result = None
        today = date.today()
        try:
            y, m, _d = [int(x) for x in (current or "").split("-")]
            self.year, self.month = y, m
        except Exception:
            self.year, self.month = today.year, today.month
        self.selected = current or ""

        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=14, pady=(12, 6))
        _small_btn(head, "上个月", self._prev, 68).pack(side="left")
        self.title_lbl = ctk.CTkLabel(head, text="", font=(FONT, 14, "bold"), text_color=C_FG)
        self.title_lbl.pack(side="left", expand=True)
        _small_btn(head, "下个月", self._next, 68).pack(side="right")

        self.grid_frame = ctk.CTkFrame(self, fg_color="transparent")
        self.grid_frame.pack(fill="both", expand=True, padx=14)

        foot = ctk.CTkFrame(self, fg_color="transparent")
        foot.pack(fill="x", padx=14, pady=(6, 12))
        _small_btn(foot, "今天", self._today, 60).pack(side="left")
        _small_btn(foot, "清空", self._clear, 60).pack(side="left", padx=6)
        _small_btn(foot, "取消", self._cancel, 60).pack(side="right")
        ctk.CTkButton(
            foot, text="确定", command=self._ok, width=70, height=32, corner_radius=8,
            fg_color=C_ACCENT, hover_color=C_ACCENT_H, text_color="#ffffff", font=(FONT, 12, "bold"),
        ).pack(side="right", padx=(6, 0))

        self._render(current)
        self.transient(parent)
        self.grab_set()
        parent.update_idletasks()
        self.geometry("+%d+%d" % (parent.winfo_rootx() + 130, parent.winfo_rooty() + 120))
        self.protocol("WM_DELETE_WINDOW", self._cancel)

    def _render(self, current: str):
        for w in list(self.grid_frame.winfo_children()):
            w.destroy()
        self.title_lbl.configure(text=f"{self.year} 年 {self.month} 月")
        for i, wd in enumerate(("一", "二", "三", "四", "五", "六", "日")):
            ctk.CTkLabel(self.grid_frame, text=wd, font=(FONT, 11), text_color=C_SUB,
                         width=34).grid(row=0, column=i, padx=2, pady=2)
        selected = self.selected
        for r, week in enumerate(calendar.monthcalendar(self.year, self.month), start=1):
            for c, day in enumerate(week):
                if not day:
                    continue
                val = f"{self.year:04d}-{self.month:02d}-{day:02d}"
                ctk.CTkButton(
                    self.grid_frame, text=str(day), width=34, height=28, corner_radius=6,
                    fg_color=C_ACCENT if val == selected else C_BTN,
                    hover_color=C_ACCENT_H,
                    text_color="#ffffff" if val == selected else C_FG,
                    font=(FONT, 11),
                    command=lambda v=val: self._pick(v),
                ).grid(row=r, column=c, padx=2, pady=2)

    def _pick(self, val: str):
        self.selected = val
        self._render(val)

    def _prev(self):
        self.month -= 1
        if self.month < 1:
            self.month, self.year = 12, self.year - 1
        self._render("")

    def _next(self):
        self.month += 1
        if self.month > 12:
            self.month, self.year = 1, self.year + 1
        self._render("")

    def _today(self):
        t = date.today()
        self.year, self.month = t.year, t.month
        self.selected = t.strftime("%Y-%m-%d")
        self._render(self.selected)

    def _ok(self):
        self.result = self.selected or ""
        self.destroy()

    def _clear(self):
        self.result = ""
        self.destroy()

    def _cancel(self):
        self.result = None
        self.destroy()


# ---------------------------------------------------------------- 主界面
class App:
    def __init__(self, root: ctk.CTk):
        self.root = root
        self._migration_msg = ""
        try:
            migrated, msg = engine.migrate_legacy_data()
            if migrated:
                self._migration_msg = msg
        except Exception:
            pass
        self.cfg = engine.load_config()
        self.q: queue.Queue = queue.Queue()
        self.busy = False
        self.detected: dict = {}
        self.accounts: list[dict] = []
        self.current_uin = ""
        self.secret_cache: dict = {}
        self._geom_after = None
        self._geom_ready = False

        tname = self.cfg.get("theme", "dark")
        self.theme_name = tname if tname in ("dark", "light") else "dark"
        ctk.set_appearance_mode(self.theme_name)

        root.title(f"QQ 群聊提示词收集器  v{engine.APP_VERSION}")
        root.geometry(self._saved_geometry() or "780x820+80+40")
        root.minsize(720, 760)
        root.configure(fg_color=C_BG)
        try:
            root.iconbitmap(default=resource_path("icon.ico"))
        except Exception:
            pass
        root.after(80, lambda: apply_titlebar(root, self.theme_name == "dark"))
        root.after(200, self._enable_geometry_saving)

        self._build()
        try:
            ok, msg = engine.init_rules()
            if not ok:
                self._log("⚠ " + msg)
        except Exception:
            pass
        try:
            updater.cleanup_old_updates()
        except Exception:
            pass
        self._detect(initial=True)
        if self._migration_msg:
            self._log("迁移提示：" + self._migration_msg)
        root.after(100, self._poll)
        root.after(1500, self._auto_check_update)
        if not self.start_date_var.get():
            self.start_date_var.set("全部（不限）")

    # ---------------- 窗口尺寸/位置记忆 ----------------
    def _saved_geometry(self) -> str:
        g = str(self.cfg.get("window_geometry") or "")
        m = re.fullmatch(r"(\d+)x(\d+)([+-]\d+)([+-]\d+)", g)
        if not m:
            return ""
        w, h = int(m.group(1)), int(m.group(2))
        if w < 720 or h < 760 or w > 5000 or h > 5000:
            return ""
        return g

    def _enable_geometry_saving(self):
        try:
            self.root.bind("<Configure>", self._on_geometry_change)
        except Exception:
            pass
        try:
            self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        except Exception:
            pass
        self._geom_ready = True

    def _on_geometry_change(self, _event=None):
        if not self._geom_ready:
            return
        if self._geom_after:
            try:
                self.root.after_cancel(self._geom_after)
            except Exception:
                pass
        self._geom_after = self.root.after(700, self._save_geometry)

    def _save_geometry(self):
        self._geom_after = None
        try:
            g = self.root.geometry()
            if re.fullmatch(r"\d+x\d+[+-]\d+[+-]\d+", g):
                self.cfg["window_geometry"] = g
                engine.save_config(self.cfg)
        except Exception:
            pass

    def _on_close(self):
        self._save_geometry()
        try:
            self.root.destroy()
        except Exception:
            pass

    # ---------------- 构建界面 ----------------
    def _card(self, parent) -> ctk.CTkFrame:
        return ctk.CTkFrame(parent, fg_color=C_CARD, border_width=1,
                            border_color=C_BORDER, corner_radius=14)

    def _build(self):
        root = self.root
        wrap = ctk.CTkFrame(root, fg_color="transparent")
        wrap.pack(fill="both", expand=True, padx=18, pady=(16, 14))

        # ---- 顶栏 ----
        head = ctk.CTkFrame(wrap, fg_color="transparent")
        head.pack(fill="x", pady=(0, 12))
        title_box = ctk.CTkFrame(head, fg_color="transparent")
        title_box.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(title_box, text="QQ 群聊提示词收集器", font=(FONT, 20, "bold"),
                     text_color=C_FG, anchor="w").pack(anchor="w")
        ctk.CTkLabel(title_box, text="自动收集群聊里的跑图提示词 · 只读本机 QQ 数据库",
                     font=(FONT, 12), text_color=C_SUB, anchor="w").pack(anchor="w")
        head_right = ctk.CTkFrame(head, fg_color="transparent")
        head_right.pack(side="right", pady=6)
        self.update_btn = ctk.CTkButton(
            head_right, text="检查更新", command=self._on_check_update,
            width=86, height=30, corner_radius=15, fg_color="transparent",
            border_width=1, border_color=C_BORDER, hover_color=C_BTN,
            text_color=C_SUB, font=(FONT, 12),
        )
        self.update_btn.pack(side="left", padx=(0, 8))
        self.theme_btn = ctk.CTkButton(
            head_right, text=self._theme_btn_text(), command=self._toggle_theme,
            width=92, height=30, corner_radius=15, fg_color="transparent",
            border_width=1, border_color=C_BORDER, hover_color=C_BTN,
            text_color=C_SUB, font=(FONT, 12),
        )
        self.theme_btn.pack(side="left")

        # ---- 变量 ----
        self.data_var = tk.StringVar()
        self.account_disp = tk.StringVar()
        self.output_var = tk.StringVar()
        self.status_var = tk.StringVar(value="就绪")
        self.groups_var = tk.StringVar(value="未选择")
        self.info_var = tk.StringVar(value="")
        self.snapshot_var = tk.StringVar(value="快照：读取中…")
        self.start_date_var = tk.StringVar(value=self.cfg.get("scan_start_date", ""))
        self.data_var.trace_add("write", lambda *a: self._save_simple("data_root", self.data_var.get().strip()))
        self.output_var.trace_add("write", lambda *a: self._save_simple("output_dir", self.output_var.get().strip()))

        # ---- 卡片 1：QQ 数据 ----
        c1 = self._card(wrap)
        c1.pack(fill="x", pady=(0, 10))
        c1.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(c1, text="QQ 数据", font=(FONT, 13, "bold"),
                     text_color=C_FG).grid(row=0, column=0, columnspan=3, sticky="w",
                                           padx=14, pady=(10, 2))

        ctk.CTkLabel(c1, text="数据目录", font=(FONT, 12), text_color=C_SUB).grid(
            row=1, column=0, sticky="w", padx=(14, 8), pady=6)
        self.entry_data = ctk.CTkEntry(
            c1, textvariable=self.data_var, height=34, corner_radius=8,
            fg_color=C_FIELD, border_color=C_FIELD_BR, border_width=1,
            text_color=C_FG, font=(FONT, 12),
        )
        self.entry_data.grid(row=1, column=1, sticky="ew", pady=6)
        _small_btn(c1, "选择", self._pick_data, 64).grid(row=1, column=2, padx=(8, 14), pady=6)

        ctk.CTkLabel(c1, text="QQ 号", font=(FONT, 12), text_color=C_SUB).grid(
            row=2, column=0, sticky="w", padx=(14, 8), pady=6)
        self.acct_combo = ctk.CTkComboBox(
            c1, variable=self.account_disp, values=[""], state="readonly",
            command=self._on_account, height=34, corner_radius=8,
            fg_color=C_FIELD, border_color=C_FIELD_BR, border_width=1,
            button_color=C_BTN, button_hover_color=C_BTN_H,
            text_color=C_FG, dropdown_fg_color=C_FIELD, dropdown_hover_color=C_BTN,
            dropdown_text_color=C_FG, font=(FONT, 12),
        )
        self.acct_combo.grid(row=2, column=1, sticky="ew", pady=6)
        _small_btn(c1, "重新检测", self._redetect, 76).grid(
            row=2, column=2, padx=(8, 14), pady=6)

        self.info_lbl = ctk.CTkLabel(c1, textvariable=self.info_var, font=(FONT, 11),
                                     text_color=C_SUB, anchor="w", justify="left")
        self.info_lbl.grid(row=3, column=0, columnspan=3, sticky="w", padx=14, pady=(0, 10))

        # ---- 卡片 2：输出与群聊 ----
        c2 = self._card(wrap)
        c2.pack(fill="x", pady=(0, 10))
        c2.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(c2, text="输出与群聊", font=(FONT, 13, "bold"),
                     text_color=C_FG).grid(row=0, column=0, columnspan=3, sticky="w",
                                           padx=14, pady=(10, 2))

        ctk.CTkLabel(c2, text="输出目录", font=(FONT, 12), text_color=C_SUB).grid(
            row=1, column=0, sticky="w", padx=(14, 8), pady=6)
        self.entry_out = ctk.CTkEntry(
            c2, textvariable=self.output_var, height=34, corner_radius=8,
            fg_color=C_FIELD, border_color=C_FIELD_BR, border_width=1,
            text_color=C_FG, font=(FONT, 12),
        )
        self.entry_out.grid(row=1, column=1, sticky="ew", pady=6)
        _small_btn(c2, "选择", self._pick_out, 64).grid(row=1, column=2, padx=(8, 14), pady=6)

        ctk.CTkLabel(c2, text="监听群聊", font=(FONT, 12), text_color=C_SUB).grid(
            row=2, column=0, sticky="w", padx=(14, 8), pady=6)
        ctk.CTkLabel(c2, textvariable=self.groups_var, font=(FONT, 12),
                     text_color=C_FG, anchor="w").grid(row=2, column=1, sticky="w", pady=6)
        _small_btn(c2, "选择群聊…", self._on_pick_groups, 84).grid(
            row=2, column=2, padx=(8, 14), pady=6)

        ctk.CTkLabel(c2, text="起始日期", font=(FONT, 12), text_color=C_SUB).grid(
            row=3, column=0, sticky="w", padx=(14, 8), pady=6)
        ctk.CTkLabel(c2, textvariable=self.start_date_var, font=(FONT, 12),
                     text_color=C_FG, anchor="w").grid(row=3, column=1, sticky="w", pady=6)
        _small_btn(c2, "选择…", self._on_pick_start_date, 64).grid(
            row=3, column=2, padx=(8, 14), pady=6)

        ctk.CTkLabel(c2, text="输出格式", font=(FONT, 12), text_color=C_SUB).grid(
            row=4, column=0, sticky="w", padx=(14, 8), pady=(4, 10))
        fmt_row = ctk.CTkFrame(c2, fg_color="transparent")
        fmt_row.grid(row=4, column=1, columnspan=2, sticky="w", pady=(4, 10))
        saved_fmts = self.cfg.get("formats", engine.DEFAULT_FORMATS)
        if "formats" not in self.cfg:
            self.cfg["formats"] = list(saved_fmts)
            engine.save_config(self.cfg)
        self.fmt_vars: dict[str, tk.BooleanVar] = {}
        for name in engine.SUPPORTED_FORMATS:
            v = tk.BooleanVar(value=(name in saved_fmts))
            self.fmt_vars[name] = v
            v.trace_add("write", lambda *a, n=name: self._save_formats())
            ctk.CTkCheckBox(
                fmt_row, text=name, variable=v, checkbox_width=17, checkbox_height=17,
                corner_radius=4, border_width=2, border_color=C_SUB,
                fg_color=C_ACCENT, hover_color=C_ACCENT_H, checkmark_color="#ffffff",
                text_color=C_FG, font=(FONT, 12),
            ).pack(side="left", padx=(0, 10))

        # ---- 操作行 ----
        act = ctk.CTkFrame(wrap, fg_color="transparent")
        act.pack(fill="x", pady=(2, 10))
        self.start_btn = ctk.CTkButton(
            act, text="开始运行", command=self._on_start, width=170, height=42,
            corner_radius=12, fg_color=C_ACCENT, hover_color=C_ACCENT_H,
            text_color="#ffffff", font=(FONT, 15, "bold"),
        )
        self.start_btn.pack(side="left")
        ctk.CTkLabel(act, textvariable=self.status_var, font=(FONT, 12),
                     text_color=C_SUB).pack(side="left", padx=14)

        # ---- 日志 ----
        self.log = ctk.CTkTextbox(
            wrap, height=190, corner_radius=12, fg_color=C_LOG, text_color=C_FG,
            border_width=1, border_color=C_BORDER, font=(FONT, 11),
            scrollbar_button_color=C_BTN, scrollbar_button_hover_color=C_BTN_H,
        )
        self.log.pack(fill="both", expand=True)
        self.log.configure(state="disabled")

        # ---- 底部：快照信息 + 规则入口 ----
        foot = ctk.CTkFrame(wrap, fg_color="transparent")
        foot.pack(fill="x", pady=(8, 0))
        foot.grid_columnconfigure(0, weight=1)
        self.snapshot_lbl = ctk.CTkLabel(
            foot, textvariable=self.snapshot_var, font=(FONT, 10),
            text_color=C_SUB, anchor="w", justify="left", wraplength=470,
        )
        self.snapshot_lbl.grid(row=0, column=0, sticky="w")
        right = ctk.CTkFrame(foot, fg_color="transparent")
        right.grid(row=0, column=1, sticky="e")
        _small_btn(right, "规则说明", self._open_rules_doc, 78).pack(side="right", padx=(6, 0))
        _small_btn(right, "编辑规则", self._open_rules, 78).pack(side="right", padx=(6, 0))
        _small_btn(right, "删除快照", self._on_delete_snapshot, 82).pack(side="right")

        if self.cfg.get("output_dir"):
            self.output_var.set(self.cfg["output_dir"])
        self._refresh_snapshot_info()

    # ---------------- 主题 ----------------
    def _theme_btn_text(self) -> str:
        return "浅色模式" if self.theme_name == "dark" else "暗色模式"

    def _toggle_theme(self):
        self.theme_name = "light" if self.theme_name == "dark" else "dark"
        ctk.set_appearance_mode(self.theme_name)
        self.theme_btn.configure(text=self._theme_btn_text())
        apply_titlebar(self.root, self.theme_name == "dark")
        self.cfg["theme"] = self.theme_name
        engine.save_config(self.cfg)

    # ---------------- 日志（主线程） ----------------
    def _log(self, s: str):
        try:
            self.log.configure(state="normal")
            self.log.insert("end", s.rstrip() + "\n")
            self.log.see("end")
            self.log.configure(state="disabled")
        except Exception:
            pass

    def _set_busy(self, busy: bool):
        self.busy = busy
        try:
            self.start_btn.configure(state="disabled" if busy else "normal")
        except Exception:
            pass

    # ---------------- 自动更新 ----------------
    def _auto_check_update(self):
        """启动时静默查一次；发现新版本再弹窗。"""
        def work():
            try:
                info = updater.check_update(engine.APP_VERSION)
            except Exception:
                return
            if info.get("available"):
                self.q.put(("update_available", info))
            elif info.get("error") and "还没有发布版本" not in info["error"]:
                self.q.put(("log", "检查更新：" + info["error"]))
        threading.Thread(target=work, daemon=True).start()

    def _on_check_update(self):
        self._log("正在检查更新…")
        def work():
            try:
                info = updater.check_update(engine.APP_VERSION)
                self.q.put(("update_checked", info))
            except Exception as exc:
                self.q.put(("error", f"检查更新出错：{exc}"))
        threading.Thread(target=work, daemon=True).start()

    def _show_update_dialog(self, info: dict):
        try:
            latest = info.get("latest") or ""
            notes = (info.get("notes") or "").strip() or "（无更新说明）"
            if not getattr(sys, "frozen", False):
                self._log(f"发现新版本 {latest}（源码运行，不自动替换）；发布页：{info.get('html_url')}")
                return
            ans = messagebox.askyesnocancel(
                "发现新版本",
                f"当前版本：v{engine.APP_VERSION}\n最新版本：{latest}\n\n"
                f"更新说明：\n{notes[:400]}\n\n"
                "是：立即下载并更新\n否：打开发布页\n取消：稍后再说",
            )
            if ans is True:
                self._start_download_update(info)
            elif ans is False:
                webbrowser.open(info.get("html_url") or f"https://github.com/{updater.REPO}/releases/latest")
        except Exception as exc:
            self._log(f"更新提示失败：{exc}")

    def _start_download_update(self, info: dict):
        url = info.get("asset_url") or ""
        if not url:
            messagebox.showwarning("提示", "该版本没有可下载的 zip 安装包，已打开发布页。")
            webbrowser.open(info.get("html_url") or f"https://github.com/{updater.REPO}/releases/latest")
            return
        self._set_busy(True)
        self.status_var.set("正在下载更新…")
        def work():
            try:
                tmp = updater.temp_update_dir()
                def prog(n):
                    self.q.put(("status", f"正在下载更新… {n // (1024 * 1024)} MB"))
                zpath = updater.download_update(url, tmp, on_progress=prog)
                bat = updater.apply_update(zpath, on_log=lambda m: self.q.put(("log", m)))
                self.q.put(("update_ready", bat))
            except Exception as exc:
                self.q.put(("error", f"更新失败：{exc}"))
            finally:
                self.q.put(("finished", None))
        threading.Thread(target=work, daemon=True).start()

    # ---------------- 快照信息 ----------------
    def _fmt_mb(self, size: int) -> str:
        if size <= 0:
            return "0 MB"
        mb = size / (1024 * 1024)
        if mb >= 1024:
            return f"{mb / 1024:.2f} GB"
        return f"{mb:.1f} MB"

    def _refresh_snapshot_info(self):
        try:
            stats = engine.snapshot_stats()
            main = engine.snapshot_files()["nt_msg_plain.db"]
            total = sum(s for _, _, s in stats)
            parts = [f"快照 {self._fmt_mb(total)}"]
            for name, _p, size in stats:
                if size:
                    parts.append(f"{name} {self._fmt_mb(size)}")
            text = " ｜ ".join(parts) + f"\n路径：{main.parent}"
            self.snapshot_var.set(text)
        except Exception as exc:
            self.snapshot_var.set(f"快照：读取失败（{exc}）")

    def _on_delete_snapshot(self):
        if self.busy:
            messagebox.showwarning("提示", "程序正在运行，结束后再删除快照。")
            return
        stats = engine.snapshot_stats()
        total = sum(s for _, _, s in stats)
        if total <= 0:
            messagebox.showinfo("提示", "当前没有可删除的快照文件。")
            self._refresh_snapshot_info()
            return
        ok = messagebox.askyesno(
            "删除快照",
            f"将删除本程序生成的明文快照（共 {self._fmt_mb(total)}）：\n"
            f"{engine.snapshot_files()['nt_msg_plain.db'].parent}\n\n"
            "删除后不影响已生成的 md / 归档；\n"
            "下次点「开始运行」会重新解密生成（约 15~30 秒）。\n\n"
            "确认删除吗？",
        )
        if not ok:
            return
        deleted, errors = engine.delete_snapshots()
        self._refresh_snapshot_info()
        if errors:
            messagebox.showwarning("删除完成（有失败项）", "\n".join(errors[:6]))
        else:
            messagebox.showinfo("已删除", f"已删除 {len(deleted)} 个快照文件。")
        self._log(f"删除快照：成功 {len(deleted)} 项，失败 {len(errors)} 项")

    def _open_rules(self):
        try:
            engine.init_rules()
            subprocess.Popen(["notepad.exe", str(engine.rules_path())])
        except Exception as exc:
            messagebox.showwarning("提示", f"打开规则文件失败：{exc}")

    def _open_rules_doc(self):
        try:
            engine.init_rules()
            subprocess.Popen(["notepad.exe", str(engine.rules_doc_path())])
        except Exception as exc:
            messagebox.showwarning("提示", f"打开规则说明失败：{exc}")

    # ---------------- 检测 ----------------
    def _redetect(self):
        self._detect(initial=False)

    def _detect(self, initial: bool = False):
        try:
            self.detected = engine.detect_all()
        except Exception:
            self.detected = {"install_dir": None, "wrapper": None, "version": None, "data_roots": []}
        d = self.detected
        cur = self.data_var.get().strip() or self.cfg.get("data_root", "")
        if not engine.is_data_root(cur):
            roots = d.get("data_roots") or []
            cur = roots[0] if roots else ""
        self.data_var.set(cur)

        if d.get("install_dir"):
            v = f"（版本 {d['version']}）" if d.get("version") else ""
            self.info_var.set(f"已检测到 QQ：{d['install_dir']}{v}")
        else:
            self.info_var.set("未检测到正在运行的 QQ —— 请先打开 QQ，或手动选择数据目录")

        self._refresh_accounts(prefer=self.cfg.get("account", ""))
        self.cfg["data_root"] = cur
        engine.save_config(self.cfg)
        self._log(("已就绪：" if initial else "检测完成：") + self.info_var.get())

    def _refresh_accounts(self, prefer: str | None = None):
        root = self.data_var.get().strip()
        self.accounts = engine.list_accounts(root) if root else []
        vals = [
            f'{a["uin"]}   （最近消息 {time.strftime("%m-%d %H:%M", time.localtime(a["db_mtime"]))}）'
            for a in self.accounts
        ]
        if not self.accounts:
            self.acct_combo.configure(values=[""])
            self.acct_combo.set("")
            self.current_uin = ""
            self._update_groups_label()
            return
        self.acct_combo.configure(values=vals)
        want = prefer or self.current_uin
        idx = 0
        for i, a in enumerate(self.accounts):
            if a["uin"] == want:
                idx = i
                break
        self.acct_combo.set(vals[idx])
        self.current_uin = self.accounts[idx]["uin"]
        if self.cfg.get("account") != self.current_uin:
            self.cfg["account"] = self.current_uin
            engine.save_config(self.cfg)
        self._update_groups_label()

    def _save_formats(self):
        try:
            fmts = [k for k, v in self.fmt_vars.items() if v.get()]
            self.cfg["formats"] = fmts
            engine.save_config(self.cfg)
        except Exception:
            pass

    def _save_simple(self, key: str, value: str):
        try:
            self.cfg[key] = value
            engine.save_config(self.cfg)
        except Exception:
            pass

    def _on_account(self, value: str):
        self.current_uin = (value or "").strip().split()[0] if value else ""
        self.cfg["account"] = self.current_uin
        engine.save_config(self.cfg)
        self._update_groups_label()

    def _update_groups_label(self):
        gs = self.cfg.get("groups_by_account", {}).get(self.current_uin, [])
        if gs:
            names = "、".join(g.get("name", str(g.get("id"))) for g in gs[:3])
            if len(gs) > 3:
                names += "…"
            self.groups_var.set(f"已选 {len(gs)} 个群：{names}")
        else:
            self.groups_var.set("未选择（首次运行会弹出勾选）")

    # ---------------- 按钮 ----------------
    def _pick_data(self):
        d = filedialog.askdirectory(title="选择 QQ 数据目录（Tencent Files）")
        if not d:
            return
        if not engine.is_data_root(d):
            messagebox.showwarning(
                "提示", "这个目录里没有找到 <QQ号>\\nt_qq\\nt_db\\nt_msg.db。\n请选到 Tencent Files 这一层。"
            )
            return
        self.data_var.set(d)
        self.cfg["data_root"] = d
        self._refresh_accounts()
        engine.save_config(self.cfg)

    def _pick_out(self):
        d = filedialog.askdirectory(title="选择输出目录")
        if d:
            self.output_var.set(d)
            self.cfg["output_dir"] = d
            engine.save_config(self.cfg)

    def _on_pick_start_date(self):
        dlg = DatePickerDialog(self.root, self.start_date_var.get())
        self.root.wait_window(dlg)
        if dlg.result is None:
            return
        val = dlg.result
        self.start_date_var.set(val or "全部（不限）")
        self.cfg["scan_start_date"] = val
        self.cfg["scan_start_reset"] = True
        engine.save_config(self.cfg)
        if val:
            self._log(f"起始日期已设为 {val}；下次运行会重置断点并从该日期扫起")
        else:
            self._log("已清除起始日期；下次运行会重置断点并扫描全部历史")

    def _on_pick_groups(self):
        if self.busy:
            return
        data = self.data_var.get().strip()
        uin = self.current_uin
        if not data or not engine.is_data_root(data):
            messagebox.showwarning("提示", "请先选择正确的 QQ 数据目录。")
            return
        if not uin:
            messagebox.showwarning("提示", "没有可用的 QQ 号。")
            return
        self._set_busy(True)
        self.status_var.set("正在读取群列表…")
        threading.Thread(target=self._worker_pick_groups, args=(data, uin), daemon=True).start()

    def _on_start(self):
        if self.busy:
            return
        data = self.data_var.get().strip()
        uin = self.current_uin
        if not data or not engine.is_data_root(data):
            messagebox.showwarning("提示", "请先选择正确的 QQ 数据目录。")
            return
        if not uin:
            messagebox.showwarning("提示", "没有选中 QQ 号。")
            return
        out = self.output_var.get().strip()
        if not out:
            out = filedialog.askdirectory(title="选择输出目录")
            if not out:
                return
            self.output_var.set(out)
        fmts = [k for k, v in self.fmt_vars.items() if v.get()]
        if not fmts:
            messagebox.showwarning("提示", "至少勾选一种输出格式（比如 md）。")
            return
        self.cfg["account"] = uin
        self.cfg["output_dir"] = out
        self.cfg["formats"] = fmts
        engine.save_config(self.cfg)
        self._set_busy(True)
        self.status_var.set("准备运行…")
        threading.Thread(target=self._worker_run, args=(data, uin, out, fmts), daemon=True).start()

    # ---------------- worker ----------------
    def _post(self, kind: str, payload=None):
        self.q.put((kind, payload))

    def _ensure_key(self, data_root: str, uin: str, db_path: str, wrapper: str) -> bytes:
        ck = (data_root, uin)
        sec = self.secret_cache.get(ck)
        if sec and engine.validate_key(db_path, sec):
            return sec
        self.secret_cache.pop(ck, None)
        self._post("log", "正在获取数据库口令（请保持 QQ 已登录）…")
        key = engine.grab_key(
            wrapper, db_path, timeout=90, on_log=lambda m: self._post("log", m)
        )
        self.secret_cache[ck] = key
        return key

    def _ask_groups(self, groups: list[dict], selected_ids: set[int]):
        holder = {"evt": threading.Event(), "result": None}
        self.q.put(("ask_groups", (groups, set(selected_ids), holder)))
        holder["evt"].wait()
        return holder["result"]

    def _worker_pick_groups(self, data: str, uin: str):
        try:
            det = engine.detect_all()
            if not det.get("wrapper"):
                raise engine.EngineError("未找到可用的 QQ（需要 QQ 正在运行且已登录）。")
            acct = next((a for a in engine.list_accounts(data) if a["uin"] == uin), None)
            if not acct:
                raise engine.EngineError("找不到该账号的数据库。")
            key = self._ensure_key(data, uin, acct["db"], det["wrapper"])
            self._post("status", "正在读取群列表…")
            groups = engine.load_group_list(acct, key, engine.work_dir())
            cur_ids = {g["id"] for g in self.cfg.get("groups_by_account", {}).get(uin, [])}
            ans = self._ask_groups(groups, cur_ids)
            if ans is not None:
                self.cfg.setdefault("groups_by_account", {})[uin] = ans
                engine.save_config(self.cfg)
                self._post("groups_updated")
                self._post("log", f"已保存 {len(ans)} 个群。")
        except engine.EngineError as exc:
            self._post("error", str(exc))
        except Exception:
            self._post("error", traceback.format_exc())
        finally:
            self._post("finished")

    def _worker_run(self, data: str, uin: str, out: str, fmts: list[str]):
        try:
            ok, msg = engine.init_rules()
            self._post("log", ("规则：" + msg) if ok else ("⚠ " + msg))
            det = engine.detect_all()
            if not det.get("wrapper"):
                raise engine.EngineError(
                    "未找到可用的 QQ（需要 QQ 正在运行且已登录）。请确认后重试。"
                )
            acct = next((a for a in engine.list_accounts(data) if a["uin"] == uin), None)
            if not acct:
                raise engine.EngineError("找不到该账号的数据库。")

            key = self._ensure_key(data, uin, acct["db"], det["wrapper"])

            groups = self.cfg.get("groups_by_account", {}).get(uin) or []
            if not groups:
                self._post("status", "请选择要监听的群聊")
                allg = engine.load_group_list(acct, key, engine.work_dir())
                ans = self._ask_groups(allg, set())
                if ans is None:
                    self._post("status", "已取消")
                    return
                if not ans:
                    raise engine.EngineError("没有选择任何群聊。")
                groups = ans
                self.cfg.setdefault("groups_by_account", {})[uin] = groups
                engine.save_config(self.cfg)
                self._post("groups_updated")

            wd = engine.work_dir()
            wd.mkdir(parents=True, exist_ok=True)
            plain = wd / "nt_msg_plain.db"
            gout = wd / "group_info_plain.db"

            start_date = self.cfg.get("scan_start_date", "")
            min_ts = None
            if start_date:
                try:
                    min_ts = int(time.mktime(time.strptime(start_date, "%Y-%m-%d")))
                except ValueError:
                    min_ts = None
            if self.cfg.get("scan_start_reset"):
                engine.reset_scan_progress(uin)
                self.cfg["scan_start_reset"] = False
                engine.save_config(self.cfg)

            stats = None
            last_err = None
            for attempt in range(3):
                if attempt == 0:
                    self._post("status", "正在解密消息数据库（约 15~30 秒）…")
                else:
                    self._post("status", f"快照不完整，正在重新解密（第 {attempt + 1} 次）…")
                engine.decrypt_to(acct["db"], str(plain), key)
                try:
                    engine.load_group_list(acct, key, wd)  # 刷新群信息/昵称表
                except Exception:
                    pass
                self._post("status", "正在扫描新消息…")
                try:
                    stats = engine.scan_plain_db(
                        plain, gout, acct, groups, Path(out),
                        on_log=lambda m: self._post("log", m), formats=fmts, min_ts=min_ts,
                    )
                    break
                except engine.ScanDatabaseError as exc:
                    last_err = exc
                    self._post("log", f"快照校验失败：{exc}；可能 QQ 正在写入数据库，重新解密再试…")
                    time.sleep(1.5)
            if stats is None:
                raise engine.EngineError(
                    f"连续 3 次解密出的快照都不完整：{last_err}\n"
                    "QQ 可能正在频繁写入数据库，请稍等片刻再点一次运行。"
                )
            self._post("done", stats)
            self._post("snapshot_refresh", None)
        except engine.EngineError as exc:
            self._post("error", str(exc))
        except Exception:
            self._post("error", traceback.format_exc())
        finally:
            self._post("finished")

    # ---------------- 队列 ----------------
    def _poll(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self._log(str(payload))
                elif kind == "status":
                    self.status_var.set(str(payload))
                elif kind == "done":
                    self._on_done(payload)
                elif kind == "error":
                    self._on_error(payload)
                elif kind == "groups_updated":
                    self._update_groups_label()
                elif kind == "snapshot_refresh":
                    self._refresh_snapshot_info()
                elif kind == "update_available":
                    self._show_update_dialog(payload)
                elif kind == "update_checked":
                    info = payload
                    if info.get("available"):
                        self._show_update_dialog(info)
                    elif info.get("error"):
                        self._log("检查更新：" + info["error"])
                    else:
                        self._log(f"已是最新版本（v{engine.APP_VERSION}）")
                elif kind == "update_ready":
                    bat = payload
                    messagebox.showinfo("更新已下载", "新版本已下载完成。程序将退出并在后台完成替换，随后自动重启。")
                    try:
                        updater.start_apply(bat)
                    except Exception as exc:
                        self._log(f"启动更新脚本失败：{exc}")
                        messagebox.showwarning("提示", f"启动更新脚本失败：{exc}")
                    try:
                        self._save_geometry()
                        self.root.destroy()
                    except Exception:
                        pass
                    return
                elif kind == "ask_groups":
                    groups, sel, holder = payload
                    try:
                        dlg = GroupDialog(self.root, groups, sel)
                        self.root.wait_window(dlg)
                        holder["result"] = dlg.result
                    except Exception:
                        holder["result"] = None
                    holder["evt"].set()
                elif kind == "finished":
                    self._set_busy(False)
        except queue.Empty:
            pass
        try:
            self.root.after(100, self._poll)
        except Exception:
            pass

    def _on_done(self, stats: dict):
        lines = [
            "完成！",
            f"扫描消息：{stats.get('scanned', 0)} 行",
            f"新增提示词：{stats.get('new', 0)} 条",
        ]
        if stats.get("days"):
            lines.append("涉及日期：" + "、".join(stats["days"]))
        msg = "\n".join(lines)
        self._log(msg.replace("\n", " ｜ "))
        self.status_var.set(f"完成：新增 {stats.get('new', 0)} 条")
        messagebox.showinfo("运行完成", msg)

    def _on_error(self, text: str):
        self._log("错误：" + str(text))
        self.status_var.set("出错")
        messagebox.showerror("出错了", str(text))


def main():
    if "--selftest" in sys.argv:
        detect = engine.detect_all()
        info = {"detect": detect, "data_roots": []}
        for r in detect.get("data_roots", []):
            accts = [{k: a[k] for k in ("uin", "db_mtime", "db_size")}
                     for a in engine.list_accounts(r)]
            info["data_roots"].append({"root": r, "accounts": accts})
        try:
            import frida
            import cryptography
            info["frida"] = frida.__version__
            info["cryptography"] = cryptography.__version__
        except Exception as exc:
            info["dep_error"] = repr(exc)
        text = json.dumps(info, ensure_ascii=False, indent=2)
        print(text)
        try:
            import tempfile
            p = Path(tempfile.gettempdir()) / "qqcollector_selftest.txt"
            p.write_text(text, encoding="utf-8")
            print("written:", p)
        except Exception:
            pass
        return

    cfg = engine.load_config()
    tname = cfg.get("theme", "dark")
    ctk.set_appearance_mode(tname if tname in ("dark", "light") else "dark")
    root = ctk.CTk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
