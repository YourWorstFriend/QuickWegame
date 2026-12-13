import json               # JSON 配置文件的读写
import os                  # 文件路径和环境变量操作
os.environ.setdefault("PNG_WARNINGS", "0")  # 抑制 libpng iCCP 警告
import sys                 # 运行时信息（打包判断、退出等）
import ctypes              # 调用 Windows API (user32/kernel32)
import ctypes.wintypes     # Windows 数据类型定义（RECT 等）
import threading           # 多线程执行耗时任务（坐标校准、自动登录等）
import time                # 延时等待
import tkinter as tk       # GUI 主框架
from tkinter import ttk, messagebox, simpledialog  # 主题控件、弹窗、输入对话框
from datetime import datetime  # 日志时间戳
import csv                 # CSV 文件读写

import psutil              # 跨平台进程管理（遍历、终止进程）
import keyboard            # 全局热键监听与键盘模拟

# pyautogui：鼠标/键盘自动化，用于坐标点击和截图（可选依赖）
try:
    import pyautogui
    HAS_PYAUTOGUI = True
except ImportError:
    HAS_PYAUTOGUI = False

# interception：驱动级键鼠输入，绕过部分游戏的输入拦截（可选依赖）
try:
    import interception
    from interception import KeyStroke
    HAS_INTERCEPTION = True
    try:
        # 初始化interception，获取设备句柄
        interception.auto_capture_devices(keyboard=True, mouse=True, verbose=False)
    except Exception as e:
        print(f"Interception初始化失败: {e}")
        HAS_INTERCEPTION = False
except ImportError:
    HAS_INTERCEPTION = False

# 检测 AutoHotkey 可执行文件路径（打包后优先使用内置的 ahk.exe）
if getattr(sys, 'frozen', False):
    _BUNDLE_DIR = sys._MEIPASS  # PyInstaller 解压的临时目录
else:
    _BUNDLE_DIR = os.path.dirname(os.path.abspath(__file__))  # 开发时取脚本所在目录



# 获取程序所在目录：打包后为 exe 所在目录，开发时为脚本所在目录
if getattr(sys, 'frozen', False):
    APP_DIR = os.path.dirname(os.path.abspath(sys.argv[0]))  # 打包后：exe 实际所在目录
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))      # 开发时：脚本目录

CONFIG_PATH = os.path.join(APP_DIR, "config.json")      # 主配置文件路径
ACCOUNTS_PATH = os.path.join(APP_DIR, "账号(accounts).csv")   # 账号数据文件路径（CSV格式）
ACCOUNTS_JSON_PATH = os.path.join(APP_DIR, "accounts.json")  # 旧版JSON账号文件路径（用于迁移）
PROCS_PATH = os.path.join(APP_DIR, "进程(processes).txt")     # 目标进程列表文件路径
LOG_PATH = os.path.join(APP_DIR, "hotkey_kill.log")     # 日志文件路径
# 重启设置单独存放：即使旧版程序覆盖了 config.json，也不会丢失重启路径
RESTART_CONFIG_PATH = os.path.join(APP_DIR, "重启设置(restart).json")

# 加载 Windows 系统 DLL，用于窗口操作和进程管理
user32 = ctypes.windll.user32    # 用户界面相关 API（窗口枚举、焦点、输入等）

def is_admin():
    """检查当前进程是否以管理员权限运行"""
    try:
        return ctypes.windll.shell32.IsUserAnAdmin()
    except Exception:
        return False

def run_as_admin():
    """如果当前不是管理员，则以管理员身份重新启动程序并退出当前实例"""
    if not is_admin():
        ctypes.windll.shell32.ShellExecuteW(
            None, "runas", sys.executable, " ".join(sys.argv), None, 1
        )
        sys.exit(0)

def load_config():
    """加载配置文件，不存在则创建默认配置；返回完整配置字典"""
    default = {
        "hotkey": "ctrl+alt+k",                           # 默认触发热键
        "processes": ["notepad.exe"],                      # 默认要终止的进程列表
        "show_notification": True,                         # 是否显示桌面通知
        "log_to_file": True,                               # 是否记录到日志文件
        "restart_enabled": False,                        # 杀进程后是否重启目标程序
        "restart_target": "",                            # 要重新启动的程序路径/链接
    }
    if not os.path.exists(CONFIG_PATH):
        save_config(default)
        return default
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        return {**default, **cfg}  # 用默认值补齐缺失的字段
    except Exception:
        return default

def save_config(cfg):
    """将配置字典写入 JSON 文件"""
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=4, ensure_ascii=False)

def update_config(patch):
    """只更新指定字段，保留 config.json 里已有的其他设置；原子写入避免损坏。"""
    cfg = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                cfg = loaded
        except Exception:
            cfg = {}
    cfg.update(patch)
    tmp_path = CONFIG_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=4, ensure_ascii=False)
    os.replace(tmp_path, CONFIG_PATH)
    return cfg

