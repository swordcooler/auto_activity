# -*- coding: utf-8 -*-
"""GUI 回调注册与分发（按 shop_name 分发）"""

import time as _time

_log_cb = None
_success_cb = None
_remain_cb = None
_activity_cb = None
_finished_cb = None
_phase_cb = None
_result_cb = None
_waiting_step2_cb = None

def register(log=None, success=None, remain=None, activity=None,
             finished=None, phase=None, result=None, waiting_step2=None):
    global _log_cb, _success_cb, _remain_cb, _activity_cb, _finished_cb
    global _phase_cb, _result_cb, _waiting_step2_cb
    _log_cb = log
    _success_cb = success
    _remain_cb = remain
    _activity_cb = activity
    _finished_cb = finished
    _phase_cb = phase
    _result_cb = result
    _waiting_step2_cb = waiting_step2

def notify_waiting_step2(shop_name, waiting):
    if _waiting_step2_cb:
        try: _waiting_step2_cb(shop_name, waiting)
        except Exception: pass

def notify_result(shop_name, result_text):
    if _result_cb:
        try: _result_cb(shop_name, result_text)
        except Exception: pass

def log(shop_name, msg):
    ts = _time.strftime("%H:%M:%S")
    full = f"[{ts}] {msg}"
    print(f"[{shop_name}] {full}")
    if _log_cb:
        try:
            _log_cb(shop_name, full)
        except Exception:
            pass

def notify_success(shop_name, total):
    if _success_cb:
        try: _success_cb(shop_name, total)
        except Exception: pass


def notify_remain(shop_name, remain):
    if _remain_cb:
        try: _remain_cb(shop_name, remain)
        except Exception: pass


def notify_activity(shop_name, act_id, status):
    if _activity_cb:
        try: _activity_cb(shop_name, act_id, status)
        except Exception: pass


def notify_finished(shop_name):
    if _finished_cb:
        try: _finished_cb(shop_name)
        except Exception: pass


def notify_phase(shop_name, phase_name, current, total):
    if _phase_cb:
        try: _phase_cb(shop_name, phase_name, current, total)
        except Exception: pass