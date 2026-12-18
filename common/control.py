# -*- coding: utf-8 -*-
import time
from common import state as state_mod
from common import callbacks as cb


def pause_shop(shop_name):
    st = state_mod.get(shop_name)
    if st: st.is_paused = True


def resume_shop(shop_name):
    st = state_mod.get(shop_name)
    if st: st.is_paused = False


def stop_shop(shop_name):
    st = state_mod.get(shop_name)
    if st:
        st.should_exit = True
        st.is_paused = False


def skip_activity(shop_name):
    st = state_mod.get(shop_name)
    if st:
        st.skip_next = True
        st.is_paused = False


def wait_if_paused(shop_name):
    """阻塞到恢复为止；返回 True 表示任务已被停止或其状态已失效，调用方必须立即退出。"""
    st = state_mod.get(shop_name)
    if not st:
        return True
    if st.is_paused:
        cb.log(shop_name, "⏸ 已暂停")
        while st.is_paused and not st.should_exit:
            time.sleep(0.5)
        if st.should_exit or state_mod.get(shop_name) is not st:
            return True
        cb.log(shop_name, "▶ 已恢复")
    return bool(st.should_exit or state_mod.get(shop_name) is not st)