def load_restart_settings():
    """读取独立的重启设置文件；不存在则返回 None，回退到 config.json。"""
    if not os.path.exists(RESTART_CONFIG_PATH):
        return None
    try:
        with open(RESTART_CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return bool(data.get("restart_enabled", False)), str(data.get("restart_target", "") or "")
    except Exception:
        pass
    return None

def save_restart_settings(enabled, target):
    """独立持久化重启设置，原子写入。"""
    tmp_path = RESTART_CONFIG_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump({"restart_enabled": bool(enabled), "restart_target": str(target or "")},
                  f, indent=4, ensure_ascii=False)
    os.replace(tmp_path, RESTART_CONFIG_PATH)

def migrate_json_to_csv():
    """迁移旧版JSON账号数据到CSV格式（如果CSV不存在且JSON存在）"""
    if os.path.exists(ACCOUNTS_PATH):
        # CSV文件已存在，无需迁移
        return False
    if not os.path.exists(ACCOUNTS_JSON_PATH):
        # JSON文件不存在，无需迁移
        return False
    try:
        with open(ACCOUNTS_JSON_PATH, "r", encoding="utf-8") as f:
            accounts = json.load(f)
        if not isinstance(accounts, list):
            return False
        # 保存为CSV格式
        save_accounts(accounts)
        # 重命名旧文件作为备份
        backup_path = ACCOUNTS_JSON_PATH + ".bak"
        if not os.path.exists(backup_path):
            os.rename(ACCOUNTS_JSON_PATH, backup_path)
        return True
    except Exception:
        return False

def load_accounts():
    """加载账号列表，支持CSV和JSON格式（向后兼容）；返回账号字典列表"""
    # 首次运行时尝试迁移
    migrate_json_to_csv()
    
    # 优先读取CSV
    if os.path.exists(ACCOUNTS_PATH):
        try:
            accounts = []
            with open(ACCOUNTS_PATH, "r", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    accounts.append({
                        "account": row.get("账号", ""),
                        "password": row.get("密码", ""),
                        "name": row.get("备注", "")
                    })
            return accounts
        except Exception:
            pass
    
    # 回退读取JSON（兼容旧版）
    if os.path.exists(ACCOUNTS_JSON_PATH):
        try:
            with open(ACCOUNTS_JSON_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    
    # 都不存在，创建空CSV文件
    save_accounts([])
    return []

def save_accounts(accounts):
    """将账号列表写入CSV文件"""
    with open(ACCOUNTS_PATH, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["账号", "密码", "备注"])
        writer.writeheader()
        for acc in accounts:
            writer.writerow({
                "账号": acc.get("account", ""),
                "密码": acc.get("password", ""),
                "备注": acc.get("name", "")
            })

def load_processes():
    """从 processes.txt 读取目标进程列表。
    新格式每行 `1\\t进程名` / `0\\t进程名`（1=勾选）；旧格式纯进程名默认勾选。
    返回 [{"name":..., "enabled":...}, ...]
    """
    if not os.path.exists(PROCS_PATH):
        return [{"name": "notepad.exe", "enabled": True}]
    try:
        items = []
        with open(PROCS_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.rstrip("\r\n")
                if not line.strip():
                    continue
                if "\t" in line:
                    flag, name = line.split("\t", 1)
                    enabled = flag.strip() != "0"
                else:
                    name, enabled = line.strip(), True
                name = name.strip()
                if name:
                    items.append({"name": name, "enabled": enabled})
        return items
    except Exception:
        return [{"name": "notepad.exe", "enabled": True}]

def save_processes(processes):
    """将目标进程列表写入 processes.txt（含勾选状态）"""
    with open(PROCS_PATH, "w", encoding="utf-8") as f:
        for item in processes:
            name = item.get("name", "").strip()
            if not name:
                continue
            f.write(("1" if item.get("enabled", True) else "0") + "\t" + name + "\n")

# 登录逻辑只依赖已校准坐标，不再检测或启动任何指定程序/窗口。

# 小米开源字体 MiSans
FONT_FAMILY = "MiSans"
FONT_MONO = "MiSans"

# 纸感暖色配色：米杏纸感底 + 墨黑 + 陶土红 + 姜黄
FLUENT = {
    "bg":           "#F7F3E9",   # 米杏纸感底：页面背景 & 标题栏
    "card":         "#FFFCF5",   # 纸卡：略亮于背景的暖白
    "shadow_1":     "#E8E0CE",   # 阴影层1（最外层，最深）
    "shadow_2":     "#EFE8D9",   # 阴影层2（中间层）
    "shadow_3":     "#F4EFE3",   # 阴影层3（最内层，最浅）
    "accent":       "#C85A32",   # 陶土红：主强调色
    "accent_hover": "#B44C29",   # 陶土红悬停态
    "accent_press": "#9E4021",   # 陶土红按下态
    "gold":         "#E09F3E",   # 姜黄：次强调色
    "gold_light":   "#F7E7C8",   # 姜黄浅色：选中/提示底
    "text":         "#1A1A1A",   # 墨黑主色
    "text_sec":     "#7A7367",   # 次要文字：暖灰墨
    "text_inv":     "#FFFCF5",   # 反色文字（深色按钮上）
    "input_bg":     "#FFFCF5",   # 输入框背景
    "input_border": "#E3DACA",   # 输入框边框
    "input_focus":  "#C85A32",   # 输入框聚焦边框色
    "log_bg":       "#F7F3E9",   # 日志区域与纸底一致
    "log_fg":       "#7A7367",   # 日志次要文字
    "log_fg2":      "#1A1A1A",   # 日志重要文字
    "danger":       "#C85A32",   # 危险色沿用陶土红
    "success":      "#8A9A5B",   # 成功色：橄榄绿，融入纸感
    "tree_sel":     "#F7E7C8",   # 表格选中行：姜黄浅色
    "tree_head":    "#F4EFE3",   # 表头背景：暖浅灰
    "separator":    "#E8E0CE",   # 分隔线
    "tab_active":   "#C85A32",   # 选项卡选中态：陶土红
}


class FluentButton(tk.Button):
    """MiMo 风格按钮：支持 default / accent / danger 三种样式，圆润感 + 悬停变色"""

    def __init__(self, parent, text="", command=None, style="default", **kw):
        c = self._calc_colors(style)
        bg = kw.pop("bg", c["bg"])
        font = kw.pop("font", (FONT_FAMILY, 10))  # 【本轮修改】允许外部覆盖 font，修复重复参数崩溃
        super().__init__(parent, text=text, command=command,
                         font=font, cursor="hand2",
                         bg=bg, fg=c["fg"], activebackground=c["press"],
                         activeforeground=c["fg"], relief="flat", borderwidth=0,
                         padx=14, pady=5, highlightthickness=0,
                         highlightbackground=bg, **kw)
        self._default_bg = bg
        self._hover_bg = c["hover"]
        self._press_bg = c["press"]
        self.bind("<Enter>", lambda e: self.configure(bg=self._hover_bg))
        self.bind("<Leave>", lambda e: self.configure(bg=self._default_bg))
        self.bind("<ButtonPress-1>", lambda e: self.configure(bg=self._press_bg))

    @staticmethod
    def _calc_colors(style):
        if style == "accent":
            return {"bg": FLUENT["accent"], "fg": FLUENT["text_inv"],
                    "hover": FLUENT["accent_hover"], "press": FLUENT["accent_press"]}
        if style == "danger":
            return {"bg": FLUENT["danger"], "fg": FLUENT["text_inv"],
                    "hover": FLUENT["accent_hover"], "press": FLUENT["accent_press"]}
        if style == "gold":
            return {"bg": FLUENT["gold"], "fg": FLUENT["text"],
                    "hover": "#D18F2E", "press": "#BE7F24"}
        return {"bg": FLUENT["card"], "fg": FLUENT["text"],
                "hover": FLUENT["shadow_2"], "press": FLUENT["shadow_1"]}


class Card(tk.Frame):
    """纸感卡片：细边框 + 暖白纸卡，内容放在 self.body"""

    def __init__(self, parent, title="", **kw):
        super().__init__(parent, bg=FLUENT["card"], bd=0,
                         highlightbackground=FLUENT["input_border"],
                         highlightthickness=1, **kw)
        self.header = None
        if title:
            self.header = tk.Label(self, text=title, font=(FONT_FAMILY, 12, "bold"),
                                   bg=FLUENT["card"], fg=FLUENT["text"])
            self.header.pack(anchor="w", padx=(20, 0), pady=(10, 0))
        self.body = tk.Frame(self, bg=FLUENT["card"])
        self.body.pack(fill="both", expand=True, padx=(20, 20), pady=(8 if title else 10, 10))


class HotkeyKillApp:
    """主应用程序类：集成一键退出游戏和坐标自动登录两大功能"""

    def __init__(self):
        run_as_admin()  # 确保以管理员权限运行（终止进程需要）
        self.cfg = load_config()
        self.accounts = []           # 账号列表
        self.running = False         # 热键监听状态
        self.current_hotkey = None   # 当前注册的热键 ID（用于取消注册）
        self.lock = threading.Lock() # 防止热键触发时的并发冲突

        # 创建主窗口
        self.root = tk.Tk()
        self.root.title("尽量快乐LOL")
        self.root.geometry("1500x900")
        self.root.minsize(900, 700)
        self.root.configure(bg=FLUENT["bg"])
        self._base_w = 1500
        self._base_h = 900
        self._scale = 1.0

        self._try_set_dpi()          # 设置高 DPI 感知
        self._set_titlebar_color()   # 标题栏颜色与背景一致
        self._configure_styles()     # 配置 ttk 样式
        self._build_ui()             # 构建界面
        self._load_ui_from_config()  # 从配置加载初始值到界面
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Configure>", self._on_resize)

    def _on_resize(self, event):
        """窗口缩放时按 min(宽比, 高比) 等比放大字体"""
        if event.widget != self.root:
            return
        w, h = event.width, event.height
        scale = min(w / self._base_w, h / self._base_h)
        if abs(scale - self._scale) < 0.02:
            return
        self._scale = scale
        s = ttk.Style()
        fs = max(8, int(10 * scale))
        s.configure("TLabel", font=(FONT_FAMILY, fs))
        s.configure("TEntry", font=(FONT_FAMILY, fs))
        s.configure("TButton", font=(FONT_FAMILY, fs))
        s.configure("Treeview", font=(FONT_FAMILY, fs + 2), rowheight=max(24, int(36 * scale)))
        s.configure("Treeview.Heading", font=(FONT_FAMILY, fs + 2))
        s.configure("TCheckbutton", font=(FONT_FAMILY, fs))
        self._draw_tabs()

    def _try_set_dpi(self):
        """设置进程 DPI 感知，避免高分辨率屏幕下界面模糊"""
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # 1 = PROCESS_SYSTEM_DPI_AWARE
        except Exception:
            pass  # 旧版 Windows 不支持，忽略

    def _set_titlebar_color(self):
        """设置标题栏颜色与页面背景一致（需要 Windows 11 22H2+）"""
        try:
            self.root.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            # DWMWA_CAPTION_COLOR = 35，Windows 11 22H2+ 支持
            # 颜色格式: COLORREF = 0x00BBGGRR
            bg = FLUENT["bg"].lstrip("#")
            r, g, b = int(bg[0:2], 16), int(bg[2:4], 16), int(bg[4:6], 16)
            colorref = r | (g << 8) | (b << 16)
            DWMWA_CAPTION_COLOR = 35
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, DWMWA_CAPTION_COLOR, ctypes.byref(ctypes.c_int(colorref)), 4
            )
        except Exception:
            pass

    def _configure_styles(self):
        """配置 ttk 控件样式，实现 MiMo Desktop 现代简洁外观"""
        s = ttk.Style()
        s.theme_use("default")

        s.configure("Card.TFrame", background=FLUENT["bg"])

        s.configure("TFrame", background=FLUENT["bg"])

        s.configure("TLabel", background=FLUENT["card"], foreground=FLUENT["text"],
                     font=(FONT_FAMILY, 10))
        s.configure("Sec.TLabel", background=FLUENT["card"], foreground=FLUENT["text_sec"],
                     font=(FONT_FAMILY, 9))
        s.configure("Title.TLabel", background=FLUENT["bg"], foreground=FLUENT["text"],
                     font=(FONT_FAMILY, 20))
        s.configure("CardTitle.TLabel", background=FLUENT["card"], foreground=FLUENT["text"],
                     font=(FONT_FAMILY, 11))

        s.configure("TEntry", fieldbackground=FLUENT["input_bg"], foreground=FLUENT["text"],
                     borderwidth=1, relief="solid", font=(FONT_FAMILY, 10))
        s.map("TEntry", fieldbackground=[("focus", FLUENT["input_bg"])],
               bordercolor=[("focus", FLUENT["input_focus"])])

        s.configure("TButton", font=(FONT_FAMILY, 10), padding=(12, 7))
        s.configure("Accent.TButton", font=(FONT_FAMILY, 11, "bold"), padding=(16, 9))

        s.configure("TCheckbutton", background=FLUENT["card"], foreground=FLUENT["text"],
                     font=(FONT_FAMILY, 10), indicatorcolor=FLUENT["input_bg"],
                     selectcolor=FLUENT["accent"])
        s.map("TCheckbutton", indicatorcolor=[("selected", FLUENT["accent"])])

        # 红线占位行样式
        s.configure("RedLine.Treeview", background=FLUENT["card"], foreground=FLUENT["accent"],
                     font=(FONT_FAMILY, 10), rowheight=36)

        # 表格：行高 36px，选中行淡橙色
        s.configure("Treeview", background=FLUENT["card"], foreground=FLUENT["text"],
                     fieldbackground=FLUENT["card"], font=(FONT_FAMILY, 10), rowheight=36,
                     borderwidth=0)
        s.configure("Treeview.Heading", background=FLUENT["tree_head"], foreground=FLUENT["text_sec"],
                     font=(FONT_FAMILY, 10), relief="flat")
        s.map("Treeview", background=[("selected", FLUENT["tree_sel"])],
               foreground=[("selected", FLUENT["text"])])

        s.configure("Horizontal.TSeparator", background=FLUENT["separator"])

    def _build_ui(self):
        """构建主界面：顶栏 + 下划线标签 + 内容区"""
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(2, weight=1)

        # ── 顶栏：品牌 + 监听状态 ──
        header = tk.Frame(self.root, bg=FLUENT["bg"])
        header.grid(row=0, column=0, sticky="ew", padx=(28, 28), pady=(16, 6))
        mark = tk.Frame(header, bg=FLUENT["accent"], width=20, height=20)
        mark.pack(side="left")
        mark.pack_propagate(False)
        tk.Frame(mark, bg=FLUENT["gold"], width=6, height=6).place(relx=0.62, rely=0.62, anchor="center")
        tk.Label(header, text="尽量快乐LOL", font=(FONT_FAMILY, 15, "bold"),
                 bg=FLUENT["bg"], fg=FLUENT["text"]).pack(side="left", padx=(10, 6))
        tk.Label(header, text="快捷工具", font=(FONT_FAMILY, 10),
                 bg=FLUENT["bg"], fg=FLUENT["text_sec"]).pack(side="left")
        status = tk.Frame(header, bg=FLUENT["shadow_3"])
        status.pack(side="right", ipadx=10, ipady=3)
        self.status_dot = tk.Canvas(status, width=10, height=10,
                                    bg=FLUENT["shadow_3"], highlightthickness=0)
        self.status_dot.pack(side="left", padx=(0, 6))
        self.status_dot_item = self.status_dot.create_oval(
            1, 1, 9, 9, fill=FLUENT["text_sec"], outline="")
        self.status_label = tk.Label(status, text="已停止", font=(FONT_FAMILY, 10),
                                     bg=FLUENT["shadow_3"], fg=FLUENT["text_sec"])
        self.status_label.pack(side="left")

        # ── 标签栏 ──
        self.tab_names = ["一键退出游戏", "自动登录"]
        self.current_tab = 0
        self.tab_hover = -1
        self.tab_bar = tk.Canvas(self.root, bg=FLUENT["bg"], highlightthickness=0,
                                 height=44, bd=0)
        self.tab_bar.grid(row=1, column=0, sticky="ew", padx=(28, 28), pady=(0, 6))
        self.tab_bar.bind("<Button-1>", self._on_tab_click)
        self.tab_bar.bind("<Motion>", self._on_tab_hover)
        self.tab_bar.bind("<Leave>", lambda e: self._clear_hover())
        self.tab_bar.bind("<Configure>", lambda e: self._draw_tabs())

        # ── 内容容器 ──
        self.content_frame = tk.Frame(self.root, bg=FLUENT["bg"])
        self.content_frame.grid(row=2, column=0, sticky="nsew",
                                padx=(28, 28), pady=(0, 20))
        self.content_frame.columnconfigure(0, weight=1)
        self.content_frame.rowconfigure(0, weight=1)

        self.tab_frames = []
        for _ in range(2):
            f = tk.Frame(self.content_frame, bg=FLUENT["bg"])
            f.grid(row=0, column=0, sticky="nsew")
            self.tab_frames.append(f)

        self._build_tab_kill(self.tab_frames[0])
        self._build_tab_login(self.tab_frames[1])

        self.tab_frames[1].grid_remove()
        self.root.after(50, self._draw_tabs)

    def _draw_tabs(self):
        """简洁标签：选中墨黑文字 + 姜黄短下划线"""
        self.tab_bar.delete("all")
        bar_h = 44
        fs = max(10, int(11 * self._scale))
        x = 4
        self._tab_rects = []
        for i, name in enumerate(self.tab_names):
            w = sum(14 if ord(c) > 127 else 7 for c in name) + 24
            active = (i == self.current_tab)
            hover = (i == self.tab_hover)
            self.tab_bar.create_text(
                x + w / 2, bar_h // 2 - 2, text=name,
                fill=FLUENT["text"] if active else FLUENT["text_sec"],
                font=(FONT_FAMILY, fs, "bold" if active else "normal"))
            if active:
                self.tab_bar.create_rectangle(x + 16, bar_h - 6, x + w - 16, bar_h - 3,
                                              fill=FLUENT["gold"], outline="")
            elif hover:
                self.tab_bar.create_rectangle(x + 16, bar_h - 5, x + w - 16, bar_h - 4,
                                              fill=FLUENT["shadow_1"], outline="")
            self._tab_rects.append((x, 0, x + w, bar_h, i))
            x += w + 18

    def _make_toggle(self, parent, variable, command=None):
        """纸感开关控件：陶土红为开，暖灰为关"""
        canvas = tk.Canvas(parent, width=44, height=22, bg=FLUENT["card"],
                           highlightthickness=0, bd=0)

        def draw():
            canvas.delete("all")
            on = variable.get()
            fill = FLUENT["accent"] if on else FLUENT["shadow_1"]
            canvas.create_rectangle(2, 2, 42, 20, fill=fill, outline="")
            canvas.create_oval(2, 2, 22, 20, fill=fill, outline="")
            canvas.create_oval(22, 2, 42, 20, fill=fill, outline="")
            cx = 31 if on else 13
            canvas.create_oval(cx - 8, 3, cx + 8, 19,
                               fill=FLUENT["card"], outline="")

        def clicked(_event):
            variable.set(not variable.get())
            draw()
            if command:
                command()

        canvas.bind("<Button-1>", clicked)
        variable.trace_add("write", lambda *_args: draw())
        draw()
        return canvas

    def _set_status(self, running):
        """同步顶栏监听状态"""
        if not hasattr(self, "status_label"):
            return
        self.status_label.configure(
            text="监听中" if running else "已停止",
            fg=FLUENT["accent"] if running else FLUENT["text_sec"])
        self.status_dot.itemconfigure(
            self.status_dot_item,
            fill=FLUENT["accent"] if running else FLUENT["text_sec"])

    def _on_tab_click(self, event):
        for x1, y1, x2, y2, idx in self._tab_rects:
            if x1 <= event.x <= x2 and y1 <= event.y <= y2:
                self._switch_tab(idx)
                break

    def _on_tab_hover(self, event):
        new_hover = -1
        for x1, y1, x2, y2, idx in self._tab_rects:
            if x1 <= event.x <= x2 and y1 <= event.y <= y2:
                if idx != self.current_tab:
                    new_hover = idx
                break
        if new_hover != self.tab_hover:
            self.tab_hover = new_hover
            self._draw_tabs()

    def _clear_hover(self):
        if self.tab_hover != -1:
            self.tab_hover = -1
            self._draw_tabs()

    def _switch_tab(self, idx):
        if idx == self.current_tab:
            return
        self.tab_frames[self.current_tab].grid_remove()
        self.current_tab = idx
        self.tab_frames[idx].grid()
        self._draw_tabs()

    def _build_tab_kill(self, parent):
        """构建"一键退出游戏"选项卡：设置卡片 + 运行日志"""
        parent.columnconfigure(0, weight=3, minsize=520)
        parent.columnconfigure(1, weight=2, minsize=280)
        parent.rowconfigure(0, weight=1)

        left = tk.Frame(parent, bg=FLUENT["bg"])
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        left.rowconfigure(1, weight=1, minsize=180)
        left.columnconfigure(0, weight=1)

        # ── 热键设置 ──
        card1 = Card(left, title="热键设置")
        card1.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        body = card1.body
        r = tk.Frame(body, bg=FLUENT["card"])
        r.pack(fill="x")
        tk.Label(r, text="触发热键", bg=FLUENT["card"], fg=FLUENT["text_sec"],
                 font=(FONT_FAMILY, 10), width=8, anchor="w").pack(side="left")
        self.hotkey_var = tk.StringVar()
        ttk.Entry(r, textvariable=self.hotkey_var, width=20).pack(side="left", padx=(8, 12))
        FluentButton(r, text="录制", command=self._record_hotkey,
                     font=(FONT_FAMILY, 9)).pack(side="left")
        tk.Label(body, text="格式：ctrl+alt+k / shift+f1 等", bg=FLUENT["card"],
                 fg=FLUENT["text_sec"], font=(FONT_FAMILY, 9)).pack(anchor="w", pady=(6, 0))

        # ── 目标进程 ──
        card2 = Card(left, title="目标进程  ·  勾选的进程将被终止")
        card2.grid(row=1, column=0, sticky="nsew", pady=(0, 10))
        body2 = card2.body
        body2.rowconfigure(0, weight=1)
        body2.columnconfigure(0, weight=1)

        self.proc_items = load_processes()
        self.proc_vars = []

        proc_wrap = tk.Frame(body2, bg=FLUENT["card"])
        proc_wrap.grid(row=0, column=0, sticky="nsew", pady=(0, 8))
        proc_wrap.rowconfigure(0, weight=1)
        proc_wrap.columnconfigure(0, weight=1)
        proc_canvas = tk.Canvas(proc_wrap, bg=FLUENT["card"], bd=0, highlightthickness=0)
        proc_canvas.grid(row=0, column=0, sticky="nsew")
        proc_scroll = ttk.Scrollbar(proc_wrap, orient="vertical", command=proc_canvas.yview)
        proc_scroll.grid(row=0, column=1, sticky="ns")
        proc_canvas.configure(yscrollcommand=proc_scroll.set)
        self.proc_canvas = proc_canvas
        self.proc_check_frame = tk.Frame(proc_canvas, bg=FLUENT["card"])
        self._proc_canvas_item = proc_canvas.create_window(
            (0, 0), window=self.proc_check_frame, anchor="nw")
        self.proc_check_frame.bind(
            "<Configure>", lambda e: proc_canvas.configure(scrollregion=proc_canvas.bbox("all")))
        proc_canvas.bind(
            "<Configure>", lambda e: proc_canvas.itemconfig(self._proc_canvas_item, width=e.width))
        self._render_processes()

        abtn = tk.Frame(body2, bg=FLUENT["card"])
        abtn.grid(row=1, column=0, sticky="w")
        FluentButton(abtn, text="添加", command=self._add_process,
                     font=(FONT_FAMILY, 9)).pack(side="left", padx=(0, 6))
        FluentButton(abtn, text="删除勾选", command=self._remove_process,
                     font=(FONT_FAMILY, 9)).pack(side="left", padx=(0, 6))
        FluentButton(abtn, text="从运行中选择", command=self._pick_running,
                     font=(FONT_FAMILY, 9)).pack(side="left")

        # ── 重启进程 ──
        restart_card = Card(left, title="重启进程")
        restart_card.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        rbody = restart_card.body
        row_toggle = tk.Frame(rbody, bg=FLUENT["card"])
        row_toggle.pack(fill="x")
        self.restart_var = tk.BooleanVar(value=False)
        self._make_toggle(row_toggle, self.restart_var,
                          self._persist_restart_settings).pack(side="left")
        tk.Label(row_toggle, text="启用（杀进程后打开）", bg=FLUENT["card"],
                 fg=FLUENT["text"], font=(FONT_FAMILY, 10)).pack(side="left", padx=(10, 0))
        row_path = tk.Frame(rbody, bg=FLUENT["card"])
        row_path.pack(fill="x", pady=(8, 0))
        tk.Label(row_path, text="目标程序", bg=FLUENT["card"], fg=FLUENT["text_sec"],
                 font=(FONT_FAMILY, 10), width=8, anchor="w").pack(side="left")
        self.restart_path_var = tk.StringVar()
        self.restart_entry = ttk.Entry(row_path, textvariable=self.restart_path_var, width=32)
        self.restart_entry.pack(side="left", padx=(8, 8), fill="x", expand=True)
        # 失焦立即保存，避免关窗前意外丢失
        self.restart_entry.bind("<FocusOut>", lambda _e: self._persist_restart_settings())
        FluentButton(row_path, text="浏览", command=self._browse_restart,
                     font=(FONT_FAMILY, 9)).pack(side="left")
        tk.Label(rbody, text="目标进程终止后自动打开，路径永久保存", bg=FLUENT["card"],
                 fg=FLUENT["text_sec"], font=(FONT_FAMILY, 9)).pack(anchor="w", pady=(6, 0))

        # ── 偏好与监听 ──
        card3 = Card(left, title="偏好")
        card3.grid(row=3, column=0, sticky="ew")
        body3 = card3.body
        self.notify_var = tk.BooleanVar(value=True)
        self.log_var = tk.BooleanVar(value=True)
        row_pref = tk.Frame(body3, bg=FLUENT["card"])
        row_pref.pack(fill="x")
        self._make_toggle(row_pref, self.notify_var).pack(side="left")
        tk.Label(row_pref, text="显示通知", bg=FLUENT["card"], fg=FLUENT["text"],
                 font=(FONT_FAMILY, 10)).pack(side="left", padx=(10, 28))
        self._make_toggle(row_pref, self.log_var).pack(side="left")
        tk.Label(row_pref, text="记录日志", bg=FLUENT["card"], fg=FLUENT["text"],
                 font=(FONT_FAMILY, 10)).pack(side="left", padx=(10, 0))
        self.toggle_btn = FluentButton(body3, text="启动监听", command=self._toggle,
                                        style="accent")
        self.toggle_btn.pack(fill="x", pady=(12, 0))

        # ── 运行日志 ──
        right = tk.Frame(parent, bg=FLUENT["bg"])
        right.grid(row=0, column=1, sticky="nsew", padx=(10, 0))
        right.rowconfigure(0, weight=1)
        right.columnconfigure(0, weight=1)
        log_frame = tk.Frame(right, bg=FLUENT["bg"])
        log_frame.grid(row=0, column=0, sticky="nsew")
        log_frame.rowconfigure(1, weight=1)
        log_frame.columnconfigure(0, weight=1)
        tk.Label(log_frame, text="运行日志", font=(FONT_FAMILY, 13, "bold"),
                 bg=FLUENT["bg"], fg=FLUENT["text"]).grid(row=0, column=0, sticky="w", pady=(0, 8))
        self.log_text = tk.Text(log_frame, bg=FLUENT["bg"], fg=FLUENT["text_sec"],
            font=(FONT_MONO, 10), borderwidth=0, state="disabled",
            highlightthickness=0, insertbackground=FLUENT["text"], wrap="word", width=26)
        self.log_text.grid(row=1, column=0, sticky="nsew")

        self.log_visible = True

    def _build_tab_login(self, parent):
        """构建"自动登录"选项卡：登录设置 + 账号管理 + 操作日志"""
        parent.columnconfigure(0, weight=3, minsize=520)
        parent.columnconfigure(1, weight=2, minsize=280)
        parent.rowconfigure(0, weight=1)

        left = tk.Frame(parent, bg=FLUENT["bg"])
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        left.rowconfigure(1, weight=1)
        left.columnconfigure(0, weight=1)

        # ── 登录设置 ──
        c2 = Card(left, title="登录设置")
        c2.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        sbody = c2.body
        r1 = tk.Frame(sbody, bg=FLUENT["card"])
        r1.pack(fill="x")
        tk.Label(r1, text="按键延迟(ms)", bg=FLUENT["card"], fg=FLUENT["text_sec"],
                 font=(FONT_FAMILY, 10), width=12, anchor="w").pack(side="left")
        self.action_delay_var = tk.StringVar(value="50")
        ttk.Entry(r1, textvariable=self.action_delay_var, width=6).pack(side="left", padx=(8, 16))
        FluentButton(r1, text="校准坐标", command=self._calibrate,
                     font=(FONT_FAMILY, 9)).pack(side="left")
        coords = self.cfg.get("input_coords", {}).get("username", {})
        coord_text = (f"已采集坐标 ({coords.get('x')}, {coords.get('y')})"
                      if coords.get("x") else "尚未采集坐标")
        self.coord_label = tk.Label(sbody, text=coord_text, bg=FLUENT["card"],
                                    fg=FLUENT["text_sec"], font=(FONT_FAMILY, 9))
        self.coord_label.pack(anchor="w", pady=(6, 0))
        tk.Label(sbody, text="点击「校准坐标」后，在目标输入框单击左键即可采集位置",
                 bg=FLUENT["card"], fg=FLUENT["text_sec"],
                 font=(FONT_FAMILY, 9)).pack(anchor="w", pady=(2, 0))

        # ── 账号管理 ──
        c3 = Card(left, title="账号管理  ·  双击可编辑")
        c3.grid(row=1, column=0, sticky="nsew")
        abody = c3.body
        abody.rowconfigure(0, weight=1)
        abody.columnconfigure(0, weight=1)

        tree_wrap = tk.Frame(abody, bg=FLUENT["card"])
        tree_wrap.grid(row=0, column=0, sticky="nsew", pady=(0, 10))
        tree_wrap.rowconfigure(0, weight=1)
        tree_wrap.columnconfigure(0, weight=1)

        cols = ("account", "password", "name")
        self.acc_tree = ttk.Treeview(tree_wrap, columns=cols, show="headings", height=10)
        self.acc_tree.heading("account", text="账号")
        self.acc_tree.heading("password", text="密码")
        self.acc_tree.heading("name", text="备注")
        self.acc_tree.column("account", width=180, minwidth=150, anchor="center")
        self.acc_tree.column("password", width=180, minwidth=150, anchor="center")
        self.acc_tree.column("name", width=160, minwidth=120, anchor="center")
        self.acc_tree.grid(row=0, column=0, sticky="nsew")
        self.acc_tree.tag_configure("redline", foreground=FLUENT["accent"])

        self._overlay_canvas = tk.Canvas(tree_wrap, bg=FLUENT["card"],
                                         highlightthickness=0, bd=0)
        self._overlay_canvas.place_forget()
        self._bounce_animating = False

        def on_mousewheel(event):
            if hasattr(self, '_red_line_iid'):
                bbox = self.acc_tree.bbox(self._red_line_iid)
                if bbox and event.delta < 0:
                    self._do_bounce(event.delta)
                    return
            self.acc_tree.yview_scroll(int(-1 * (event.delta / 120)), "units")
            self.root.after(10, self._update_tree_overlay)

        def on_tree_configure(_event):
            self.root.after(100, self._update_tree_overlay)

        self.acc_tree.bind("<MouseWheel>", on_mousewheel)
        tree_wrap.bind("<Configure>", on_tree_configure)

        abtn = tk.Frame(abody, bg=FLUENT["card"])
        abtn.grid(row=1, column=0, sticky="w", pady=(0, 10))
        FluentButton(abtn, text="添加", command=self._add_account,
                     font=(FONT_FAMILY, 9)).pack(side="left", padx=(0, 6))
        FluentButton(abtn, text="编辑", command=self._edit_account,
                     font=(FONT_FAMILY, 9)).pack(side="left", padx=(0, 6))
        FluentButton(abtn, text="删除", command=self._del_account,
                     font=(FONT_FAMILY, 9)).pack(side="left", padx=(0, 6))
        FluentButton(abtn, text="导入", command=self._import_accounts,
                     font=(FONT_FAMILY, 9)).pack(side="left")

        self.acc_tree.bind("<Double-1>", self._on_tree_double_click)

        self.login_btn = FluentButton(abody, text="一键登录",
                                       command=self._do_login,
                                       style="accent")
        self.login_btn.grid(row=2, column=0, sticky="ew")

        # ── 操作日志 ──
        right = tk.Frame(parent, bg=FLUENT["bg"])
        right.grid(row=0, column=1, sticky="nsew", padx=(10, 0))
        right.rowconfigure(0, weight=1)
        right.columnconfigure(0, weight=1)
        log_frame2 = tk.Frame(right, bg=FLUENT["bg"])
        log_frame2.grid(row=0, column=0, sticky="nsew")
        log_frame2.rowconfigure(1, weight=1)
        log_frame2.columnconfigure(0, weight=1)
        tk.Label(log_frame2, text="操作日志", font=(FONT_FAMILY, 13, "bold"),
                 bg=FLUENT["bg"], fg=FLUENT["text"]).grid(row=0, column=0, sticky="w", pady=(0, 8))
        self.login_log = tk.Text(log_frame2, bg=FLUENT["bg"], fg=FLUENT["text_sec"],
            font=(FONT_MONO, 10), borderwidth=0, state="disabled",
            highlightthickness=0, wrap="word", width=26)
        self.login_log.grid(row=1, column=0, sticky="nsew")

    def _get_visible_rows(self):
        """获取 Treeview 可视区域能显示的行数"""
        if not hasattr(self, 'acc_tree'):
            return 10
        h = self.acc_tree.winfo_height()
        row_h = 36  # 与 style 中 rowheight 一致
        return max(1, h // row_h)

    def _update_tree_overlay(self):
        """永久遮罩：始终覆盖可视区最后一行的下半截"""
        if not hasattr(self, '_overlay_canvas'):
            return
        self._overlay_canvas.delete("all")
        children = self.acc_tree.get_children()
        if not children:
            self._overlay_canvas.place_forget()
            return

        tree_h = self.acc_tree.winfo_height()
        tree_w = self.acc_tree.winfo_width()
        row_h = 36
        clip_h = row_h // 2

        # 遮罩永久存在：覆盖可视区底部半行
        self._overlay_canvas.place(x=0, y=tree_h - clip_h, relwidth=1.0, height=clip_h)
        self._overlay_canvas.create_rectangle(0, 0, tree_w, clip_h,
                                               fill=FLUENT["card"], outline="")
        # 透传鼠标事件
        self._overlay_canvas.bind("<Button-1>", lambda e: self.acc_tree.event_generate("<Button-1>", x=e.x, y=e.y + (tree_h - clip_h)))
        self._overlay_canvas.bind("<Double-Button-1>", lambda e: self.acc_tree.event_generate("<Double-Button-1>", x=e.x, y=e.y + (tree_h - clip_h)))
        self._overlay_canvas.bind("<MouseWheel>", lambda e: self.acc_tree.event_generate("<MouseWheel>", delta=e.delta))

    def _do_bounce(self, delta):
        """滚动反弹：小幅弹跳，弹回后红线仍可见"""
        if self._bounce_animating:
            return
        self._bounce_animating = True
        direction = 1 if delta > 0 else -1

        # 记录当前滚动位置
        cur_pos = self.acc_tree.yview()[0]

        # 临时添加 3 行空行制造滚动空间
        temp_ids = []
        for _ in range(3):
            tid = self.acc_tree.insert("", tk.END, values=("", "", ""))
            temp_ids.append(tid)

        # 小幅弹出
        offset = cur_pos + 0.03 * direction
        self.acc_tree.yview_moveto(max(0, min(1, offset)))

        def snap_back():
            # 弹回到原位置（红线仍可见）
            self.acc_tree.yview_moveto(cur_pos)
            for tid in temp_ids:
                try:
                    self.acc_tree.delete(tid)
                except Exception:
                    pass
            self._bounce_animating = False
            self.root.after(50, self._update_tree_overlay)
        self.root.after(120, snap_back)

    def _wlog(self, msg):
        """向操作日志区域追加一行带时间戳的日志"""
        try:
            ts = datetime.now().strftime("%H:%M:%S")
            line = f"[{ts}] {msg}\n"
            self.login_log.configure(state="normal")   # 临时启用编辑
            self.login_log.insert(tk.END, line)
            self.login_log.see(tk.END)                 # 自动滚动到底部
            self.login_log.configure(state="disabled")  # 恢复只读
        except tk.TclError:
            pass

    def _load_ui_from_config(self):
        """从配置文件和账号文件加载初始值填充到界面控件"""
        # 填充热键设置
        self.hotkey_var.set(self.cfg.get("hotkey", "ctrl+alt+k"))
        self.notify_var.set(self.cfg.get("show_notification", True))
        self.log_var.set(self.cfg.get("log_to_file", True))
        # 填充目标进程列表（含勾选状态）
        self.proc_items = load_processes()
        self._render_processes()
        # 填充重启进程设置（优先独立文件，先赋值再挂监听，避免加载时误触发保存）
        saved_restart = load_restart_settings()
        if saved_restart is not None:
            enabled, target = saved_restart
        else:
            enabled = self.cfg.get("restart_enabled", False)
            target = self.cfg.get("restart_target", "")
            # 首次运行时把现有配置里的路径迁移到独立文件
            try:
                save_restart_settings(enabled, target)
            except Exception:
                pass
        self.restart_var.set(enabled)
        self.restart_path_var.set(target)
        self._restart_save_job = None
        self.restart_path_var.trace_add("write", self._on_restart_path_changed)
        # 填充登录设置
        self.action_delay_var.set(str(self.cfg.get("action_delay", 50)))
        # 填充账号表格
        self.accounts = load_accounts()
        for acc in self.accounts:
            self.acc_tree.insert("", tk.END, values=(acc.get("account", ""), acc.get("password", ""), acc.get("name", "")))
        # 插入红线
        self._refresh_red_line()
        self._update_window_height()
        self.root.after(300, self._update_tree_overlay)

    def _update_window_height(self):
        """根据账号数量动态调整窗口高度，最多不超过屏幕 85%"""
        count = len(self.acc_tree.get_children())
        row_h = 32  # Treeview 每行高度（像素）
        base_h = 900  # 基础窗口高度
        extra = max(0, count - 10) * row_h  # 超过 10 个账号后每多一个加一行高度
        new_h = min(base_h + extra, int(self.root.winfo_screenheight() * 0.9))
        self.root.geometry(f"1500x{new_h}")

    def _save_ui_to_config(self):
        """将界面当前状态保存到配置文件和账号文件"""
        if hasattr(self, "proc_vars"):
            self._sync_process_items()
        processes = getattr(self, "proc_items", [])
        accounts = []
        for item in self.acc_tree.get_children():
            vals = self.acc_tree.item(item, "values")
            if vals[0]:  # 只保存有账号的行（跳过空行）
                accounts.append({"account": vals[0], "password": vals[1], "name": vals[2]})
        self.accounts = accounts
        # 文件被 WPS/Excel 等占用时不要阻断界面操作（例如“启动监听”）
        for label, fn in (
            ("账号文件", lambda: save_accounts(accounts)),
            ("进程列表", lambda: save_processes(processes)),
        ):
            try:
                fn()
            except Exception as e:
                self._log(f"! {label}保存失败（可能被其他程序占用）: {e}")
        try:
            delay_value = int(self.action_delay_var.get() or 50)
        except ValueError:
            delay_value = 50
        patch = {
            "hotkey": self.hotkey_var.get().strip(),
            "show_notification": self.notify_var.get(),
            "log_to_file": self.log_var.get(),
            "action_delay": delay_value,
            "restart_enabled": self.restart_var.get() if hasattr(self, "restart_var") else False,
            "restart_target": self.restart_path_var.get().strip() if hasattr(self, "restart_path_var") else "",
        }
        try:
            # 合并写回：保留 input_coords 等未在界面上显示的字段
            self.cfg = update_config(patch)
        except Exception as e:
            self._log(f"! 配置保存失败: {e}")

    def _refresh_red_line(self):
        """删除旧红线行，在真实账号下面第三行重新插入"""
        if hasattr(self, '_red_line_iid'):
            try:
                self.acc_tree.delete(self._red_line_iid)
            except Exception:
                pass
        children = self.acc_tree.get_children()
        real_last_idx = -1
        for idx, iid in enumerate(children):
            vals = self.acc_tree.item(iid, "values")
            if vals[0]:
                real_last_idx = idx
        insert_at = real_last_idx + 3
        while len(self.acc_tree.get_children()) < insert_at:
            self.acc_tree.insert("", tk.END, values=("", "", ""))
        # 用连续横线字符确保可见
        line_text = "━" * 30
        children = self.acc_tree.get_children()
        if insert_at < len(children):
            self._red_line_iid = self.acc_tree.insert("", insert_at, values=("", line_text, ""), tags=("redline",))
        else:
            self._red_line_iid = self.acc_tree.insert("", tk.END, values=("", line_text, ""), tags=("redline",))

    def _find_account(self, account_id):
        """按账号 ID 在账号列表中查找，返回账号字典或 None"""
        for acc in self.accounts:
            if acc.get("account") == account_id:
                return acc
        return None

    def _log(self, msg):
        """向一键退出游戏的日志区域追加一行带时间戳的日志"""
        try:
            ts = datetime.now().strftime("%H:%M:%S")
            line = f"[{ts}] {msg}\n"
            self.log_text.configure(state="normal")
            self.log_text.insert(tk.END, line)
            self.log_text.see(tk.END)
            self.log_text.configure(state="disabled")
        except tk.TclError:
            pass

    def _record_hotkey(self):
        """弹出热键录制对话框：用户按下组合键后自动识别并设置"""
        dlg = tk.Toplevel(self.root)
        dlg.title("录制热键")
        dlg.geometry("380x180")
        dlg.configure(bg=FLUENT["bg"])
        dlg.resizable(False, False)
        dlg.grab_set()
        dlg.transient(self.root)
        tk.Label(dlg, text="按下想要的组合键…", font=(FONT_FAMILY, 12),
                 bg=FLUENT["bg"], fg=FLUENT["text_sec"]).pack(pady=32)
        hint = tk.Label(dlg, text="", font=(FONT_FAMILY, 14),
                        bg=FLUENT["bg"], fg=FLUENT["accent"])
        hint.pack()
        pressed = set()  # 记录当前按下的键
        def on_key(e):
            if e.event_type == "down":
                pressed.add(e.name)
                hint.configure(text=" + ".join(sorted(pressed)))  # 实时显示按键
            if e.event_type == "up" and pressed:
                combo = "+".join(sorted(pressed))  # 按字母排序拼接
                keyboard.unhook_all()  # 取消键盘钩子
                self.hotkey_var.set(combo)
                dlg.destroy()
        keyboard.hook(on_key)  # 注册全局键盘钩子

    def _render_processes(self):
        """按 self.proc_items 重建带勾选框的进程列表"""
        for widget in self.proc_check_frame.winfo_children():
            widget.destroy()
        self.proc_vars = []
        for item in self.proc_items:
            var = tk.BooleanVar(value=item.get("enabled", True))
            row = tk.Frame(self.proc_check_frame, bg=FLUENT["card"])
            row.pack(fill="x", pady=2)
            ttk.Checkbutton(row, text=item["name"], variable=var,
                            command=self._save_ui_to_config).pack(side="left", anchor="w")
            self.proc_vars.append({"name": item["name"], "var": var})
        region = self.proc_canvas.bbox("all")
        if region:
            self.proc_canvas.configure(scrollregion=region)

    def _sync_process_items(self):
        """把界面勾选状态写回 self.proc_items"""
        self.proc_items = [
            {"name": entry["name"], "enabled": entry["var"].get()}
            for entry in self.proc_vars
        ]
        return self.proc_items

    def _add_process(self):
        """弹出输入对话框，手动添加一个进程名到目标列表（默认勾选）"""
        name = simpledialog.askstring("添加进程", "输入进程名 (如 notepad.exe):", parent=self.root)
        if name and name.strip():
            self._sync_process_items()
            name = name.strip()
            if not any(i["name"].lower() == name.lower() for i in self.proc_items):
                self.proc_items.append({"name": name, "enabled": True})
                self._render_processes()
                self._save_ui_to_config()

    def _remove_process(self):
        """删除当前勾选的进程项"""
        checked = {entry["name"] for entry in self.proc_vars if entry["var"].get()}
        if not checked:
            messagebox.showinfo("提示", "请先勾选要删除的进程")
            return
        self._sync_process_items()
        before = len(self.proc_items)
        self.proc_items = [i for i in self.proc_items if i["name"] not in checked]
        self._render_processes()
        self._save_ui_to_config()
        self._log(f"已删除 {before - len(self.proc_items)} 个目标进程")

    def _pick_running(self):
        """弹出对话框列出当前运行的所有进程，双击即可添加到目标列表"""
        win = tk.Toplevel(self.root)
        win.title("选择运行中的进程")
        win.geometry("480x540")
        win.configure(bg=FLUENT["bg"])
        win.grab_set()
        win.transient(self.root)
        tk.Label(win, text="双击添加到目标列表", font=(FONT_FAMILY, 10),
                 bg=FLUENT["bg"], fg=FLUENT["text_sec"]).pack(pady=12)
        lb = tk.Listbox(win, bg=FLUENT["card"], fg=FLUENT["text"],
            selectbackground=FLUENT["tree_sel"], selectforeground=FLUENT["accent"],
            font=(FONT_FAMILY, 10), borderwidth=0, relief="flat", highlightthickness=0)
        lb.pack(fill="both", expand=True, padx=18, pady=(0, 14))
        # 遍历所有运行中的进程，去重并排序
        procs = sorted(set(
            p.info["name"] for p in psutil.process_iter(["name"])
            if p.info["name"] and p.info["name"] != "System"
        ), key=str.lower)
        for p in procs:
            lb.insert(tk.END, p)
        def on_dbl(event):
            s = lb.curselection()
            if s:
                name = lb.get(s[0])
                self._sync_process_items()
                if not any(i["name"].lower() == name.lower() for i in self.proc_items):
                    self.proc_items.append({"name": name, "enabled": True})
                    self._render_processes()
                    self._save_ui_to_config()
                win.destroy()
        lb.bind("<Double-Button-1>", on_dbl)

    def _on_restart_path_changed(self, *_args):
        """重启路径输入时延迟保存，输入过程中不会每次按键都写盘"""
        job = getattr(self, "_restart_save_job", None)
        if job:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        self._restart_save_job = self.root.after(400, self._persist_restart_settings)

    def _persist_restart_settings(self):
        """立即把重启进程的启用状态与路径写入配置，不依赖关窗时机"""
        job = getattr(self, "_restart_save_job", None)
        if job:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        self._restart_save_job = None
        if not hasattr(self, "restart_path_var"):
            return
        patch = {
            "restart_enabled": self.restart_var.get(),
            "restart_target": self.restart_path_var.get().strip(),
        }
        # 独立文件优先保存，确保即使 config.json 被其他版本覆盖也不丢失
        try:
            save_restart_settings(patch["restart_enabled"], patch["restart_target"])
        except Exception as e:
            self._log(f"! 重启设置独立文件保存失败: {e}")
        try:
            self.cfg = update_config(patch)
        except Exception as e:
            self._log(f"! 重启设置保存失败: {e}")

    def _browse_restart(self):
        """为“重启进程”选择要打开的程序"""
        from tkinter import filedialog
        path = filedialog.askopenfilename(
            title="选择要启动的程序",
            filetypes=[("可执行文件 / 链接", "*.exe;*.lnk;*.bat;*.cmd"), ("所有文件", "*.*")]
        )
        if path:
            self.restart_path_var.set(path)
            self._persist_restart_settings()

    def _restart_target(self):
        """在目标进程被终止后打开指定的程序或链接"""
        target = self.restart_path_var.get().strip().strip('"')
        if not target:
            self._log("? 重启进程已启用，但未填写目标程序")
            return
        try:
            if target.lower().startswith(("http://", "https://")):
                import webbrowser
                webbrowser.open(target)
                self._log(f"✓ 已打开链接: {target}")
            elif os.path.exists(target):
                os.startfile(target)
                self._log(f"✓ 已启动程序: {target}")
            else:
                self._log(f"✗ 目标程序不存在: {target}")
        except Exception as e:
            self._log(f"✗ 启动目标程序失败: {e}")

    def _toggle(self):
        """切换监听状态（启动/停止）"""
        if self.running:
            self._stop()
        else:
            self._start()

    def _start(self):
        """注册全局热键并开始监听，按钮变为红色停止监听"""
        hotkey = self.hotkey_var.get().strip()
        if not hotkey:
            messagebox.showwarning("提示", "请先设置热键")
            return
        self._sync_process_items()
        processes = [i["name"] for i in self.proc_items if i["enabled"]]
        if not processes:
            messagebox.showwarning("提示", "请先添加并勾选至少一个目标进程")
            return
        self._save_ui_to_config()
        try:
            # 注册全局热键，触发时通过 after 在主线程执行 _do_kill
            self.current_hotkey = keyboard.add_hotkey(hotkey, lambda: self.root.after(0, self._do_kill))
        except ValueError as e:
            messagebox.showerror("热键错误", f"无效的热键格式: {e}")
            return
        self.running = True
        self._set_status(True)
        # 切换按钮为停止态
        try:
            c = FluentButton._calc_colors("danger")
            self.toggle_btn.configure(text="停止监听", bg=c["bg"], fg=c["fg"],
                                       activebackground=c["press"])
            self.toggle_btn._default_bg = c["bg"]
            self.toggle_btn._hover_bg = c["hover"]
            self.toggle_btn._press_bg = c["press"]
        except tk.TclError:
            pass
        self._log(f"监听已启动 | 热键: {hotkey} | 目标: {', '.join(processes)}")

    def _stop(self):
        """取消热键注册并停止监听，按钮恢复为主题色启动监听"""
        if self.current_hotkey is not None:
            try:
                keyboard.remove_hotkey(self.current_hotkey)
            except Exception:
                pass
            self.current_hotkey = None
        self.running = False
        self._set_status(False)
        # 切换按钮为启动态
        try:
            c = FluentButton._calc_colors("accent")
            self.toggle_btn.configure(text="启动监听", bg=c["bg"], fg=c["fg"],
                                       activebackground=c["press"])
            self.toggle_btn._default_bg = c["bg"]
            self.toggle_btn._hover_bg = c["hover"]
            self.toggle_btn._press_bg = c["press"]
        except tk.TclError:
            pass
        self._log("监听已停止")

    def _do_kill(self):
        """热键触发时执行：终止勾选的目标进程，然后按需重启指定程序"""
        with self.lock:  # 防止快速连按导致并发
            enabled = [i for i in load_processes() if i.get("enabled", True)]
            names = [i["name"].lower() for i in enabled]
            killed, failed = [], []
            # 遍历所有运行中的进程
            for proc in psutil.process_iter(["pid", "name"]):
                pname = proc.info["name"]
                if pname and pname.lower() in names:
                    try:
                        psutil.Process(proc.info["pid"]).kill()  # 强制终止进程
                        killed.append(f"{pname}(PID:{proc.info['pid']})")
                    except (psutil.NoSuchProcess, psutil.AccessDenied) as e:
                        failed.append(f"{pname}: {e}")
            # 记录结果
            if killed:
                self._log(f"✓ 已终止: {', '.join(killed)}")
            if failed:
                self._log(f"✗ 失败: {', '.join(failed)}")
            if not killed and not failed:
                self._log(f"? 未找到: {', '.join(i['name'] for i in enabled)}")
            # 勾选了“重启进程”时，在杀进程后打开指定程序
            if self.restart_var.get():
                self.root.after(800, self._restart_target)

    def _add_account(self):
        """在账号表格末尾添加一行空行供用户填写"""
        self.acc_tree.insert("", tk.END, values=("", "", ""))
        self._refresh_red_line()
        self._update_window_height()

    def _on_tree_double_click(self, event):
        """双击表格单元格时，在原位创建内联编辑框进行编辑"""
        region = self.acc_tree.identify_region(event.x, event.y)
        if region != "cell":
            return  # 只处理单元格区域的双击
        column = self.acc_tree.identify_column(event.x)
        item = self.acc_tree.identify_row(event.y)
        if not item or not column:
            return

        # 获取列索引（identify_column 返回 "#1", "#2", "#3" 格式）
        col_idx = int(column.replace("#", "")) - 1
        if col_idx < 0 or col_idx > 2:
            return

        # 获取当前单元格的值
        vals = self.acc_tree.item(item, "values")
        current_val = vals[col_idx]

        # 获取单元格在画布中的位置和尺寸
        bbox = self.acc_tree.bbox(item, column)
        if not bbox:
            return

        x, y, width, height = bbox

        # 在单元格位置创建内联编辑框
        entry = tk.Entry(self.acc_tree, font=(FONT_FAMILY, 10), relief="solid", borderwidth=1,
                         highlightthickness=1, highlightcolor=FLUENT["input_focus"],
                         highlightbackground=FLUENT["input_border"])
        entry.place(x=x, y=y, width=width, height=height)
        entry.insert(0, current_val)
        entry.select_range(0, tk.END)  # 全选
        entry.focus_set()

        def on_confirm(event=None):
            """确认编辑：更新表格值并保存到文件"""
            new_val = entry.get().strip()
            entry.destroy()
            new_vals = list(vals)
            new_vals[col_idx] = new_val
            self.acc_tree.item(item, values=new_vals)
            self._save_accounts_from_tree()

        def on_cancel(event=None):
            """取消编辑：销毁编辑框"""
            entry.destroy()

        entry.bind("<Return>", on_confirm)    # 回车确认
        entry.bind("<Escape>", on_cancel)     # Esc 取消
        entry.bind("<FocusOut>", on_confirm)  # 失去焦点也确认

    def _save_accounts_from_tree(self):
        """从 Treeview 表格中提取所有有效账号并保存到文件"""
        accounts = []
        for item in self.acc_tree.get_children():
            vals = self.acc_tree.item(item, "values")
            if vals[0]:
                accounts.append({"account": vals[0], "password": vals[1], "name": vals[2]})
        self.accounts = accounts
        save_accounts(accounts)
        self._refresh_red_line()

    def _edit_account(self):
        """弹出编辑对话框修改选中账号的信息"""
        sel = self.acc_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选择一个账号")
            return
        item = sel[0]
        vals = self.acc_tree.item(item, "values")
        # 创建编辑对话框
        dlg = tk.Toplevel(self.root)
        dlg.title("编辑账号")
        dlg.geometry("420x220")
        dlg.configure(bg=FLUENT["bg"])
        dlg.resizable(False, False)
        dlg.grab_set()
        dlg.transient(self.root)

        container = tk.Frame(dlg, bg=FLUENT["bg"])
        container.pack(fill="both", expand=True, padx=22, pady=22)

        tk.Label(container, text="编辑账号", font=(FONT_FAMILY, 14),
                 bg=FLUENT["bg"], fg=FLUENT["text"]).pack(anchor="w", pady=(0, 18))

        fields = tk.Frame(container, bg=FLUENT["bg"])
        fields.pack(fill="x")

        tk.Label(fields, text="账号", bg=FLUENT["bg"], fg=FLUENT["text"],
                 font=(FONT_FAMILY, 10)).grid(row=0, column=0, sticky="w", pady=(0, 10))
        acc_var = tk.StringVar(value=vals[0])
        ttk.Entry(fields, textvariable=acc_var, width=30).grid(row=0, column=1, sticky="ew", pady=(0, 10))

        tk.Label(fields, text="密码", bg=FLUENT["bg"], fg=FLUENT["text"],
                 font=(FONT_FAMILY, 10)).grid(row=1, column=0, sticky="w", pady=(0, 10))
        pwd_var = tk.StringVar(value=vals[1])
        ttk.Entry(fields, textvariable=pwd_var, width=30).grid(row=1, column=1, sticky="ew", pady=(0, 10))

        tk.Label(fields, text="备注", bg=FLUENT["bg"], fg=FLUENT["text"],
                 font=(FONT_FAMILY, 10)).grid(row=2, column=0, sticky="w", pady=(0, 10))
        name_var = tk.StringVar(value=vals[2])
        ttk.Entry(fields, textvariable=name_var, width=30).grid(row=2, column=1, sticky="ew", pady=(0, 10))

        fields.columnconfigure(1, weight=1)

        btn_frame = tk.Frame(container, bg=FLUENT["bg"])
        btn_frame.pack(fill="x", pady=(16, 0))

        def on_ok():
            new_acc = acc_var.get().strip()
            new_pwd = pwd_var.get().strip()
            new_name = name_var.get().strip()
            if not new_acc:
                messagebox.showwarning("提示", "账号不能为空", parent=dlg)
                return
            self.acc_tree.item(item, values=(new_acc, new_pwd, new_name))
            # 更新 accounts 列表
            for a in self.accounts:
                if a.get("account") == vals[0]:
                    a["account"] = new_acc
                    a["password"] = new_pwd
                    a["name"] = new_name
                    break
            else:
                if new_acc:
                    self.accounts.append({"account": new_acc, "password": new_pwd, "name": new_name})
            save_accounts(self.accounts)
            self._refresh_red_line()
            dlg.destroy()

        FluentButton(btn_frame, text="取消", command=dlg.destroy).pack(side="right", padx=(8, 0))
        FluentButton(btn_frame, text="确定", command=on_ok, style="accent").pack(side="right")

    def _del_account(self):
        """删除选中的账号行，并补充空行保持至少 10 行"""
        sel = self.acc_tree.selection()
        if not sel:
            return
        vals = self.acc_tree.item(sel[0], "values")
        self.acc_tree.delete(sel[0])
        # 同步删除 accounts 列表中的对应项
        self.accounts = [a for a in self.accounts if a.get("account") != vals[0]]
        save_accounts(self.accounts)
        self._refresh_red_line()
        self._update_window_height()

    def _import_accounts(self):
        """从CSV或JSON文件导入账号列表（自动跳过重复项）"""
        from tkinter import filedialog
        path = filedialog.askopenfilename(
            title="选择账号文件",
            filetypes=[("CSV文件", "*.csv"), ("JSON文件", "*.json"), ("所有文件", "*.*")],
            initialdir=os.path.dirname(os.path.abspath(__file__))
        )
        if not path:
            return
        try:
            imported = []
            if path.lower().endswith('.csv'):
                # 读取CSV文件
                with open(path, "r", encoding="utf-8-sig") as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        imported.append({
                            "account": row.get("账号", ""),
                            "password": row.get("密码", ""),
                            "name": row.get("备注", "")
                        })
            else:
                # 读取JSON文件
                with open(path, "r", encoding="utf-8") as f:
                    imported = json.load(f)
            
            if not isinstance(imported, list):
                messagebox.showerror("格式错误", "文件内容格式不正确")
                return
            
            existing = {a.get("account") for a in self.accounts}  # 已有账号集合
            added = 0
            for acc in imported:
                if not isinstance(acc, dict) or not acc.get("account"):
                    continue  # 跳过无效条目
                if acc["account"] in existing:
                    continue  # 跳过重复账号
                self.acc_tree.insert("", tk.END, values=(
                    acc["account"], acc.get("password", ""), acc.get("name", "")
                ))
                self.accounts.append(acc)
                existing.add(acc["account"])
                added += 1
            save_accounts(self.accounts)
            self._refresh_red_line()
            self._update_window_height()
            messagebox.showinfo("导入完成", f"成功导入 {added} 个账号")
        except Exception as e:
            messagebox.showerror("导入失败", str(e))

    def _calibrate(self):
        """坐标校准：检测到鼠标左键单击时，把当时的鼠标位置作为账号输入框坐标"""
        messagebox.showinfo("坐标校准",
            "即将开始校准，请点击：\n\n"
            "账号输入框\n\n"
            "单击左键后自动采集当前鼠标位置")

        self._wlog("坐标校准开始...")

        def capture_points():
            """在后台线程轮询鼠标左键，按下时读取当前指针坐标"""
            if not HAS_PYAUTOGUI:
                self._wlog("错误: 未安装 pyautogui")
                return

            # 稍等一下，避免关闭弹窗的那次点击被误判
            time.sleep(0.2)
            self.root.after(0, lambda: self._wlog("请左键点击: 账号输入框"))

            deadline = time.time() + 60  # 最多等待 60 秒，防止线程永久挂起
            while time.time() < deadline:
                if user32.GetAsyncKeyState(0x01) & 0x8000:  # 0x01 = 鼠标左键
                    x, y = pyautogui.position()  # 读取按下瞬间的鼠标坐标
                    coords = {"username": {"x": x, "y": y}}
                    self.root.after(0, lambda px=x, py=y: self._wlog(f"  账号输入框: ({px}, {py})"))
                    break
                time.sleep(0.02)
            else:
                self.root.after(0, lambda: self._wlog("✗ 校准超时，未检测到鼠标左键点击"))
                return

            # 保存坐标到全局配置（合并写回，保留重启设置等字段）
            self.cfg["input_coords"] = coords
            try:
                self.cfg = update_config({"input_coords": coords})
                px, py = coords["username"]["x"], coords["username"]["y"]
                self.root.after(0, lambda: self._wlog("✓ 坐标校准完成并已保存"))
                self.root.after(0, lambda x=px, y=py: self.coord_label.configure(
                    text=f"已采集坐标 ({x}, {y})") if hasattr(self, "coord_label") else None)
            except Exception as e:
                self.root.after(0, lambda err=e: self._wlog(f"! 坐标保存失败: {err}"))

        threading.Thread(target=capture_points, daemon=True).start()

    def _do_login(self):
        """一键登录入口：校验参数后隐藏主窗口，启动后台登录线程"""
        if not HAS_PYAUTOGUI:
            messagebox.showerror("错误", "未安装 pyautogui，请运行: pip install pyautogui")
            return
        sel = self.acc_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选择一个账号")
            return
        vals = self.acc_tree.item(sel[0], "values")
        account = vals[0]
        password = vals[1]
        if not account or not password:
            messagebox.showwarning("提示", "账号或密码为空，请编辑账号信息")
            return

        # 从全局配置读取校准坐标
        coords = self.cfg.get("input_coords", {})
        if not coords.get("username", {}).get("x"):
            messagebox.showwarning("提示", "坐标未校准，请先点击「校准坐标」")
            return

        # 按要求不再自动隐藏主窗口，登录过程保持界面可见
        # 在后台线程执行登录操作
        try:
            threading.Thread(target=self._login_worker, args=(account, password, coords), daemon=True).start()
        except Exception as e:
            self._wlog(f"✗ 启动登录线程失败: {e}")
            self._restore_main_window()

    def _restore_main_window(self):
        """登录结束后恢复主窗口，避免窗口被隐藏后看起来像闪退"""
        try:
            def _show():
                try:
                    self.root.deiconify()
                    self.root.lift()
                except tk.TclError:
                    pass
            self.root.after(0, _show)
        except tk.TclError:
            pass

    def _login_worker(self, account, password, coords):
        """后台登录工作线程：仅按已校准坐标输入账号密码并回车，不检测任何窗口/进程"""
        # 整个流程都包在 try/finally 中：任何一步提前返回或出错，都要恢复主窗口
        try:
            self._wlog("=" * 40)
            self._wlog(f"开始自动登录: {account}")
            # 不隐藏窗口，只在输入期间把它移到下层，避免遮挡目标窗口
            self.root.after(0, self.root.lower)

            if not HAS_INTERCEPTION:
                self._wlog("✗ 未安装 interception-python，请运行: pip install interception-python")
                return

            try:
                delay = int(self.action_delay_var.get() or 50) / 1000.0  # 毫秒转秒
            except ValueError:
                delay = 0.05

            uc = coords.get("username", {})
            pc = coords.get("password", {})
            if not uc.get("x"):
                self._wlog("✗ 坐标未校准，请先点击「校准坐标」")
                return
            self._wlog("按校准坐标输入，不再检测窗口或进程")

            # 第一步：使用 Interception 驱动级点击账号输入框
            self._wlog(f"点击账号框: ({uc['x']}, {uc['y']})")
            time.sleep(0.1)
            interception.click(uc["x"], uc["y"], delay=0.5)  # 驱动级点击，增加延迟
            time.sleep(0.5)  # 增加点击后等待时间

            # 第二步：Ctrl+A 全选并清除旧内容，然后输入账号
            with interception.hold_key("ctrl"):
                interception.press("a")
            time.sleep(0.1)  # 增加等待时间
            # 尝试删除可能残留的内容
            interception.press("delete")
            time.sleep(0.1)
            interception.write(account, interval=delay)  # 逐字符输入
            self._wlog("✓ 账号已输入 (Interception驱动级)")

            # 第三步：移动到密码输入框
            time.sleep(0.3)
            if pc.get("x"):
                # 优先使用校准的密码框坐标
                self._wlog(f"点击密码框: ({pc['x']}, {pc['y']})")
                interception.click(pc["x"], pc["y"], delay=0.3)
                time.sleep(0.3)
            else:
                # 回退到Tab跳转
                self._wlog("使用Tab跳转到密码框")
                interception.press("tab")
                time.sleep(0.3)

            # 第四步：Ctrl+A 全选并清除旧内容，然后输入密码
            with interception.hold_key("ctrl"):
                interception.press("a")
            time.sleep(0.05)
            interception.write(password, interval=delay)
            self._wlog("✓ 密码已输入 (Interception驱动级)")

            # 第五步：回车提交登录
            time.sleep(0.3)
            interception.press("enter")
            self._wlog("✓ 已按回车登录，等待结果...")

            time.sleep(3)  # 等待登录响应
            self._wlog("✓ 自动登录流程完成")

        except Exception as e:
            self._wlog(f"✗ 登录出错: {e}")
        finally:
            time.sleep(1)
            self._restore_main_window()  # 无论成功、失败还是提前返回，都恢复主窗口



    def _on_close(self):
        """窗口关闭事件处理：保存配置、停止监听、销毁窗口"""
        try:
            self._persist_restart_settings()  # 关闭前先确保重启路径已落盘
            self._save_ui_to_config()  # 关闭前保存配置
            self._stop()               # 停止热键监听
            self.root.destroy()
        except tk.TclError:
            pass

    def run(self):
        """启动 Tkinter 主事件循环"""
        self.root.mainloop()


if __name__ == "__main__":
    app = HotkeyKillApp()
    app.run()
