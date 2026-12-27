import json               # JSON 配置文件的读写
import queue               # 后台线程 -> Tk 主线程的安全消息队列
import os                  # 文件路径和环境变量操作
os.environ.setdefault("PNG_WARNINGS", "0")  # 抑制 libpng iCCP 警告
import sys                 # 运行时信息（打包判断、退出等）
import ctypes              # 调用 Windows API (user32/kernel32)
import ctypes.wintypes     # Windows 数据类型定义（RECT 等）
import threading           # 多线程执行耗时任务（坐标校准、自动登录等）
import time                # 延时等待
import math                # 弹性回弹缓动计算
import subprocess          # 调用 taskkill 终止进程树
import tkinter as tk       # GUI 主框架
import tkinter.font as tkfont  # 测量按钮文字宽度
import base64              # 内嵌窗口图标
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
user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.wintypes.RECT)]
user32.GetWindowRect.restype = ctypes.c_int
user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.SetWindowPos.restype = ctypes.c_int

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

# 全局缩放系数：容器横纵分别按窗口宽/高相对基准拉宽拉高，字体取两者较小比例
# 基准高度 952 = 原 900 内容高度 + 52 自绘标题栏，保证内容区不被压缩
SX_SCALE = 1.0   # 横向缩放 = 当前窗宽 / BASE_W
SY_SCALE = 1.0   # 纵向缩放 = 当前窗高 / BASE_H
FS_SCALE = 1.0   # 字体缩放 = min(SX_SCALE, SY_SCALE)
UI_SCALE = 1.0   # 兼容旧引用（等于 FS_SCALE）
BASE_W, BASE_H = 1500, 952


def W(px):
    """横向尺寸：按窗口宽度相对基准宽度拉伸"""
    return max(1, int(round(px * SX_SCALE)))


def H(px):
    """纵向尺寸：按窗口高度相对基准高度拉伸"""
    return max(1, int(round(px * SY_SCALE)))


def S(px):
    """按横纵较小比例换算：用于正方形图标与圆角，避免压扁或拉长"""
    return max(1, int(round(px * FS_SCALE)))


def F(size, *extra):
    """把设计基准字号按横纵较小比例换算为当前字体元组"""
    return (FONT_FAMILY, max(6, int(round(size * FS_SCALE))), *extra)


def FM(size):
    """等宽/日志字体，随横纵较小比例缩放"""
    return (FONT_MONO, max(6, int(round(size * FS_SCALE))))


# 纸感暖色配色：标题栏+标签栏同色，左右两栏合并为同一模块，取消层级阴影；
# 按钮统一为「主色实心 / 中性描边」两套
FLUENT = {
    # 模块色块
    "bg":           "#F7F3E9",   # 统一工作区底色（左右两栏 + 底部操作条同一模块）
    "panel":        "#FBF8F1",   # 自绘标题栏 / 标签栏：贴合设计图的浅米白
    "card":         "#FFFCF5",   # 模块卡片：暖白纸面
    "border":       "#D9CFBC",   # 圆角描边
    "separator":    "#E2D8C8",   # 表格与列表细边框
    "switch_off":   "#C9BDA8",   # 开关关闭态
    # 品牌与主按钮（全软件按钮统一使用 #A94422 实心，不再出现第三种按钮色）
    "accent":       "#C85A32",   # Primary-500：品牌标识、开关开启
    "primary_btn":  "#A94422",   # Primary-700：主按钮底（白字 5.94:1）
    "primary_btn_hover": "#8A361A",
    "primary_btn_press":  "#762B14",
    "primary_50":   "#FDF3EC",   # 浅橙提示底
    "gold":         "#E09F3E",
    "gold_light":   "#F7E7C8",   # Primary-100：选中行底
    # 文字与控件
    "text":         "#1A1A1A",   # Neutral-900：主文字
    "text_sec":     "#625B50",   # Neutral-600：次要文字（沙色块 5.13:1）
    "text_inv":     "#FFFCF5",
    "input_bg":     "#FFFCF5",
    "input_border": "#8D806C",   # Neutral-500：控件描边（3.77:1）
    "input_focus":  "#A94422",
    "log_bg":       "#FFFCF5",
    "log_fg":       "#625B50",
    "log_fg2":      "#1A1A1A",
    "danger":       "#B42318",   # 仅用于触底红线与错误提示
    "danger_bg":    "#FDEEEC",
    "success":      "#2E7D32",   # 成功 / 监听中
    "success_bg":   "#EAF4EC",
    "tree_sel":     "#FDF3EC",   # 选中行浅橙底
    "tree_head":    "#F1EADB",   # 表头：与卡片区分
    "tab_active":   "#FFFCF5",
}

# 橙色圆角 L 窗口图标（内嵌，免外部文件）
ICON_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAAAnklEQVR4nO2XMQ6AIAxFyw8n"
    "ctHFizh4OAcv4qKLV9I4kKgBJQqtBt6kKfF9ikkDkTDKVRibYgkpqvrZ6lKxxXdBwCm3OcA"
    "pt7lAwoB79wbjBAmjfReW3XB4n9o6SAAE+UoO8AKQMMgBKB+BMEg+gH7agfNssOEzL5D8Ee"
    "A3/8AUaP5/rgO4ujTExDhBwsA8cHZh74KrwCHfEL+cirMCBBQrpDKd+QQAAAAASUVORK5CYII="
)


def _rounded_rect(canvas, x1, y1, x2, y2, r=8, fill="", outline="", width=1,
                  top_only=False, bottom_only=False):
    """Canvas 精确圆角矩形；top_only 使底边平直以贴合模块边界；r 按 UI_SCALE 等比缩放"""
    r = S(r)
    r = max(0, min(r, int((x2 - x1) / 2), int((y2 - y1) / 2)))
    if r <= 0:
        return canvas.create_rectangle(x1, y1, x2, y2, fill=fill, outline=outline, width=width)
    rt = 0 if bottom_only else r
    rb = 0 if top_only else r
    if fill:
        canvas.create_rectangle(x1 + rt, y1, x2 - rt, y2, fill=fill, outline="")
        canvas.create_rectangle(x1, y1 + rt, x2, y2 - rb, fill=fill, outline="")
        if rt:
            canvas.create_arc(x1, y1, x1 + 2 * rt, y1 + 2 * rt, start=90, extent=90,
                              fill=fill, outline="")
            canvas.create_arc(x2 - 2 * rt, y1, x2, y1 + 2 * rt, start=0, extent=90,
                              fill=fill, outline="")
        if rb:
            canvas.create_arc(x1, y2 - 2 * rb, x1 + 2 * rb, y2, start=180, extent=90,
                              fill=fill, outline="")
            canvas.create_arc(x2 - 2 * rb, y2 - 2 * rb, x2, y2, start=270, extent=90,
                              fill=fill, outline="")
    if outline:
        canvas.create_line(x1 + rt, y1, x2 - rt, y1, fill=outline, width=width)
        canvas.create_line(x1 + rb, y2, x2 - rb, y2, fill=outline, width=width)
        canvas.create_line(x1, y1 + rt, x1, y2 - rb, fill=outline, width=width)
        canvas.create_line(x2, y1 + rt, x2, y2 - rb, fill=outline, width=width)
        if rt:
            canvas.create_arc(x1, y1, x1 + 2 * rt, y1 + 2 * rt, start=90, extent=90,
                              outline=outline, width=width, style="arc")
            canvas.create_arc(x2 - 2 * rt, y1, x2, y1 + 2 * rt, start=0, extent=90,
                              outline=outline, width=width, style="arc")
        if rb:
            canvas.create_arc(x1, y2 - 2 * rb, x1 + 2 * rb, y2, start=180, extent=90,
                              outline=outline, width=width, style="arc")
            canvas.create_arc(x2 - 2 * rb, y2 - 2 * rb, x2, y2, start=270, extent=90,
                              outline=outline, width=width, style="arc")


class CompactLabel(tk.Frame):
    """固定行高的文本标签。

    MiSans 在 Tkinter 下的字体度量(ascent+descent)偏大，直接 pack 原生 Label
    会把 9pt/10pt 文字撑到 30px/33px 行高，导致卡片比设计图高出 20~40px。
    本类用固定高度容器 + 内部 Label 垂直居中：字号不变，仅约束行高。
    """

    def __init__(self, parent, text="", textvariable=None, font=None, fg=None,
                 bg=None, line_h=18, width=None, anchor="w", **kw):
        bg = bg or parent.cget("bg")
        super().__init__(parent, bg=bg, bd=0, highlightthickness=0, **kw)
        self._lbl_font = font or F(10)
        self._line_h = line_h
        f = tkfont.Font(font=self._lbl_font)
        label = textvariable.get() if textvariable else text
        w = W(width) if width else f.measure(label) + W(4)
        super().configure(width=w, height=H(line_h))
        self.pack_propagate(False)
        self.grid_propagate(False)
        self._label = tk.Label(self, text=text, textvariable=textvariable,
                               font=self._lbl_font, bg=bg, fg=fg or FLUENT["text"],
                               anchor=anchor, bd=0, pady=0)
        self._label.pack(fill="both", expand=True)

    def configure(self, **kw):
        text = kw.pop("text", None)
        fg = kw.pop("fg", None)
        bg = kw.pop("bg", None)
        if text is not None:
            self._label.configure(text=text)
            f = tkfont.Font(font=self._lbl_font)
            super().configure(width=f.measure(text) + W(4))
        if fg is not None:
            self._label.configure(fg=fg)
        if bg is not None:
            super().configure(bg=bg)
            self._label.configure(bg=bg)
        if kw:
            super().configure(**kw)

    config = configure


class RoundedButton(tk.Canvas):
    """圆角按钮：只有 primary（主色实心）与 secondary（中性描边）两种配色"""

    def __init__(self, parent, text="", command=None, style="secondary",
                 font=None, padx=14, pady=6, radius=6, width=None, height=None, **kw):
        self._style = style
        self._colors = self._calc_colors(style)
        self._text = text
        self._command = command
        self._font = font or F(10)
        self._radius = radius
        self._bg_override = None
        self._fg_override = None
        self._hover = False
        self._pressed = False
        self._ready = False
        padx, pady = W(padx), H(pady)
        f = tkfont.Font(font=self._font)
        tw = f.measure(text)
        w = W(width) if width else (tw + padx * 2 + W(6))
        # 固定默认高度 30px：不跟随 MiSans 字体度量撑高，与设计图次按钮一致
        h = H(height) if height else H(30)
        super().__init__(parent, width=w, height=h, bg=parent.cget("bg"),
                         highlightthickness=0, bd=0, cursor="hand2", **kw)
        self._ready = True
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<ButtonPress-1>", lambda e: self._set_pressed(True))
        self.bind("<ButtonRelease-1>", self._on_release)
        self._draw()

    @staticmethod
    def _calc_colors(style):
        if style in ("accent", "primary"):
            return {"bg": FLUENT["primary_btn"], "fg": FLUENT["text_inv"],
                    "hover": FLUENT["primary_btn_hover"], "press": FLUENT["primary_btn_press"],
                    "border": FLUENT["primary_btn"]}
        return {"bg": FLUENT["card"], "fg": FLUENT["text_sec"],
                "hover": FLUENT["primary_50"], "press": FLUENT["gold_light"],
                "border": FLUENT["border"]}

    def _set_hover(self, on):
        self._hover = on
        self._draw()

    def _set_pressed(self, on):
        self._pressed = on
        self._draw()

    def _on_release(self, _event=None):
        self._pressed = False
        self._draw()
        if self._command:
            self._command()

    def configure(self, **kw):
        if not getattr(self, "_ready", False):
            return super().configure(**kw)
        text = kw.pop("text", None)
        bg = kw.pop("bg", None)
        fg = kw.pop("fg", None)
        style = kw.pop("style", None)
        kw.pop("activebackground", None)
        kw.pop("activeforeground", None)
        if style:
            self._style = style
            self._colors = self._calc_colors(style)
            self._bg_override = None
            self._fg_override = None
        if text is not None:
            self._text = text
        if bg is not None:
            self._bg_override = bg
        if fg is not None:
            self._fg_override = fg
        if kw:
            super().configure(**kw)
        self._draw()

    config = configure

    def _draw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 2 or h < 2:
            return
        c = self._colors
        bg = c["press"] if self._pressed else (c["hover"] if self._hover else (self._bg_override or c["bg"]))
        fg = self._fg_override or c["fg"]
        _rounded_rect(self, 0.5, 0.5, w - 1, h - 1, r=self._radius,
                      fill=bg, outline=c["border"], width=1)
        self.create_text(w / 2, h / 2, text=self._text, fill=fg, font=self._font)


