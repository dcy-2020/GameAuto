"""GameAuto GUI - CustomTkinter 图形界面"""
import os
import sys
import json
import threading
import queue
import copy
import gc
from pathlib import Path
import customtkinter as ctk
from tkinter import filedialog, messagebox

from gameauto.ai_providers import EFFORT_DEFAULTS, EFFORTS, PRESETS

# ===== 全局字体配置 =====
# 引入现代化无衬线字体，增强秩序感
FONT_FAMILY = "Microsoft YaHei UI"
FONT_DEFAULT = (FONT_FAMILY, 13)
FONT_BOLD = (FONT_FAMILY, 13, "bold")
FONT_TITLE = (FONT_FAMILY, 16, "bold")
FONT_SMALL = (FONT_FAMILY, 11)
FONT_CODE = ("Consolas", 12)  # 日志区域使用等宽字体

# ===== 圆角 & 间距标准 =====
CORNER_SMALL  = 4
CORNER_MEDIUM = 6
CORNER_LARGE  = 10

# ===== 主题系统 =====
THEMES = {
    "暗夜绿": {
        "appearance": "dark",
        "ctk_theme":  "green",
        "bg":        "#0d1117",
        "fg":        "#161b22",
        "accent":    "#21262d",
        "highlight": "#3fb950",
        "success":   "#3fb950",
        "warning":   "#d29922",
        "error":     "#f85149",
        "info":      "#58a6ff",
        "text":      "#c9d1d9",
        "text_dim":  "#8b949e",
        "border":    "#30363d",
        "log_bg":    "#090c10",
    },
    "深海蓝": {
        "appearance": "dark",
        "ctk_theme":  "blue",
        "bg":        "#0a0e27",
        "fg":        "#151b3a",
        "accent":    "#1a2250",
        "highlight": "#5b9cf5",
        "success":   "#3fb950",
        "warning":   "#d4a843",
        "error":     "#f85149",
        "info":      "#79b8ff",
        "text":      "#e2e8f0",
        "text_dim":  "#a0aec0",
        "border":    "#2a3560",
        "log_bg":    "#050714",
    },
    "碳素灰": {
        "appearance": "dark",
        "ctk_theme":  "dark-blue",
        "bg":        "#1a1b1e",
        "fg":        "#25262b",
        "accent":    "#2c2e33",
        "highlight": "#9ca3b4",
        "success":   "#4ec9a0",
        "warning":   "#e6ca62",
        "error":     "#fa5252",
        "info":      "#79b8ff",
        "text":      "#c1c2c5",
        "text_dim":  "#8a8d93",
        "border":    "#373a40",
        "log_bg":    "#141517",
    },
    "日落橙": {
        "appearance": "dark",
        "ctk_theme":  "green",
        "bg":        "#1c1410",
        "fg":        "#2d2218",
        "accent":    "#3a2c20",
        "highlight": "#e88a20",
        "success":   "#4ec9a0",
        "warning":   "#fbbf24",
        "error":     "#ef4444",
        "info":      "#79b8ff",
        "text":      "#d4c5b9",
        "text_dim":  "#9e8e7e",
        "border":    "#3d3028",
        "log_bg":    "#120d0a",
    },
    "极光白": {
        "appearance": "light",
        "ctk_theme":  "green",
        "bg":        "#dde2e8",
        "fg":        "#ffffff",
        "accent":    "#b8c4ce",
        "highlight": "#1a7f37",
        "success":   "#1a7f37",
        "warning":   "#9a6700",
        "error":     "#cf222e",
        "info":      "#0969da",
        "text":      "#1f2328",
        "text_dim":  "#545d68",
        "border":    "#9aa5b4",
        "log_bg":    "#f0f2f5",
    },
}

# 当前激活的主题配色（运行时动态切换）
_current_theme_name = "暗夜绿"
COLORS = dict(THEMES[_current_theme_name])

LOG_LEVEL_COLORS = {
    "INFO":    COLORS["text"],
    "WARN":    COLORS["warning"],
    "ERROR":   COLORS["error"],
    "SUCCESS": COLORS["success"],
}


def _darker(hex_color: str, factor: float = 0.8) -> str:
    """返回 hex 颜色的暗色变体，用于 hover 状态"""
    r, g, b = int(hex_color[1:3], 16), int(hex_color[3:5], 16), int(hex_color[5:7], 16)
    r, g, b = int(r * factor), int(g * factor), int(b * factor)
    return f"#{r:02x}{g:02x}{b:02x}"


def _lighter(hex_color: str, factor: float = 1.25) -> str:
    """返回 hex 颜色的亮色变体，用于亮色主题 hover 反馈"""
    r, g, b = int(hex_color[1:3], 16), int(hex_color[3:5], 16), int(hex_color[5:7], 16)
    r, g, b = min(255, int(r * factor)), min(255, int(g * factor)), min(255, int(b * factor))
    return f"#{r:02x}{g:02x}{b:02x}"


def _is_light(hex_color: str) -> bool:
    """判断颜色是否为背景偏亮（> 0.5 相对亮度）"""
    r, g, b = int(hex_color[1:3], 16), int(hex_color[3:5], 16), int(hex_color[5:7], 16)
    return (0.299 * r + 0.587 * g + 0.114 * b) > 128


