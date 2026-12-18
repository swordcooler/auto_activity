# -*- coding: utf-8 -*-
import tkinter as tk
from tkinter import ttk, messagebox
import threading

from utils import load_config
from common import state as state_mod
from common import callbacks as cb
from common import control as control_mod
from modules.online import core as online_core
from modules.offline import core as offline_core
from modules.price import core as price_core
from modules.wash import core as wash_core
from tkinter import simpledialog
from datetime import datetime
from common.orchestrator import load_config as orch_load
from common.orchestrator import save_config as orch_save
from common.orchestrator import gen_group_id


MAX_ACTIVE_SHOPS = 8


class App:
    def __init__(self, root):
        self.root = root
        self.root.title("拼多多自动化")
        self.root.geometry("1280x820")
        self.root.update_idletasks()
        self._center_window(self.root, 1280, 820)

        # 全局字体
        self.root.option_add("*Font", ("Microsoft YaHei UI", 10))
        self.root.option_add("*Label.Font", ("Microsoft YaHei UI", 10))
        self.root.option_add("*Button.Font", ("Microsoft YaHei UI", 10))
        self.root.option_add("*Entry.Font", ("Microsoft YaHei UI", 10))
        self.root.option_add("*TCombobox.Font", ("Microsoft YaHei UI", 10))
        self.root.option_add("*Text.Font", ("Consolas", 9))

        import tkinter.ttk as _ttk
        style = _ttk.Style()
        style.configure("TCombobox", font=("Microsoft YaHei UI", 10))
        style.configure("TNotebook.Tab", font=("Microsoft YaHei UI", 10), padding=[12, 6])
        style.configure("TLabelframe.Label", font=("Microsoft YaHei UI", 10, "bold"))

        self.config = load_config()
        self._build_shop_display_map()      # ← 新增
        self.shop_widgets = {}
        self.log_tabs = {}
        self._task_id_map = {"未登录": None, "无": None}
        self._current_logged_shop = None
        self._online_logged_shop = None

        from common import orchestrator as orch_mod
        self.orchestrator = orch_mod.Orchestrator(
            log_fn=lambda msg: self._append_log_ui("编排", msg),
            execute_fn=self._execute_task_from_params,
            on_status_change=self._on_orch_group_status,
        )
        self._current_orch_group_id = None
        self._orch_done_groups = set()    # 已完成的组 id

        self._build_top()
        self._build_middle()
        self._build_orchestrate()
        self._build_bottom()
        self._create_log_tab("编排")     # ← 加这一行（notebook 已存在）

        cb.register(
            log=self._on_log,
            success=self._on_success,
            remain=self._on_remain,
            activity=self._on_activity,
            finished=self._on_finished,
            phase=self._on_phase,
            result=self._on_result,
            waiting_step2=self._on_waiting_step2,
        )

        self._bind_hotkey()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ============================================================
    # 窗口居中
    # ============================================================
    def _center_window(self, win, width, height):
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()
        x = int((sw - width) / 2)
        y = int((sh - height) / 2)
        win.geometry(f"{width}x{height}+{x}+{y}")

    def _build_shop_display_map(self):
        """构建 显示名 ↔ short_name 双向映射。
        - 显示名 = full_shop_name（缺失则回退 short_name）
        - 业务标识 = shops 的 key（short_name）
        """
        shops = self.config.get("shops", {})
        self._shop_display_to_short = {}
        self._shop_short_to_display = {}
        for short_name, cfg in shops.items():
            full = (cfg.get("full_shop_name") or "").strip() or short_name
            self._shop_display_to_short[full] = short_name
            self._shop_short_to_display[short_name] = full

    def _get_selected_shop(self):
        """返回当前选中店铺的 short_name（业务标识）。"""
        display = self.shop_combo.get()              # ← 这里必须读下拉框本身
        return self._shop_display_to_short.get(display, display)

    def _copy_batch_ids(self, combo_widget):
        """复制当前选中批次的商品ID"""
        from utils import get_product_ids_str_by_batch, get_all_product_ids_by_shop
        shop_name = self._get_selected_shop()
        if not shop_name:
            messagebox.showwarning("提示", "请先选择店铺")
            return
            
        batch_type = combo_widget.get()
        if not batch_type:
            return
            
        # “全量”返回该店铺配置中的全部有效商品ID；“批次A/B/C”按原取模规则返回。
        if batch_type == "全量":
            ids_str = ",".join(sorted(get_all_product_ids_by_shop(shop_name)))
        else:
            ids_str = get_product_ids_str_by_batch(shop_name, batch_type)
        
        if not ids_str:
            messagebox.showinfo("提示", f"店铺【{shop_name}】在【{batch_type}】下没有商品ID")
            return
            
        # 写入剪贴板
        self.root.clipboard_clear()
        self.root.clipboard_append(ids_str)
        
        count = len(ids_str.split(","))
        messagebox.showinfo("成功", f"已成功复制【{shop_name}】的【{batch_type}】商品ID\n共 {count} 个。")

    # ============================================================
    # F9 热键（同步所有店铺的暂停状态）
    # ============================================================
    def _bind_hotkey(self):
        try:
            import keyboard
            from common import state as sm
            def _toggle():
                states = getattr(sm, "_states", {})
                if not states:
                    return
                first = next(iter(states.values()))
                new_val = not first.is_paused
                for s in states.values():
                    s.is_paused = new_val
            keyboard.add_hotkey('f9', _toggle)
        except Exception:
            pass

    # ============================================================
    # 顶部功能区域
    # ============================================================
    def _build_top(self):
        top = tk.LabelFrame(self.root, text="功能区域", padx=10, pady=8)
        top.pack(fill=tk.X, padx=10, pady=(10, 5))

        # 行1：功能 + 店铺
        row1 = tk.Frame(top)
        row1.pack(fill=tk.X)

        tk.Label(row1, text="功能:").pack(side=tk.LEFT)
        self.task_combo = ttk.Combobox(
            row1, values=["活动下线", "妙手洗货", "活动上线", "活动改价"],
            state="readonly", width=10
        )
        self.task_combo.pack(side=tk.LEFT, padx=5)
        self.task_combo.current(0)
        self.task_combo.bind("<<ComboboxSelected>>", self._on_task_changed)

        tk.Label(row1, text="店铺:").pack(side=tk.LEFT, padx=(20, 5))
        shop_names = list(self.config.get("shops", {}).keys())
        shop_displays = [self._shop_short_to_display.get(s, s) for s in shop_names]
        self.shop_combo = ttk.Combobox(
            row1, values=shop_displays, state="readonly", width=16
        )
        self.shop_combo.pack(side=tk.LEFT)
        if shop_displays:
            self.shop_combo.current(0)
        self.shop_combo.bind("<<ComboboxSelected>>", self._on_shop_selected)

        # 行2：参数区（动态）
        self.param_frame = tk.Frame(top, pady=8)
        self.param_frame.pack(fill=tk.X)

        # 行3：开始 + 已运行 + 改价配置
        row3 = tk.Frame(top)
        row3.pack(fill=tk.X, pady=(5, 0))

        self.btn_start = tk.Button(row3, text="开始", width=10, command=self._on_start)
        self.btn_start.pack(side=tk.LEFT)

        self.running_label = tk.Label(
            row3, text=f"已运行: 0 / {MAX_ACTIVE_SHOPS}", fg="blue"
        )
        self.running_label.pack(side=tk.LEFT, padx=20)

        self.btn_price_cfg = tk.Button(
            row3, text="改价配置", width=10, command=self._open_price_config
        )
        self.btn_price_cfg.pack(side=tk.RIGHT, padx=5)

        self._on_task_changed()

    def _on_task_changed(self, event=None):
        for w in self.param_frame.winfo_children():
            w.destroy()
        task = self.task_combo.get()
        if task == "活动下线":
            self._build_offline_params()
        elif task == "活动上线":
            self._build_online_params()
        elif task == "活动改价":
            self._build_price_params()
        elif task == "妙手洗货":
            self._build_wash_params()

    def _on_shop_selected(self, event=None):
        self._on_task_changed()

    # ============================================================
    # 参数区
    # ============================================================
    def _build_offline_params(self):
        # 行1：批次选择
        row1 = tk.Frame(self.param_frame)
        row1.pack(fill=tk.X)

        tk.Label(row1, text="批次:").pack(side=tk.LEFT)
        self.offline_batch_combo = ttk.Combobox(
            row1, values=["全量", "批次A", "批次B", "批次C"], 
            state="readonly", width=6
        )
        self.offline_batch_combo.pack(side=tk.LEFT, padx=5)
        self.offline_batch_combo.current(0)

        # ★ 新增：复制按钮
        tk.Button(row1, text="复制ID", command=lambda: self._copy_batch_ids(self.offline_batch_combo)).pack(side=tk.LEFT, padx=(2, 0))

        # 状态展示
        self.offline_status_label = tk.Label(row1, text="", fg="blue")
        self.offline_status_label.pack(side=tk.LEFT, padx=10)

        shop_name = self._get_selected_shop()
        if shop_name:
            from utils import load_batch_status
            status = load_batch_status().get(shop_name, {})
            last_offline = status.get("offline")
            offline_time = status.get("offline_time", "")
            if last_offline:
                display_text = f"上次下: {last_offline} ({offline_time})" if offline_time else f"上次下: {last_offline}"
                self.offline_status_label.config(text=display_text)

    def _build_online_params(self):
        # 行1：版本 + 起始活动 + 停止数量 + 批次
        row1 = tk.Frame(self.param_frame)
        row1.pack(fill=tk.X)

        tk.Label(row1, text="版本:").pack(side=tk.LEFT)
        self.version_combo = ttk.Combobox(
            row1, values=["V1", "V2"], state="readonly", width=6
        )
        self.version_combo.pack(side=tk.LEFT)
        self.version_combo.current(0)

        # ★ 读取配置里的默认版本
        shop_name = self._get_selected_shop()
        shop_cfg = self.config.get("shops", {}).get(shop_name, {})
        default_version = shop_cfg.get("version", "V1")
        if default_version in ["V1", "V2"]:
            self.version_combo.set(default_version)
        else:
            self.version_combo.current(0)

        tk.Label(row1, text="起始活动:").pack(side=tk.LEFT, padx=(15, 5))
        self.activity_combo = ttk.Combobox(
            row1, values=self.config.get("activity_ids", []),
            state="readonly", width=12
        )
        self.activity_combo.pack(side=tk.LEFT)
        if self.config.get("activity_ids"):
            self.activity_combo.current(0)

        tk.Label(row1, text="停止数量:").pack(side=tk.LEFT, padx=(15, 5))
        self.stop_num_combo = ttk.Combobox(
            row1, values=["5", "10", "15", "20", "30"],
            state="readonly", width=6
        )
        self.stop_num_combo.pack(side=tk.LEFT)
        self.stop_num_combo.current(0)

        # ===== 新增：批次选择 =====
        tk.Label(row1, text="批次:").pack(side=tk.LEFT, padx=(15, 5))
        self.online_batch_combo = ttk.Combobox(
            row1, values=["全量", "批次A", "批次B", "批次C"], 
            state="readonly", width=6
        )
        self.online_batch_combo.pack(side=tk.LEFT)
        self.online_batch_combo.current(0)
        # ==========================

        # ★ 新增：展示上次跑的记录
        self.online_status_label = tk.Label(row1, text="", fg="blue")
        self.online_status_label.pack(side=tk.LEFT, padx=(10, 0))

        shop_name = self._get_selected_shop()
        if shop_name:
            from utils import load_batch_status
            status = load_batch_status().get(shop_name, {})
            last_online = status.get("online")
            online_time = status.get("online_time", "")
            if last_online:
                display_text = f"上次上: {last_online} ({online_time})" if online_time else f"上次上: {last_online}"
                self.online_status_label.config(text=display_text)
        # ==========================

        # 行2：妙手登录 + 任务选择
        row2 = tk.Frame(self.param_frame)
        row2.pack(fill=tk.X, pady=(6, 0))

        self.btn_online_login = tk.Button(
            row2, text="登录", width=8, command=self._on_online_login
        )
        self.btn_online_login.pack(side=tk.LEFT, padx=(0, 10))

        tk.Label(row2, text="使用任务:").pack(side=tk.LEFT)
        self.online_task_combo = ttk.Combobox(
            row2, values=["不选（用Excel/批次）"], state="readonly", width=48
        )
        self.online_task_combo.pack(side=tk.LEFT, padx=(0, 5))
        self.online_task_combo.current(0)

       # ★ 绑定选择事件
        self.online_task_combo.bind("<<ComboboxSelected>>", self._on_online_task_selected)

        self.btn_online_refresh = tk.Button(
            row2, text="刷新任务", width=10,
            command=self._on_online_refresh, state=tk.DISABLED
        )
        self.btn_online_refresh.pack(side=tk.LEFT, padx=(0, 10))

        self._online_task_id_map = {"不选（用Excel/批次）": None}

        # 从底层 session 判断登录态
        shop_name = self._get_selected_shop()
        if shop_name and wash_core.get_session(shop_name):
            self._online_logged_shop = shop_name
            self.btn_online_login.config(state=tk.NORMAL)
            self.btn_online_refresh.config(state=tk.NORMAL)
            self._append_log_ui(shop_name, "ℹ️ 检测到已登录会话")
        else:
            self._online_logged_shop = None
    def _build_price_params(self):
        tk.Label(self.param_frame, text="模式:").pack(side=tk.LEFT)
        self.price_mode_combo = ttk.Combobox(
            self.param_frame, values=["导出改价", "查询改价"],
            state="readonly", width=10
        )
        self.price_mode_combo.pack(side=tk.LEFT, padx=(0, 20))
        self.price_mode_combo.current(0)

        tk.Label(self.param_frame, text="折扣:").pack(side=tk.LEFT)
        self.discount_combo = ttk.Combobox(
            self.param_frame, values=["0", "1", "2", "3","4","5"],
            state="readonly", width=5
        )
        self.discount_combo.pack(side=tk.LEFT)
        self.discount_combo.current(0)

    def _build_wash_params(self):
        self.btn_login = tk.Button(
            self.param_frame, text="登录", width=8,
            command=self._on_login_shop
        )
        self.btn_login.pack(side=tk.LEFT, padx=(0, 10))

        tk.Label(self.param_frame, text="排除:").pack(side=tk.LEFT)
        self.exclude_combo = ttk.Combobox(
            self.param_frame, values=["未登录"], state="readonly", width=42
        )
        self.exclude_combo.pack(side=tk.LEFT, padx=(0, 5))
        self.exclude_combo.current(0)

        self.btn_refresh_tasks = tk.Button(
            self.param_frame, text="刷新任务", width=10,
            command=self._on_refresh_tasks, state=tk.DISABLED
        )
        self.btn_refresh_tasks.pack(side=tk.LEFT, padx=(0, 20))

        tk.Label(self.param_frame, text="自动两步:").pack(side=tk.LEFT)
        self.auto_steps_combo = ttk.Combobox(
            self.param_frame, values=["关", "开"], state="readonly", width=5
        )
        self.auto_steps_combo.pack(side=tk.LEFT)
        self.auto_steps_combo.current(1)   # 默认"开"

        # ===== 新增：批次选择 =====
        tk.Label(self.param_frame, text="批次:").pack(side=tk.LEFT, padx=(15, 5))
        self.wash_batch_combo = ttk.Combobox(
            self.param_frame, values=["全量", "批次A", "批次B", "批次C"], 
            state="readonly", width=6
        )
        self.wash_batch_combo.pack(side=tk.LEFT)
        self.wash_batch_combo.current(0)
        # ==========================

        # ★ 新增：展示上次跑的记录
        self.wash_status_label = tk.Label(self.param_frame, text="", fg="blue")
        self.wash_status_label.pack(side=tk.LEFT, padx=(10, 0))
        
        shop_name = self._get_selected_shop()
        if shop_name:
            from utils import load_batch_status
            status = load_batch_status().get(shop_name, {})
            last_wash = status.get("wash")
            wash_time = status.get("wash_time", "")
            if last_wash:
                display_text = f"上次洗: {last_wash} ({wash_time})" if wash_time else f"上次洗: {last_wash}"
                self.wash_status_label.config(text=display_text)
        # ==========================

        self._task_id_map = {"未登录": None, "无": None}

        # 从底层 session 判断登录态
        shop_name = self._get_selected_shop()
        sess = wash_core.get_session(shop_name) if shop_name else None

        if shop_name and sess:
            self._current_logged_shop = shop_name
            self.btn_login.config(state=tk.NORMAL)
            self.btn_refresh_tasks.config(state=tk.NORMAL)
            self.exclude_combo["values"] = ["无"]
            self.exclude_combo.current(0)
            self._task_id_map = {"无": None}
            self._append_log_ui(shop_name, "ℹ️ 检测到已登录会话，请点【刷新任务】")
        else:
            self._current_logged_shop = None

    def _on_online_task_selected(self, event=None):
        # 如果选了具体任务，把批次强制设为全量
        label = self.online_task_combo.get()
        task_id = self._online_task_id_map.get(label)
        if task_id:
            self.online_batch_combo.set("全量")
        else:
            # 如果切回不选，恢复批次下拉框，默认可以选批次A
            self.online_batch_combo.set("全量")

    # ============================================================
    # 妙手登录 & 刷新
    # ============================================================
    def _on_login_shop(self):
        shop_name = self._get_selected_shop()
        if not shop_name:
            messagebox.showwarning("提示", "请先选择店铺")
            return
        self._create_log_tab(shop_name)          # ← 新增：确保有日志 Tab    
        shop_cfg = self.config["shops"].get(shop_name)
        if not shop_cfg:
            return
        port = shop_cfg.get("port")

        self.btn_login.config(state=tk.DISABLED)
        self.btn_refresh_tasks.config(state=tk.DISABLED)
        self.exclude_combo["values"] = ["登录中..."]
        self.exclude_combo.current(0)
        self._current_logged_shop = None

        def _do_login():
            try:
                ok, mall_id = wash_core.login_shop(shop_name, port)
                if ok:
                    self.root.after(0, lambda: self._on_login_success(shop_name))
                else:
                    self.root.after(0, lambda: self._on_login_failed(shop_name, ""))
            except Exception as e:
                err_text = str(e)
                self.root.after(0, lambda msg=err_text: self._on_login_failed(shop_name, msg))

        threading.Thread(target=_do_login, daemon=True).start()

    def _on_login_success(self, shop_name):
        if self._get_selected_shop() != shop_name:
            return
        self._current_logged_shop = shop_name
        self.btn_login.config(state=tk.NORMAL)
        self.btn_refresh_tasks.config(state=tk.NORMAL)
        self.exclude_combo["values"] = ["无"]      # ← 复位
        self.exclude_combo.current(0)
        self._task_id_map = {"无": None}            # ← 复位
        self._append_log_ui(shop_name, f"✅ [{shop_name}] 登录成功，请点【刷新任务】加载任务列表")

    def _on_login_failed(self, shop_name, err=""):
        if self._get_selected_shop() == shop_name:
            self.btn_login.config(state=tk.NORMAL)
            self.exclude_combo["values"] = ["未登录"]
            self.exclude_combo.current(0)
            self._task_id_map = {"未登录": None, "无": None}
        msg = f"❌ [{shop_name}] 登录失败"
        if err:
            msg += f": {err}"
        self._append_log_ui(shop_name, msg)

    def _on_refresh_tasks(self):
        shop_name = self._get_selected_shop()
        if not shop_name:
            messagebox.showwarning("提示", "请先选择店铺")
            return
        self._create_log_tab(shop_name)          # ← 新增    
        if shop_name != self._current_logged_shop:
            messagebox.showwarning("提示", f"店铺 [{shop_name}] 未登录，请先点【登录】")
            return

        self.btn_refresh_tasks.config(state=tk.DISABLED)
        self.exclude_combo["values"] = ["加载中..."]
        self.exclude_combo.current(0)

        def _fetch():
            try:
                tasks, err = wash_core.list_recent_success_tasks(shop_name)
                if err:
                    self.root.after(0, lambda: self._append_log_ui(shop_name, f"⚠️ 刷新失败: {err}"))
                    self.root.after(0, lambda: self._on_tasks_loaded([], shop_name))
                else:
                    self.root.after(0, lambda result=tasks or []: self._on_tasks_loaded(result, shop_name))
            except Exception as e:
                err_text = str(e)
                self.root.after(0, lambda msg=err_text: self._append_log_ui(shop_name, f"❌ 刷新异常: {msg}"))
                self.root.after(0, lambda: self._on_tasks_loaded([], shop_name))

        threading.Thread(target=_fetch, daemon=True).start()

    # ============================================================
    # 活动上线 - 妙手登录 & 任务刷新
    # ============================================================
    def _on_online_login(self):
        shop_name = self._get_selected_shop()
        if not shop_name:
            messagebox.showwarning("提示", "请先选择店铺")
            return
        self._create_log_tab(shop_name)          # ← 加       
        shop_cfg = self.config["shops"].get(shop_name)
        if not shop_cfg:
            return
        port = shop_cfg.get("port")

        self.btn_online_login.config(state=tk.DISABLED)
        self.btn_online_refresh.config(state=tk.DISABLED)
        self.online_task_combo["values"] = ["登录中..."]
        self.online_task_combo.current(0)
        self._online_logged_shop = None

        def _do():
            try:
                ok, mall_id = wash_core.login_shop(shop_name, port)
                if ok:
                    self.root.after(0, lambda: self._on_online_login_success(shop_name))
                else:
                    self.root.after(0, lambda: self._on_online_login_failed(shop_name, ""))
            except Exception as e:
                err_text = str(e)
                self.root.after(0, lambda msg=err_text: self._on_online_login_failed(shop_name, msg))

        threading.Thread(target=_do, daemon=True).start()

    def _on_online_login_success(self, shop_name):
        if self._get_selected_shop() != shop_name:
            return
        self._online_logged_shop = shop_name
        self.btn_online_login.config(state=tk.NORMAL)
        self.btn_online_refresh.config(state=tk.NORMAL)
        self.online_task_combo["values"] = ["不选（用Excel）"]
        self.online_task_combo.current(0)
        self._online_task_id_map = {"不选（用Excel）": None}
        self._append_log_ui(shop_name, f"✅ [{shop_name}] 妙手登录成功，请点【刷新任务】加载任务列表")

    def _on_online_login_failed(self, shop_name, err=""):
        if self._get_selected_shop() == shop_name:
            self.btn_online_login.config(state=tk.NORMAL)
            self.online_task_combo["values"] = ["不选（用Excel）"]
            self.online_task_combo.current(0)
            self._online_task_id_map = {"不选（用Excel）": None}
        msg = f"❌ [{shop_name}] 妙手登录失败"
        if err:
            msg += f": {err}"
        self._append_log_ui(shop_name, msg)

    def _on_online_refresh(self):
        shop_name = self._get_selected_shop()
        if not shop_name:
            return
        if shop_name != getattr(self, "_online_logged_shop", None):
            messagebox.showwarning("提示", f"店铺 [{shop_name}] 未登录，请先点【登录】")
            return

        self.btn_online_refresh.config(state=tk.DISABLED)
        self.online_task_combo["values"] = ["加载中..."]
        self.online_task_combo.current(0)

        def _fetch():
            try:
                tasks, err = wash_core.list_recent_success_tasks(shop_name)
                if err:
                    self.root.after(0, lambda: self._append_log_ui(shop_name, f"⚠️ 刷新失败: {err}"))
                    self.root.after(0, lambda: self._on_online_tasks_loaded([], shop_name))
                else:
                    self.root.after(0, lambda result=tasks or []: self._on_online_tasks_loaded(result, shop_name))
            except Exception as e:
                err_text = str(e)
                self.root.after(0, lambda msg=err_text: self._append_log_ui(shop_name, f"❌ 刷新异常: {msg}"))
                self.root.after(0, lambda: self._on_online_tasks_loaded([], shop_name))

        threading.Thread(target=_fetch, daemon=True).start()

    def _on_online_tasks_loaded(self, tasks, shop_name=None):
        selected_shop = self._get_selected_shop()
        if shop_name is not None and shop_name != selected_shop:
            return
        self.btn_online_refresh.config(state=tk.NORMAL)
        self._online_task_id_map = {"不选（用Excel）": None}
        values = ["不选（用Excel）"]
        for t in tasks:
            values.append(t["label"])
            self._online_task_id_map[t["label"]] = t["task_id"]
        self.online_task_combo["values"] = values
        self.online_task_combo.current(0)
        shop_name = selected_shop
        if tasks:
            self._append_log_ui(shop_name, f"✅ 已加载 {len(tasks)} 个任务（昨天至今）")
        else:
            self._append_log_ui(shop_name, "ℹ️ 没有可用任务")

    def _on_tasks_loaded(self, tasks, shop_name=None):
        selected_shop = self._get_selected_shop()
        if shop_name is not None and shop_name != selected_shop:
            return
        self.btn_refresh_tasks.config(state=tk.NORMAL)
        self._task_id_map = {"无": None}
        values = ["无"]
        for t in tasks:
            values.append(t["label"])
            self._task_id_map[t["label"]] = t["task_id"]
        self.exclude_combo["values"] = values
        self.exclude_combo.current(0)
        shop_name = selected_shop
        if tasks:
            self._append_log_ui(shop_name, f"✅ 已加载 {len(tasks)} 个任务（昨天至今）")
    # ============================================================
    # 中部：运行区域
    # ============================================================
    def _build_middle(self):
        mid = tk.LabelFrame(self.root, text="运行区域", padx=5, pady=5)
        mid.pack(fill=tk.X, padx=10, pady=5)

        self.header_frame = tk.Frame(
            mid, bd=1, relief=tk.GROOVE,
            padx=8, pady=6, bg="#E8E8E8"
        )
        self.header_frame.pack(fill=tk.X, padx=(2, 19))

        header_cols = [
            ("店铺",     100, "w"),
            ("任务",      70, "w"),
            ("活动 / 结果", 0, "w"),
            ("阶段",      80, "center"),
            ("轮数",      70, "center"),
            ("剩余",      60, "center"),
            ("累计成功",   80, "center"),
            ("操作",     340, "e"),
        ]
        for i, (txt, w, anchor) in enumerate(header_cols):
            if w > 0:
                self.header_frame.grid_columnconfigure(i, minsize=w)
            else:
                self.header_frame.grid_columnconfigure(i, weight=1)
            tk.Label(
                self.header_frame, text=txt, bg="#E8E8E8", anchor=anchor
            ).grid(row=0, column=i, sticky="ew", padx=6)

        body = tk.Frame(mid)
        body.pack(fill=tk.X, padx=2)

        self.mid_canvas = tk.Canvas(body, height=60, highlightthickness=0)
        self.mid_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        vsb = ttk.Scrollbar(body, orient="vertical", command=self.mid_canvas.yview)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        self.mid_frame = tk.Frame(self.mid_canvas)
        self._mid_canvas_window = self.mid_canvas.create_window(
            (0, 0), window=self.mid_frame, anchor="nw"
        )
        self.mid_canvas.configure(yscrollcommand=vsb.set)

        self.mid_canvas.bind(
            "<Configure>",
            lambda e: self.mid_canvas.itemconfig(self._mid_canvas_window, width=e.width)
        )
        self.mid_frame.bind(
            "<Configure>",
            lambda e: self.mid_canvas.configure(scrollregion=self.mid_canvas.bbox("all"))
        )

        self._bind_mousewheel(self.mid_canvas)

        self.empty_hint = tk.Label(
            self.mid_frame, text="（暂无运行中的店铺）", fg="gray"
        )
        self.empty_hint.pack(pady=20)

        self._refresh_canvas_height()

    def _bind_mousewheel(self, canvas):
        def _on_wheel(event):
            canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        def _bind(_): canvas.bind_all("<MouseWheel>", _on_wheel)
        def _unbind(_): canvas.unbind_all("<MouseWheel>")
        canvas.bind("<Enter>", _bind)
        canvas.bind("<Leave>", _unbind)

    def _refresh_canvas_height(self):
        self.mid_frame.update_idletasks()
        req_h = self.mid_frame.winfo_reqheight()
        if req_h <= 0:
            self.mid_canvas.configure(height=60)
        else:
            self.mid_canvas.configure(height=min(req_h, 240))
        self.mid_canvas.yview_moveto(0)

    # ============================================================
    # 底部日志
    # ============================================================
    def _build_bottom(self):
        bot = tk.LabelFrame(self.root, text="日志区域", padx=5, pady=5)
        bot.pack(fill=tk.BOTH, expand=True, padx=10, pady=(5, 10))
        self.notebook = ttk.Notebook(bot)
        self.notebook.pack(fill=tk.BOTH, expand=True)

    # ============================================================
    # 开始
    # ============================================================
    def _on_start(self):
        task = self.task_combo.get()
        shop_name = self._get_selected_shop()

        if not shop_name:
            messagebox.showwarning("提示", "请选择店铺")
            return

        old = state_mod.get(shop_name)
        if old:
            if getattr(old, "should_exit", False):
                messagebox.showinfo("提示", f"店铺 [{shop_name}] 正在停止中，请等 3~5 秒后再点开始。")
            else:
                messagebox.showwarning("提示",
                    f"店铺 [{shop_name}] 正在运行中（任务：{old.task_type}），请先停止")
            return

        if state_mod.count_active() >= MAX_ACTIVE_SHOPS:
            messagebox.showwarning("提示", f"最多同时运行 {MAX_ACTIVE_SHOPS} 个店铺")
            return

        shop_config = self.config["shops"].get(shop_name)
        if not shop_config:
            messagebox.showerror("错误", f"找不到店铺配置: {shop_name}")
            return

        port = shop_config.get("port")
        if not port:
            messagebox.showerror("错误", f"店铺 {shop_name} 未配置 port")
            return

        if task == "活动上线":
            self._start_online(shop_name, port, shop_config)
        elif task == "活动下线":
            self._start_offline(shop_name, port)
        elif task == "活动改价":
            self._start_price(shop_name, port)
        elif task == "妙手洗货":
            self._start_wash(shop_name, port)

    def _start_online(self, shop_name, port, shop_config):
        version = self.version_combo.get()
        start_activity = self.activity_combo.get()
        stop_num = int(self.stop_num_combo.get())
        product_path = shop_config.get("product_path")
        activity_ids = self.config.get("activity_ids", [])
        
        batch_type = self.online_batch_combo.get()   # <--- 获取批次

        # 拿选中的妙手任务ID（如果有）
        wash_task_id = None
        if hasattr(self, "online_task_combo") and hasattr(self, "_online_task_id_map"):
            label = self.online_task_combo.get()
            wash_task_id = self._online_task_id_map.get(label)

        # 校验
        if wash_task_id:
            if shop_name != getattr(self, "_online_logged_shop", None):
                messagebox.showwarning("提示", "已选任务但未登录，请先点【登录】")
                return
        elif batch_type == "全量":
            # 只有纯全量才强校验 Excel 是否存在
            if not product_path:
                messagebox.showerror("错误", f"店铺 {shop_name} 未配置 product_path")
                return
                
        if not start_activity:
            messagebox.showwarning("提示", "请选择起始活动")
            return
        if not activity_ids:
            messagebox.showerror("错误", "未配置 activity_ids")
            return

        # 校验全部通过后再记录状态，避免启动失败却更新“上次上”记录。
        from utils import save_batch_status
        save_batch_status(shop_name, "online", batch_type)
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if hasattr(self, "online_status_label"):
            self.online_status_label.config(text=f"上次上: {batch_type} ({now_str})")

        state_mod.create(shop_name, "online", activity_ids=activity_ids)
        self._create_shop_row(shop_name, "online", activity_ids)
        self._create_log_tab(shop_name)
        self._update_running_count()

        target_func = online_core.run_v1_flow if version == "V1" else online_core.run_v2_flow
        threading.Thread(
            target=target_func,
            args=(shop_name, port, product_path, activity_ids,
                  start_activity, stop_num, wash_task_id, batch_type),
            daemon=True
        ).start()
    def _start_offline(self, shop_name, port):
        batch_type = self.offline_batch_combo.get()

        # 记录状态
        from utils import save_batch_status
        save_batch_status(shop_name, "offline", batch_type)
        from datetime import datetime
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if hasattr(self, "offline_status_label"):
            self.offline_status_label.config(text=f"上次下: {batch_type} ({now_str})")

        state_mod.create(shop_name, "offline")
        self._create_shop_row(shop_name, "offline", [])
        self._create_log_tab(shop_name)
        self._update_running_count()
        
        threading.Thread(
            target=offline_core.run, 
            args=(shop_name, port, None, batch_type), 
            daemon=True
        ).start()

    def _start_price(self, shop_name, port):
        mode_text = self.price_mode_combo.get()
        discount = int(self.discount_combo.get())
        mode = "query" if mode_text == "查询改价" else "export"

        state_mod.create(shop_name, "price")
        self._create_shop_row(shop_name, "price", [])
        self._create_log_tab(shop_name)
        self._update_running_count()
        threading.Thread(
            target=price_core.run, args=(shop_name, port, mode, discount), daemon=True
        ).start()

    def _start_wash(self, shop_name, port):
        if shop_name != self._current_logged_shop:
            messagebox.showwarning("提示", f"店铺 [{shop_name}] 未登录，请先点【登录】")
            return

        exclude_label = self.exclude_combo.get()
        exclude_task_id = self._task_id_map.get(exclude_label)
        auto_two_steps = (self.auto_steps_combo.get() == "开")
        batch_type = self.wash_batch_combo.get()   # <--- 获取批次

        # ★ 新增：记录到本地文件
        from utils import save_batch_status
        save_batch_status(shop_name, "wash", batch_type)
        from datetime import datetime
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if hasattr(self, "wash_status_label"):
            self.wash_status_label.config(text=f"上次洗: {batch_type} ({now_str})")
        # ==========================

        state_mod.create(shop_name, "wash")
        self._create_shop_row(shop_name, "wash", [])
        self._create_log_tab(shop_name)
        self._update_running_count()
        threading.Thread(
            target=wash_core.run,
            args=(shop_name, port, exclude_task_id, auto_two_steps, batch_type),
            daemon=True
        ).start()
    # ============================================================
    # 店铺行
    # ============================================================
    def _create_shop_row(self, shop_name, task_type, activity_ids):
        if shop_name in self.shop_widgets:
            self.shop_widgets[shop_name]["frame"].destroy()
            del self.shop_widgets[shop_name]

        if self.empty_hint.winfo_ismapped():
            self.empty_hint.pack_forget()

        row = tk.Frame(self.mid_frame, bd=1, relief=tk.GROOVE, padx=8, pady=6)

        # 新任务排在最上面
        first_shop_row = None
        for w in self.mid_frame.pack_slaves():
            if w is self.empty_hint:
                continue
            first_shop_row = w
            break

        if first_shop_row is not None:
            row.pack(fill=tk.X, padx=2, pady=3, before=first_shop_row)
        else:
            row.pack(fill=tk.X, padx=2, pady=3)

        row.grid_columnconfigure(0, minsize=100)
        row.grid_columnconfigure(1, minsize=70)
        row.grid_columnconfigure(2, weight=1)
        row.grid_columnconfigure(3, minsize=80)
        row.grid_columnconfigure(4, minsize=70)
        row.grid_columnconfigure(5, minsize=60)
        row.grid_columnconfigure(6, minsize=80)
        row.grid_columnconfigure(7, minsize=340)

        tk.Label(row, text=shop_name, anchor="w",
                 font=("Arial", 10, "bold")).grid(
            row=0, column=0, sticky="ew", padx=6
        )

        task_map = {"online": "活动上线", "offline": "活动下线",
                    "price": "活动改价", "wash": "妙手洗货"}
        tk.Label(row, text=task_map.get(task_type, task_type),
                 fg="purple", anchor="w").grid(
            row=0, column=1, sticky="ew", padx=6
        )

        widgets = {"frame": row, "task_type": task_type}

        if task_type == "online":
            act_frame = tk.Frame(row)
            act_frame.grid(row=0, column=2, sticky="w", padx=6)
            act_labels = {}
            for act_id in activity_ids:
                lbl = tk.Label(
                    act_frame, text=str(act_id), bg="#cccccc", fg="black",
                    padx=6, pady=2, font=("Consolas", 9)
                )
                lbl.pack(side=tk.LEFT, padx=2)
                act_labels[act_id] = lbl
            widgets["act_labels"] = act_labels
            widgets["activity_ids"] = activity_ids
        else:
            result_var = tk.StringVar(value="-")
            result_lbl = tk.Label(row, textvariable=result_var,
                                  anchor="w", fg="green")
            result_lbl.grid(row=0, column=2, sticky="ew", padx=6)
            widgets["result_var"] = result_var
            widgets["result_label"] = result_lbl

        phase_var = tk.StringVar(value="-")
        tk.Label(row, textvariable=phase_var, anchor="center",
                 fg="blue").grid(row=0, column=3, sticky="ew", padx=6)

        round_var = tk.StringVar(value="-")
        tk.Label(row, textvariable=round_var, anchor="center",
                 fg="blue").grid(row=0, column=4, sticky="ew", padx=6)

        remain_var = tk.StringVar(value="-")
        tk.Label(row, textvariable=remain_var, anchor="center",
                 fg="red").grid(row=0, column=5, sticky="ew", padx=6)

        success_var = tk.StringVar(value="0")
        tk.Label(row, textvariable=success_var, anchor="center",
                 fg="green", font=("Arial", 10, "bold")).grid(
            row=0, column=6, sticky="ew", padx=6
        )

        btn_frame = tk.Frame(row)
        btn_frame.grid(row=0, column=7, sticky="e", padx=6)

        btn_pause = btn_resume = btn_stop = btn_skip = btn_step2 = None

        if task_type == "wash":
            btn_stop = tk.Button(btn_frame, text="停止", width=6,
                                 command=lambda: self._on_stop(shop_name))
            btn_stop.pack(side=tk.LEFT, padx=2)

            btn_step2 = tk.Button(btn_frame, text="二次清洗", width=10,
                                  command=lambda: self._on_trigger_step2(shop_name))
            btn_step2.pack(side=tk.LEFT, padx=2)
            btn_step2.config(state=tk.DISABLED)
        else:
            btn_pause = tk.Button(btn_frame, text="暂停", width=6,
                                  command=lambda: self._on_pause(shop_name))
            btn_pause.pack(side=tk.LEFT, padx=2)
            btn_resume = tk.Button(btn_frame, text="恢复", width=6,
                                   command=lambda: self._on_resume(shop_name))
            btn_resume.pack(side=tk.LEFT, padx=2)
            btn_stop = tk.Button(btn_frame, text="停止", width=6,
                                 command=lambda: self._on_stop(shop_name))
            btn_stop.pack(side=tk.LEFT, padx=2)
            if task_type == "online":
                btn_skip = tk.Button(btn_frame, text="切换下一活动", width=12,
                                     command=lambda: self._on_skip(shop_name))
                btn_skip.pack(side=tk.LEFT, padx=2)

            btn_pause.config(state=tk.NORMAL)
            btn_resume.config(state=tk.DISABLED)
            btn_stop.config(state=tk.NORMAL)
            if btn_skip is not None:
                btn_skip.config(state=tk.NORMAL)

        widgets.update({
            "phase_var": phase_var,
            "round_var": round_var,
            "remain_var": remain_var,
            "success_var": success_var,
            "btn_pause": btn_pause,
            "btn_resume": btn_resume,
            "btn_stop": btn_stop,
            "btn_skip": btn_skip,
            "btn_step2": btn_step2,
        })

        self.shop_widgets[shop_name] = widgets
        self._refresh_canvas_height()

    # ============================================================
    # 日志 Tab
    # ============================================================
    def _create_log_tab(self, shop_name):
        if shop_name in self.log_tabs:
            self.notebook.select(self.log_tabs[shop_name].master)
            return

        frame = tk.Frame(self.notebook)
        self.notebook.add(frame, text=shop_name)

        txt = tk.Text(frame, bg="#1E1E1E", fg="#CCCCCC",
                      font=("Consolas", 9), wrap="word")
        txt.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        vsb = ttk.Scrollbar(frame, orient="vertical", command=txt.yview)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        txt.config(yscrollcommand=vsb.set)

        self.log_tabs[shop_name] = txt
        self.notebook.select(frame)

    # ============================================================
    # 按钮事件
    # ============================================================
    def _on_pause(self, shop_name):
        control_mod.pause_shop(shop_name)
        w = self.shop_widgets.get(shop_name)
        if w and w.get("btn_pause"): w["btn_pause"].config(state=tk.DISABLED)
        if w and w.get("btn_resume"): w["btn_resume"].config(state=tk.NORMAL)

    def _on_resume(self, shop_name):
        control_mod.resume_shop(shop_name)
        w = self.shop_widgets.get(shop_name)
        if w and w.get("btn_pause"): w["btn_pause"].config(state=tk.NORMAL)
        if w and w.get("btn_resume"): w["btn_resume"].config(state=tk.DISABLED)

    def _on_stop(self, shop_name):
        if not messagebox.askyesno("确认", f"确定要停止店铺 [{shop_name}] 吗？\n停止后不可恢复。"):
            return
        control_mod.stop_shop(shop_name)
        w = self.shop_widgets.get(shop_name)
        if w:
            for key in ("btn_pause", "btn_resume", "btn_stop", "btn_skip", "btn_step2"):
                b = w.get(key)
                if b is not None:
                    b.config(state=tk.DISABLED)

    def _on_skip(self, shop_name):
        st = state_mod.get(shop_name)
        if not st or st.task_type != "online":
            return
        current = st.current_activity
        others_pending = [
            act for act, status in st.activity_status.items()
            if status != "done" and act != current
        ]
        if not others_pending:
            messagebox.showinfo("提示", "没有其它未完成的活动可以切换")
            return
        control_mod.skip_activity(shop_name)
        self._append_log_ui(
            shop_name,
            f"⏭ 已请求切换下一活动（当前 {current} 跳过，下一个：{others_pending[0]}）"
        )

    def _on_trigger_step2(self, shop_name):
        wash_core.trigger_step2(shop_name)
        w = self.shop_widgets.get(shop_name)
        if w and w.get("btn_step2"):
            w["btn_step2"].config(state=tk.DISABLED)
        self._append_log_ui(shop_name, "⏭ 已触发二次清洗")

    # ============================================================
    # 回调
    # ============================================================
    def _on_log(self, shop_name, msg):
        self.root.after(0, lambda: self._append_log_ui(shop_name, msg))

    def _append_log_ui(self, shop_name, msg):
        txt = self.log_tabs.get(shop_name)
        if not txt:
            print(f"[{shop_name}] {msg}")
            return
        txt.insert(tk.END, msg + "\n")
        line_count = int(txt.index("end-1c").split(".")[0])
        if line_count > 2000:
            txt.delete("1.0", f"{line_count - 2000}.0")
        txt.see(tk.END)

    def _on_success(self, shop_name, total):
        self.root.after(0, lambda: self._update_success_ui(shop_name, total))

    def _update_success_ui(self, shop_name, total):
        w = self.shop_widgets.get(shop_name)
        if w and w.get("success_var"):
            w["success_var"].set(str(total))

    def _on_remain(self, shop_name, remain):
        self.root.after(0, lambda: self._update_remain_ui(shop_name, remain))

    def _update_remain_ui(self, shop_name, remain):
        w = self.shop_widgets.get(shop_name)
        if w and w.get("remain_var"):
            w["remain_var"].set(str(remain))

    def _on_activity(self, shop_name, act_id, status):
        self.root.after(0, lambda: self._update_activity_ui(shop_name, act_id, status))

    def _update_activity_ui(self, shop_name, act_id, status):
        w = self.shop_widgets.get(shop_name)
        if not w:
            return
        labels = w.get("act_labels") or {}
        lbl = labels.get(act_id)
        if not lbl:
            return
        if status == "running":
            lbl.config(bg="#4CAF50", fg="white")
        elif status == "done":
            lbl.config(bg="#2196F3", fg="white")
        else:
            lbl.config(bg="#cccccc", fg="black")

    def _on_phase(self, shop_name, phase_name, current, total):
        self.root.after(0, lambda: self._update_phase_ui(shop_name, phase_name, current, total))

    def _update_phase_ui(self, shop_name, phase_name, current, total):
        w = self.shop_widgets.get(shop_name)
        if not w:
            return
        pv = w.get("phase_var")
        rv = w.get("round_var")
        if pv is not None: pv.set(phase_name)
        if rv is not None: rv.set(f"{current}/{total}" if total > 0 else "-")

    def _on_result(self, shop_name, result_text):
        from common import orchestrator as orch_mod
        orch_mod.notify_result(shop_name, result_text)
        self.root.after(0, lambda: self._update_result_ui(shop_name, result_text))

    def _prepare_running_row_threadsafe(self, shop_name, task_type, activity_ids):
        """编排任务在后台线程启动，Tk 控件必须回到主线程创建。"""
        def _prepare():
            self._create_shop_row(shop_name, task_type, activity_ids)
            self._create_log_tab(shop_name)
            self._update_running_count()

        if threading.current_thread() is threading.main_thread():
            try:
                _prepare()
            except Exception:
                state_mod.remove(shop_name)
                raise
            return
        done = threading.Event()
        errors = []

        def _on_main():
            try:
                _prepare()
            except Exception as exc:
                errors.append(exc)
            finally:
                done.set()

        self.root.after(0, _on_main)
        if not done.wait(5):
            state_mod.remove(shop_name)
            raise RuntimeError("创建任务界面行超时")
        if errors:
            state_mod.remove(shop_name)
            raise errors[0]

    def _execute_task_from_params(self, task):
        ttype = task.get("type")
        shop_name = task.get("shop")
        params = task.get("params", {}) or {}

        shop_cfg = self.config["shops"].get(shop_name)
        if not shop_cfg:
            raise Exception(f"找不到店铺配置: {shop_name}")
        port = shop_cfg.get("port")
        if state_mod.get(shop_name) is not None:
            raise RuntimeError(f"店铺 [{shop_name}] 已有任务正在运行，拒绝重复启动")

        # 统一记录状态
        if ttype in ("offline", "wash", "online"):
            batch_type = params.get("batch_type", "全量")
            from utils import save_batch_status
            save_batch_status(shop_name, ttype, batch_type)

        if ttype == "offline":
            batch_type = params.get("batch_type", "全量")
            state_mod.create(shop_name, "offline")
            self._prepare_running_row_threadsafe(shop_name, "offline", [])
            threading.Thread(
                target=offline_core.run, 
                args=(shop_name, port, None, batch_type),
                daemon=True
            ).start()

        elif ttype == "wash":
            exclude_task_id = params.get("exclude_task_id")
            auto_two = params.get("auto_two_steps", False)
            batch_type = params.get("batch_type", "全量")

            # 补齐的洗货逻辑
            def _wash_with_login():
                # ★ 改动：强制清理旧 session，不管有没有，都重新走一遍登录
                cb.log(shop_name, "→ 编排：强制刷新妙手登录态...")
                if wash_core.get_session(shop_name):
                    wash_core.close_session(shop_name)
                
                ok, _ = wash_core.login_shop(shop_name, port)
                if not ok:
                    cb.log(shop_name, "❌ 编排：妙手登录失败")
                    cb.notify_result(shop_name, "登录失败")
                    state_mod.remove(shop_name)
                    cb.notify_finished(shop_name)
                    return
                
                # 登录成功后再跑
                wash_core.run(shop_name, port, exclude_task_id, auto_two, batch_type)

            state_mod.create(shop_name, "wash")
            self._prepare_running_row_threadsafe(shop_name, "wash", [])
            threading.Thread(target=_wash_with_login, daemon=True).start()

        elif ttype == "online":
            version = params.get("version", "V1")
            start_activity = params.get("activity")
            stop_num = int(params.get("stop_num", 5))
            wash_task_id = params.get("wash_task_id")
            batch_type = params.get("batch_type", "全量")
            
            product_path = shop_cfg.get("product_path")
            activity_ids = self.config.get("activity_ids", [])

            state_mod.create(shop_name, "online", activity_ids=activity_ids)
            self._prepare_running_row_threadsafe(shop_name, "online", activity_ids)

            target_func = online_core.run_v1_flow if version == "V1" else online_core.run_v2_flow
            threading.Thread(
                target=target_func,
                args=(shop_name, port, product_path, activity_ids, 
                      start_activity, stop_num, wash_task_id, batch_type),
                daemon=True
            ).start()

        elif ttype == "price":
            mode = params.get("mode", "export")
            discount = int(params.get("discount", 0))
            state_mod.create(shop_name, "price")
            self._prepare_running_row_threadsafe(shop_name, "price", [])
            threading.Thread(
                target=price_core.run,
                args=(shop_name, port, mode, discount),
                daemon=True
            ).start()

        else:
            raise Exception(f"未知任务类型: {ttype}")
        
    def _update_result_ui(self, shop_name, result_text):
        w = self.shop_widgets.get(shop_name)
        if not w:
            return
        rv = w.get("result_var")
        if rv is None:
            return
        rv.set(result_text)
        lbl = w.get("result_label")
        if lbl is None:
            return
        if any(k in result_text for k in ("失败", "异常", "超时", "未登录", "未就绪", "未完成", "为空", "无商品")):
            lbl.config(fg="red")
        elif "完成" in result_text or "成功" in result_text or "无需" in result_text:
            lbl.config(fg="green")
        else:
            lbl.config(fg="black")

    def _on_waiting_step2(self, shop_name, waiting):
        self.root.after(0, lambda: self._update_step2_btn(shop_name, waiting))

    def _update_step2_btn(self, shop_name, waiting):
        w = self.shop_widgets.get(shop_name)
        if not w:
            return
        btn = w.get("btn_step2")
        if btn is not None:
            btn.config(state=tk.NORMAL if waiting else tk.DISABLED)

    def _on_finished(self, shop_name):
        self.root.after(0, lambda: self._on_finished_ui(shop_name))

    def _on_finished_ui(self, shop_name):
        w = self.shop_widgets.get(shop_name)
        if w:
            for key in ("btn_pause", "btn_resume", "btn_stop", "btn_skip", "btn_step2"):
                b = w.get(key)
                if b is not None:
                    b.config(state=tk.DISABLED)
        self._update_running_count()
        self._refresh_canvas_height()

    def _update_running_count(self):
        n = state_mod.count_active()
        self.running_label.config(text=f"已运行: {n} / {MAX_ACTIVE_SHOPS}")

    # ============================================================
    # 改价配置弹窗
    # ============================================================
    def _open_price_config(self):
        from utils import load_price_config, save_price_config
        from modules.shoucan import core as sc
        import tkinter as tk
        from tkinter import ttk, messagebox
        import threading

        try:
            config = load_price_config()
        except Exception as e:
            messagebox.showerror("错误", f"读取 price_config.json 失败:\n{e}")
            return
        if not config:
            messagebox.showwarning("提示", "price_config.json 为空或不存在")
            return

        win = tk.Toplevel(self.root)
        win.title("改价配置")
        win.geometry("720x700")
        win.transient(self.root)
        win.grab_set()
        win.update_idletasks()
        self._center_window(win, 720, 700)

        # ---------- 顶部按钮区 ----------
        top_bar = tk.Frame(win)
        top_bar.pack(fill=tk.X, padx=10, pady=(10, 0))

        tk.Button(top_bar, text="同步商品", width=10,
                  command=self._open_price_config_sync).pack(side=tk.LEFT)
        tk.Button(top_bar, text="刷新收货价", width=10,
                  command=lambda: on_refresh_price()).pack(side=tk.LEFT, padx=5)

        # ---------- 表格区 ----------
        body = tk.Frame(win)
        body.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        canvas = tk.Canvas(body, highlightthickness=0)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        vsb = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        canvas.configure(yscrollcommand=vsb.set)

        inner = tk.Frame(canvas)
        window_id = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(window_id, width=e.width))
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))

        # 配置列宽
        inner.grid_columnconfigure(0, weight=1)
        inner.grid_columnconfigure(1, minsize=80)
        inner.grid_columnconfigure(2, minsize=90)
        inner.grid_columnconfigure(3, minsize=60)   # 利润列
        inner.grid_columnconfigure(4, minsize=60)   # 操作列

        # 表头
        tk.Label(inner, text="商品名", font=("Microsoft YaHei UI", 11, "bold"),
                 anchor="w").grid(row=0, column=0, sticky="w", padx=(15, 0), pady=(5, 10))
        tk.Label(inner, text="价格(元)", font=("Microsoft YaHei UI", 11, "bold"),
                 anchor="e").grid(row=0, column=1, sticky="e", padx=(0, 10), pady=(5, 10))
        tk.Label(inner, text="收货价格(元)", font=("Microsoft YaHei UI", 11, "bold"),
                 anchor="e").grid(row=0, column=2, sticky="e", padx=(0, 10), pady=(5, 10))
        tk.Label(inner, text="利润", font=("Microsoft YaHei UI", 11, "bold"),
                 anchor="e").grid(row=0, column=3, sticky="e", padx=(0, 10), pady=(5, 10))
        tk.Label(inner, text="操作", font=("Microsoft YaHei UI", 11, "bold"),
                 anchor="center").grid(row=0, column=4, sticky="ew", padx=(0, 20), pady=(5, 10))

        # 读缓存（收单平台历史价格）
        cached_prices = sc.load_price_cache()

        entries = {}          
        receipt_entries = {}  

        for idx, (product_name, group) in enumerate(config.items(), start=1):
            default_price = group.get("default_price", 0)

            # 0. 商品名
            tk.Label(inner, text=product_name, anchor="w",
                     font=("Microsoft YaHei UI", 10)).grid(
                row=idx, column=0, sticky="w", padx=(15, 0), pady=4)

            # 1. 价格输入
            var = tk.StringVar(value=str(default_price))
            tk.Entry(inner, textvariable=var, width=10,
                     font=("Microsoft YaHei UI", 10), justify="center").grid(
                row=idx, column=1, sticky="e", padx=(0, 10), pady=4)
            entries[product_name] = var

            # 2. 收货价格输入
            cached = cached_prices.get(product_name, {})
            rp = cached.get("price") if isinstance(cached, dict) else None
            cached_source = cached.get("source_id") if isinstance(cached, dict) else None
            current_source = sc.get_ranbao_first_id(config, product_name)
            if rp is not None and str(cached_source or "") != str(current_source or ""):
                # 商品组更换了商品后，旧来源的收货价不能继续作为现价使用。
                rp = None
            rvar = tk.StringVar(value=str(rp) if rp is not None else "")
            tk.Entry(inner, textvariable=rvar, width=10,
                     font=("Microsoft YaHei UI", 10), justify="center").grid(
                row=idx, column=2, sticky="e", padx=(0, 10), pady=4)
            receipt_entries[product_name] = rvar

            # 3. 利润列
            profit_var = tk.StringVar(value="-")
            tk.Label(inner, textvariable=profit_var, fg="red",
                     font=("Microsoft YaHei UI", 10, "bold")).grid(
                row=idx, column=3, sticky="e", padx=(0, 10), pady=4)

            # 实时计算闭包
            def update_profit(*args, v=var, rv=rvar, pv=profit_var):
                try:
                    price_str = v.get().strip()
                    receipt_str = rv.get().strip()
                    if not price_str or not receipt_str:
                        pv.set("-")
                        return
                    price_val = float(price_str)
                    receipt_val = float(receipt_str)
                    profit = price_val - receipt_val
                    pv.set(f"{profit:.2f}")
                except (ValueError, TypeError):
                    pv.set("-")

            var.trace_add("write", update_profit)
            rvar.trace_add("write", update_profit)
            update_profit()  # 初始化

            # 4. 提交按钮
            tk.Button(inner, text="提交", width=6,
                      command=lambda n=product_name: on_submit_receipt(n)).grid(
                row=idx, column=4, sticky="ew", padx=(0, 20), pady=4)

        win.bind_all("<MouseWheel>",
                     lambda e: canvas.yview_scroll(int(-1 * (e.delta / 120)), "units"))

        # ---------- 底部 ----------
        bottom = tk.Frame(win)
        bottom.pack(fill=tk.X, pady=(0, 15))

        tip = tk.Label(win, text="", fg="green",
                       font=("Microsoft YaHei UI", 10, "bold"))
        tip.pack(side=tk.LEFT, padx=20)

        def on_save():
            new_config = {}
            for name, group in config.items():
                new_group = dict(group)
                raw = entries[name].get().strip()
                try:
                    price = float(raw)
                except ValueError:
                    messagebox.showerror("错误", f"商品【{name}】价格无效: {raw}")
                    return
                new_group["default_price"] = price
                new_config[name] = new_group
            try:
                save_price_config(new_config)
            except Exception as e:
                messagebox.showerror("错误", f"保存失败:\n{e}")
                return
            tip.config(text="✅ 已保存")
            win.after(1500, lambda: tip.config(text=""))

        def on_refresh_price():
            """后台线程查所有商品组的收货价"""
            def _worker():
                inner_cfg = load_price_config()
                names = list(inner_cfg.keys())
                self.root.after(0, lambda: tip.config(text=f"⏳ 查询收货价 0/{len(names)}..."))
                failed = []

                for i, name in enumerate(names, 1):
                    pid = sc.get_ranbao_first_id(inner_cfg, name)
                    if not pid:
                        failed.append(name)
                        continue
                    try:
                        price = sc.query_receipt_price(pid)
                    except Exception:
                        price = None
                    
                    if price is not None:
                        def _upd(n=name, p=price, pid_=pid):
                            if n in receipt_entries:
                                receipt_entries[n].set(str(p))
                                sc.set_cached_price(n, p, source_id=pid_)
                        self.root.after(0, _upd)
                    else:
                        failed.append(name)
                    
                    self.root.after(0, lambda c=i, t=len(names): tip.config(
                        text=f"⏳ 查询收货价 {c}/{t}..."))

                if failed:
                    result_text = f"⚠️ 收货价已刷新，但 {len(failed)} 个未获取到价格"
                    tip_fg = "orange"
                else:
                    result_text = "✅ 收货价已刷新"
                    tip_fg = "green"
                self.root.after(0, lambda: tip.config(text=result_text, fg=tip_fg))
                self.root.after(2000, lambda: tip.config(text=""))

            threading.Thread(target=_worker, daemon=True).start()

        def on_submit_receipt(product_name):
            """提交单个商品组的收货价到收单平台"""
            raw = receipt_entries[product_name].get().strip()
            if not raw:
                messagebox.showwarning("提示", f"【{product_name}】收货价为空")
                return
            try:
                price = float(raw)
            except ValueError:
                messagebox.showerror("错误", f"【{product_name}】收货价格无效: {raw}")
                return

            all_ids = sc.get_group_all_ids(config, product_name)
            if not all_ids:
                messagebox.showerror("错误", f"【{product_name}】没有商品ID")
                return
            source_id = sc.get_ranbao_first_id(config, product_name)

            if not messagebox.askyesno(
                    "确认",
                    f"【{product_name}】\n"
                    f"收货价改为: {price}\n"
                    f"涉及商品ID: {len(all_ids)} 个\n"
                    f"确定提交？"):
                return

            def _worker():
                self.root.after(0, lambda: tip.config(text=f"⏳ 提交中 {product_name}..."))
                try:
                    ok, fails = sc.batch_set_price(all_ids, price)
                except Exception as e:
                    err_text = str(e)
                    self.root.after(0, lambda: messagebox.showerror(
                        "错误", f"提交异常: {err_text}"))
                    return

                def _done():
                    if fails:
                        messagebox.showwarning(
                            "部分失败",
                            f"成功 {ok} / {len(all_ids)} 个\n\n" + "\n".join(fails[:5]))
                        tip.config(text=f"⚠️ {product_name} 部分失败")
                    else:
                        sc.set_cached_price(product_name, price, source_id=source_id)
                        tip.config(text=f"✅ {product_name} 已改价 {price}")
                        win.after(2000, lambda: tip.config(text=""))

                self.root.after(0, _done)

            threading.Thread(target=_worker, daemon=True).start()

        def on_close():
            win.unbind_all("<MouseWheel>")
            win.destroy()

        tk.Button(bottom, text="保存", width=10,
                  font=("Microsoft YaHei UI", 10),
                  command=on_save).pack(side=tk.RIGHT, padx=(5, 20))
        tk.Button(bottom, text="关闭", width=10,
                  font=("Microsoft YaHei UI", 10),
                  command=on_close).pack(side=tk.RIGHT, padx=5)

        win.protocol("WM_DELETE_WINDOW", on_close)
    def _open_price_config_sync(self):
        """同步商品到收单平台（后台线程）"""
        # 确保有"编排"日志 Tab
        try:
            self._create_log_tab("编排")
        except Exception:
            pass

        def _log(msg):
            self.root.after(0, lambda: self._append_log_ui("编排", msg))

        def _worker():
            try:
                from modules.shoucan import core as sc
                sc.sync_products(log_fn=_log)
                _log("✅ 同步完成")
            except Exception as e:
                _log(f"❌ 同步异常: {type(e).__name__}: {e}")

        threading.Thread(target=_worker, daemon=True).start()        
    # ============================================================
    # 关闭
    # ============================================================
    def _on_close(self):
        n = state_mod.count_active()
        if n > 0:
            if not messagebox.askyesno("确认", f"仍有 {n} 个店铺在运行，确定退出？"):
                return
        for gid in list(self.orchestrator.runners.keys()):
            try:
                self.orchestrator.stop_group(gid)
            except Exception:
                pass
        for shop_name in list(getattr(state_mod, "_states", {}).keys()):
            try:
                control_mod.stop_shop(shop_name)
            except Exception:
                pass
        try:
            wash_core.close_all_sessions()
        except Exception:
            pass
        self.root.destroy()

    # ============================================================
    # 任务组
    # ============================================================
    def _build_orchestrate(self):
        box = tk.LabelFrame(self.root, text="任务组", padx=8, pady=6)
        box.pack(fill=tk.X, padx=10, pady=5)

        # 行1：选择组 + 新建/删除
        row1 = tk.Frame(box)
        row1.pack(fill=tk.X)

        tk.Label(row1, text="当前组:").pack(side=tk.LEFT)
        self.orch_group_combo = ttk.Combobox(row1, state="readonly", width=28)
        self.orch_group_combo.pack(side=tk.LEFT, padx=5)
        self.orch_group_combo.bind("<<ComboboxSelected>>", self._on_orch_group_selected)

        tk.Button(row1, text="新建组", width=8,
                  command=self._on_orch_new_group).pack(side=tk.LEFT, padx=5)
        tk.Button(row1, text="删除组", width=8,
                  command=self._on_orch_del_group).pack(side=tk.LEFT, padx=5)

        self.orch_status_label = tk.Label(row1, text="", fg="blue")
        self.orch_status_label.pack(side=tk.LEFT, padx=20)

        # ★ 快捷组合按钮
        tk.Label(row1, text=" | 快捷组合:").pack(side=tk.LEFT, padx=(10, 0))
        self.quick_btns = {}
        for combo_name, combo_code in [
            ("下A洗A上C", "A_A_C"),
            ("下B洗B上A", "B_B_A"),
            ("下C洗C上B", "C_C_B"),
            ("定时全量", "FULL"),
            ("即时全量", "FULL_NOW"),
        ]:
            if combo_code == "FULL":
                btn = tk.Button(row1, text=combo_name, command=self._on_quick_combo_full)
            elif combo_code == "FULL_NOW":
                btn = tk.Button(row1, text=combo_name, command=self._on_quick_combo_full_now)
            else:
                btn = tk.Button(
                    row1, text=combo_name,
                    command=lambda c=combo_code: self._on_quick_combo(c[0], c[2], c[4])
                )
            btn.pack(side=tk.LEFT, padx=2)
            self.quick_btns[combo_code] = btn

        # ★ 新增：全局操作按钮
        tk.Button(row1, text="🔄 全部刷新", bg="#E0E0E0", font=("Microsoft YaHei UI", 9, "bold"),
                  command=self._on_global_refresh_next).pack(side=tk.LEFT, padx=(15, 5))
        tk.Button(row1, text="🚀 全部启动", bg="#90EE90", font=("Microsoft YaHei UI", 9, "bold"),
                  command=self._on_global_start_all).pack(side=tk.LEFT, padx=5)
            
        # 行2：组信息
        row2 = tk.Frame(box)
        row2.pack(fill=tk.X, pady=(6, 0))

        tk.Label(row2, text="组名:").pack(side=tk.LEFT)
        self.orch_name_var = tk.StringVar()
        tk.Entry(row2, textvariable=self.orch_name_var, width=15).pack(side=tk.LEFT, padx=(2, 15))

        tk.Label(row2, text="店铺:").pack(side=tk.LEFT)
        self.orch_shop_label = tk.Label(row2, text="-", fg="blue", width=15, anchor="w")
        self.orch_shop_label.pack(side=tk.LEFT, padx=(2, 15))

        tk.Label(row2, text="时间:").pack(side=tk.LEFT)
        self.orch_time_var = tk.StringVar()
        tk.Entry(row2, textvariable=self.orch_time_var, width=20).pack(side=tk.LEFT, padx=(2, 5))

        # ★ 新增：呼出时间选择器的按钮
        tk.Button(row2, text="🕒 选择", width=6, 
                  command=self._open_time_picker).pack(side=tk.LEFT)

        # 行3：任务列表操作
        row3 = tk.Frame(box)
        row3.pack(fill=tk.X, pady=(6, 0))

        tk.Button(row3, text="添加当前配置", width=13,
                  command=self._on_orch_add).pack(side=tk.LEFT, padx=(0, 5))
        tk.Button(row3, text="删除选中", width=8,
                  command=self._on_orch_delete).pack(side=tk.LEFT, padx=5)
        tk.Button(row3, text="上移", width=6,
                  command=lambda: self._on_orch_move(-1)).pack(side=tk.LEFT, padx=5)
        tk.Button(row3, text="下移", width=6,
                  command=lambda: self._on_orch_move(1)).pack(side=tk.LEFT, padx=5)
        tk.Button(row3, text="清空本组", width=8,
                  command=self._on_orch_clear).pack(side=tk.LEFT, padx=5)

        # ★ 新增：专属等待功能
        tk.Label(row3, text=" | 插等待:").pack(side=tk.LEFT, padx=(10, 2))
        self.orch_wait_combo = ttk.Combobox(row3, values=["5", "10", "15", "20", "30", "45", "60", "90"], state="readonly", width=4)
        self.orch_wait_combo.set("30")
        self.orch_wait_combo.pack(side=tk.LEFT)
        tk.Button(row3, text="分钟", width=5, command=self._on_orch_add_wait).pack(side=tk.LEFT, padx=2)

        # 行4：任务列表
        row4 = tk.Frame(box)
        row4.pack(fill=tk.X, pady=(6, 0))
        self.orch_listbox = tk.Listbox(row4, height=4, font=("Consolas", 9))
        self.orch_listbox.pack(side=tk.LEFT, fill=tk.X, expand=True)
        sb = ttk.Scrollbar(row4, orient="vertical", command=self.orch_listbox.yview)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.orch_listbox.config(yscrollcommand=sb.set)

        # 行5：启停
        row5 = tk.Frame(box)
        row5.pack(fill=tk.X, pady=(6, 0))

        self.btn_orch_start = tk.Button(row5, text="启动本组", width=10,
                                        command=self._on_orch_start, state=tk.DISABLED)
        self.btn_orch_start.pack(side=tk.LEFT, padx=(0, 5))
        self.btn_orch_resume = tk.Button(row5, text="继续", width=6,
                                         command=self._on_orch_resume, state=tk.DISABLED)
        self.btn_orch_resume.pack(side=tk.LEFT, padx=5)
        self.btn_orch_stop = tk.Button(row5, text="停止本组", width=10,
                                       command=self._on_orch_stop, state=tk.DISABLED)
        self.btn_orch_stop.pack(side=tk.LEFT, padx=5)

        # 初始化
        self._refresh_orch_groups()


    # ---------------- 组列表刷新 ----------------
    def _refresh_orch_groups(self, keep_id=None):
        cfg = orch_load()
        groups = cfg.get("groups", [])
        
        names = []
        for g in groups:
            gid = g["id"]
            
            # 1. 判断当前组的状态
            if gid in getattr(self, "_orch_done_groups", set()):
                prefix = "✅"
            elif self.orchestrator.is_group_running(gid):
                runner = self.orchestrator.runners.get(gid)
                if runner:
                    if runner._pause_flag:
                        prefix = "⏸"
                    elif runner._status == "waiting": # 读到了这里
                        prefix = "⏳"  
                    else:
                        prefix = "▶"   
                else:
                    prefix = "▶"
            else:
                prefix = "📝"
                
            name_str = g.get('name', '?')
            time_str = g.get('time', '?')
            names.append(f"{prefix} {name_str}  ({time_str})")
            
        self.orch_group_combo["values"] = names

        if not names:
            self._current_orch_group_id = None
            self.orch_group_combo.set("")
            self.orch_name_var.set("")
            self.orch_time_var.set("")
            self.orch_shop_label.config(text="-")
            self.orch_listbox.delete(0, tk.END)
            self.orch_status_label.config(text="")
            self._update_orch_btn_state()
            return

        cur_id = keep_id or self._current_orch_group_id
        idx = 0
        if cur_id:
            for i, g in enumerate(groups):
                if g["id"] == cur_id:
                    idx = i
                    break
                    
        self.orch_group_combo.current(idx)
        self._load_orch_group(groups[idx]["id"])

    def _load_orch_group(self, group_id):
        cfg = orch_load()
        groups = cfg.get("groups", [])
        g = next((x for x in groups if x["id"] == group_id), None)
        if not g:
            return
            
        self._current_orch_group_id = group_id
        self.orch_name_var.set(g.get("name", ""))
        self.orch_time_var.set(g.get("time", ""))

        # 更新店铺标签显示（不要带文字标记，按钮标红就够了）
        shop = g.get("shop", "")
        display = self._shop_short_to_display.get(shop, shop)
        self.orch_shop_label.config(text=display)

        # 刷新任务列表
        self.orch_listbox.delete(0, tk.END)
        for i, t in enumerate(g.get("tasks", []), 1):
            self.orch_listbox.insert(tk.END, f"{i}. {t.get('label', t.get('type'))}")
            
        self._update_orch_btn_state()

        # ★ 修复 2：给上次执行的快捷组合按钮标红
        last_combo = g.get("last_combo", "")
        for code, btn in getattr(self, "quick_btns", {}).items():
            if code == last_combo:
                btn.config(fg="red", font=("Microsoft YaHei UI", 9, "bold"))
            else:
                btn.config(fg="black", font=("Microsoft YaHei UI", 9, "normal"))

    def _on_quick_combo(self, offline_batch, wash_batch, online_batch):
        """快捷生成并复用组：下线X -> 洗X -> 等40分 -> 上线X"""
        from datetime import datetime, timedelta
        import uuid
        
        shop_name = self._get_selected_shop()
        if not shop_name:
            messagebox.showwarning("提示", "请先在顶部选择店铺")
            return
            
        shop_display = self._shop_short_to_display.get(shop_name, shop_name)
        group_name = shop_display 
        
        shop_cfg = self.config.get("shops", {}).get(shop_name, {})
        version = shop_cfg.get("version", "V1")
        activities = self.config.get("activity_ids", [])
        default_activity = activities[0] if activities else ""
        
        # 强制设置时间为明天的 08:00
        tomorrow_8am = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d 08:00")
        self.orch_time_var.set(tomorrow_8am)
        
        # 生成新的任务列表（等待 40 分钟）
        tasks = [
            {
                "type": "offline",
                "params": {"batch_type": f"批次{offline_batch}"},
                "label": f"活动下线(批次{offline_batch})"
            },
            {
                "type": "wash",
                "params": {"exclude_task_id": None, "auto_two_steps": True, "batch_type": f"批次{wash_batch}"},
                "label": f"妙手洗货(批次{wash_batch}, 两步:开)"
            },
            {
                "type": "wait",
                "params": {"minutes": 40},
                "label": "等待 40 分钟"
            },
            {
                "type": "online",
                "params": {"version": version, "activity": default_activity, "stop_num": 10, 
                           "wash_task_id": None, "batch_type": f"批次{online_batch}"},
                "label": f"上线{version} 活动{default_activity} 批次{online_batch}"
            }
        ]
        
        cfg = orch_load()
        groups = cfg.setdefault("groups", [])
        
        # 查找该店铺是否已经有组了
        existing_group = next((g for g in groups if g.get("shop") == shop_name), None)
        combo_code  = f"{offline_batch}_{wash_batch}_{online_batch}"

        if existing_group:
            existing_group["tasks"] = tasks
            existing_group["name"] = group_name 
            existing_group["time"] = tomorrow_8am
            existing_group["last_combo"] = combo_code
            gid = existing_group["id"]
            self._append_log_ui("编排", f"已覆盖 {shop_display} 的任务组合: {offline_batch}转{online_batch}")
        else:
            gid = "g_" + uuid.uuid4().hex[:8]
            new_group = {
                "id": gid,
                "name": group_name,
                "shop": shop_name,
                "time": tomorrow_8am,
                "tasks": tasks,
                "last_combo": combo_code,
            }
            groups.append(new_group)
            self._append_log_ui("编排", f"已创建新组: {group_name}")

        orch_save(cfg)

        if hasattr(self, "_orch_done_groups"):
            self._orch_done_groups.discard(gid)
        
        # ★ 修复 1：强制重新加载该组的信息，刷新按钮状态
        self._refresh_orch_groups(keep_id=gid)
        self._load_orch_group(gid) 
        
        # 确保启动按钮是亮的
        self.btn_orch_start.config(state=tk.NORMAL)
        self.btn_orch_stop.config(state=tk.DISABLED)
        self.orch_status_label.config(text="待执行")

    def _on_quick_combo_full(self):
        """快捷生成并复用组：全量下线 -> 全量洗货 -> 全量上线"""
        from datetime import datetime, timedelta
        import uuid

        shop_name = self._get_selected_shop()
        if not shop_name:
            messagebox.showwarning("提示", "请先在顶部选择店铺")
            return

        shop_display = self._shop_short_to_display.get(shop_name, shop_name)
        group_name = shop_display

        shop_cfg = self.config.get("shops", {}).get(shop_name, {})
        version = shop_cfg.get("version", "V1")
        activities = self.config.get("activity_ids", [])
        default_activity = activities[0] if activities else ""

        tomorrow_8am = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d 08:00")
        self.orch_time_var.set(tomorrow_8am)

        # ★ 去掉了两个 wait，只保留 下线 → 洗货 → 上线
        tasks = [
            {
                "type": "offline",
                "params": {"batch_type": "全量"},
                "label": "活动下线(全量)"
            },
            {
                "type": "wash",
                "params": {"exclude_task_id": None, "auto_two_steps": True, "batch_type": "全量"},
                "label": "妙手洗货(全量, 两步:开)"
            },
            {
                "type": "online",
                "params": {
                    "version": version,
                    "activity": default_activity,
                    "stop_num": 10,
                    "wash_task_id": None,
                    "batch_type": "全量"
                },
                "label": f"上线{version} 活动{default_activity} 全量"
            }
        ]

        cfg = orch_load()
        groups = cfg.setdefault("groups", [])
        existing_group = next((g for g in groups if g.get("shop") == shop_name), None)
        combo_code = "FULL"

        if existing_group:
            existing_group["tasks"] = tasks
            existing_group["name"] = group_name
            existing_group["time"] = tomorrow_8am
            existing_group["last_combo"] = combo_code
            gid = existing_group["id"]
            self._append_log_ui("编排", f"已覆盖 {shop_display} 的任务组合: 全量")
        else:
            gid = "g_" + uuid.uuid4().hex[:8]
            new_group = {
                "id": gid,
                "name": group_name,
                "shop": shop_name,
                "time": tomorrow_8am,
                "tasks": tasks,
                "last_combo": combo_code,
            }
            groups.append(new_group)
            self._append_log_ui("编排", f"已创建新组: {group_name}")

        orch_save(cfg)

        if hasattr(self, "_orch_done_groups"):
            self._orch_done_groups.discard(gid)

        self._refresh_orch_groups(keep_id=gid)
        self._load_orch_group(gid)

        self.btn_orch_start.config(state=tk.NORMAL)
        self.btn_orch_stop.config(state=tk.DISABLED)
        self.orch_status_label.config(text="待执行")

    def _on_quick_combo_full_now(self):
        """快捷生成并复用组：即时全量（时间 = 当前时间）"""
        from datetime import datetime
        import uuid

        shop_name = self._get_selected_shop()
        if not shop_name:
            messagebox.showwarning("提示", "请先在顶部选择店铺")
            return

        shop_display = self._shop_short_to_display.get(shop_name, shop_name)
        group_name = shop_display

        shop_cfg = self.config.get("shops", {}).get(shop_name, {})
        version = shop_cfg.get("version", "V1")
        activities = self.config.get("activity_ids", [])
        default_activity = activities[0] if activities else ""

        # ★ 当前时间
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
        self.orch_time_var.set(now_str)

        tasks = [
            {"type": "offline", "params": {"batch_type": "全量"}, "label": "活动下线(全量)"},
            {"type": "wash", "params": {"exclude_task_id": None, "auto_two_steps": True, "batch_type": "全量"}, "label": "妙手洗货(全量, 两步:开)"},
            {"type": "online", "params": {"version": version, "activity": default_activity, "stop_num": 10, "wash_task_id": None, "batch_type": "全量"}, "label": f"上线{version} 活动{default_activity} 全量"}
        ]

        cfg = orch_load()
        groups = cfg.setdefault("groups", [])
        existing_group = next((g for g in groups if g.get("shop") == shop_name), None)
        combo_code = "FULL_NOW"

        if existing_group:
            existing_group["tasks"] = tasks
            existing_group["name"] = group_name
            existing_group["time"] = now_str
            existing_group["last_combo"] = combo_code
            gid = existing_group["id"]
            self._append_log_ui("编排", f"已覆盖 {shop_display} 的任务组合: 即时全量")
        else:
            gid = "g_" + uuid.uuid4().hex[:8]
            new_group = {
                "id": gid, "name": group_name, "shop": shop_name,
                "time": now_str, "tasks": tasks, "last_combo": combo_code,
            }
            groups.append(new_group)
            self._append_log_ui("编排", f"已创建新组: {group_name}")

        orch_save(cfg)

        if hasattr(self, "_orch_done_groups"):
            self._orch_done_groups.discard(gid)

        self._refresh_orch_groups(keep_id=gid)
        self._load_orch_group(gid)

        self.btn_orch_start.config(state=tk.NORMAL)
        self.btn_orch_stop.config(state=tk.DISABLED)
        self.orch_status_label.config(text="待执行")

    def _on_global_refresh_next(self):
        """一键刷新所有任务组：A/B/C 顺延下一组合；全量组重置为定时全量"""
        from datetime import datetime, timedelta

        cfg = orch_load()
        groups = cfg.get("groups", [])
        if not groups:
            messagebox.showinfo("提示", "当前没有任务组")
            return

        if not messagebox.askyesno("确认", "确定要刷新所有任务组吗？\nA/B/C 组顺延下一组合；全量组重置为定时全量（明天08:00）。"):
            return

        tomorrow_8am = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d 08:00")
        combo_cycle = ["A_A_C", "B_B_A", "C_C_B"]
        updated_count = 0
        skipped_count = 0

        for g in groups:
            if self.orchestrator.is_group_running(g["id"]):
                skipped_count += 1
                continue
            last_combo = g.get("last_combo", "A_A_C")
            shop_name = g.get("shop")
            shop_cfg = self.config.get("shops", {}).get(shop_name, {})
            version = shop_cfg.get("version", "V1")
            activities = self.config.get("activity_ids", [])
            default_activity = activities[0] if activities else ""

            # ★ 全量组：重置为定时全量
            if last_combo in ("FULL", "FULL_NOW"):
                g["tasks"] = [
                    {"type": "offline", "params": {"batch_type": "全量"}, "label": "活动下线(全量)"},
                    {"type": "wash", "params": {"exclude_task_id": None, "auto_two_steps": True, "batch_type": "全量"}, "label": "妙手洗货(全量, 两步:开)"},
                    {"type": "online", "params": {"version": version, "activity": default_activity, "stop_num": 10, "wash_task_id": None, "batch_type": "全量"}, "label": f"上线{version} 活动{default_activity} 全量"}
                ]
                g["time"] = tomorrow_8am
                g["last_combo"] = "FULL"
                if hasattr(self, "_orch_done_groups"):
                    self._orch_done_groups.discard(g["id"])
                updated_count += 1
                continue

            # A/B/C 顺延
            if last_combo not in combo_cycle:
                last_combo = "A_A_C"
            idx = combo_cycle.index(last_combo)
            next_combo = combo_cycle[(idx + 1) % len(combo_cycle)]
            offline_b, wash_b, online_b = next_combo.split("_")

            g["tasks"] = [
                {"type": "offline", "params": {"batch_type": f"批次{offline_b}"}, "label": f"活动下线(批次{offline_b})"},
                {"type": "wash", "params": {"exclude_task_id": None, "auto_two_steps": True, "batch_type": f"批次{wash_b}"}, "label": f"妙手洗货(批次{wash_b}, 两步:开)"},
                {"type": "wait", "params": {"minutes": 40}, "label": "等待 40 分钟"},
                {"type": "online", "params": {"version": version, "activity": default_activity, "stop_num": 10, "wash_task_id": None, "batch_type": f"批次{online_b}"}, "label": f"上线{version} 活动{default_activity} 批次{online_b}"}
            ]
            g["time"] = tomorrow_8am
            g["last_combo"] = next_combo
            if hasattr(self, "_orch_done_groups"):
                self._orch_done_groups.discard(g["id"])
            updated_count += 1

        orch_save(cfg)

        cur_id = self._current_orch_group_id
        self._refresh_orch_groups(keep_id=cur_id)
        if cur_id:
            self._load_orch_group(cur_id)

        msg = f"已刷新 {updated_count} 个任务组。"
        if skipped_count:
            msg += f"\n已跳过 {skipped_count} 个运行中的任务组。"
        self._append_log_ui("编排", f"🔄 全部刷新完成！{msg}")
        messagebox.showinfo("全部刷新", msg)

    def _on_global_start_all(self):
        """一键启动所有任务组（含全量组）"""
        cfg = orch_load()
        groups = cfg.get("groups", [])
        if not groups:
            messagebox.showinfo("提示", "当前没有任务组")
            return

        started_count = 0
        skipped_count = 0

        for g in groups:
            gid = g["id"]

            # 运行中的组不能直接丢弃 runner 后重建：旧线程仍在操作浏览器/店铺。
            if self.orchestrator.is_group_running(gid):
                skipped_count += 1
                continue
            if any(r.is_running() and r.shop == g.get("shop")
                   for r in self.orchestrator.runners.values()):
                skipped_count += 1
                continue

            if hasattr(self, "_orch_done_groups"):
                self._orch_done_groups.discard(gid)

            if self.orchestrator.start_group(g):
                started_count += 1
            else:
                skipped_count += 1

        cur_id = self._current_orch_group_id
        self._refresh_orch_groups(keep_id=cur_id)
        if cur_id:
            self._load_orch_group(cur_id)

        msg = f"成功启动 {started_count} 个任务组。"
        if skipped_count:
            msg += f"\n跳过 {skipped_count} 个正在运行的组（同一店铺不能重复启动）。"
        self._append_log_ui("编排", f"🚀 一键启动完成！{msg}")
        messagebox.showinfo("全部启动", msg)

    def _update_orch_btn_state(self):
        gid = self._current_orch_group_id
        if not gid:
            self.btn_orch_start.config(state=tk.DISABLED)
            self.btn_orch_stop.config(state=tk.DISABLED)
            self.btn_orch_resume.config(state=tk.DISABLED)
            self.orch_status_label.config(text="")
            return

        running = self.orchestrator.is_group_running(gid)
        done = gid in self._orch_done_groups

        if running:
            self.btn_orch_start.config(state=tk.DISABLED)
            self.btn_orch_stop.config(state=tk.NORMAL)
        elif done:
            self.btn_orch_start.config(state=tk.DISABLED)   # 已完成，禁止再启动
            self.btn_orch_stop.config(state=tk.DISABLED)
            self.orch_status_label.config(text="✅ 已完成")
        else:
            self.btn_orch_start.config(state=tk.NORMAL)
            self.btn_orch_stop.config(state=tk.DISABLED)

        self.btn_orch_resume.config(state=tk.DISABLED)

    def _save_current_group(self):
        gid = self._current_orch_group_id
        if not gid:
            return
        cfg = orch_load()
        for g in cfg.get("groups", []):
            if g["id"] == gid:
                g["name"] = self.orch_name_var.get().strip() or g.get("name", "未命名")
                g["time"] = self.orch_time_var.get().strip()
                break
        orch_save(cfg)

    # ---------------- 组操作 ----------------
    def _on_orch_group_selected(self, event=None):
        self._save_current_group()
        idx = self.orch_group_combo.current()
        cfg = orch_load()
        groups = cfg.get("groups", [])
        if 0 <= idx < len(groups):
            self._load_orch_group(groups[idx]["id"])

    def _on_orch_new_group(self):
        shop = self._get_selected_shop()
        if not shop:
            messagebox.showwarning("提示", "请先在功能区选择店铺")
            return
        name = simpledialog.askstring("新建任务组", "请输入组名：", parent=self.root)
        if not name:
            return
        cfg = orch_load()
        g = {
            "id": gen_group_id(),
            "name": name.strip(),
            "shop": shop,
            "time": "",
            "tasks": [],
        }
        cfg.setdefault("groups", []).append(g)
        orch_save(cfg)
        self._refresh_orch_groups(keep_id=g["id"])

    def _on_orch_del_group(self):
        gid = self._current_orch_group_id
        if not gid:
            return
        if not messagebox.askyesno("确认", "删除这个任务组？"):
            return
        if self.orchestrator.is_group_running(gid):
            messagebox.showwarning("提示", "该组正在运行，请先停止")
            return
        cfg = orch_load()
        cfg["groups"] = [g for g in cfg.get("groups", []) if g["id"] != gid]
        orch_save(cfg)
        self._current_orch_group_id = None
        self._refresh_orch_groups()

    # ---------------- 任务操作 ----------------
    def _open_time_picker(self):
        """弹出一个时间选择器"""
        from datetime import datetime, timedelta
        
        # 默认取当前时间 + 10 分钟作为初始值，或者读取输入框现有的值
        current_val = self.orch_time_var.get().strip()
        now = datetime.now() + timedelta(minutes=10)
        
        try:
            if current_val:
                now = datetime.strptime(current_val, "%Y-%m-%d %H:%M")
        except Exception:
            pass

        win = tk.Toplevel(self.root)
        win.title("选择执行时间")
        win.transient(self.root)
        win.grab_set()
        self._center_window(win, 320, 150)

        frame = tk.Frame(win, padx=20, pady=20)
        frame.pack(fill=tk.BOTH, expand=True)

        # 年份
        years = [str(y) for y in range(now.year, now.year + 5)]
        year_cb = ttk.Combobox(frame, values=years, width=5, state="readonly")
        year_cb.set(str(now.year))
        year_cb.grid(row=0, column=0, padx=2)
        tk.Label(frame, text="年").grid(row=0, column=1, padx=(0, 10))

        # 月份
        months = [f"{m:02d}" for m in range(1, 13)]
        month_cb = ttk.Combobox(frame, values=months, width=3, state="readonly")
        month_cb.set(f"{now.month:02d}")
        month_cb.grid(row=0, column=2, padx=2)
        tk.Label(frame, text="月").grid(row=0, column=3, padx=(0, 10))

        # 日期
        days = [f"{d:02d}" for d in range(1, 32)]
        day_cb = ttk.Combobox(frame, values=days, width=3, state="readonly")
        day_cb.set(f"{now.day:02d}")
        day_cb.grid(row=0, column=4, padx=2)
        tk.Label(frame, text="日").grid(row=0, column=5, padx=(0, 0))

        # 小时
        hours = [f"{h:02d}" for h in range(24)]
        hour_cb = ttk.Combobox(frame, values=hours, width=3, state="readonly")
        hour_cb.set(f"{now.hour:02d}")
        hour_cb.grid(row=1, column=1, padx=2, pady=15)
        tk.Label(frame, text="时").grid(row=1, column=2, padx=(0, 10))

        # 分钟
        minutes = [f"{m:02d}" for m in range(60)]
        min_cb = ttk.Combobox(frame, values=minutes, width=3, state="readonly")
        min_cb.set(f"{now.minute:02d}")
        min_cb.grid(row=1, column=3, padx=2, pady=15)
        tk.Label(frame, text="分").grid(row=1, column=4, padx=(0, 10))

        def on_ok():
            y = year_cb.get()
            m = month_cb.get()
            d = day_cb.get()
            h = hour_cb.get()
            mi = min_cb.get()
            time_str = f"{y}-{m}-{d} {h}:{mi}"
            self.orch_time_var.set(time_str)
            win.destroy()

        tk.Button(frame, text="确定", width=8, command=on_ok).grid(row=2, column=1, columnspan=4, pady=10)

        # 居中弹窗
        win.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() - win.winfo_width()) // 2
        y = self.root.winfo_y() + (self.root.winfo_height() - win.winfo_height()) // 2
        win.geometry(f"+{x}+{y}")

    def _on_orch_add(self):
        gid = self._current_orch_group_id
        if not gid:
            messagebox.showwarning("提示", "请先【新建组】")
            return
        cfg = orch_load()
        g = next((x for x in cfg.get("groups", []) if x["id"] == gid), None)
        if not g:
            return

        cur_shop = self._get_selected_shop()
        if cur_shop != g["shop"]:
            disp = self._shop_short_to_display.get(g["shop"], g["shop"])
            messagebox.showwarning("提示", f"本组固定店铺【{disp}】\n请先在功能区切换店铺")
            return

        task = self.task_combo.get()

        if task == "活动下线":
            batch = self.offline_batch_combo.get()
            item = {"type": "offline", "params": {"batch_type": batch}, "label": f"活动下线({batch})"}

        elif task == "妙手洗货":
            # ★ 移除了 if not wash_core.get_session(shop_name) 的校验
            exclude_label = self.exclude_combo.get()
            exclude_task_id = self._task_id_map.get(exclude_label)
            auto_two = (self.auto_steps_combo.get() == "开")
            batch = self.wash_batch_combo.get()
            
            excl_text = exclude_label[:20] if exclude_label != "无" else "无"
            item = {"type": "wash",
                    "params": {"exclude_task_id": exclude_task_id, "auto_two_steps": auto_two, "batch_type": batch},
                    "label": f"妙手洗货({batch}, 排除:{excl_text}, 两步:{'开' if auto_two else '关'})"}

        elif task == "活动上线":
            version = self.version_combo.get()
            activity = self.activity_combo.get()
            stop_num = int(self.stop_num_combo.get())
            batch = self.online_batch_combo.get()
            
            wash_task_id = None
            task_label = "Excel"
            if hasattr(self, "online_task_combo") and hasattr(self, "_online_task_id_map"):
                lbl = self.online_task_combo.get()
                wash_task_id = self._online_task_id_map.get(lbl)
                if wash_task_id:
                    task_label = lbl[:20]

            # ★ 移除了 if wash_task_id and not wash_core.get_session 的校验
            item = {"type": "online",
                    "params": {"version": version, "activity": activity, "stop_num": stop_num, "wash_task_id": wash_task_id, "batch_type": batch},
                    "label": f"上线{version} 活动{activity} 停{stop_num} {batch} 源:{task_label}"}
                    
        elif task == "活动改价":
            mode_text = self.price_mode_combo.get()
            discount = int(self.discount_combo.get())
            mode = "query" if mode_text == "查询改价" else "export"
            item = {"type": "price",
                    "params": {"mode": mode, "discount": discount},
                    "label": f"{mode_text} 折扣{discount}"}
        else:
            return

        g.setdefault("tasks", []).append(item)
        g["name"] = self.orch_name_var.get().strip() or g.get("name", "未命名")
        g["time"] = self.orch_time_var.get().strip()
        orch_save(cfg)
        self._refresh_orch_groups(keep_id=gid)
        self._append_log_ui("编排", f"已添加: {item['label']}")

    def _on_orch_add_wait(self):
        """在任务组中插入等待任务"""
        gid = self._current_orch_group_id
        if not gid:
            messagebox.showwarning("提示", "请先【新建组】")
            return
            
        mins_str = self.orch_wait_combo.get()
        try:
            mins = int(mins_str)
        except ValueError:
            return
            
        cfg = orch_load()
        g = next((x for x in cfg.get("groups", []) if x["id"] == gid), None)
        if not g:
            return

        item = {
            "type": "wait",
            "params": {"minutes": mins},
            "label": f"等待 {mins} 分钟"
        }
        
        g.setdefault("tasks", []).append(item)
        orch_save(cfg)
        self._refresh_orch_groups(keep_id=gid)
        self._append_log_ui("编排", f"已添加: 等待 {mins} 分钟")

    def _on_orch_delete(self):
        sel = self.orch_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        gid = self._current_orch_group_id
        cfg = orch_load()
        g = next((x for x in cfg.get("groups", []) if x["id"] == gid), None)
        if not g:
            return
        tasks = g.get("tasks", [])
        if 0 <= idx < len(tasks):
            tasks.pop(idx)
            orch_save(cfg)
            self._load_orch_group(gid)
            self._refresh_orch_groups(keep_id=gid)

    def _on_orch_move(self, direction):
        sel = self.orch_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        new_idx = idx + direction
        gid = self._current_orch_group_id
        cfg = orch_load()
        g = next((x for x in cfg.get("groups", []) if x["id"] == gid), None)
        if not g:
            return
        tasks = g.get("tasks", [])
        if new_idx < 0 or new_idx >= len(tasks):
            return
        tasks[idx], tasks[new_idx] = tasks[new_idx], tasks[idx]
        orch_save(cfg)
        self._load_orch_group(gid)
        self._refresh_orch_groups(keep_id=gid)
        self.orch_listbox.selection_set(new_idx)

    def _on_orch_clear(self):
        if not messagebox.askyesno("确认", "清空本组的所有任务？"):
            return
        gid = self._current_orch_group_id
        cfg = orch_load()
        g = next((x for x in cfg.get("groups", []) if x["id"] == gid), None)
        if not g:
            return
        g["tasks"] = []
        orch_save(cfg)
        self._load_orch_group(gid)
        self._refresh_orch_groups(keep_id=gid)

    # ---------------- 启停 ----------------
    def _on_orch_start(self):
        gid = self._current_orch_group_id
        if not gid:
            return
        self._save_current_group()
        cfg = orch_load()
        g = next((x for x in cfg.get("groups", []) if x["id"] == gid), None)
        if not g:
            return
        t = (g.get("time") or "").strip()
        try:
            datetime.strptime(t, "%Y-%m-%d %H:%M")
        except Exception:
            messagebox.showerror("错误", "时间格式应为 YYYY-MM-DD HH:MM")
            return
        if not g.get("tasks"):
            messagebox.showwarning("提示", "本组任务为空")
            return

        # ★ 核心修复 1：无论后台成不成功，先把界面状态锁死
        self.btn_orch_start.config(state=tk.DISABLED)
        self.btn_orch_stop.config(state=tk.NORMAL)
        self.btn_orch_resume.config(state=tk.DISABLED)
        self.orch_status_label.config(text="等待触发")
        
        # 只处理待重绘任务，避免 update() 重入事件循环导致重复点击。
        self.root.update_idletasks()

        # 启动后台
        if self.orchestrator.start_group(g):
            self._append_log_ui("编排", f"已启动: {g.get('name')}")
            # 再刷新下拉框图标
            self._refresh_orch_groups(keep_id=gid)
        else:
            # 如果启动失败（比如已经在运行了），恢复按钮
            self._update_orch_btn_state()

    def _on_orch_stop(self):
        gid = self._current_orch_group_id
        if gid:
            self.orchestrator.stop_group(gid)
            self._append_log_ui("编排", "已请求停止")
            
            # ★ 加上这一行，让下拉框立刻刷新状态
            self._refresh_orch_groups(keep_id=gid)

    def _on_orch_resume(self):
        gid = self._current_orch_group_id
        if gid:
            self.orchestrator.resume_group(gid)
            self.btn_orch_resume.config(state=tk.DISABLED)
            self._append_log_ui("编排", "已请求继续")

    def _on_orch_group_status(self, group_id, status):
        def _do():
            if status == "done":
                self._orch_done_groups.add(group_id)

            status_map = {
                "waiting": "待执行",
                "running": "运行中",
                "paused": "已暂停",
                "idle": "空闲",
                "stopped": "已停止",
                "done": "✅ 已完成",
            }
            if group_id == self._current_orch_group_id:
                self.orch_status_label.config(text=status_map.get(status, status))
                if status == "paused":
                    self.btn_orch_resume.config(state=tk.NORMAL)
                else:
                    self.btn_orch_resume.config(state=tk.DISABLED)
                self._update_orch_btn_state()
                if status == "done":
                    self._refresh_orch_groups(keep_id=group_id)
        self.root.after(0, _do)

if __name__ == "__main__":
    root = tk.Tk()
    app = App(root)
    root.mainloop()