class Card(tk.Frame):
    """圆角卡片：Canvas 绘制圆角底与描边，内容内缩 radius 保证四角不被覆盖"""

    def __init__(self, parent, title="", sub="", badge_var=None, fill=None, radius=8, **kw):
        parent_bg = parent.cget("bg")
        super().__init__(parent, bg=parent_bg, bd=0, highlightthickness=0, **kw)
        self._fill = fill or FLUENT["card"]
        self._radius = radius
        self._canvas = tk.Canvas(self, bg=parent_bg, highlightthickness=0, bd=0)
        self._canvas.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._canvas.bind("<Configure>", self._redraw)
        self.surface = tk.Frame(self, bg=self._fill, bd=0, highlightthickness=0)
        pad, padx = H(radius), W(radius)
        self.surface.pack(fill="both", expand=True,
                          padx=(padx, padx), pady=(pad, pad))
        self.header = None
        if title:
            self.header = tk.Frame(self.surface, bg=self._fill, height=H(22))
            self.header.pack(fill="x", padx=(W(14), W(14)), pady=(H(10), H(10)))
            self.header.pack_propagate(False)
            CompactLabel(self.header, text=title, font=F(12, "bold"),
                         bg=self._fill, fg=FLUENT["text"], line_h=22).pack(side="left")
            if sub:
                CompactLabel(self.header, text="·  " + sub, font=F(9),
                             bg=self._fill, fg=FLUENT["text_sec"],
                             line_h=22).pack(side="left", padx=(W(6), 0))
            if badge_var is not None:
                RoundedBadge(self.header, textvariable=badge_var,
                             bg=FLUENT["primary_50"], fg=FLUENT["primary_btn"]).pack(side="right")
        self.body = tk.Frame(self.surface, bg=self._fill)
        self.body.pack(fill="both", expand=True, padx=(W(14), W(14)),
                       pady=(H(6) if title else H(12), H(12)))

    def _redraw(self, _event=None):
        self._canvas.delete("all")
        w, h = self._canvas.winfo_width(), self._canvas.winfo_height()
        if w > 2 and h > 2:
            _rounded_rect(self._canvas, 0.5, 0.5, w - 1, h - 1,
                          r=self._radius, fill=self._fill, outline=FLUENT["border"], width=1)


class RoundedBox(tk.Frame):
    """圆角内容框：用于进程列表与账号表，内容放在 self.body（固定可见行数不受影响）"""

    def __init__(self, parent, content_height=0, radius=6, pad=6, **kw):
        parent_bg = parent.cget("bg")
        super().__init__(parent, bg=parent_bg, bd=0, highlightthickness=0, **kw)
        self._radius = radius
        self._pad = H(pad)
        self._padx = W(pad)
        self._canvas = tk.Canvas(self, bg=parent_bg, highlightthickness=0, bd=0)
        self._canvas.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._canvas.bind("<Configure>", self._redraw)
        self.body = tk.Frame(self, bg=FLUENT["card"], bd=0, highlightthickness=0)
        self.body.pack(fill="both", expand=True,
                       padx=(self._padx, self._padx), pady=(self._pad, self._pad))
        if content_height:
            self.configure(height=H(content_height) + self._pad * 2)
            self.pack_propagate(False)

    def _redraw(self, _event=None):
        self._canvas.delete("all")
        w, h = self._canvas.winfo_width(), self._canvas.winfo_height()
        if w > 2 and h > 2:
            _rounded_rect(self._canvas, 0.5, 0.5, w - 1, h - 1,
                          r=self._radius, fill=FLUENT["card"], outline=FLUENT["separator"], width=1)


class RoundedBadge(tk.Canvas):
    """圆角徽章 / 提示标签：支持 textvariable 同步"""

    def __init__(self, parent, textvariable=None, text="", bg=None, fg=None,
                 font=None, padx=8, pady=2, radius=5, **kw):
        self._bg = bg or FLUENT["primary_50"]
        self._fg = fg or FLUENT["primary_btn"]
        self._font = font or F(9, "bold")
        self._textvariable = textvariable
        self._text = text
        self._padx, self._pady, self._radius = W(padx), H(pady), radius
        f = tkfont.Font(font=self._font)
        label = textvariable.get() if textvariable else text
        w = f.measure(label) + self._padx * 2
        h = H(22)  # 徽章高度固定，不随 MiSans 字体度量膨胀
        super().__init__(parent, width=w, height=h, bg=parent.cget("bg"),
                         highlightthickness=0, bd=0, **kw)
        self.bind("<Configure>", lambda e: self._draw())
        if textvariable:
            textvariable.trace_add("write", lambda *_a: self._resize())
        self._draw()

    def configure(self, **kw):
        text = kw.pop("text", None)
        if text is not None:
            self._text = text
        if kw:
            super().configure(**kw)
        self._resize()

    config = configure

    def _resize(self):
        f = tkfont.Font(font=self._font)
        label = self._textvariable.get() if self._textvariable else self._text
        super().configure(width=f.measure(label) + self._padx * 2)
        self._draw()

    def _draw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 2 or h < 2:
            return
        label = self._textvariable.get() if self._textvariable else self._text
        _rounded_rect(self, 0.5, 0.5, w - 1, h - 1, r=self._radius,
                      fill=self._bg, outline="", width=0)
        self.create_text(w / 2, h / 2, text=label, fill=self._fg, font=self._font)


class RoundedPill(tk.Frame):
    """圆角状态胶囊：外层画布画圆角，内容放在 self.inner"""

    def __init__(self, parent, bg, radius=11, padx=10, pady=4, **kw):
        parent_bg = parent.cget("bg")
        super().__init__(parent, bg=parent_bg, bd=0, highlightthickness=0, **kw)
        self._fill = bg
        self._radius = radius
        self._ready = False
        self._canvas = tk.Canvas(self, bg=parent_bg, highlightthickness=0, bd=0)
        self._canvas.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._canvas.bind("<Configure>", self._redraw)
        self.inner = tk.Frame(self, bg=bg)
        self.inner.pack(padx=(W(padx), W(padx)), pady=(H(pady), H(pady)))
        self._ready = True

    def configure(self, **kw):
        if not getattr(self, "_ready", False):
            return super().configure(**kw)
        bg = kw.pop("bg", None)
        if bg is not None:
            self._fill = bg
            self.inner.configure(bg=bg)
        if kw:
            super().configure(**kw)
        self._redraw()

    config = configure

    def _redraw(self, _event=None):
        self._canvas.delete("all")
        w, h = self._canvas.winfo_width(), self._canvas.winfo_height()
        if w > 2 and h > 2:
            _rounded_rect(self._canvas, 0.5, 0.5, w - 1, h - 1,
                          r=self._radius, fill=self._fill, outline="", width=0)


class RoundedEntry(tk.Frame):
    """圆角输入框：Canvas 圆角描边 + 内嵌平边 tk.Entry"""

    def __init__(self, parent, textvariable=None, width=20, font=None, **kw):
        parent_bg = parent.cget("bg")
        font_obj = font or F(10)
        # 固定高度后需显式给出宽度请求：Tk Entry 的 width 单位是当前字体的 "0" 宽度
        req_w = tkfont.Font(font=font_obj).measure("0") * width + W(20)
        super().__init__(parent, bg=parent_bg, bd=0, highlightthickness=0,
                         width=req_w, height=H(34))
        self.pack_propagate(False)
        self._focused = False
        self._canvas = tk.Canvas(self, bg=parent_bg, highlightthickness=0, bd=0, height=H(34))
        self._canvas.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._canvas.bind("<Configure>", self._redraw)
        self.entry = tk.Entry(self, textvariable=textvariable, width=width,
                              font=font_obj,
                              bg=FLUENT["input_bg"], fg=FLUENT["text"],
                              relief="flat", bd=0, highlightthickness=0,
                              insertbackground=FLUENT["primary_btn"])
        self.entry.pack(fill="both", expand=True, padx=(W(10), W(10)), pady=(H(3), H(3)))
        self.entry.bind("<FocusIn>", lambda e: self._set_focus(True))
        self.entry.bind("<FocusOut>", lambda e: self._set_focus(False))

    def _set_focus(self, on):
        self._focused = on
        self._redraw()

    def _redraw(self, _event=None):
        self._canvas.delete("all")
        w, h = self._canvas.winfo_width(), self._canvas.winfo_height()
        if w > 2 and h > 2:
            _rounded_rect(self._canvas, 0.5, 0.5, w - 1, h - 1, r=6,
                          fill=FLUENT["input_bg"],
                          outline=FLUENT["input_focus"] if self._focused else FLUENT["border"],
                          width=1)

    def get(self):
        return self.entry.get()

    def bind(self, sequence=None, func=None, add=None):
        return self.entry.bind(sequence, func, add)

    def focus_set(self):
        return self.entry.focus_set()

    def configure(self, **kw):
        return self.entry.configure(**kw)

    config = configure


class ElasticScroller:
    """两段式滚动极限：软极限=末行下方半行(19px)，继续下滚进入 57px 弹性过冲；
    推满 57px 才显示细红线（真正最大极限），停手 150ms 后弹性回弹到软极限。

    get_max_soft() 返回软极限像素偏移；apply_state(soft, over) 负责移动内容并绘制红线。
    """

    @property
    def ROW_H(self):
        return H(38)

    @property
    def HALF_ROW(self):
        return H(19)

    @property
    def OVER_LIMIT(self):
        return H(57)  # 两个空行 76 − 半行 19

    def __init__(self, root, get_max_soft, apply_state):
        self.root = root
        self.get_max_soft = get_max_soft
        self.apply_state = apply_state
        self.soft = 0.0
        self.over = 0.0
        self._release_timer = None
        self._anim_job = None
        self._animating = False

    def reset(self):
        self._cancel_timers()
        self.soft = 0.0
        self.over = 0.0
        self._animating = False
        self.apply_state(0.0, 0.0)

    def _cancel_timers(self):
        for attr in ("_release_timer", "_anim_job"):
            job = getattr(self, attr)
            if job:
                try:
                    self.root.after_cancel(job)
                except Exception:
                    pass
                setattr(self, attr, None)

    def on_wheel(self, delta_tk):
        """Windows 下滚轮向下 delta_tk=-120；返回 True 表示已接管、阻止事件继续传播。"""
        down = -delta_tk / 120.0
        if not down:
            return False
        self._cancel_timers()
        self._animating = False
        max_soft = max(0.0, float(self.get_max_soft()))
        if down > 0:
            if self.soft < max_soft - 0.5:
                self.soft = min(max_soft, self.soft + down * self.ROW_H)
                self.over = 0.0
                self.apply_state(self.soft, self.over)
                return False
            self.soft = max_soft
            step = min(down, 1.0) * 22.0 * (1.0 - 0.45 * (self.over / self.OVER_LIMIT))
            self.over = min(self.OVER_LIMIT, self.over + step)
            self.apply_state(self.soft, self.over)
            self._release_timer = self.root.after(150, self._rebound)
            return True
        # 向上滚：先收掉过冲，再进入常规滚动
        if self.over > 0.5:
            self._rebound()
            return True
        self.soft = max(0.0, self.soft + down * self.ROW_H)
        self.apply_state(self.soft, self.over)
        return False

    def _rebound(self):
        self._release_timer = None
        if self.over <= 0.5:
            self.over = 0.0
            self.apply_state(self.soft, 0.0)
            return
        start = self.over
        began = time.perf_counter()
        duration = 0.48
        self._animating = True

        def step():
            p = min(1.0, (time.perf_counter() - began) / duration)
            # 弹性曲线：轻微过冲后归位
            eased = 1.0 - (1.0 - p) ** 3 * (1.0 + 0.22 * math.sin(p * math.pi))
            val = max(0.0, start * (1.0 - eased))
            if p >= 1.0:
                self.over = 0.0
                self._animating = False
                self._anim_job = None
                self.apply_state(self.soft, 0.0)
            else:
                self.over = val
                self.apply_state(self.soft, val)
                self._anim_job = self.root.after(16, step)

        self._anim_job = self.root.after(16, step)