class LogViewer(ctk.CTkFrame):
    """实时日志查看器 - 彩色分级显示"""

    def __init__(self, master, max_lines=3000, **kwargs):
        super().__init__(master, **kwargs)
        self.max_lines = max_lines

        self.textbox = ctk.CTkTextbox(
            self,
            fg_color=COLORS.get("log_bg", COLORS["bg"]),
            text_color=COLORS["text"],
            font=ctk.CTkFont(*FONT_CODE),
            corner_radius=CORNER_MEDIUM,
            border_width=1,
            border_color=COLORS["border"]
        )
        self.textbox.pack(fill="both", expand=True, padx=2, pady=2)

        # 自定义滚动条颜色，与主题一致
        scrollbar_color = COLORS["border"]
        scrollbar_hover = COLORS["highlight"]
        self.textbox.configure(scrollbar_button_color=scrollbar_color, scrollbar_button_hover_color=scrollbar_hover)

        self.textbox.tag_config("INFO", foreground=LOG_LEVEL_COLORS["INFO"])
        self.textbox.tag_config("WARN", foreground=LOG_LEVEL_COLORS["WARN"])
        self.textbox.tag_config("ERROR", foreground=LOG_LEVEL_COLORS["ERROR"])
        self.textbox.tag_config("SUCCESS", foreground=LOG_LEVEL_COLORS["SUCCESS"])

        self._line_count = 0

    def append(self, message: str, level: str = "INFO"):
        self.textbox.configure(state="normal")
        tag = level if level in LOG_LEVEL_COLORS else "INFO"
        self.textbox.insert("end", message + "\n", tag)
        self._line_count += 1
        actual_lines = int(self.textbox.index("end-1c").split(".")[0])
        if actual_lines > self.max_lines:
            self.textbox.delete("1.0", f"{actual_lines - self.max_lines + 1}.0")
            self._line_count = self.max_lines
        self.textbox.configure(state="disabled")
        self.textbox.see("end")

    def clear(self):
        self.textbox.configure(state="normal")
        self.textbox.delete("1.0", "end")
        self._line_count = 0
        self.textbox.configure(state="disabled")


class StringListEditor(ctk.CTkFrame):
    """字符串列表编辑器 - 可增删"""

    def __init__(self, master, **kwargs):
        super().__init__(master, **kwargs)
        self._items = []
        self._entries = []
        self._item_frames = []

        self.grid_columnconfigure(0, weight=1)

        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.grid(row=0, column=0, sticky="ew", padx=0, pady=(0, 6))

        ctk.CTkButton(
            btn_row, text="+ 添加项目", width=80, height=28,
            font=ctk.CTkFont(*FONT_DEFAULT), corner_radius=CORNER_SMALL,
            fg_color=COLORS["accent"], hover_color=COLORS["border"], text_color=COLORS["text"],
            command=self._add_item,
        ).pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            btn_row, text="清空列表", width=70, height=28,
            font=ctk.CTkFont(*FONT_DEFAULT), corner_radius=CORNER_SMALL,
            fg_color="transparent", border_width=1, border_color=COLORS["border"], text_color=COLORS["text_dim"],
            hover_color=COLORS["accent"],
            command=self.clear,
        ).pack(side="left")

        self._scroll_frame = ctk.CTkScrollableFrame(self, fg_color=COLORS["bg"], height=100, corner_radius=CORNER_MEDIUM,
                                                     scrollbar_fg_color=COLORS["border"], scrollbar_button_hover_color=COLORS["highlight"])
        self._scroll_frame.grid(row=1, column=0, sticky="nsew")
        self._scroll_frame.grid_columnconfigure(0, weight=1)

    def set_items(self, items: list):
        self.clear()
        for item in items:
            self._add_item(item)

    def get_items(self) -> list:
        return [entry.get().strip() for entry in self._entries if entry.get().strip()]

    def _add_item(self, value: str = ""):
        row = len(self._item_frames)
        frame = ctk.CTkFrame(self._scroll_frame, fg_color="transparent")
        frame.grid(row=row, column=0, sticky="ew", pady=2)
        frame.grid_columnconfigure(0, weight=1)

        entry = ctk.CTkEntry(frame, placeholder_text="请输入内容...", font=ctk.CTkFont(*FONT_DEFAULT), height=28,
                              corner_radius=CORNER_SMALL,
                              fg_color=COLORS["bg"], text_color=COLORS["text"],
                              border_width=1, border_color=COLORS["border"])
        entry.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        if value:
            entry.insert(0, value)

        btn = ctk.CTkButton(
            frame, text="✕", width=28, height=28,
            font=ctk.CTkFont(*FONT_DEFAULT), corner_radius=CORNER_SMALL,
            fg_color="transparent", hover_color=COLORS["error"], text_color=COLORS["text_dim"],
            command=lambda f=frame, e=entry: self._remove_item(f, e),
        )
        btn.grid(row=0, column=1)

        self._item_frames.append(frame)
        self._items.append(value)
        self._entries.append(entry)

    def _remove_item(self, frame, entry):
        if frame in self._item_frames:
            idx = self._item_frames.index(frame)
            if idx < len(self._items):
                self._items.pop(idx)
            self._item_frames.pop(idx)
            self._entries.pop(idx)
            frame.destroy()
            for row, item in enumerate(self._item_frames):
                item.grid(row=row)

    def clear(self):
        for frame in self._item_frames:
            frame.destroy()
        self._item_frames.clear()
        self._items.clear()
        self._entries.clear()


