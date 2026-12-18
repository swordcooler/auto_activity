# -*- coding: utf-8 -*-
"""全局店铺状态池（同一店铺全局互斥）"""

import threading


class ShopState:
    def __init__(self, shop_name, task_type):
        self.shop_name = shop_name
        self.task_type = task_type          # "online" / "offline" / "price"
        self.is_paused = False
        self.should_exit = False
        self.total_success = 0
        self.remain_count = 0
        self.skip_next = False
        self.current_activity = None
        self.activity_status = {}           # 仅 online 使用
        self.waiting_step2 = False   # ★ 妙手洗货：等待用户点二次清洗

_states = {}
_lock = threading.Lock()


def get(shop_name):
    with _lock:
        return _states.get(shop_name)


def create(shop_name, task_type, activity_ids=None):
    with _lock:
        st = ShopState(shop_name, task_type)
        if activity_ids:
            for act in activity_ids:
                st.activity_status[act] = "pending"
        _states[shop_name] = st
        return st


def remove(shop_name):
    with _lock:
        _states.pop(shop_name, None)


def count_active():
    with _lock:
        return len(_states)