_WNDPROC_KEEPALIVE = {}


def _install_border_resize(hwnd, get_margin, on_size_state=None):
    """无边框窗口通过 WM_NCHITTEST 恢复 Windows 原生八向边缘缩放；
    标题栏拖拽与三大金刚键仍由自绘 Canvas 的 Tk 事件处理，避免非客户区接管冲突。"""
    u = ctypes.windll.user32
    GWL_WNDPROC, GWL_STYLE, GWL_EXSTYLE = -4, -16, -20
    WM_NCHITTEST, WM_NCCALCSIZE, WM_SIZE = 0x0084, 0x0083, 0x0005
    SIZE_MAXIMIZED, SIZE_RESTORED = 2, 1
    HTCLIENT = 1
    HTLEFT, HTRIGHT, HTTOP, HTBOTTOM = 10, 11, 12, 15
    HTTOPLEFT, HTTOPRIGHT, HTBOTTOMLEFT, HTBOTTOMRIGHT = 13, 14, 16, 17
    WS_THICKFRAME, WS_SYSMENU = 0x00040000, 0x00080000
    WS_MINIMIZEBOX, WS_MAXIMIZEBOX = 0x00020000, 0x00010000
    WS_EX_APPWINDOW = 0x00040000
    SWP_FRAMECHANGED, SWP_NOMOVE, SWP_NOSIZE = 0x0020, 0x0002, 0x0001
    SWP_NOZORDER, SWP_NOACTIVATE = 0x0004, 0x0010

    u.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
    u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.CallWindowProcW.argtypes = [ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint,
                                  ctypes.c_ssize_t, ctypes.c_ssize_t]
    u.CallWindowProcW.restype = ctypes.c_ssize_t
    u.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.wintypes.RECT)]
    u.GetWindowRect.restype = ctypes.c_int
    u.IsZoomed.argtypes = [ctypes.c_void_p]
    u.IsZoomed.restype = ctypes.c_int
    u.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    u.SetWindowPos.restype = ctypes.c_int

    old = u.GetWindowLongPtrW(hwnd, GWL_WNDPROC)
    WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p,
                                 ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_ssize_t)

    def proc(hWnd, msg, wParam, lParam):
        try:
            if msg == WM_NCCALCSIZE:
                # 保留原生可缩放边框样式，但视觉上抹掉系统边框，客户区铺满整窗
                return 0
            if msg == WM_NCHITTEST:
                rect = ctypes.wintypes.RECT()
                u.GetWindowRect(hWnd, ctypes.byref(rect))
                x = ctypes.c_short(lParam & 0xFFFF).value
                y = ctypes.c_short((lParam >> 16) & 0xFFFF).value
                m = max(4, get_margin())
                left = x - rect.left <= m
                right = rect.right - x <= m
                top = y - rect.top <= m
                bottom = rect.bottom - y <= m
                if not u.IsZoomed(hWnd):
                    if top and left:
                        return HTTOPLEFT
                    if top and right:
                        return HTTOPRIGHT
                    if bottom and left:
                        return HTBOTTOMLEFT
                    if bottom and right:
                        return HTBOTTOMRIGHT
                    if left:
                        return HTLEFT
                    if right:
                        return HTRIGHT
                    if top:
                        return HTTOP
                    if bottom:
                        return HTBOTTOM
                return HTCLIENT
            if msg == WM_SIZE and on_size_state is not None:
                if wParam in (SIZE_MAXIMIZED, SIZE_RESTORED):
                    on_size_state(wParam == SIZE_MAXIMIZED)
        except Exception:
            pass
        return u.CallWindowProcW(old, hWnd, msg, wParam, lParam)

    new = WNDPROC(proc)
    _WNDPROC_KEEPALIVE[hwnd] = new
    u.SetWindowLongPtrW(hwnd, GWL_WNDPROC, ctypes.cast(new, ctypes.c_void_p).value)

    # 原生可缩放边框 + 最小化/系统菜单样式：让双箭头光标、八向拉伸与最小化生效；
    # 标题栏仍返回 HTCLIENT，自绘按钮与拖拽继续由 Tk 事件处理
    style = u.GetWindowLongPtrW(hwnd, GWL_STYLE)
    u.SetWindowLongPtrW(hwnd, GWL_STYLE,
                        style | WS_THICKFRAME | WS_SYSMENU
                        | WS_MINIMIZEBOX | WS_MAXIMIZEBOX)
    ex_style = u.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    u.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex_style | WS_EX_APPWINDOW)
    u.SetWindowPos(hwnd, None, 0, 0, 0, 0,
                   SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)