class GameAutoGUI(ctk.CTk):
    """主窗口"""

    def __init__(self, config: dict):
        super().__init__()
        self.config = copy.deepcopy(config)
        self._events = queue.Queue(maxsize=10000)
        self._closing = False
        self._task_generation = 0
        self._auto_exit_after_id = None
        self._auto_exit_token = 0
        self._runner = None
        self._TaskRunner = None
        self._import_error = None
        self._theme = config.get("_theme", "暗夜绿")
        if self._theme not in THEMES:
            self._theme = "暗夜绿"

        # 应用主题外观
        global COLORS, LOG_LEVEL_COLORS, _current_theme_name
        _current_theme_name = self._theme
        COLORS.update(THEMES[self._theme])
        LOG_LEVEL_COLORS.update({
            "INFO": COLORS["text"], "WARN": COLORS["warning"],
            "ERROR": COLORS["error"], "SUCCESS": COLORS["success"],
        })
        ctk.set_appearance_mode(THEMES[self._theme]["appearance"])
        ctk.set_default_color_theme(THEMES[self._theme]["ctk_theme"])

        # 延迟导入 TaskRunner
        try:
            from core.task_runner import TaskRunner
            self._TaskRunner = TaskRunner
        except ImportError as e:
            self._import_error = str(e)

        self.title("🎮 GameAuto Daily v3.0")
        self.geometry("1400x850")
        self.minsize(1100, 650)
        self.configure(fg_color=COLORS["bg"])

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(80, self._drain_events)

    def _build_ui(self):
        # ---- 顶部标题栏 ----
        title_bar = ctk.CTkFrame(self, height=56, fg_color=COLORS["fg"],
                                 corner_radius=0)
        title_bar.pack(fill="x", padx=0, pady=0)

        ctk.CTkLabel(
            title_bar, text="🎮  GameAuto Daily",
            font=ctk.CTkFont(*FONT_TITLE),
            text_color=COLORS["highlight"],
        ).pack(side="left", padx=24, pady=16)

        # 主题切换按钮组
        theme_group = ctk.CTkFrame(title_bar, fg_color="transparent")
        theme_group.pack(side="right", padx=(0, 16), pady=12)

        self._theme_btns = {}
        theme_names = list(THEMES.keys())
        for i, name in enumerate(theme_names):
            is_active = (name == self._theme)
            btn = ctk.CTkButton(
                theme_group, text=name, width=54, height=26,
                font=ctk.CTkFont(*FONT_SMALL),
                fg_color=COLORS["highlight"] if is_active else "transparent",
                text_color="#ffffff" if THEMES[self._theme]["appearance"] == "dark" else COLORS["text"],
                hover_color=COLORS["highlight"] if is_active else COLORS["accent"],
                corner_radius=CORNER_SMALL,
                command=lambda n=name: self._switch_theme(n),
            )
            btn.pack(side="left", padx=2)
            self._theme_btns[name] = btn

        self._status_label = ctk.CTkLabel(
            title_bar, text="● 就绪",
            font=ctk.CTkFont(*FONT_BOLD),
            text_color=COLORS["success"],
        )
        self._status_label.pack(side="right", padx=(0, 24), pady=16)

        # ---- 主内容区：左右分栏 ----
        main_area = ctk.CTkFrame(self, fg_color="transparent")
        main_area.pack(fill="both", expand=True, padx=16, pady=16)
        main_area.grid_columnconfigure(0, weight=1)  # 左侧伸展
        main_area.grid_columnconfigure(1, weight=0)  # 拖拽手柄(固定)
        main_area.grid_columnconfigure(2, weight=0)  # 右侧(可拖拽调整)
        main_area.grid_rowconfigure(0, weight=1)

        # ===== 左侧：配置 Tab =====
        left_panel = ctk.CTkFrame(main_area, fg_color=COLORS["fg"],
                                  corner_radius=CORNER_LARGE)
        left_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 4))
        left_panel.grid_rowconfigure(0, weight=1)
        left_panel.grid_columnconfigure(0, weight=1)

        # ===== 拖拽手柄 =====
        self._handle = ctk.CTkFrame(main_area, width=12, fg_color="transparent",
                                     cursor="sb_h_double_arrow")
        self._handle.grid(row=0, column=1, sticky="ns", padx=2)
        self._handle.bind("<ButtonPress-1>", self._on_handle_press)
        self._handle.bind("<B1-Motion>", self._on_handle_drag)
        # 手柄中间画一条竖线
        handle_line = ctk.CTkFrame(self._handle, width=3, fg_color=COLORS["border"], corner_radius=2)
        handle_line.place(relx=0.5, rely=0.5, relheight=0.6, anchor="center")
        # 手柄悬停高亮
        def on_enter(e): handle_line.configure(fg_color=COLORS["highlight"])
        def on_leave(e): handle_line.configure(fg_color=COLORS["border"])
        self._handle.bind("<Enter>", on_enter)
        self._handle.bind("<Leave>", on_leave)

        # 右侧面板初始宽度
        self._right_width = self.config.get("_splitter_pos", 480)
        main_area.grid_columnconfigure(2, minsize=self._right_width)

        self._tabview = ctk.CTkTabview(
            left_panel,
            fg_color="transparent",
            segmented_button_fg_color=COLORS["bg"],
            segmented_button_selected_color=COLORS["accent"],
            segmented_button_unselected_color=COLORS["bg"],
            segmented_button_unselected_hover_color=COLORS["border"],
            text_color=COLORS["text"],
            text_color_disabled=COLORS["text_dim"],
            corner_radius=CORNER_MEDIUM,
        )
        self._tabview._segmented_button.configure(font=ctk.CTkFont(FONT_FAMILY, 14, "bold"))
        self._tabview.pack(fill="both", expand=True, padx=12, pady=(0, 12))

        from config_manager import CONFIG_GROUPS
        self._config_widgets = {}

        for group_key, group_info in CONFIG_GROUPS.items():
            tab_name = group_info["label"]
            self._tabview.add(tab_name)
            tab = self._tabview.tab(tab_name)
            self._build_config_form(tab, group_info["keys"])

        # ===== 右侧：日志 + 控制面板 =====
        right_panel = ctk.CTkFrame(main_area, fg_color=COLORS["fg"],
                                   corner_radius=CORNER_LARGE)
        right_panel.grid(row=0, column=2, sticky="nsew", padx=(4, 0))
        right_panel.grid_rowconfigure(0, weight=1)
        right_panel.grid_rowconfigure(1, weight=0)
        right_panel.grid_rowconfigure(2, weight=0)
        right_panel.grid_columnconfigure(0, weight=1)

        # 日志
        log_header = ctk.CTkFrame(right_panel, fg_color="transparent", height=36)
        log_header.grid(row=0, column=0, sticky="ew", padx=16, pady=(16, 0))

        ctk.CTkLabel(log_header, text="📋 运行日志", font=ctk.CTkFont(*FONT_BOLD)).pack(side="left")
        ctk.CTkButton(
            log_header, text="清空", width=60, height=26,
            font=ctk.CTkFont(*FONT_SMALL), corner_radius=CORNER_SMALL,
            fg_color="transparent", border_width=1, border_color=COLORS["border"], text_color=COLORS["text_dim"],
            hover_color=COLORS["accent"],
            command=self._clear_log,
        ).pack(side="right")

        self._log_viewer = LogViewer(right_panel, max_lines=self.config.get("log_history_limit", 3000), fg_color="transparent")
        self._log_viewer.grid(row=0, column=0, sticky="nsew", padx=12, pady=(45, 12))

        # 计划任务状态
        sched_bar = ctk.CTkFrame(right_panel, fg_color=COLORS["bg"], corner_radius=CORNER_MEDIUM)
        sched_bar.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 12))
        sched_bar.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(sched_bar, text="⏰", font=ctk.CTkFont(size=20)).pack(side="left", padx=(12, 4), pady=12)
        
        sched_info_frame = ctk.CTkFrame(sched_bar, fg_color="transparent")
        sched_info_frame.pack(side="left", fill="y", pady=8)
        ctk.CTkLabel(sched_info_frame, text="计划任务", font=ctk.CTkFont(*FONT_BOLD)).pack(anchor="w", pady=(0, 0))
        
        self._schedule_status_label = ctk.CTkLabel(
            sched_info_frame, text="检查中...", font=ctk.CTkFont(*FONT_SMALL), text_color=COLORS["text_dim"],
        )
        self._schedule_status_label.pack(anchor="w")

        ctk.CTkButton(
            sched_bar, text="配置任务", width=70, height=30,
            font=ctk.CTkFont(*FONT_DEFAULT), corner_radius=CORNER_SMALL,
            fg_color=COLORS["accent"], text_color=COLORS["text"], hover_color=COLORS["border"],
            command=self._schedule_create,
        ).pack(side="right", padx=(4, 12), pady=12)
        ctk.CTkButton(
            sched_bar, text="取消任务", width=60, height=30,
            font=ctk.CTkFont(*FONT_DEFAULT), corner_radius=CORNER_SMALL,
            fg_color="transparent", text_color=COLORS["error"], hover_color=COLORS["accent"],
            command=self._schedule_delete,
        ).pack(side="right", padx=0, pady=12)

        # 控制按钮
        ctrl_bar = ctk.CTkFrame(right_panel, fg_color="transparent")
        ctrl_bar.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 16))

        ctk.CTkButton(
            ctrl_bar, text="💾 保存配置", width=95, height=36,
            font=ctk.CTkFont(*FONT_DEFAULT), corner_radius=CORNER_SMALL,
            fg_color=COLORS["accent"], hover_color=COLORS["border"], text_color=COLORS["text"],
            command=self._save_config,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            ctrl_bar, text="🔄 恢复默认", width=95, height=36,
            font=ctk.CTkFont(*FONT_DEFAULT), corner_radius=CORNER_SMALL,
            fg_color="transparent", border_width=1, border_color=COLORS["border"], text_color=COLORS["text_dim"],
            hover_color=COLORS["accent"],
            command=self._reset_config,
        ).pack(side="left")

        self._start_btn = ctk.CTkButton(
            ctrl_bar, text="▶ 开始执行", width=110, height=36,
            font=ctk.CTkFont(*FONT_BOLD), corner_radius=CORNER_SMALL,
            fg_color=COLORS["success"],
            hover_color=_darker(COLORS["success"]) if THEMES[self._theme]["appearance"] == "dark" else _lighter(COLORS["success"]),
            text_color="#ffffff",
            command=self._start_task,
        )
        self._start_btn.pack(side="right", padx=(8, 0))

        self._stop_btn = ctk.CTkButton(
            ctrl_bar, text="⏹ 停止", width=80, height=36,
            font=ctk.CTkFont(*FONT_BOLD), corner_radius=CORNER_SMALL,
            fg_color=COLORS["error"],
            hover_color=_darker(COLORS["error"]) if THEMES[self._theme]["appearance"] == "dark" else _lighter(COLORS["error"]),
            text_color="#ffffff",
            command=self._stop_task,
            state="disabled",
        )
        self._stop_btn.pack(side="right")

        self.after(500, self._refresh_schedule_status)

    def _build_section_header(self, parent, title: str, row: int) -> int:
        """在配置表单中插入分区标题 + 分割线"""
        ctk.CTkLabel(
            parent, text=title,
            font=ctk.CTkFont(FONT_FAMILY, 12, "bold"),
            text_color=COLORS["highlight"], anchor="w",
        ).grid(row=row, column=0, columnspan=3, sticky="w", padx=(8, 0), pady=(16, 2))
        ctk.CTkFrame(
            parent, height=1, fg_color=COLORS["border"],
        ).grid(row=row + 1, column=0, columnspan=3, sticky="ew", padx=(8, 8), pady=(0, 6))
        return row + 2

    @staticmethod
    def _get_sections_for_group(group_key: str, keys: list) -> list:
        """将配置 key 列表按逻辑分组，返回 [(title, [keys]), ...]"""
        path_keys = {"okww_path", "okww_exe", "okww_log_dir", "maaend_path", "maaend_exe",
                     "maaend_log_dir", "oknte_path", "oknte_exe", "oknte_log_dir",
                     "ww_game_exe", "ef_game_exe"}
        time_keys = {"watchdog_interval", "log_timeout", "retry_wait", "global_task_timeout",
                     "max_program_runtime", "boot_max_wait", "cleanup_wait_first",
                     "cleanup_wait_check", "window_activate_wait", "process_start_wait"}

        if group_key == "general":
            run_keys = {"report_log_path", "auto_shutdown", "auto_exit_on_finish", "shutdown_timeout_seconds",
                        "schedule_enabled", "schedule_time", "schedule_task_name",
                        "total_rounds", "round_interval"}
            sections = []
            run_section = [k for k in keys if k in run_keys]
            if run_section:
                sections.append(("运行控制", run_section))
            time_section = [k for k in keys if k in time_keys]
            if time_section:
                sections.append(("超时与看门狗", time_section))
            other = [k for k in keys if k not in run_keys and k not in time_keys]
            if other:
                sections.append(("系统与窗口", other))
            return sections

        if group_key in ("okww", "maaend", "oknte"):
            path_section = [k for k in keys if k in path_keys]
            param_section = [k for k in keys if k not in path_keys]
            sections = []
            if path_section:
                sections.append(("路径配置", path_section))
            if param_section:
                sections.append(("运行参数", param_section))
            return sections

        return [("配置", keys)]

    def _build_config_form(self, parent_tab, keys: list):
        from config_manager import CONFIG_HELP, CONFIG_GROUPS

        scroll_frame = ctk.CTkScrollableFrame(parent_tab, fg_color="transparent", scrollbar_fg_color=COLORS["border"], scrollbar_button_hover_color=COLORS["highlight"])
        scroll_frame.pack(fill="both", expand=True, padx=4, pady=4)
        scroll_frame.grid_columnconfigure(1, weight=1)

        # 确定当前 Tab 对应的 group_key
        group_key = None
        for gk, gi in CONFIG_GROUPS.items():
            if set(gi["keys"]) == set(keys):
                group_key = gk
                break

        sections = self._get_sections_for_group(group_key or "other", keys)
        row = 0

        for section_title, section_keys in sections:
            row = self._build_section_header(scroll_frame, section_title, row)
            for key in section_keys:
                help_info = CONFIG_HELP.get(key, (key, ""))
                label_text = help_info[0] if isinstance(help_info, tuple) else key

                ctk.CTkLabel(
                    scroll_frame, text=label_text, font=ctk.CTkFont(*FONT_DEFAULT), anchor="w",
                    text_color=COLORS["text"],
                ).grid(row=row, column=0, sticky="nw", padx=(8, 16), pady=(8, 0))

                value = self.config.get(key, "")

                if isinstance(value, bool):
                    var = ctk.BooleanVar(value=value)
                    ctk.CTkSwitch(
                        scroll_frame, text="", variable=var, width=40,
                        fg_color=COLORS["accent"],
                        progress_color=COLORS["highlight"],
                        button_color=COLORS["text"],
                        border_width=0, border_color=COLORS["border"],
                    ).grid(row=row, column=1, sticky="w", padx=4, pady=(8, 0))
                    self._config_widgets[key] = ("bool", var)

                elif isinstance(value, list):
                    editor = StringListEditor(scroll_frame, height=90)
                    editor.grid(row=row, column=1, sticky="ew", padx=4, pady=(8, 0))
                    editor.set_items(value)
                    self._config_widgets[key] = ("list", editor)

                elif key == "ai_provider":
                    var = ctk.StringVar(value=value)
                    ctk.CTkOptionMenu(scroll_frame, values=list(PRESETS), variable=var, width=150,
                                      command=self._select_ai_provider).grid(row=row, column=1, sticky="w", padx=4)
                    self._config_widgets[key] = ("option", var)

                elif key in EFFORT_DEFAULTS or key == "ww_account_strategy":
                    var = ctk.StringVar(value=str(value))
                    choices = list(EFFORTS) if key in EFFORT_DEFAULTS else ["external", "engine"]
                    ctk.CTkOptionMenu(
                        scroll_frame, values=choices, variable=var, width=120, height=30,
                        font=ctk.CTkFont(*FONT_DEFAULT), corner_radius=CORNER_SMALL,
                        fg_color=COLORS["bg"], button_color=COLORS["accent"],
                        text_color=COLORS["text"], button_hover_color=COLORS["border"],
                        dropdown_fg_color=COLORS["bg"], dropdown_text_color=COLORS["text"],
                    ).grid(row=row, column=1, sticky="w", padx=4, pady=(8, 0))
                    self._config_widgets[key] = ("option", var)

                elif isinstance(value, int) and key in ("okww_run_mode",):
                    var = ctk.StringVar(value=str(value))
                    ctk.CTkOptionMenu(
                        scroll_frame, values=["1", "2"], variable=var, width=120, height=30,
                        font=ctk.CTkFont(*FONT_DEFAULT), corner_radius=CORNER_SMALL,
                        fg_color=COLORS["bg"], button_color=COLORS["accent"],
                        text_color=COLORS["text"], button_hover_color=COLORS["border"],
                        dropdown_fg_color=COLORS["bg"], dropdown_text_color=COLORS["text"],
                    ).grid(row=row, column=1, sticky="w", padx=4, pady=(8, 0))
                    self._config_widgets[key] = ("option", var)

                elif isinstance(value, (int, float)):
                    var = ctk.StringVar(value=str(value))
                    ctk.CTkEntry(
                        scroll_frame, textvariable=var, width=120, height=30, font=ctk.CTkFont(*FONT_DEFAULT),
                        corner_radius=CORNER_SMALL,
                        fg_color=COLORS["bg"], text_color=COLORS["text"],
                        border_width=1, border_color=COLORS["border"],
                    ).grid(row=row, column=1, sticky="w", padx=4, pady=(8, 0))
                    self._config_widgets[key] = ("number", var, type(value))

                else:
                    var = ctk.StringVar(value=str(value) if value else "")
                    ctk.CTkEntry(
                        scroll_frame, textvariable=var, height=30, font=ctk.CTkFont(*FONT_DEFAULT),
                        show="*" if key in ("dingtalk_secret", "dingtalk_webhook") else "",
                        corner_radius=CORNER_SMALL,
                        fg_color=COLORS["bg"], text_color=COLORS["text"],
                        border_width=1, border_color=COLORS["border"],
                    ).grid(row=row, column=1, sticky="ew", padx=4, pady=(8, 0))

                    if "path" in key or "dir" in key or "exe" in key or "log" in key:
                        is_dir = "path" in key or "dir" in key
                        self._config_widgets[key] = ("path_str", var, is_dir)
                        ctk.CTkButton(
                            scroll_frame, text="📂", width=36, height=30, corner_radius=CORNER_SMALL,
                            fg_color=COLORS["bg"], hover_color=COLORS["border"], text_color=COLORS["text"],
                            command=lambda k=key, v=var, d=is_dir: self._browse_path(k, v, d),
                        ).grid(row=row, column=2, padx=(8, 8), pady=(8, 0))
                    else:
                        self._config_widgets[key] = ("str", var)

                if isinstance(help_info, tuple) and help_info[1]:
                    ctk.CTkLabel(
                        scroll_frame, text=f"💡 {help_info[1]}",
                        font=ctk.CTkFont(*FONT_SMALL), text_color=COLORS["text_dim"], anchor="w",
                    ).grid(row=row + 1, column=1, sticky="w", padx=4, pady=(2, 12))
                    row += 2
                else:
                    row += 2

    # ===== 主题切换 =====

    def _switch_theme(self, name: str):
        """切换主题皮肤 — 重建 UI 以完全生效"""
        if name not in THEMES or name == self._theme:
            return
        self._theme = name

        global COLORS, LOG_LEVEL_COLORS, _current_theme_name
        _current_theme_name = name
        t = THEMES[name]
        COLORS.update(t)
        LOG_LEVEL_COLORS.update({
            "INFO": COLORS["text"], "WARN": COLORS["warning"],
            "ERROR": COLORS["error"], "SUCCESS": COLORS["success"],
        })
        ctk.set_appearance_mode(t["appearance"])
        ctk.set_default_color_theme(t["ctk_theme"])

        # Preserve unsaved form edits across theme changes.
        saved_config = {**self.config, **self._read_config_from_ui()}
        saved_config["_theme"] = name

        # Release destroyed widgets and their fonts on the Tk thread. Otherwise
        # a later worker allocation can run a Tk font finalizer off-thread.
        self._destroy_ui()
        gc.collect()

        self.config = saved_config
        self._build_ui()
        if self._runner and self._runner.is_running():
            self._emit("status", "running")

        # 仅持久化主题选择，不覆盖其他配置项
        from config_manager import load_config, save_config
        try:
            disk_config = load_config()
            disk_config["_theme"] = name
            save_config(disk_config)
        except (OSError, ValueError) as exc:
            self._log_viewer.append(str(exc), "ERROR")

    # ===== 拖拽分栏 =====

    def _on_handle_press(self, event):
        self._drag_start_x = event.x_root
        self._drag_start_w = self._right_width

    def _on_handle_drag(self, event):
        delta = self._drag_start_x - event.x_root
        win_w = self.winfo_width()
        min_w, max_w = 320, int(win_w * 0.7)
        new_w = max(min_w, min(max_w, self._drag_start_w + delta))
        self._right_width = new_w
        self._handle.master.grid_columnconfigure(2, minsize=new_w)

    def _save_splitter_pos(self):
        """保存分栏位置到 config"""
        self.config["_splitter_pos"] = self._right_width
        from config_manager import save_config
        try:
            save_config(self.config)
        except (OSError, ValueError) as exc:
            self._log_viewer.append(str(exc), "ERROR")

    def _browse_path(self, key, var, is_dir):
        if is_dir:
            path = filedialog.askdirectory(title="选择目录")
        else:
            path = filedialog.askopenfilename(
                title="选择文件",
                filetypes=[("可执行文件", "*.exe"), ("所有文件", "*.*")],
            )
        if path:
            var.set(path)
            if key in ("okww_exe", "maaend_exe", "oknte_exe"):
                prefix = key[:-4]
                for suffix, value in (("_path", str(Path(path).parent)), ("_log_dir", str(Path(path).parent / "logs"))):
                    item = self._config_widgets.get(prefix + suffix)
                    if item and not item[1].get().strip():
                        item[1].set(value)

    def _select_ai_provider(self, provider):
        base, model, _ = PRESETS[provider]
        for key, value in (("ai_base_url", base), ("ai_model", model), ("ai_input_price", "0"),
                           ("ai_cached_price", "0"), ("ai_output_price", "0")):
            self._config_widgets[key][1].set(value)
        self._config_widgets["enable_ai_assist"][1].set(False)

    def _read_config_from_ui(self):
        config = {}
        for key, info in self._config_widgets.items():
            wtype = info[0]
            if wtype == "bool":
                config[key] = info[1].get()
            elif wtype == "list":
                config[key] = info[1].get_items()
            elif wtype == "option":
                val = info[1].get()
                config[key] = int(val) if val.isdigit() else val
            elif wtype == "number":
                raw = info[1].get()
                try:
                    config[key] = info[2](raw)
                except (ValueError, TypeError):
                    config[key] = raw
            elif wtype in ("str", "path_str"):
                config[key] = info[1].get()
        return config

    def _emit(self, kind, *values):
        try:
            self._events.put_nowait((kind, values))
        except queue.Full:
            # Bound GUI memory; full detail remains in the local report.
            try:
                self._events.get_nowait()
            except queue.Empty:
                pass
            try:
                self._events.put_nowait((kind, values))
            except queue.Full:
                pass

    def _drain_events(self):
        for _ in range(200):
            try:
                kind, values = self._events.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                self._log_viewer.append(*values)
            elif kind == "status":
                status = values[0]
                if len(values) > 1 and values[1] != self._task_generation:
                    continue  # A prior run must not update or exit the new one.
                labels = {"running": "运行中", "success": "完成", "failed": "失败", "cancelled": "已停止", "timeout": "超时", "shutdown_pending": "关机倒计时（停止可取消）"}
                active = status in ("running", "shutdown_pending")
                self._start_btn.configure(state="disabled" if active else "normal")
                self._stop_btn.configure(state="normal" if active else "disabled")
                self._status_label.configure(text="● " + labels.get(status, status), text_color=COLORS["warning"] if active else COLORS["success"] if status == "success" else COLORS["error"] if status in ("failed", "timeout") else COLORS["text_dim"])
                if not active and not self._closing:
                    self.deiconify()
                    if status in ("success", "failed", "timeout"):
                        self._schedule_auto_exit()
            elif kind == "schedule":
                info = values[0]
                self._schedule_status_label.configure(text=("已创建 | 下次运行: " + info["next_run"]) if info else "未创建", text_color=COLORS["success"] if info else COLORS["text_dim"])
        if not self._closing:
            self.after(80, self._drain_events)

    def _refresh_schedule_status(self):
        name = self.config.get("schedule_task_name", "GameAutoDaily")
        def work():
            from core.scheduler import get_task_info
            self._emit("schedule", get_task_info(name))
        threading.Thread(target=work, daemon=True).start()

    def _persist(self, runtime=False):
        from gameauto.config import normalize_config, save_config, validate_config, get_config_path
        try:
            cfg = normalize_config({**self.config, **self._read_config_from_ui()}, Path(get_config_path()).parent)
            errors = validate_config(cfg, check_runtime=runtime)
            if errors:
                raise ValueError("\n".join(errors))
            save_config(cfg)
            self.config = cfg
            return True
        except (OSError, ValueError) as exc:
            messagebox.showerror("配置问题", str(exc))
            return False

    def _schedule_sync(self, enabled):
        cfg = copy.deepcopy(self.config)
        def work():
            from core.scheduler import create_daily_task, delete_task, task_exists, get_task_info
            if enabled:
                ok = create_daily_task(cfg)
            else:
                ok = not task_exists(cfg["schedule_task_name"]) or delete_task(cfg["schedule_task_name"])
            self._emit("log", "计划任务已同步" if ok else "计划任务操作失败：检查路径、权限和执行时间", "INFO" if ok else "ERROR")
            self._emit("schedule", get_task_info(cfg["schedule_task_name"]))
        threading.Thread(target=work, daemon=True).start()

    def _schedule_create(self):
        self._config_widgets["schedule_enabled"][1].set(True)
        if self._persist(runtime=True):
            self._schedule_sync(True)

    def _schedule_delete(self):
        self._config_widgets["schedule_enabled"][1].set(False)
        if self._persist():
            self._schedule_sync(False)

    def _save_config(self):
        if self._persist():
            self._log_viewer.append("配置已保存", "SUCCESS")
            self._schedule_sync(self.config["schedule_enabled"])

    def _reset_config(self):
        if messagebox.askyesno("确认", "确定要恢复默认配置吗？当前配置将被覆盖。"):
            from config_manager import DEFAULT_CONFIG
            import copy
            self.config = copy.deepcopy(DEFAULT_CONFIG)
            # 同步更新所有 UI 控件
            for key, info in self._config_widgets.items():
                default_val = self.config.get(key, "")
                wtype = info[0]
                if wtype == "bool":
                    info[1].set(default_val)
                elif wtype == "list":
                    info[1].set_items(default_val)
                elif wtype in ("option", "number", "str", "path_str"):
                    info[1].set(str(default_val) if default_val is not None else "")
            self._log_viewer.append("🔄 已恢复默认配置（请点击保存以持久化）", "WARN")

    def _start_task(self):
        if self._TaskRunner is None:
            messagebox.showerror(
                "启动失败",
                f"核心模块加载失败。\n错误: {self._import_error}\n请确认项目文件完整。"
            )
            return

        if self._runner and self._runner.is_running():
            return
        if not self._persist(runtime=True):
            return

        self._cancel_auto_exit()
        self._task_generation += 1
        generation = self._task_generation

        self._start_btn.configure(state="disabled")
        self._stop_btn.configure(state="normal")
        self._status_label.configure(text="● 运行中", text_color=COLORS["warning"])
        self._log_viewer.clear()

        self._runner = self._TaskRunner(
            config=self.config,
            log_callback=self._on_log,
            status_callback=lambda status: self._on_status_change(status, generation),
        )
        self._runner.start()

        # 最小化 GUI，避免遮挡游戏画面导致模板匹配失败
        self.after(1000, lambda: self.iconify() if self._runner and self._runner.is_running() else None)

    def _stop_task(self):
        """停止任务（非阻塞：发信号后轮询等待线程结束）"""
        self._cancel_auto_exit()
        if self._runner:
            self._log_viewer.append("⏹️ 正在停止任务...", "WARN")
            self._runner.stop()
            self._stop_btn.configure(state="disabled")
            self._status_label.configure(text="● 停止中...", text_color=COLORS["warning"])
            # Final status arrives through the main-thread event queue.

    def _on_log(self, message, level="INFO"):
        self._emit("log", message, level)

    def _on_status_change(self, status, generation=None):
        self._emit("status", status, self._task_generation if generation is None else generation)

    def _cancel_auto_exit(self):
        self._auto_exit_token += 1
        if self._auto_exit_after_id is not None:
            self.after_cancel(self._auto_exit_after_id)
            self._auto_exit_after_id = None

    def _schedule_auto_exit(self):
        if (not self.config.get("auto_exit_on_finish", False) or self._closing
                or (self._runner and self._runner.is_running())):
            return
        self._cancel_auto_exit()
        generation = self._task_generation
        token = self._auto_exit_token
        self._log_viewer.append("🚪 已启用自动退出，3 秒后退出程序...", "INFO")
        self._auto_exit_after_id = self.after(3000, lambda: self._auto_exit(generation, token))

    def _auto_exit(self, generation, token):
        if generation != self._task_generation or token != self._auto_exit_token:
            return
        self._auto_exit_after_id = None
        if (self._closing
                or not self.config.get("auto_exit_on_finish", False)
                or (self._runner and self._runner.is_running())):
            return
        self._save_splitter_pos()
        self.destroy()

    def _clear_log(self):
        self._log_viewer.clear()

    def _cancel_widget_timers(self, widget):
        commands = set()
        def collect(current):
            commands.update(getattr(current, '_tclCommands', None) or ())
            for child in current.winfo_children():
                collect(child)
        collect(widget)
        for timer in self.tk.call('after', 'info'):
            script = self.tk.call('after', 'info', timer)[0]
            if script in commands:
                self.tk.call('after', 'cancel', timer)

    def _release_ui_references(self):
        self._config_widgets.clear()
        self._theme_btns.clear()
        for name in ('_status_label', '_handle', '_tabview', '_log_viewer',
                     '_schedule_status_label', '_start_btn', '_stop_btn'):
            setattr(self, name, None)

    def _destroy_ui(self):
        for child in self.winfo_children():
            self._cancel_widget_timers(child)
            child.destroy()
        self._release_ui_references()

    def destroy(self):
        self._closing = True
        self._cancel_auto_exit()
        # Tk timers outlive their registered commands unless explicitly
        # cancelled, particularly when tests create another root afterward.
        for timer in self.tk.call('after', 'info'):
            self.tk.call('after', 'cancel', timer)
        super().destroy()
        self._release_ui_references()
        gc.collect()

    def _on_close(self):
        self._cancel_auto_exit()
        if self._runner and self._runner.is_running():
            if not messagebox.askyesno("确认", "任务正在运行。停止并完成进程清理后退出？"):
                return
            self._runner.stop()
            self._closing = True
            self._status_label.configure(text="正在停止并清理…")
            self.after(100, self._close_when_stopped)
            return
        self._save_splitter_pos()
        self.destroy()

    def _close_when_stopped(self):
        if self._runner and self._runner.is_running():
            self.after(100, self._close_when_stopped)
        else:
            self._save_splitter_pos()
            self.destroy()


def launch_gui(config: dict = None):
    if config is None:
        from config_manager import load_config
        config = load_config()
    app = GameAutoGUI(config)
    app.mainloop()
