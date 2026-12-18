# -*- coding: utf-8 -*-
"""任务编排：多任务组，各组独立时间、独立启停"""

import json
import threading
import time
import uuid
from datetime import datetime

from paths import BASE_DIR
from common import state as state_mod

ORCHESTRATE_FILE = BASE_DIR / "orchestrate.json"

_task_results = {}   # {shop_name: 最近一次结果文本}
_FAIL_KEYWORDS = [
    "失败", "异常", "超时", "未登录", "未就绪", "打开页面失败", "采集失败",
    "为空", "无商品", "无活动ID", "未完成",
]
_SUCCESS_KEYWORDS = ["完成", "成功", "无需", "跳过"]


def notify_result(shop_name, text):
    _task_results[shop_name] = text


def load_config():
    if not ORCHESTRATE_FILE.exists():
        return {"groups": []}
    try:
        with open(ORCHESTRATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if "groups" not in data:
                data["groups"] = []
            return data
    except Exception:
        return {"groups": []}


def save_config(cfg):
    with open(ORCHESTRATE_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def gen_group_id():
    return "g_" + uuid.uuid4().hex[:8]


def _result_is_failure(result):
    """把模块结果文本归类为失败/成功；无法识别的结果按失败处理。"""
    if not result:
        return True
    if any(k in result for k in _FAIL_KEYWORDS):
        return True
    return not any(k in result for k in _SUCCESS_KEYWORDS)


class GroupRunner:
    """单个任务组的执行器：组内串行，组间由 Orchestrator 各起一线程"""

    def __init__(self, group, log_fn, execute_fn, on_status_change):
        self.group_id = group["id"]
        self.group_name = group.get("name", "未命名")
        self.shop = group.get("shop", "")
        self.time_str = group.get("time", "")
        self.tasks = list(group.get("tasks", []))

        self._log = log_fn
        self._execute = execute_fn
        self._on_status = on_status_change

        self._thread = None
        self._stop_flag = False
        self._pause_flag = False
        self._running = False
        self._status = "idle"  # ★ 加上这一行，记录当前状态

    def is_running(self):
        return self._running

    def start(self):
        if self._running:
            return False
        self._stop_flag = False
        self._pause_flag = False
        self._running = True
        self._status = "waiting"  # ★ 关键：立刻设为等待中
        self._set_status("waiting") # 立刻通知 UI 刷新
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return True

    def stop(self):
        self._stop_flag = True
        self._pause_flag = False
        # 只设置编排器标志不会中断已经开始的店铺任务；必须同时通知底层任务退出。
        st = state_mod.get(self.shop)
        if st is not None:
            st.should_exit = True
            st.is_paused = False

    def resume(self):
        self._pause_flag = False

    def _log_p(self, msg):
        self._log(f"[{self.group_name}] {msg}")

    def _set_status(self, status):
        self._status = status  # ★ 加上这一行，同步保存
        if self._on_status:
            try:
                self._on_status(self.group_id, status)
            except Exception:
                pass

    def _run(self):
        final_status = "stopped"
        try:
            if not self.tasks:
                self._log_p("队列为空，退出")
                return

            try:
                target = datetime.strptime(self.time_str, "%Y-%m-%d %H:%M")
            except Exception:
                self._log_p(f"时间格式错误 {self.time_str!r}，退出")
                return

            self._set_status("waiting")
            self._log_p(f"等待到 {self.time_str}（共 {len(self.tasks)} 个任务）")

            while not self._stop_flag:
                now = datetime.now()
                if now >= target:
                    break
                delta = (target - now).total_seconds()
                time.sleep(10 if delta > 60 else 1)

            if self._stop_flag:
                self._log_p("已停止")
                return

            self._set_status("running")
            self._log_p("到达执行时间，开始")

            idx = 0
            while idx < len(self.tasks):
                if self._stop_flag:
                    self._log_p("已停止")
                    return

                if self._pause_flag:
                    self._set_status("paused")
                    self._log_p("队列暂停，等待【继续】...")
                    while self._pause_flag and not self._stop_flag:
                        time.sleep(1)
                    if self._stop_flag:
                        return
                    self._set_status("running")
                    self._log_p(f"继续，重跑任务 {idx+1}")

                task = self.tasks[idx]
                label = task.get("label", task.get("type"))
                self._log_p(f"--- 任务 {idx+1}/{len(self.tasks)}：{label} ---")

                _task_results.pop(self.shop, None)

                ttype = task.get("type")
                params = task.get("params", {})

                if ttype == "wait":
                    mins = params.get("minutes", 30)
                    self._log_p(f"⏳ 进入等待状态，时长 {mins} 分钟...")
                    try:
                        wait_seconds = max(0, int(float(mins) * 60))
                    except (TypeError, ValueError):
                        self._log_p(f"等待时长无效 {mins!r}，退出")
                        return
                    for _ in range(wait_seconds):
                        if self._stop_flag:
                            self._log_p("⏹ 等待被中断")
                            return
                        time.sleep(1)
                    self._log_p(f"✅ 等待 {mins} 分钟结束")
                    idx += 1
                    continue

                full_task = dict(task)
                full_task["shop"] = self.shop

                try:
                    self._execute(full_task)
                except Exception as e:
                    self._log_p(f"启动任务失败 {e}，暂停")
                    self._set_status("paused")
                    self._pause_flag = True
                    continue

                fail = self._wait_task_done()
                if self._stop_flag:
                    self._log_p("任务组已终止")
                    return

                if fail:
                    self._log_p(f"任务 {idx+1} 失败，暂停（点【继续】重跑）")
                    self._set_status("paused")
                    self._pause_flag = True
                    continue

                self._log_p(f"✅ 任务 {idx+1} 完成")
                idx += 1

            self._log_p("🎉 所有任务已完成")
            final_status = "done"
            
        finally:
            # ★ 无论怎么退出，都必须把这个组的状态重置为空闲
            self._finish(final_status)

    def _wait_task_done(self, timeout_sec=7200):
        """等 state 出现→消失；返回 True 表示失败/被停止"""
        # 等出现
        appeared = False
        for _ in range(30):
            if self._stop_flag:
                return False
            if state_mod.get(self.shop) is not None:
                appeared = True
                break
            time.sleep(1)
        if not appeared:
            self._log_p(f"店铺 {self.shop} 任务未启动")
            return True

        # 等消失
        start = time.monotonic()
        timed_out = True
        while time.monotonic() - start < timeout_sec:
            if self._stop_flag:
                return False
            if state_mod.get(self.shop) is None:
                timed_out = False
                break
            time.sleep(2)
        if timed_out:
            st = state_mod.get(self.shop)
            if st is not None:
                st.should_exit = True
                st.is_paused = False
            self._log_p(f"等待任务结束超时（{timeout_sec}s），已请求终止任务")
            return True

        # 等结果写入
        result = ""
        for _ in range(10):
            result = _task_results.get(self.shop, "")
            if result:
                break
            time.sleep(0.5)

        self._log_p(f"结果 = {result or '(无)'}")

       # ★ 新增逻辑：如果结果里包含“停止”或“中断”，直接强杀
        if result and ("停止" in result or "中断" in result):
            self._log_p("⏹ 检测到任务被手动停止，整个任务组随之终止！")
            self._stop_flag = True   # 强行设置编排器的停止标志
            self._pause_flag = False # 确保不走暂停分支
            return False

        if not result:
            return True
            
        is_failure = _result_is_failure(result)
        if is_failure and not any(k in result for k in _FAIL_KEYWORDS):
            # 结果文案无法识别时按失败处理，宁可暂停等待人工确认，也不能误报成功。
            self._log_p(f"无法识别的任务结果，按失败处理: {result}")
        return is_failure
    
    def _finish(self, status="done"):
        self._running = False
        self._set_status(status)


class Orchestrator:
    """管理多个任务组"""

    def __init__(self, log_fn, execute_fn, on_status_change=None):
        self._log = log_fn
        self._execute = execute_fn
        self._on_status = on_status_change
        self.runners = {}   # {group_id: GroupRunner}

    def start_group(self, group):
        gid = group["id"]
        if gid in self.runners and self.runners[gid].is_running():
            return False
        shop = group.get("shop")
        # 同一店铺不允许同时被两个任务组操作，否则状态池和页面会被互相覆盖。
        if any(r.is_running() and r.shop == shop for r in self.runners.values()):
            self._log(f"[{group.get('name', gid)}] 店铺 [{shop}] 已有任务组在运行，不能重复启动")
            return False
        runner = GroupRunner(group, self._log, self._execute, self._on_status)
        self.runners[gid] = runner
        runner.start()
        return True

    def stop_group(self, group_id):
        r = self.runners.get(group_id)
        if r:
            r.stop()

    def resume_group(self, group_id):
        r = self.runners.get(group_id)
        if r:
            r.resume()

    def is_group_running(self, group_id):
        r = self.runners.get(group_id)
        return r.is_running() if r else False