class HotkeyKillApp:
    """主应用程序类：集成一键退出游戏和坐标自动登录两大功能"""

    def __init__(self):
        run_as_admin()  # 确保以管理员权限运行（终止进程需要）
        self.cfg = load_config()
        self.accounts = []           # 账号列表
        self.running = False         # 热键监听状态
        self.current_hotkey = None   # 当前注册的热键 ID（用于取消注册）
        self.lock = threading.Lock() # 防止热键触发时的并发冲突
        self._kill_busy = False      # 杀进程+重启流程进行中，避免连按热键排队重复重启
        self._account_data = {}      # iid -> 真实账号字典（表格密码列显示掩码）
        self.show_passwords = False  # 密码默认掩码
        self._proc_scroller = None   # 终止进程列表弹性滚动控制器
        self._acct_scroller = None   # 账号表弹性滚动控制器

        # DPI 感知必须在创建任何窗口之前设置，否则 Tk 与 Win32 坐标基准不一致
        self._try_set_dpi()
        # 创建主窗口：去掉 Windows 系统标题栏，使用贴合设计图的自绘标题栏
        global SX_SCALE, SY_SCALE, FS_SCALE, UI_SCALE
        self.root = tk.Tk()
        self.root.title("尽量快乐LOL")
        self.root.configure(bg=FLUENT["bg"])
        self._base_w, self._base_h = BASE_W, BASE_H
        sw = user32.GetSystemMetrics(0)
        sh = user32.GetSystemMetrics(1)
        avail_w, avail_h = max(600, sw - 60), max(500, sh - 80)
        SX_SCALE = SY_SCALE = FS_SCALE = UI_SCALE = min(1.0, avail_w / BASE_W, avail_h / BASE_H)
        self._sx, self._sy = SX_SCALE, SY_SCALE
        init_w, init_h = W(BASE_W), H(BASE_H)
        pos_x = max(0, (sw - init_w) // 2)
        pos_y = max(0, (sh - init_h) // 2 - 20)
        self.root.geometry(f"{init_w}x{init_h}+{pos_x}+{pos_y}")
        self.root.minsize(W(900), H(700))
        self.root.resizable(True, True)
        self.root.overrideredirect(True)

        self._ui_queue = queue.Queue()
        self._rebuild_job = None
        self._rebuilding = False
        self._maximized = False
        self._restore_geom = None
        self._drag = None
        self._title_hover = ""
        self._title_pressed = ""
        self._title_buttons = []

        self._configure_styles()     # 配置 ttk 样式
        self._build_ui()             # 构建界面
        self._load_ui_from_config()  # 从配置加载初始值到界面
        self.root.update_idletasks()
        self.root.deiconify()        # 无边框窗口需显式映射子控件

        try:
            # 必须在 deiconify 之后取窗口句柄，此时才是真正的顶层包装窗口
            hwnd = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            _install_border_resize(
                hwnd, lambda: W(6),
                on_size_state=self._on_native_size_state)
            # Windows 11 窗口圆角，贴合设计图
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 33, ctypes.byref(ctypes.c_int(2)), 4)  # DWMWCP_ROUND
        except Exception:
            pass

        self.root.bind_all("<MouseWheel>", self._on_global_wheel)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Configure>", self._on_resize)
        self.root.bind("<Escape>", self._on_escape)
        self.root.after(80, self._drain_ui_queue)

    def _on_resize(self, event):
        """容器宽高分别按窗口宽/高相对常态比例拉伸，字体取两者较小比例"""
        global SX_SCALE, SY_SCALE, FS_SCALE, UI_SCALE
        if event.widget != self.root or self._rebuilding:
            return
        w, h = event.width, event.height
        if w < 200 or h < 200:
            return
        sx = max(0.4, min(4.0, w / BASE_W))
        sy = max(0.4, min(4.0, h / BASE_H))
        SX_SCALE, SY_SCALE = sx, sy
        FS_SCALE = UI_SCALE = min(sx, sy)
        if hasattr(self, "shell") and self.shell.winfo_exists():
            # shell 始终铺满整个窗口，保证最上面一条（标题栏/标签栏）通长
            self.shell.place(relx=0, rely=0, relwidth=1, relheight=1)
        if abs(sx - self._sx) >= 0.015 or abs(sy - self._sy) >= 0.015:
            if self._rebuild_job:
                try:
                    self.root.after_cancel(self._rebuild_job)
                except Exception:
                    pass
            # 分屏/最大化属于一次性大幅跳变，立即重建；连续拖拽用 45ms 防抖合并
            prev_w, prev_h = getattr(self, "_last_size", (w, h))
            self._last_size = (w, h)
            delay = 0 if (abs(w - prev_w) > 120 or abs(h - prev_h) > 120) else 45
            self._rebuild_job = self.root.after(delay, lambda: self._apply_scale(sx, sy))

    def _apply_scale(self, sx, sy):
        """按新的横纵比例重建界面，保留标签页、日志、配置与账号数据"""
        global SX_SCALE, SY_SCALE, FS_SCALE, UI_SCALE
        self._rebuild_job = None
        if abs(sx - self._sx) < 0.005 and abs(sy - self._sy) < 0.005:
            return
        self._rebuilding = True
        try:
            prev_tab = self.current_tab
            saved_logs = {
                "exit": self.log_text.get("1.0", tk.END),
                "login": self.login_log.get("1.0", tk.END),
            }
            saved_counts = dict(self._log_count)
            # 只在内存快照/恢复，避开重建时的多文件读写，缩短最大化/还原重排耗时
            try:
                self._snapshot_ui_state()
            except Exception:
                pass
            SX_SCALE, SY_SCALE = sx, sy
            FS_SCALE = UI_SCALE = min(sx, sy)
            self._sx, self._sy = sx, sy
            # ttk 样式是全局共享的，必须随缩放重建，否则账密表格与进程列表字号停留在初始尺寸
            self._configure_styles(reset_theme=False)
            for child in list(self.root.winfo_children()):
                child.destroy()
            self._status_pills = []
            self._main_canvases = {}
            self._tab_rects = []
            self._proc_scroller = None
            self._acct_scroller = None
            self._reuse_memory_state = True
            self._build_ui()
            self._apply_ui_state()
            for key, txt in saved_logs.items():
                w = self.log_text if key == "exit" else self.login_log
                w.configure(state="normal")
                w.delete("1.0", tk.END)
                w.insert("1.0", txt)
                w.configure(state="disabled")
            self._log_count = saved_counts
            self.current_tab = 0
            if prev_tab == 1:
                self._switch_tab(1)
            else:
                self._show_active_log()
            self._update_log_sub()
            # 重建后保留监听按钮文案与密码明文/掩码状态
            try:
                self.toggle_btn.configure(
                    text="■ 停止监听" if self.running else "▶ 开始监听", style="primary")
            except tk.TclError:
                pass
        finally:
            self._reuse_memory_state = False
            self.root.update_idletasks()
            if not self.root.winfo_ismapped():
                self.root.deiconify()
            self._rebuilding = False

    def _drain_ui_queue(self):
        """主线程定时消费后台日志 / 热键消息，避免跨线程调用 Tk"""
        try:
            while True:
                kind, payload = self._ui_queue.get_nowait()
                if kind == "log":
                    self._log(payload)
                elif kind == "wlog":
                    self._write_wlog(payload)
                elif kind == "kill":
                    self._do_kill(payload)
                elif kind == "coord":
                    px, py = payload
                    if hasattr(self, "coord_label"):
                        self.coord_label.configure(text=f"已采集坐标 ({px}, {py})")
        except queue.Empty:
            pass
        finally:
            try:
                self.root.after(80, self._drain_ui_queue)
            except tk.TclError:
                pass

    def _try_set_dpi(self):
        """设置进程 DPI 感知，避免高分辨率屏幕下界面模糊"""
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # 1 = PROCESS_SYSTEM_DPI_AWARE
        except Exception:
            pass  # 旧版 Windows 不支持，忽略

    def _configure_styles(self, reset_theme=True):
        """配置 ttk 控件样式：38px 统一行高、隐藏滚动条、浅橙选中态"""
        s = ttk.Style()
        if reset_theme:
            s.theme_use("default")

        s.configure("TFrame", background=FLUENT["bg"])
        s.configure("TLabel", background=FLUENT["card"], foreground=FLUENT["text"],
                     font=F(10))
        s.configure("Sec.TLabel", background=FLUENT["card"], foreground=FLUENT["text_sec"],
                     font=F(9))

        s.configure("TEntry", fieldbackground=FLUENT["input_bg"], foreground=FLUENT["text"],
                     borderwidth=1, relief="solid", font=F(10), padding=(W(8), H(7)))
        s.map("TEntry", bordercolor=[("focus", FLUENT["input_focus"])])

        s.configure("TButton", font=F(10), padding=(W(12), H(7)))
        s.configure("Accent.TButton", font=F(11, "bold"), padding=(W(16), H(9)))

        s.configure("TCheckbutton", background=FLUENT["card"], foreground=FLUENT["text"],
                     font=F(10), indicatorcolor=FLUENT["input_bg"],
                     selectcolor=FLUENT["primary_btn"], padding=(0, 0))
        s.map("TCheckbutton",
              indicatorcolor=[("selected", FLUENT["primary_btn"])],
              background=[("active", FLUENT["card"])])

        # 表格：行高随界面等比缩放，表头固定，选中行浅橙底
        s.configure("Treeview", background=FLUENT["card"], foreground=FLUENT["text"],
                     fieldbackground=FLUENT["card"], font=F(10), rowheight=H(38),
                     borderwidth=0)
        s.configure("Treeview.Heading", background=FLUENT["tree_head"], foreground=FLUENT["text_sec"],
                     font=F(10, "bold"), relief="flat", padding=(W(8), H(8)))
        s.map("Treeview", background=[("selected", FLUENT["tree_sel"])],
               foreground=[("selected", FLUENT["text"])])
        s.map("Treeview.Heading", background=[("active", FLUENT["tree_head"])])

    def _build_ui(self):
        """构建主界面：自绘标题栏 + 标签栏同色模块，左右两栏合并为同一模块，等比缩放"""
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        self._status_pills = []
        self._main_canvases = {}
        self._tab_rects = []
        self._title_buttons = []
        self._title_hover = ""
        self._title_pressed = ""
        self._drag = None

        try:
            self._icon_photo = tk.PhotoImage(data=base64.b64decode(ICON_B64))
            self.root.iconphoto(True, self._icon_photo)
        except Exception:
            pass

        # 容器占满整窗：最上面一条（标题栏 / 标签栏）始终通长，无左右留白
        self.viewport = tk.Frame(self.root, bg=FLUENT["bg"])
        self.viewport.grid(row=0, column=0, sticky="nsew")
        self.shell = tk.Frame(self.viewport, bg=FLUENT["bg"])
        self.shell.place(relx=0, rely=0, relwidth=1, relheight=1)
        self.shell.rowconfigure(0, weight=0)
        self.shell.rowconfigure(1, weight=0)
        self.shell.rowconfigure(2, weight=1)
        self.shell.columnconfigure(0, weight=1)

        # ── 自绘标题栏：橙色 L + 尽量快乐LOL + 最小化 / 最大化 / 关闭 ──
        self.title_bar = tk.Canvas(self.shell, bg=FLUENT["panel"], highlightthickness=0,
                                   height=H(52), bd=0)
        self.title_bar.grid(row=0, column=0, sticky="ew")
        self.title_bar.bind("<Configure>", lambda e: self._draw_titlebar())
        # 自绘标题栏：拖拽、双击最大化、三大金刚键由 Tk 事件处理
        self.title_bar.bind("<Motion>", self._on_titlebar_motion)
        self.title_bar.bind("<Leave>", lambda e: self._on_titlebar_leave())
        self.title_bar.bind("<ButtonPress-1>", self._on_titlebar_press)
        self.title_bar.bind("<B1-Motion>", self._on_titlebar_drag)
        self.title_bar.bind("<ButtonRelease-1>", self._on_titlebar_release)
        self.title_bar.bind("<Double-Button-1>", self._on_titlebar_double)

        # ── 标签栏：与标题栏同一色块，每个 154px，首标签贴窗口左缘 ──
        self.tab_names = ["一键退出游戏", "自动登录"]
        self.current_tab = 0
        self.tab_hover = -1
        self.tab_bar = tk.Canvas(self.shell, bg=FLUENT["panel"], highlightthickness=0,
                                 height=H(48), bd=0)
        self.tab_bar.grid(row=1, column=0, sticky="ew")
        self.tab_bar.bind("<Button-1>", self._on_tab_click)
        self.tab_bar.bind("<Motion>", self._on_tab_hover)
        self.tab_bar.bind("<Leave>", lambda e: self._clear_hover())
        self.tab_bar.bind("<Configure>", lambda e: self._draw_tabs())

        # ── 工作区：左右两栏合并成同一模块（同色、无分界色块）──
        # 左栏吃掉全部剩余宽度，右栏按基准宽度 420 横向等比拉宽
        self.workspace = tk.Frame(self.shell, bg=FLUENT["bg"])
        self.workspace.grid(row=2, column=0, sticky="nsew")
        self.workspace.columnconfigure(0, weight=1, minsize=W(520))
        self.workspace.columnconfigure(1, weight=0)
        self.workspace.rowconfigure(0, weight=1)

        left_col = tk.Frame(self.workspace, bg=FLUENT["bg"])
        left_col.grid(row=0, column=0, sticky="nsew")
        left_col.rowconfigure(0, weight=1)
        left_col.columnconfigure(0, weight=1)

        right_col = tk.Frame(self.workspace, bg=FLUENT["bg"], width=W(420))
        right_col.grid(row=0, column=1, sticky="nsew")
        right_col.grid_propagate(False)
        right_col.rowconfigure(1, weight=1)
        right_col.columnconfigure(0, weight=1)

        self.tab_frames = []
        for _ in range(2):
            f = tk.Frame(left_col, bg=FLUENT["bg"])
            f.grid(row=0, column=0, sticky="nsew")
            f.rowconfigure(0, weight=1)
            f.columnconfigure(0, weight=1)
            self.tab_frames.append(f)

        self._build_tab_kill(self.tab_frames[0])
        self._build_tab_login(self.tab_frames[1])
        self._build_right_panel(right_col)
        self.tab_frames[1].grid_remove()
        self.root.after(50, self._draw_tabs)
        self.root.after(50, self._draw_titlebar)

    # ===== 自绘标题栏：拖拽、最大化与窗口控制 =====

    def _draw_titlebar(self):
        bar = getattr(self, "title_bar", None)
        if bar is None or not bar.winfo_exists():
            return
        bar.delete("all")
        w, h = bar.winfo_width(), bar.winfo_height()
        if w < 2 or h < 2:
            return
        logo = S(28)
        x0, y0 = W(28), (h - logo) // 2
        _rounded_rect(bar, x0, y0, x0 + logo, y0 + logo, r=6,
                      fill=FLUENT["accent"], outline="")
        bar.create_text(x0 + logo / 2, y0 + logo / 2, text="L",
                        fill=FLUENT["text_inv"], font=F(15, "bold"))
        bar.create_text(x0 + logo + W(10), h / 2, text="尽量快乐LOL",
                        anchor="w", fill=FLUENT["text"], font=F(16, "bold"))

        bw, bh = W(46), h
        self._title_buttons = []
        start = w - bw * 3 - W(8)
        for i, name in enumerate(("min", "max", "close")):
            bx = start + i * bw
            hovered = (self._title_hover == name)
            fill = "#FDEEEC" if (name == "close" and hovered) else ("#F2EADB" if hovered else "")
            if fill:
                bar.create_rectangle(bx, 0, bx + bw, bh, fill=fill, outline="")
            color = FLUENT["danger"] if (name == "close" and hovered) else FLUENT["text_sec"]
            cx, cy = bx + bw / 2, bh / 2
            lw = max(1, S(1))
            r = S(6)
            if name == "min":
                bar.create_line(cx - r, cy + H(1), cx + r, cy + H(1), fill=color, width=lw)
            elif name == "max":
                if self._maximized:
                    # 最大化后切换为「向下还原」双叠方框
                    off = S(3)
                    icon_bg = fill or FLUENT["panel"]
                    bar.create_rectangle(cx - r - off, cy - r + off,
                                         cx + r - off, cy + r + off,
                                         fill=icon_bg, outline=color, width=lw)
                    bar.create_rectangle(cx - r + off, cy - r - off,
                                         cx + r + off, cy + r - off,
                                         fill=icon_bg, outline=color, width=lw)
                else:
                    bar.create_rectangle(cx - r, cy - r, cx + r, cy + r,
                                         outline=color, width=lw)
            else:
                bar.create_line(cx - r, cy - r, cx + r, cy + r, fill=color, width=lw)
                bar.create_line(cx + r, cy - r, cx - r, cy + r, fill=color, width=lw)
            self._title_buttons.append((bx, 0, bx + bw, bh, name))

    def _hit_titlebar(self, event):
        for x1, y1, x2, y2, name in self._title_buttons:
            if x1 <= event.x <= x2 and y1 <= event.y <= y2:
                return name
        return ""

    def _on_native_size_state(self, maximized):
        """Windows 原生最大化 / 还原时同步还原图标"""
        if self._maximized != maximized:
            self._maximized = maximized
            self.root.after_idle(self._draw_titlebar)

    def _on_titlebar_motion(self, event):
        name = self._hit_titlebar(event)
        if name != self._title_hover:
            self._title_hover = name
            self._draw_titlebar()

    def _on_titlebar_leave(self):
        self._title_hover = ""
        self._draw_titlebar()

    def _hwnd(self):
        return user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()

    def _move_window(self, x, y):
        """按窗口矩形绝对定位，避免不可见边框造成跳位"""
        user32.SetWindowPos(
            self._hwnd(), None, int(x), int(y), 0, 0,
            0x0001 | 0x0004 | 0x0010)  # SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE

    def _on_titlebar_press(self, event):
        name = self._hit_titlebar(event)
        if name:
            self._title_pressed = name
            self._drag = None
            return
        self._title_pressed = ""
        hwnd = self._hwnd()
        rect = ctypes.wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        # 按下时只记录起点，绝不在这里还原最大化窗口（否则单击标题栏就会跳位）
        self._drag = {
            "start_x": event.x_root,
            "start_y": event.y_root,
            "off_x": event.x_root - rect.left,
            "off_y": event.y_root - rect.top,
            "was_maximized": bool(self._maximized),
            "started": False,
            "frac": min(0.95, max(0.05, event.x / max(1, self.title_bar.winfo_width()))),
        }

    def _on_titlebar_drag(self, event):
        drag = self._drag
        if not drag:
            return
        dx = event.x_root - drag["start_x"]
        dy = event.y_root - drag["start_y"]
        if not drag["started"]:
            if abs(dx) + abs(dy) < 4:
                return  # 未达到拖动阈值：只当点击处理，窗口位置不变
            drag["started"] = True
            if drag["was_maximized"]:
                # 真正开始拖动最大化窗口时才还原，并按标题栏相对位置接管鼠标
                hwnd = self._hwnd()
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                self._maximized = False
                self.root.after_idle(self._draw_titlebar)
                rect = ctypes.wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                drag["off_x"] = int((rect.right - rect.left) * drag["frac"])
                drag["off_y"] = event.y_root - rect.top
        self._move_window(event.x_root - drag["off_x"], event.y_root - drag["off_y"])

    def _on_titlebar_double(self, event):
        """双击标题栏空白处最大化/还原，不影响三大金刚键"""
        if not self._hit_titlebar(event):
            self._toggle_maximize()

    def _on_titlebar_release(self, event):
        name = self._hit_titlebar(event)
        pressed = self._title_pressed
        self._title_pressed = ""
        self._drag = None
        if name and name == pressed:
            if name == "min":
                self._minimize()
            elif name == "max":
                self._toggle_maximize()
            elif name == "close":
                self._on_close()

    def _minimize(self):
        """最小化到任务栏：走原生 SW_MINIMIZE，带动任务栏按钮状态同步"""
        hwnd = self._hwnd()
        user32.ShowWindow(hwnd, 6)   # SW_MINIMIZE
        self.root.iconify()

    def _on_escape(self, event=None):
        """全屏/最大化时按 Esc 还原到默认大小；弹窗自身的 Esc 不受影响"""
        if self._maximized:
            self._toggle_maximize()
            return "break"

    def _toggle_maximize(self):
        """调用 Windows 原生 API 在窗口所在显示器最大化/还原，不再跳到主屏"""
        hwnd = self._hwnd()
        if self._maximized:
            user32.ShowWindow(hwnd, 9)   # SW_RESTORE
            self._maximized = False
        else:
            self._restore_geom = self.root.geometry()
            user32.ShowWindow(hwnd, 3)   # SW_MAXIMIZE：按窗口当前所在显示器
            self._maximized = True
        self.root.after_idle(self._draw_titlebar)

    def _make_main_scroll(self, parent, scrollable=True, tab_idx=None):
        """左栏内容容器：scrollable=False 时卡片固定，不随鼠标滚轮滚动"""
        holder = tk.Frame(parent, bg=FLUENT["bg"])
        holder.pack(fill="both", expand=True, padx=(W(20), W(20)), pady=(H(10), H(6)))
        if not scrollable:
            return holder
        canvas = tk.Canvas(holder, bg=FLUENT["bg"], bd=0, highlightthickness=0)
        canvas.pack(side="left", fill="both", expand=True)
        inner = tk.Frame(canvas, bg=FLUENT["bg"])
        win = canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(win, width=e.width))
        if tab_idx is not None:
            self._main_canvases[tab_idx] = canvas
        return inner

    def _on_global_wheel(self, event):
        """仅滚动可滚动页签的主内容；固定页签与弹窗内滚动互不干扰"""
        try:
            if event.widget.winfo_toplevel() is not self.root:
                return
        except Exception:
            pass
        canvas = self._main_canvases.get(self.current_tab)
        if canvas is not None and canvas.winfo_exists():
            canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _make_status_pill(self, parent):
        """左下角圆角状态胶囊：✓ 监听中（绿） / ○ 已停止（暖灰）"""
        pill = RoundedPill(parent, bg=FLUENT["success_bg"])
        dot = tk.Canvas(pill.inner, width=W(8), height=H(8), bg=FLUENT["success_bg"],
                        highlightthickness=0, bd=0)
        dot.pack(side="left", padx=(0, W(6)), pady=(H(6), H(6)))
        item = dot.create_oval(W(1), H(1), W(7), H(7), fill=FLUENT["success"], outline="")
        lbl = CompactLabel(pill.inner, text="✓ 监听中", font=F(10, "bold"),
                           bg=FLUENT["success_bg"], fg=FLUENT["success"], line_h=20)
        lbl.pack(side="left")
        self._status_pills.append((pill, dot, item, lbl))
        return pill

    def _make_action_bar(self, parent, text, command):
        """底部满铺操作条：与工作区同一模块底色，无阴影条"""
        bar = tk.Frame(parent, bg=FLUENT["bg"], height=H(64))
        bar.pack(fill="x", side="top")
        bar.pack_propagate(False)
        self._make_status_pill(bar).pack(side="left", padx=(W(20), 0))
        btn_box = tk.Frame(bar, bg=FLUENT["bg"], width=W(188), height=H(40))
        btn_box.pack(side="right", padx=(W(20), W(20)))
        btn_box.pack_propagate(False)
        btn = RoundedButton(btn_box, text=text, command=command, style="primary",
                            font=F(11, "bold"), radius=6)
        btn.pack(fill="both", expand=True)
        return btn

    def _draw_tabs(self):
        """圆角标签：154px 宽，选中态顶圆角、底边直接贴合模块边界，无阴影"""
        if not hasattr(self, "tab_bar") or not self.tab_bar.winfo_exists():
            return
        self.tab_bar.delete("all")
        bar_h = H(48)
        tab_w = W(154)
        gap = 0
        self._tab_rects = []
        x = 0
        for i, name in enumerate(self.tab_names):
            active = (i == self.current_tab)
            hover = (i == self.tab_hover)
            top = H(6) if active else H(10)
            if active:
                _rounded_rect(self.tab_bar, x + 0.5, top, x + tab_w - 0.5, bar_h,
                              r=8, fill=FLUENT["card"], outline=FLUENT["border"],
                              width=1, top_only=True)
            elif hover:
                _rounded_rect(self.tab_bar, x + 0.5, top, x + tab_w - 0.5, bar_h,
                              r=8, fill="#F2EADB", outline="", width=0, top_only=True)
            self.tab_bar.create_text(
                x + tab_w / 2, (top + bar_h) // 2,
                text=name, fill=FLUENT["text"] if active else FLUENT["text_sec"],
                font=F(11, "bold" if active else "normal"))
            self._tab_rects.append((x, 0, x + tab_w, bar_h, i))
            x += tab_w + gap

    def _make_toggle(self, parent, variable, command=None):
        """圆角开关控件：主橙色为开，暖灰为关"""
        canvas = tk.Canvas(parent, width=W(44), height=H(22), bg=parent["bg"],
                           highlightthickness=0, bd=0)

        def draw():
            canvas.delete("all")
            on = variable.get()
            fill = FLUENT["accent"] if on else FLUENT["switch_off"]
            _rounded_rect(canvas, W(2), H(2), W(42), H(20), r=9, fill=fill, outline="")
            cx = W(31 if on else 13)
            canvas.create_oval(cx - W(8), H(3), cx + W(8), H(19),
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
        """同步两个标签页左下角的监听状态"""
        for pill, dot, item, lbl in getattr(self, "_status_pills", []):
            bg = FLUENT["success_bg"] if running else "#F0E9DC"
            fg = FLUENT["success"] if running else FLUENT["text_sec"]
            pill.configure(bg=bg)
            dot.configure(bg=bg)
            dot.itemconfigure(item, fill=fg)
            lbl.configure(text="✓ 监听中" if running else "○ 已停止", bg=bg, fg=fg)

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
        if hasattr(self, "log_title"):
            self.log_title.configure(text="运行日志" if idx == 0 else "操作日志")
        self._show_active_log()
        self._update_log_sub()

    def _show_active_log(self):
        """只显示当前标签对应的日志文本框，避免两个 Text 叠放时互相遮挡"""
        if not (hasattr(self, "log_text") and hasattr(self, "login_log")):
            return
        active = self._active_log_widget()
        other = self.login_log if active is self.log_text else self.log_text
        other.place_forget()
        active.place(relx=0, rely=0, relwidth=1, relheight=1)
        active.lift()

    def _build_tab_kill(self, parent):
        """构建「一键退出游戏」：热键设置 / 终止进程(4.5行) / 重启进程 + 满铺操作条"""
        inner = self._make_main_scroll(parent, scrollable=False)

        # ── 热键设置 ──
        card1 = Card(inner, title="热键设置", sub="按下组合键即可触发终止流程")
        card1.pack(fill="x", pady=(0, H(16)))
        r = tk.Frame(card1.body, bg=FLUENT["card"], height=H(34))
        r.pack(fill="x")
        r.pack_propagate(False)
        tk.Label(r, text="触发热键", bg=FLUENT["card"], fg=FLUENT["text_sec"],
                 font=F(10), width=9, anchor="w").pack(side="left", fill="y")
        self.hotkey_var = tk.StringVar()
        RoundedEntry(r, textvariable=self.hotkey_var, width=20).pack(side="left", padx=(W(8), W(12)))
        RoundedButton(r, text="录制", command=self._record_hotkey,
                      font=F(10), style="secondary").pack(side="left", pady=(H(2), H(2)))
        CompactLabel(card1.body, text="格式：ctrl+alt+k / shift+f1 等", bg=FLUENT["card"],
                     fg=FLUENT["text_sec"], font=F(9), line_h=18).pack(anchor="w", pady=(H(8), 0))

        # ── 终止进程（固定 4.5 行，无滚动条）──
        self.proc_badge_var = tk.StringVar(value="已选 0 / 0")
        card2 = Card(inner, title="终止进程", sub="勾选的进程将被终止",
                     badge_var=self.proc_badge_var)
        card2.pack(fill="x", pady=(0, H(16)))
        body2 = card2.body

        if not getattr(self, "_reuse_memory_state", False):
            self.proc_items = load_processes()
        self.proc_vars = []
        # 4×38 + 半行 19 = 171px 可视区；随界面等比缩放，始终保留半行提示
        proc_clip = RoundedBox(body2, content_height=171, radius=6, pad=6)
        proc_clip.pack(fill="x")
        proc_canvas = tk.Canvas(proc_clip.body, bg=FLUENT["card"], bd=0, highlightthickness=0)
        proc_canvas.pack(fill="both", expand=True)
        self.proc_canvas = proc_canvas
        self.proc_check_frame = tk.Frame(proc_canvas, bg=FLUENT["card"])
        self._proc_canvas_item = proc_canvas.create_window(
            (0, 0), window=self.proc_check_frame, anchor="nw")
        self.proc_check_frame.bind(
            "<Configure>", lambda e: proc_canvas.configure(scrollregion=proc_canvas.bbox("all")))
        proc_canvas.bind(
            "<Configure>", lambda e: proc_canvas.itemconfig(self._proc_canvas_item, width=e.width))
        self._proc_end = tk.Canvas(proc_clip.body, height=H(14), bg=FLUENT["card"],
                                   highlightthickness=0, bd=0)
        self._proc_end.place_forget()
        self._proc_scroller = ElasticScroller(
            self.root, self._proc_max_soft, self._apply_proc_scroll)
        on_proc_wheel = lambda e: self._proc_on_wheel(e)
        proc_canvas.bind("<MouseWheel>", on_proc_wheel)
        self.proc_check_frame.bind("<MouseWheel>", on_proc_wheel)
        self._render_processes()

        abtn = tk.Frame(body2, bg=FLUENT["card"], height=H(30))
        abtn.pack(fill="x", pady=(H(10), 0))
        abtn.pack_propagate(False)
        RoundedButton(abtn, text="＋ 添加", command=self._add_process,
                      font=F(10), style="secondary").pack(side="left", padx=(0, W(8)))
        RoundedButton(abtn, text="删除勾选", command=self._remove_process,
                      font=F(10), style="secondary").pack(side="left", padx=(0, W(8)))
        RoundedButton(abtn, text="从运行中选中", command=self._pick_running,
                      font=F(10), style="secondary").pack(side="left")

        # ── 重启进程 ──
        restart_card = Card(inner, title="重启进程")
        restart_card.pack(fill="x", pady=(0, H(16)))
        rbody = restart_card.body
        row_toggle = tk.Frame(rbody, bg=FLUENT["card"], height=H(22))
        row_toggle.pack(fill="x")
        row_toggle.pack_propagate(False)
        self.restart_var = tk.BooleanVar(value=False)
        self._make_toggle(row_toggle, self.restart_var,
                          self._persist_restart_settings).pack(side="left")
        tk.Label(row_toggle, text="启用", bg=FLUENT["card"],
                 fg=FLUENT["text"], font=F(10), anchor="w").pack(side="left", fill="y", padx=(W(10), 0))
        tk.Label(row_toggle, text="杀进程后自动打开目标程序", bg=FLUENT["card"],
                 fg=FLUENT["text_sec"], font=F(9), anchor="w").pack(side="left", fill="y", padx=(W(8), 0))
        row_path = tk.Frame(rbody, bg=FLUENT["card"], height=H(34))
        row_path.pack(fill="x", pady=(H(14), 0))
        row_path.pack_propagate(False)
        tk.Label(row_path, text="目标程序", bg=FLUENT["card"], fg=FLUENT["text_sec"],
                 font=F(10), width=9, anchor="w").pack(side="left", fill="y")
        self.restart_path_var = tk.StringVar()
        self.restart_entry = RoundedEntry(row_path, textvariable=self.restart_path_var, width=32)
        self.restart_entry.pack(side="left", padx=(W(8), W(12)), fill="x", expand=True)
        self.restart_entry.bind("<FocusOut>", lambda _e: self._persist_restart_settings())
        RoundedButton(row_path, text="浏览", command=self._browse_restart,
                      font=F(10), style="secondary").pack(side="left", pady=(H(2), H(2)))
        CompactLabel(rbody, text="目标进程终止后自动打开，路径永久保存", bg=FLUENT["card"],
                     fg=FLUENT["text_sec"], font=F(9), line_h=18).pack(anchor="w", pady=(H(10), 0))

        # ── 满铺底部操作条：左下角状态胶囊 + 主按钮 ──
        self.toggle_btn = self._make_action_bar(parent, "■ 停止监听", self._toggle)

    def _build_tab_login(self, parent):
        """构建「自动登录」：登录设置 + 账号管理(10.5行) + 满铺操作条"""
        inner = self._make_main_scroll(parent, scrollable=True, tab_idx=1)

        # ── 登录设置 ──
        c2 = Card(inner, title="登录设置")
        c2.pack(fill="x", pady=(0, H(16)))
        sbody = c2.body
        r1 = tk.Frame(sbody, bg=FLUENT["card"], height=H(36))
        r1.pack(fill="x")
        r1.pack_propagate(False)
        tk.Label(r1, text="按键延迟 (ms)", bg=FLUENT["card"], fg=FLUENT["text_sec"],
                 font=F(10), width=13, anchor="w").pack(side="left", fill="y")
        self.action_delay_var = tk.StringVar(value="50")
        RoundedEntry(r1, textvariable=self.action_delay_var, width=6).pack(side="left", padx=(W(8), 0), pady=(H(1), H(1)))
        # 校准坐标与一键登录同款深橙实心圆角按钮，离延迟框 24px
        RoundedButton(r1, text="校准坐标", command=self._calibrate,
                      style="primary", font=F(10, "bold"),
                      padx=18, pady=8, height=36).pack(side="left", padx=(W(24), 0))
        coords = self.cfg.get("input_coords", {}).get("username", {})
        coord_text = (f"已采集坐标 ({coords.get('x')}, {coords.get('y')})"
                      if coords.get("x") else "尚未采集坐标")
        self.coord_label = RoundedBadge(sbody, text=coord_text, padx=8, pady=3)
        self.coord_label.pack(anchor="w", pady=(H(8), 0))
        CompactLabel(sbody, text="点击「校准坐标」后，在账号输入框单击左键即可采集位置",
                     bg=FLUENT["card"], fg=FLUENT["text_sec"],
                     font=F(9), line_h=18).pack(anchor="w", pady=(H(8), 0))

        # ── 账号管理（固定 10.5 行，表头独立固定，无滚动条）──
        self.acct_badge_var = tk.StringVar(value="共 0 个账号")
        self.sel_account_var = tk.StringVar(value="未选择")
        c3 = Card(inner, title="账号管理", sub="双击可编辑", badge_var=self.acct_badge_var)
        c3.pack(fill="x", pady=(0, H(16)))
        abody = c3.body

        # Treeview 表头 44px 固定在顶部，滚动区 10×38 + 半行 19 = 399px；等比缩放
        head_h, scroll_h = H(44), H(399)
        tree_wrap = RoundedBox(abody, content_height=44 + 399, radius=6, pad=6)
        tree_wrap.pack(fill="x")

        cols = ("account", "password", "name")
        self.acc_tree = ttk.Treeview(tree_wrap.body, columns=cols, show="headings",
                                     height=10, selectmode="browse")
        self.acc_tree.heading("account", text="账号", anchor="w")
        self.acc_tree.heading("password", text="密码", anchor="w")
        self.acc_tree.heading("name", text="备注", anchor="w")
        for key, w in (("account", 300), ("password", 360), ("name", 220)):
            self.acc_tree.column(key, width=W(w), minwidth=W(60), anchor="w", stretch=True)
        # Treeview 自带表头固定在顶部，内容区恰好 10.5 行
        self.acc_tree.place(x=0, y=0, relwidth=1, height=head_h + scroll_h)
        self.acc_tree.bind("<Double-1>", self._on_tree_double_click)
        self.acc_tree.bind("<<TreeviewSelect>>", self._on_account_select)

        self._acct_end = tk.Canvas(tree_wrap.body, height=H(14), bg=FLUENT["card"],
                                   highlightthickness=0, bd=0)
        self._acct_end.place_forget()
        self._acct_scroller = ElasticScroller(
            self.root, self._acct_max_soft, self._apply_acct_scroll)
        on_acct_wheel = lambda e: self._acct_on_wheel(e)
        self.acc_tree.bind("<MouseWheel>", on_acct_wheel)
        tree_wrap.body.bind("<MouseWheel>", on_acct_wheel)

        abtn = tk.Frame(abody, bg=FLUENT["card"], height=H(30))
        abtn.pack(fill="x", pady=(H(8), 0))
        abtn.pack_propagate(False)
        RoundedButton(abtn, text="＋ 添加", command=self._add_account,
                      font=F(10), style="secondary").pack(side="left", padx=(0, W(8)))
        RoundedButton(abtn, text="编辑", command=self._edit_account,
                      font=F(10), style="secondary").pack(side="left", padx=(0, W(8)))
        RoundedButton(abtn, text="删除", command=self._del_account,
                      font=F(10), style="secondary").pack(side="left", padx=(0, W(8)))
        RoundedButton(abtn, text="导入", command=self._import_accounts,
                      font=F(10), style="secondary").pack(side="left")
        tk.Label(abtn, textvariable=self.sel_account_var, bg=FLUENT["card"],
                 fg=FLUENT["text_sec"], font=F(9), anchor="e").pack(side="right", fill="y")

        # ── 满铺底部操作条：左下角状态胶囊 + 主按钮 ──
        self.login_btn = self._make_action_bar(parent, "↗ 一键登录", self._do_login)

    # ===== 共享的弹性滚动极限与触底红线 =====

    def _draw_end_line(self, canvas, over):
        """细红线 = 真正最大滚动极限：推满 57px 才进入视口，并跟随过冲/回弹同步移动"""
        canvas.delete("all")
        if over < H(50):
            canvas.place_forget()
            return
        w = canvas.master.winfo_width() or canvas.winfo_width() or W(600)
        y = max(0, min(H(12), H(56) - over + H(7)))
        left = (w - W(160)) // 2
        canvas.create_rectangle(left, y, left + W(24), y + H(2), fill="#EEC8C2", outline="")
        canvas.create_rectangle(left + W(24), y, left + W(136), y + H(2),
                                fill=FLUENT["danger"], outline="")
        canvas.create_rectangle(left + W(136), y, left + W(160), y + H(2),
                                fill="#EEC8C2", outline="")
        canvas.place(relx=0, rely=1, relwidth=1, height=H(14), y=-H(14))
        canvas.tk.call("raise", canvas._w)

    def _proc_max_soft(self):
        return max(0, len(self.proc_vars) * H(38) - (H(171) - H(19)))

    def _apply_proc_scroll(self, soft, over):
        total_h = max(H(171), len(self.proc_vars) * H(38) + H(76))  # 末尾两个空行提供过冲行程
        self.proc_canvas.yview_moveto((soft + over) / total_h)
        self._draw_end_line(self._proc_end, over)

    def _proc_on_wheel(self, event):
        self._proc_scroller.on_wheel(event.delta)
        return "break"

    def _acct_max_soft(self):
        return max(0, len(self._account_data) * H(38) - (H(399) - H(19)))

    def _apply_acct_scroll(self, soft, over):
        total_h = max(H(399) + H(76), len(self._account_data) * H(38) + H(76))
        self.acc_tree.yview_moveto((soft + over) / total_h)
        self._draw_end_line(self._acct_end, over)

    def _acct_on_wheel(self, event):
        self._acct_scroller.on_wheel(event.delta)
        return "break"

    def _pwd_display(self, password):
        if not password:
            return ""
        return password if self.show_passwords else "•" * max(4, len(password))

    def _acct_vals(self, iid):
        """返回指定行的真实账号字典（不受密码掩码影响）"""
        data = self._account_data.get(iid)
        if data is not None:
            return data
        vals = self.acc_tree.item(iid, "values")
        return {"account": vals[0], "password": vals[1], "name": vals[2]}

    def _set_acct_vals(self, iid, account, password, name):
        self._account_data[iid] = {"account": account, "password": password, "name": name}
        self.acc_tree.item(iid, values=(account, self._pwd_display(password), name))

    def _on_account_select(self, _event=None):
        sel = self.acc_tree.selection()
        if sel:
            self.sel_account_var.set("已选 " + self._acct_vals(sel[0]).get("account", ""))
        else:
            self.sel_account_var.set("未选择")

    # ===== 右侧栏：偏好（日志上方）+ 运行/操作日志 =====

    def _build_right_panel(self, parent):
        self.notify_var = tk.BooleanVar(value=True)
        self.log_var = tk.BooleanVar(value=True)
        # 偏好卡片：独立于日志，位于右半边日志上方
        pref = Card(parent, title="偏好")
        pref.grid(row=0, column=0, sticky="ew", padx=(W(16), W(16)), pady=(H(16), H(16)))
        row_pref = tk.Frame(pref.body, bg=FLUENT["card"])
        row_pref.pack(fill="x")
        self._make_toggle(row_pref, self.notify_var).pack(side="left")
        tk.Label(row_pref, text="显示通知", bg=FLUENT["card"], fg=FLUENT["text"],
                 font=F(10)).pack(side="left", padx=(W(10), W(24)))
        self._make_toggle(row_pref, self.log_var).pack(side="left")
        tk.Label(row_pref, text="记录日志", bg=FLUENT["card"], fg=FLUENT["text"],
                 font=F(10)).pack(side="left", padx=(W(10), 0))

        # 日志卡片
        log_card = Card(parent, title="")
        log_card.grid(row=1, column=0, sticky="nsew", padx=(W(16), W(16)), pady=(0, H(16)))
        lbody = log_card.body
        head = tk.Frame(lbody, bg=FLUENT["card"])
        head.pack(fill="x", pady=(0, H(8)))
        self.log_title = tk.Label(head, text="运行日志", font=F(12, "bold"),
                                  bg=FLUENT["card"], fg=FLUENT["text"])
        self.log_title.pack(side="left")
        RoundedButton(head, text="清空", command=lambda: self._clear_active_log(),
                      font=F(9), style="secondary").pack(side="right", padx=(W(6), 0))
        RoundedButton(head, text="复制", command=lambda: self._copy_active_log(),
                      font=F(9), style="secondary").pack(side="right")
        self.log_sub = tk.Label(lbody, text="实时记录 · 共 0 条", bg=FLUENT["card"],
                                fg=FLUENT["text_sec"], font=F(9))
        self.log_sub.pack(anchor="w", pady=(0, H(8)))
        self._log_count = {"exit": 0, "login": 0}

        body = tk.Frame(lbody, bg=FLUENT["card"])
        body.pack(fill="both", expand=True)
        self.log_text = tk.Text(body, bg=FLUENT["card"], fg=FLUENT["text_sec"],
            font=FM(9), borderwidth=0, state="disabled",
            highlightthickness=0, insertbackground=FLUENT["text"], wrap="word", width=26)
        self.login_log = tk.Text(body, bg=FLUENT["card"], fg=FLUENT["text_sec"],
            font=FM(9), borderwidth=0, state="disabled",
            highlightthickness=0, insertbackground=FLUENT["text"], wrap="word", width=26)
        for txt in (self.log_text, self.login_log):
            txt.bind("<MouseWheel>", lambda e: txt.yview_scroll(int(-1 * (e.delta / 120)), "units"))
        self._show_active_log()  # 初始仅显示运行日志，避免空的登录日志覆盖
        self.log_visible = True

    def _active_log_widget(self):
        return self.log_text if self.current_tab == 0 else self.login_log

    def _update_log_sub(self):
        if hasattr(self, "log_sub"):
            key = "exit" if self.current_tab == 0 else "login"
            self.log_sub.configure(text=f"实时记录 · 共 {self._log_count[key]} 条")

    def _clear_active_log(self):
        txt = self._active_log_widget()
        txt.configure(state="normal")
        txt.delete("1.0", tk.END)
        txt.configure(state="disabled")
        self._log_count["exit" if self.current_tab == 0 else "login"] = 0
        self._update_log_sub()

    def _copy_active_log(self):
        txt = self._active_log_widget()
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(txt.get("1.0", tk.END))
        except Exception:
            pass

    def _wlog(self, msg):
        """操作日志入口：线程安全投递到主线程写入"""
        try:
            self._ui_queue.put(("wlog", msg))
        except Exception:
            pass

    def _write_wlog(self, msg):
        """主线程向操作日志区域追加一行带时间戳的日志"""
        try:
            ts = datetime.now().strftime("%H:%M:%S")
            line = f"[{ts}] {msg}\n"
            self.login_log.configure(state="normal")   # 临时启用编辑
            self.login_log.insert(tk.END, line)
            self.login_log.see(tk.END)                 # 自动滚动到底部
            self.login_log.configure(state="disabled")  # 恢复只读
            self._log_count["login"] += 1
            self._update_log_sub()
        except tk.TclError:
            pass

    def _snapshot_ui_state(self):
        """缩放重建前把界面状态同步到内存，避免反复读写磁盘"""
        if hasattr(self, "proc_vars"):
            self._sync_process_items()
        accounts = []
        for item in self.acc_tree.get_children():
            data = self._account_data.get(item)
            if data and data.get("account"):
                accounts.append(dict(data))
        self.accounts = accounts
        try:
            delay_value = int(self.action_delay_var.get() or 50)
        except ValueError:
            delay_value = 50
        self.cfg.update({
            "hotkey": self.hotkey_var.get().strip(),
            "show_notification": self.notify_var.get(),
            "log_to_file": self.log_var.get(),
            "action_delay": delay_value,
            "restart_enabled": (self.restart_var.get()
                                if hasattr(self, "restart_var") else False),
            "restart_target": (self.restart_path_var.get().strip()
                               if hasattr(self, "restart_path_var") else ""),
        })

    def _apply_ui_state(self):
        """从内存恢复界面状态（缩放重建专用，进程/账号已由 _build_ui 加载）"""
        self.hotkey_var.set(self.cfg.get("hotkey", "ctrl+alt+k"))
        self.notify_var.set(self.cfg.get("show_notification", True))
        self.log_var.set(self.cfg.get("log_to_file", True))
        self.restart_var.set(self.cfg.get("restart_enabled", False))
        self.restart_path_var.set(self.cfg.get("restart_target", ""))
        self._restart_save_job = None
        self.restart_path_var.trace_add("write", self._on_restart_path_changed)
        self.action_delay_var.set(str(self.cfg.get("action_delay", 50)))
        self._refresh_account_list()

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
        # 填充账号表格（默认密码掩码，真实密码保存在 self._account_data）
        self.accounts = load_accounts()
        self._refresh_account_list()

    def _update_window_height(self):
        """保留固定窗口高度：账号表改为固定 10.5 行滚动，不再随账号数撑高窗口"""
        return None

    def _save_ui_to_config(self):
        """将界面当前状态保存到配置文件和账号文件"""
        if hasattr(self, "proc_vars"):
            self._sync_process_items()
        processes = getattr(self, "proc_items", [])
        accounts = []
        for item in self.acc_tree.get_children():
            data = self._account_data.get(item)
            if data and data.get("account"):
                accounts.append({"account": data["account"],
                                 "password": data.get("password", ""),
                                 "name": data.get("name", "")})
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

    def _refresh_account_list(self):
        """按 self.accounts 重建账号表：末尾两行空行提供 57px 弹性过冲行程"""
        self.acc_tree.delete(*self.acc_tree.get_children())
        self._account_data.clear()
        for acc in self.accounts:
            iid = self.acc_tree.insert("", tk.END, values=(
                acc.get("account", ""), self._pwd_display(acc.get("password", "")),
                acc.get("name", "")))
            self._account_data[iid] = {"account": acc.get("account", ""),
                                       "password": acc.get("password", ""),
                                       "name": acc.get("name", "")}
        for _ in range(2):
            self.acc_tree.insert("", tk.END, values=("", "", ""))
        self.acct_badge_var.set(f"共 {len(self.accounts)} 个账号")
        self._on_account_select()
        if self._acct_scroller:
            self._acct_scroller.reset()

    def _refresh_red_line(self):
        """兼容旧调用：刷新账号表与计数"""
        self._refresh_account_list()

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
            # 限制日志行数，避免长时间运行后 Tk 文本重排拖慢主线程
            total_lines = int(self.log_text.index("end-1c").split(".")[0])
            if total_lines > 500:
                self.log_text.delete("1.0", f"{total_lines - 500}.0")
            self.log_text.see(tk.END)
            self.log_text.configure(state="disabled")
            self._log_count["exit"] += 1
            self._update_log_sub()
        except tk.TclError:
            pass

    def _ui_log(self, msg):
        """后台线程安全地写日志到主线程（队列投递，避免跨线程调用 Tk 丢日志）"""
        try:
            self._ui_queue.put(("log", msg))
        except Exception:
            pass

    def _record_hotkey(self):
        """弹出热键录制对话框：用户按下组合键后自动识别并设置"""
        dlg = tk.Toplevel(self.root)
        dlg.title("录制热键")
        dlg.geometry(f"{W(380)}x{H(180)}")
        dlg.configure(bg=FLUENT["bg"])
        dlg.resizable(False, False)
        dlg.grab_set()
        dlg.transient(self.root)
        tk.Label(dlg, text="按下想要的组合键…", font=F(12),
                 bg=FLUENT["bg"], fg=FLUENT["text_sec"]).pack(pady=32)
        hint = tk.Label(dlg, text="", font=F(14),
                        bg=FLUENT["bg"], fg=FLUENT["accent"])
        hint.pack()
        pressed = set()  # 记录当前按下的键
        modifiers = {"ctrl", "control", "shift", "alt", "win", "cmd", "super"}

        def cleanup():
            try:
                keyboard.unhook_all()
            except Exception:
                pass

        def on_key(e):
            if e.event_type == "down":
                pressed.add(e.name)
                hint.configure(text=" + ".join(sorted(pressed)))  # 实时显示按键
            # 仅在非修饰键松开时提交，避免组合键按到一半就结束录制
            elif e.event_type == "up" and pressed and e.name not in modifiers:
                combo = "+".join(sorted(pressed))  # 按字母排序拼接
                cleanup()
                self.hotkey_var.set(combo)
                dlg.destroy()

        dlg.protocol("WM_DELETE_WINDOW", lambda: (cleanup(), dlg.destroy()))
        dlg.bind("<Destroy>", lambda _e: cleanup())
        keyboard.hook(on_key)  # 注册全局键盘钩子

    def _on_proc_toggle(self):
        """进程勾选状态变化时更新计数并落盘"""
        self._update_proc_badge()
        self._save_ui_to_config()

    def _update_proc_badge(self):
        n = sum(1 for entry in self.proc_vars if entry["var"].get())
        self.proc_badge_var.set(f"已选 {n} / {len(self.proc_vars)}")

    def _render_processes(self):
        """按 self.proc_items 重建 38px 行高的进程勾选列表，末尾两空行供弹性过冲"""
        for widget in self.proc_check_frame.winfo_children():
            widget.destroy()
        self.proc_vars = []
        for item in self.proc_items:
            var = tk.BooleanVar(value=item.get("enabled", True))
            row = tk.Frame(self.proc_check_frame, bg=FLUENT["card"], height=H(38))
            row.pack(fill="x")
            row.pack_propagate(False)
            ttk.Checkbutton(row, text=item["name"], variable=var,
                            command=self._on_proc_toggle).pack(side="left", padx=(W(12), 0), anchor="w")
            self.proc_vars.append({"name": item["name"], "var": var})
        for _ in range(2):
            tk.Frame(self.proc_check_frame, bg=FLUENT["card"], height=H(38)).pack(fill="x")
        region = self.proc_canvas.bbox("all")
        if region:
            self.proc_canvas.configure(scrollregion=region)
        self._update_proc_badge()
        if self._proc_scroller:
            self._proc_scroller.reset()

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
        win.geometry(f"{W(480)}x{H(540)}")
        win.configure(bg=FLUENT["bg"])
        win.grab_set()
        win.transient(self.root)
        tk.Label(win, text="双击添加到目标列表", font=F(10),
                 bg=FLUENT["bg"], fg=FLUENT["text_sec"]).pack(pady=12)
        lb = tk.Listbox(win, bg=FLUENT["card"], fg=FLUENT["text"],
            selectbackground=FLUENT["tree_sel"], selectforeground=FLUENT["accent"],
            font=F(10), borderwidth=0, relief="flat", highlightthickness=0)
        lb.pack(fill="both", expand=True, padx=W(18), pady=(0, H(14)))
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

    @staticmethod
    def _is_pid_alive(pid, create_time=None):
        """检查进程是否真正仍在运行；Windows 下 zombie（已终止但未释放句柄）视为已退出"""
        try:
            p = psutil.Process(pid)
            if create_time is not None and abs(p.create_time() - create_time) > 0.01:
                return False  # PID 已被系统复用，不是原来的进程
            try:
                return p.is_running() and p.status() != psutil.STATUS_ZOMBIE
            except psutil.ZombieProcess:
                return False
            except psutil.AccessDenied:
                return True
        except psutil.NoSuchProcess:
            return False
        except psutil.AccessDenied:
            return True

    def _restart_target(self, guard_names=None, target=None):
        """在目标进程被确认终止后打开指定的程序或链接"""
        if guard_names:
            still = [f"{p.info['name']}(PID:{p.info['pid']})"
                     for p in psutil.process_iter(["pid", "name"])
                     if (p.info.get("name") or "").lower() in guard_names
                     and self._is_pid_alive(p.info["pid"])]
            if still:
                self._ui_log(f"! 目标进程仍存活，取消重启: {', '.join(still)}")
                return
        if target is None:
            target = self.restart_path_var.get().strip().strip('"')
        else:
            target = str(target).strip().strip('"')
        if not target:
            self._ui_log("? 重启进程已启用，但未填写目标程序")
            return
        try:
            if target.lower().startswith(("http://", "https://")):
                import webbrowser
                webbrowser.open(target)
                self._ui_log(f"✓ 已打开链接: {target}")
            elif os.path.exists(target):
                os.startfile(target)
                self._ui_log(f"✓ 已启动程序: {target}")
            else:
                self._ui_log(f"✗ 目标程序不存在: {target}")
        except Exception as e:
            self._ui_log(f"✗ 启动目标程序失败: {e}")

    def _kill_matching_processes(self, names, rounds=3, wait_timeout=4.0):
        """终止匹配进程及其子进程树，并轮询确认真正退出。

        返回 (killed, failed, survived)：
          killed   - 已确认退出的进程描述
          failed   - 终止调用失败的进程描述
          survived - 等待超时后仍存活的进程描述
        """
        killed, failed = [], []
        seen_failed = set()
        names = set(n.lower() for n in names)

        for _round in range(rounds):
            # 采集快照：记录 create_time 用于防止 PID 复用误杀
            targets = []
            for proc in psutil.process_iter(["pid", "name", "create_time"]):
                pname = proc.info.get("name") or ""
                if pname and pname.lower() in names:
                    targets.append((proc.info["pid"], pname, proc.info.get("create_time")))
            if not targets:
                break

            for pid, pname, ctime in targets:
                desc = f"{pname}(PID:{pid})"
                if desc in killed:
                    continue
                # 优先 taskkill /F /T：连带子进程树一起结束（LOL/WeGame 系存在守护/子进程）
                ok = False
                try:
                    res = subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(pid)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    )
                    ok = (res.returncode == 0)
                except Exception:
                    pass
                if not ok:
                    try:
                        p = psutil.Process(pid)
                        if ctime is not None and abs(p.create_time() - ctime) > 0.01:
                            continue  # PID 已被复用，绝不误杀
                        p.kill()
                        ok = True
                    except Exception as e:
                        if desc not in seen_failed:
                            seen_failed.add(desc)
                            failed.append(f"{pname}(PID:{pid}): {e}")

            # 等待本轮进程真正退出；Windows 上 zombie 视为已终止
            deadline = time.time() + wait_timeout
            while time.time() < deadline:
                if not any(self._is_pid_alive(pid, ctime) for pid, _, ctime in targets):
                    for pid, pname, _ in targets:
                        desc = f"{pname}(PID:{pid})"
                        if desc not in killed:
                            killed.append(desc)
                    break
                time.sleep(0.15)
            else:
                # 仍有存活进程：短暂等待后进入下一轮补杀（应对守护进程拉起）
                time.sleep(0.3)

        # 最终确认是否仍有目标进程存活（被守护进程重新拉起的也算）
        survived = []
        for proc in psutil.process_iter(["pid", "name"]):
            pname = proc.info.get("name") or ""
            if pname and pname.lower() in names and self._is_pid_alive(proc.info["pid"]):
                survived.append(f"{pname}(PID:{proc.info['pid']})")
        return killed, failed, survived

    def _kill_worker(self, names, restart_enabled, restart_target):
        """后台线程：终止并确认退出，再按需重启目标程序"""
        try:
            with self.lock:
                if not names:
                    self._ui_log("? 未勾选任何目标进程")
                    return
                self._ui_log(f"· 开始终止 {len(names)} 个目标进程: {', '.join(names)}")
                killed, failed, survived = self._kill_matching_processes(names)
                if killed:
                    self._ui_log(f"✓ 已终止: {', '.join(killed)}")
                if failed:
                    self._ui_log(f"✗ 失败: {', '.join(failed)}")
                if survived:
                    self._ui_log(f"! 仍未退出(可能被守护进程拉起或权限不足): {', '.join(survived)}")
                if not killed and not failed and not survived:
                    self._ui_log(f"? 未找到运行中的目标进程: {', '.join(names)}")

                if restart_enabled:
                    if survived:
                        self._ui_log("! 目标进程未完全退出，跳过重启")
                        return
                    self._ui_log("· 已确认进程退出，准备重启目标程序...")
                    time.sleep(0.4)
                    self._restart_target(guard_names=set(names), target=restart_target)
        finally:
            self._kill_busy = False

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
            # 注册全局热键，回调只投递线程安全队列，由主线程消费后执行终止
            self.current_hotkey = keyboard.add_hotkey(
                hotkey, lambda: self._ui_queue.put(("kill", None)))
        except ValueError as e:
            messagebox.showerror("热键错误", f"无效的热键格式: {e}")
            return
        self.running = True
        self._set_status(True)
        # 切换按钮为停止态（统一主色实心）
        try:
            self.toggle_btn.configure(text="■ 停止监听", style="primary")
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
        # 切换按钮为启动态（统一主色实心）
        try:
            self.toggle_btn.configure(text="▶ 开始监听", style="primary")
        except tk.TclError:
            pass
        self._log("监听已停止")

    def _do_kill(self, names=None):
        """热键入口：在主线程采集目标，后台线程执行终止与重启"""
        if self._kill_busy:
            self._ui_log("· 上一次终止/重启仍在进行，已忽略本次热键")
            return
        if names is None:
            self._sync_process_items()
            names = [i["name"].lower() for i in self.proc_items if i["enabled"]]
        self._kill_busy = True
        restart_enabled = bool(self.restart_var.get())
        restart_target = self.restart_path_var.get().strip().strip('"')
        self._log(f"▶ 触发终止流程 | 目标: {', '.join(names) or '无'}")
        threading.Thread(target=self._kill_worker,
                         args=(names, restart_enabled, restart_target), daemon=True).start()

    def _add_account(self):
        """在账号表格末尾新增一条可编辑的空账号"""
        self.accounts.append({"account": "", "password": "", "name": ""})
        self._refresh_account_list()
        children = [i for i in self.acc_tree.get_children() if i in self._account_data]
        if children:
            self.acc_tree.selection_set(children[-1])
            self._acct_scroller.reset()

    def _on_tree_double_click(self, event):
        """双击表格单元格时，在原位创建内联编辑框进行编辑"""
        region = self.acc_tree.identify_region(event.x, event.y)
        if region != "cell":
            return  # 只处理单元格区域的双击
        column = self.acc_tree.identify_column(event.x)
        item = self.acc_tree.identify_row(event.y)
        if not item or not column:
            return

        col_idx = int(column.replace("#", "")) - 1
        if col_idx < 0 or col_idx > 2:
            return

        # 始终取真实值（密码列即使处于掩码状态也能正确编辑）
        data = self._acct_vals(item)
        vals = [data.get("account", ""), data.get("password", ""), data.get("name", "")]
        current_val = vals[col_idx]

        bbox = self.acc_tree.bbox(item, column)
        if not bbox:
            return
        x, y, width, height = bbox

        entry = tk.Entry(self.acc_tree, font=F(10), relief="solid", borderwidth=1,
                         highlightthickness=1, highlightcolor=FLUENT["input_focus"],
                         highlightbackground=FLUENT["input_border"])
        entry.place(x=x, y=y, width=width, height=height)
        entry.insert(0, current_val)
        entry.select_range(0, tk.END)
        entry.focus_set()

        def on_confirm(event=None):
            new_val = entry.get().strip()
            entry.destroy()
            vals[col_idx] = new_val
            self._set_acct_vals(item, vals[0], vals[1], vals[2])
            self._save_accounts_from_tree()

        def on_cancel(event=None):
            entry.destroy()

        entry.bind("<Return>", on_confirm)
        entry.bind("<Escape>", on_cancel)
        entry.bind("<FocusOut>", on_confirm)

    def _save_accounts_from_tree(self):
        """从真实账号数据中提取所有有效账号并保存到文件"""
        accounts = []
        for item in self.acc_tree.get_children():
            data = self._account_data.get(item)
            if data and data.get("account"):
                accounts.append({"account": data["account"],
                                 "password": data.get("password", ""),
                                 "name": data.get("name", "")})
        self.accounts = accounts
        save_accounts(accounts)
        self.acct_badge_var.set(f"共 {len(accounts)} 个账号")
        self._on_account_select()

    def _edit_account(self):
        """弹出编辑对话框修改选中账号的信息"""
        sel = self.acc_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选择一个账号")
            return
        item = sel[0]
        data = self._acct_vals(item)
        vals = [data.get("account", ""), data.get("password", ""), data.get("name", "")]
        # 创建编辑对话框
        dlg = tk.Toplevel(self.root)
        dlg.title("编辑账号")
        dlg.geometry(f"{W(420)}x{H(220)}")
        dlg.configure(bg=FLUENT["bg"])
        dlg.resizable(False, False)
        dlg.grab_set()
        dlg.transient(self.root)

        container = tk.Frame(dlg, bg=FLUENT["bg"])
        container.pack(fill="both", expand=True, padx=W(22), pady=H(22))

        tk.Label(container, text="编辑账号", font=F(14),
                 bg=FLUENT["bg"], fg=FLUENT["text"]).pack(anchor="w", pady=(0, H(18)))

        fields = tk.Frame(container, bg=FLUENT["bg"])
        fields.pack(fill="x")

        tk.Label(fields, text="账号", bg=FLUENT["bg"], fg=FLUENT["text"],
                 font=F(10)).grid(row=0, column=0, sticky="w", pady=(0, H(10)))
        acc_var = tk.StringVar(value=vals[0])
        RoundedEntry(fields, textvariable=acc_var, width=30).grid(row=0, column=1, sticky="ew", pady=(0, H(10)))

        tk.Label(fields, text="密码", bg=FLUENT["bg"], fg=FLUENT["text"],
                 font=F(10)).grid(row=1, column=0, sticky="w", pady=(0, H(10)))
        pwd_var = tk.StringVar(value=vals[1])
        RoundedEntry(fields, textvariable=pwd_var, width=30).grid(row=1, column=1, sticky="ew", pady=(0, H(10)))

        tk.Label(fields, text="备注", bg=FLUENT["bg"], fg=FLUENT["text"],
                 font=F(10)).grid(row=2, column=0, sticky="w", pady=(0, H(10)))
        name_var = tk.StringVar(value=vals[2])
        RoundedEntry(fields, textvariable=name_var, width=30).grid(row=2, column=1, sticky="ew", pady=(0, H(10)))

        fields.columnconfigure(1, weight=1)

        btn_frame = tk.Frame(container, bg=FLUENT["bg"])
        btn_frame.pack(fill="x", pady=(H(16), 0))

        def on_ok():
            new_acc = acc_var.get().strip()
            new_pwd = pwd_var.get().strip()
            new_name = name_var.get().strip()
            if not new_acc:
                messagebox.showwarning("提示", "账号不能为空", parent=dlg)
                return
            self._set_acct_vals(item, new_acc, new_pwd, new_name)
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
            self._on_account_select()
            dlg.destroy()

        RoundedButton(btn_frame, text="取消", command=dlg.destroy,
                      style="secondary").pack(side="right", padx=(8, 0))
        RoundedButton(btn_frame, text="确定", command=on_ok,
                      style="primary").pack(side="right")

    def _del_account(self):
        """删除选中的账号行"""
        sel = self.acc_tree.selection()
        if not sel:
            return
        vals = self._acct_vals(sel[0])
        # 同步删除 accounts 列表中的对应项
        self.accounts = [a for a in self.accounts if a.get("account") != vals.get("account")
                         or a.get("password") != vals.get("password")]
        save_accounts(self.accounts)
        self._refresh_account_list()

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
                self.accounts.append(acc)
                existing.add(acc["account"])
                added += 1
            save_accounts(self.accounts)
            self._refresh_account_list()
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
            self._wlog("请左键点击: 账号输入框")

            deadline = time.time() + 60  # 最多等待 60 秒，防止线程永久挂起
            while time.time() < deadline:
                if user32.GetAsyncKeyState(0x01) & 0x8000:  # 0x01 = 鼠标左键
                    x, y = pyautogui.position()  # 读取按下瞬间的鼠标坐标
                    coords = {"username": {"x": x, "y": y}}
                    self._wlog(f"  账号输入框: ({x}, {y})")
                    break
                time.sleep(0.02)
            else:
                self._wlog("✗ 校准超时，未检测到鼠标左键点击")
                return

            # 保存坐标到全局配置（合并写回，保留重启设置等字段）
            self.cfg["input_coords"] = coords
            try:
                self.cfg = update_config({"input_coords": coords})
                px, py = coords["username"]["x"], coords["username"]["y"]
                self._wlog("✓ 坐标校准完成并已保存")
                self._ui_queue.put(("coord", (px, py)))
            except Exception as e:
                self._wlog(f"! 坐标保存失败: {e}")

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
        vals = self._acct_vals(sel[0])
        account = vals.get("account", "")
        password = vals.get("password", "")
        if not account or not password:
            messagebox.showwarning("提示", "账号或密码为空，请编辑账号信息")
            return

        # 从全局配置读取校准坐标
        coords = self.cfg.get("input_coords", {})
        if not coords.get("username", {}).get("x"):
            messagebox.showwarning("提示", "坐标未校准，请先点击「校准坐标」")
            return

        # Tk 变量须在主线程读取后再传给后台线程（交接规格 7.5）
        try:
            delay = int(self.action_delay_var.get() or 50) / 1000.0
        except ValueError:
            delay = 0.05

        # 按要求不再自动隐藏主窗口，登录过程保持界面可见
        # 在后台线程执行登录操作
        try:
            threading.Thread(target=self._login_worker,
                             args=(account, password, coords, delay), daemon=True).start()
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

    def _login_worker(self, account, password, coords, delay):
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
