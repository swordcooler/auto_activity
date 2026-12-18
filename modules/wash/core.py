# -*- coding: utf-8 -*-
"""妙手洗货（纯 requests 版本；Playwright 仅用于登录取 cookie）"""

import time
import json
import requests
from datetime import datetime, timedelta

from common import state as state_mod
from common import callbacks as cb
from common import browser as browser_mod
from common.control import wait_if_paused


# ============================================================
# 常量
# ============================================================
MIAOSHOU_HOME = "https://v2-cpdd-sp.chengji-inc.com/design/poster/system"

API_USER_INFO = "https://v2-cpdd-sp.chengji-inc.com/api/v2/user/user/userInfo"
API_TASK_LIST = "https://v2-cpdd-sp.chengji-inc.com/api/v2/goods/goods_batch/getGoodsBatchTaskList"
API_TASK_GOODS = "https://v2-cpdd-sp.chengji-inc.com/api/v2/goods/goods_batch/searchTaskGoodsList"
API_SAVE_TASK = "https://v2-cpdd-sp.chengji-inc.com/api/v2/goods/goods_batch/saveBatchTask"

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

_step2_triggered = {}     # {shop_name: bool}
_shop_sessions = {}       # {shop_name: {"mall_id": str, "http": requests.Session}}


def log(shop_name, msg): cb.log(shop_name, msg)


# ============================================================
# 会话管理（供 GUI 调用）
# ============================================================
def trigger_step2(shop_name):
    _step2_triggered[shop_name] = True


def get_session(shop_name):
    return _shop_sessions.get(shop_name)


def close_session(shop_name):
    sess = _shop_sessions.pop(shop_name, None)
    if sess:
        try:
            sess["http"].close()
        except Exception:
            pass


def close_all_sessions():
    for name in list(_shop_sessions.keys()):
        close_session(name)


# ============================================================
# 登录
# ============================================================
def login_shop(shop_name, port):
    """
    连接 Edge，打开妙手页面。
    - 已登录：直接抓 cookie
    - 未登录：持续尝试点【免费试用】，并等登录态
    成功后抓 cookie 构造 requests.Session，并关闭 Playwright。
    返回 (ok, mall_id)
    """
    close_session(shop_name)

    p, browser, context, page = browser_mod.connect_edge(shop_name, port)
    if not p:
        return False, None

    try:
        log(shop_name, "→ 打开妙手页面...")
        page.goto(MIAOSHOU_HOME, wait_until="domcontentloaded", timeout=30000)
    except Exception as e:
        log(shop_name, f"❌ 打开妙手页面失败: {e}")
        browser_mod.close_edge(shop_name, p, page)
        return False, None

    page.wait_for_timeout(2000)

    mall_id = None
    clicked = False
    max_attempts = 60          # 60 × 2s = 120s

    log(shop_name, "→ 等待登录态（未登录会自动尝试点【免费试用】，如出现手动确认请在浏览器完成）...")
    for attempt in range(1, max_attempts + 1):
        # 1) 先探一次登录态
        mall_id = _probe_user_info(page)
        if mall_id:
            log(shop_name, f"✅ 登录成功（mallId={mall_id}，第 {attempt} 次确认）")
            break

        # 2) 未登录 → 若还没点过，就继续尝试点【免费试用】
        if not clicked:
            if _click_trial_button(shop_name, page):
                clicked = True
                log(shop_name, "  ✅ 已触发【免费试用】，等待跳转...")
                page.wait_for_timeout(3000)
                # 如果开了新标签页，切到最新页面
                try:
                    pages = context.pages
                    if pages and pages[-1] is not page:
                        old_page = page
                        page = pages[-1]
                        log(shop_name, "  → 已切换到新打开的页面")
                        page.wait_for_timeout(1500)
                        try:
                            old_page.close()
                        except Exception:
                            pass
                except Exception:
                    pass

        if attempt % 5 == 0:
            log(shop_name, f"  等待登录中... {attempt * 2}s")

        page.wait_for_timeout(2000)

    if not mall_id:
        log(shop_name, "❌ 120 秒内未获取到 mallId")
        browser_mod.close_edge(shop_name, p, page)
        return False, None

    # ---------- 抓 cookie（只取妙手域名的） ----------
    try:
        cookies_list = context.cookies([MIAOSHOU_HOME])
    except Exception as e:
        log(shop_name, f"⚠️ 读取 cookie 失败: {e}")
        cookies_list = []

    # ---------- 关闭 Playwright ----------
    browser_mod.close_edge(shop_name, p, page)

    # ---------- 构造 requests 会话 ----------
    http = requests.Session()
    for c in cookies_list:
        try:
            http.cookies.set(
                c["name"], c["value"],
                domain=c.get("domain", ""),
                path=c.get("path", "/"),
            )
        except Exception:
            pass

    http.headers.update({
        "User-Agent": DEFAULT_UA,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Referer": MIAOSHOU_HOME,
        "Origin": "https://v2-cpdd-sp.chengji-inc.com",
    })

    # ===== 预热连接（建立 TLS 连接池，忽略结果） =====
    log(shop_name, "→ 预热连接...")
    try:
        r = http.get(API_USER_INFO, timeout=30)
        if r.ok:
            log(shop_name, f"✅ 预热完成（HTTP {r.status_code}）")
        else:
            log(shop_name, f"⚠️ 预热 HTTP {r.status_code}")
    except Exception as e:
        log(shop_name, f"⚠️ 预热失败: {type(e).__name__}: {e}（后续请求会重试）")

    # ---------- 用 requests 软验证（失败不阻断） ----------
    _shop_sessions[shop_name] = {
        "mall_id": mall_id,
        "http": http,
    }
    log(shop_name, "✅ 登录完成，会话已保存")
    return True, mall_id

def _probe_user_info(page):
    """探一次 userInfo，拿到 mallId 就返回，否则 None。"""
    try:
        resp = page.request.get(API_USER_INFO, timeout=10000)
        if resp.ok:
            data = resp.json()
            if data.get("result") == "success" and data.get("mallId"):
                return data["mallId"]
    except Exception:
        pass
    return None


def _click_trial_button(shop_name, page):
    """尝试点击【免费试用】按钮，触发登录。返回是否点到了。"""
    candidates = [
        "button:has-text('免费试用')",
        "a:has-text('免费试用')",
        "text='免费试用'",
    ]
    for sel in candidates:
        try:
            loc = page.locator(sel)
            n = loc.count()
        except Exception:
            continue
        if n == 0:
            continue
        # 从后往前找可见的（主卡片的大按钮通常在后面）
        for i in range(n - 1, -1, -1):
            try:
                el = loc.nth(i)
                if not el.is_visible():
                    continue
                el.scroll_into_view_if_needed(timeout=2000)
                el.click(timeout=5000)
                log(shop_name, f"  ✅ 已点击【免费试用】（选择器: {sel}）")
                return True
            except Exception:
                continue
    return False

# ============================================================
# 任务列表（供 GUI 刷新按钮调用）
# ============================================================
def list_recent_success_tasks(shop_name):
    """拉取昨天 00:00 至今的成功任务。3 次重试。"""
    sess = get_session(shop_name)
    if not sess:
        return None, "未登录"

    http = sess["http"]
    last_err = None

    for attempt in range(1, 4):
        try:
            r = http.get(
                f"{API_TASK_LIST}?page=1&pageSize=100&batchType=sku",
                timeout=30,
            )
            if not r.ok:
                last_err = f"HTTP {r.status_code}"
                time.sleep(2)
                continue

            data = r.json()
            if data.get("result") != "success":
                last_err = f"接口返回失败: {data.get('errorMsg') or data.get('msg') or data.get('result')}"
                if attempt < 3:
                    log(shop_name, f"  [重试] 第 {attempt} 次失败（{last_err}），2 秒后再试...")
                    time.sleep(2)
                    continue
                return None, last_err
            task_list = data.get("taskList", []) or []

            yesterday_zero = (datetime.now() - timedelta(days=1)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )

            result = []
            for t in task_list:
                if t.get("status") != "finish":
                    continue
                gmt = t.get("gmtCreate", "") or ""
                if not gmt:
                    continue
                try:
                    dt = datetime.strptime(gmt[:19], "%Y-%m-%d %H:%M:%S")
                except Exception:
                    continue
                if dt < yesterday_zero:
                    continue
                task_id = str(t.get("batchTaskId", "")).strip()
                if not task_id:
                    continue
                success_cnt = t.get("successCount", "0")
                fail_cnt = t.get("failCount", "0")
                skip_cnt = t.get("skipCount", "0")
                label = f"{gmt}  成功{success_cnt}  失败{fail_cnt}  跳过{skip_cnt}"
                result.append({"task_id": task_id, "label": label})

            return result, None

        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
            if attempt < 3:
                log(shop_name, f"  [重试] 第 {attempt} 次失败（{type(e).__name__}），2 秒后再试...")
                time.sleep(2)
                continue

    return None, last_err
# ============================================================
# 主流程
# ============================================================
def run(shop_name, port, exclude_task_id=None, auto_two_steps=False, batch_type="全量"):
    st = state_mod.get(shop_name)
    if not st:
        return

    _step2_triggered[shop_name] = False
    st.waiting_step2 = False

    log(shop_name, f"===== [妙手洗货] 开始 [{shop_name}] =====")
    log(shop_name, f"  排除任务: {exclude_task_id or '无'}")
    log(shop_name, f"  自动两步: {'开' if auto_two_steps else '关'}")
    log(shop_name, f"  批次选择: {batch_type}")

    sess = get_session(shop_name)
    if not sess:
        log(shop_name, "❌ 未登录，请先点【登录】按钮")
        cb.notify_result(shop_name, "未登录")
        _finalize(shop_name)
        return

    http = sess["http"]
    mall_id = sess["mall_id"]
    log(shop_name, f"✅ 使用已登录会话（mallId={mall_id}）")

    try:
        # 处理排除
        del_goods_json = {}
        if exclude_task_id:
            log(shop_name, f"→ 拉取排除任务 [{exclude_task_id}] 的成功商品...")
            ids, complete, err = _fetch_task_success_goods_ids(shop_name, http, exclude_task_id)
            if not complete:
                log(shop_name, f"❌ 排除任务商品名单获取失败/不完整: {err or '未知原因'}")
                cb.notify_result(shop_name, "异常: 排除任务商品名单不完整，已中止洗货")
                return
            if ids:
                for gid in ids:
                    del_goods_json[gid] = gid
                log(shop_name, f"✅ 排除商品数: {len(del_goods_json)}")
            else:
                log(shop_name, "ℹ️ 排除任务没有成功商品")

        if st.should_exit:
            cb.notify_result(shop_name, "已停止")
            return

        # 指定商品范围
        if batch_type != "全量":
            from utils import get_product_ids_str_by_batch
            batch_ids_str = get_product_ids_str_by_batch(shop_name, batch_type)
            if not batch_ids_str:
                log(shop_name, f"❌ 批次[{batch_type}]没有商品ID，终止")
                cb.notify_result(shop_name, "异常: 批次无商品")
                return
            log(shop_name, f"✅ 启用[{batch_type}]，共 {len(batch_ids_str.split(','))} 个商品")
        else:
            # ★ 全量：抓"已打标"作为排除名单
            log(shop_name, "→ 全量模式：抓取已打标商品作为排除名单...")
            p, browser, context, page = browser_mod.connect_edge(shop_name, port)
            if not p:
                log(shop_name, "❌ 连接 Edge 失败，无法获取已打标商品")
                cb.notify_result(shop_name, "连接Edge失败")
                _finalize(shop_name)
                return
            try:
                from modules.offline.core import extract_unmarked_product_ids
                act_url = (
                    "https://mms.pinduoduo.com/act/enroll/promotionEnroll"
                    "?theme_activity_id=10141&SourceType=PROMO-Theme&SceneType=Theme"
                )
                marked_ids = extract_unmarked_product_ids(
                    shop_name, page, act_url,
                    require_enroll_link=False,
                    limit=None,
                    status_filter="已打标",
                    raise_on_error=True,
                )
            except Exception as e:
                log(shop_name, f"❌ 获取已打标排除名单失败: {type(e).__name__}: {e}")
                cb.notify_result(shop_name, "异常: 获取已打标排除名单失败，已中止洗货")
                return
            finally:
                browser_mod.close_edge(shop_name, p, page)

            if not marked_ids:
                log(shop_name, "⚠️ 未抓到已打标商品，将不排除任何商品（按全店）")
            else:
                for gid in marked_ids:
                    del_goods_json[gid] = gid
                log(shop_name, f"✅ 已打标排除数: {len(marked_ids)}")

            batch_ids_str = None
            log(shop_name, "✅ 全量模式：不传商品ID，按店铺全量处理（带排除名单）")

        if st.should_exit:
            cb.notify_result(shop_name, "已停止")
            return

        # ========== 第 1 步 ==========
        log(shop_name, "\n========== 第 1 步清洗 ==========")
        cb.notify_phase(shop_name, "第1步清洗", 0, 0)
        ok1, finish1 = _run_one_step_chunks(shop_name, http, mall_id, del_goods_json, step=1, batch_ids_str=batch_ids_str)
        if not ok1:
            log(shop_name, "❌ 第 1 步执行失败" if not st.should_exit else "⏹ 第 1 步已停止")
            cb.notify_phase(shop_name, "-", 0, 0)
            cb.notify_result(shop_name, "已停止" if st.should_exit else "第1步失败")
            return

        st.waiting_step2 = True
        cb.notify_waiting_step2(shop_name, True)

        if auto_two_steps:
            log(shop_name, "▶ 自动两步开 → 进入第 2 步")
        else:
            log(shop_name, "⏸ 自动两步关 → 停下等用户点【二次清洗】")
            cb.notify_phase(shop_name, "等待二次清洗", 0, 0)
            while not _step2_triggered.get(shop_name) and not st.should_exit:
                time.sleep(0.5)
            if st.should_exit:
                cb.notify_phase(shop_name, "-", 0, 0)
                cb.notify_result(shop_name, "已停止")
                return
            log(shop_name, "▶ 用户已触发二次清洗")

        # ========== 第 2 步 ==========
        st.waiting_step2 = False
        cb.notify_waiting_step2(shop_name, False)
        _step2_triggered[shop_name] = False

        if st.should_exit:
            cb.notify_phase(shop_name, "-", 0, 0)
            cb.notify_result(shop_name, "已停止")
            return

        log(shop_name, "\n========== 第 2 步清洗 ==========")
        cb.notify_phase(shop_name, "第2步清洗", 0, 0)
        ok2, _ = _run_one_step_chunks(shop_name, http, mall_id, del_goods_json, step=2, batch_ids_str=batch_ids_str)

        cb.notify_phase(shop_name, "-", 0, 0)
        if not ok2:
            if st.should_exit:
                log(shop_name, "⏹ 第 2 步已停止")
                cb.notify_result(shop_name, "已停止")
            else:
                log(shop_name, "⚠️ 第 2 步执行失败")
                cb.notify_result(shop_name, "第2步失败")
        else:
            log(shop_name, "✅ 第 2 步清洗完成")
            cb.notify_result(shop_name, "清洗完成")

    except Exception as e:
        import traceback
        log(shop_name, f"❌ 洗货发生致命异常: {e}")
        log(shop_name, traceback.format_exc())
        cb.notify_result(shop_name, "异常中断")
    finally:
        _finalize(shop_name)

def _run_one_step_chunks(shop_name, http, mall_id, del_goods_json, step, batch_ids_str=None):
    """
    单步执行：
    - batch_ids_str 为 None → 全量，一次提交；
    - 否则直接作为 goodsIds 提交。
    返回 (ok, normal_finish)
    """
    st = state_mod.get(shop_name)
    if not st:
        return False, False
    if st.should_exit:
        return False, False

    prev_task_id = _get_latest_task_id(http)
    log(shop_name, f"  提交前最新任务: {prev_task_id}")

    log(shop_name, f"  → 提交第 {step} 步任务...")
    if st.should_exit:
        return False, False
    if not _submit_wash_task(shop_name, http, mall_id, del_goods_json, step, batch_ids_str):
        return False, False

    new_task_id = None
    for _ in range(25):
        if st.should_exit:
            return False, False
        time.sleep(2)
        cur = _get_latest_task_id(http)
        if cur and cur != prev_task_id:
            new_task_id = cur
            break

    if not new_task_id:
        log(shop_name, "  ❌ 50 秒内未检测到新任务 ID")
        return False, False

    log(shop_name, f"  ✅ 新任务 ID: {new_task_id}")

    normal_finish = _poll_wait_check(shop_name, http, new_task_id, max_minutes=20)
    # 轮询超时或任务被停止时，底层任务尚未完成，绝不能把 ok 当作成功。
    return normal_finish, normal_finish

def _poll_wait_check(shop_name, http, task_id, max_minutes=20):
    st = state_mod.get(shop_name)
    if not st:
        return False

    seen_positive = False
    total_seconds = 0
    max_seconds = max_minutes * 60
    iteration = 0

    while total_seconds < max_seconds:
        if st.should_exit:
            return False
        if wait_if_paused(shop_name):
            return False

        # 拆成 1 秒，方便停止按钮尽快响应
        for _ in range(10):
            if st.should_exit:
                return False
            time.sleep(1)
        total_seconds += 10
        iteration += 1

        cnt = _get_wait_check_count(http, task_id)
        if cnt >= 0:
            st.remain_count = cnt
            cb.notify_remain(shop_name, cnt)
        else:
            cnt = -1

        succ = _get_task_success_count(http, task_id)
        if succ >= 0:
            st.total_success = succ
            cb.notify_success(shop_name, succ)

        log(shop_name,
            f"  [第{iteration}次] wait_check={cnt} 成功={succ}（{total_seconds}s）")

        if cnt < 0:
            continue

        # 只要观测到一次正数，就记下来（不限前 6 次）
        if cnt > 0:
            seen_positive = True

        # 前 6 次（60 秒）只观察、不判定，避免任务刚提交时的抖动
        if iteration <= 6:
            continue

        # 看到过正数、现在归零 → 完成
        if seen_positive and cnt == 0:
            log(shop_name, "  ✅ wait_check 归零，任务完成")
            return True

        # 兜底：wait_check 一直没捕捉到正数（任务太快），
        #      但成功数已经 > 0 → 判定完成
        if not seen_positive and cnt == 0 and succ > 0:
            log(shop_name, f"  ✅ wait_check 一直为 0 但成功数={succ} → 判定完成")
            return True

    log(shop_name, f"  ⚠️ wait_check 超过 {max_minutes} 分钟仍未归零")
    return False

def _submit_wash_task(shop_name, http, mall_id, del_goods_json, step, batch_ids_str=None):
    del_json_str = json.dumps(del_goods_json, ensure_ascii=False) if del_goods_json else "{}"

    payload = {
        "authMallIds": str(mall_id),
        "skuNameSetSkuNameRange": "allSkuName",
        "editSkuSpecType[0]": "3",
        "skuEditType": "onlySkuName",
        "editSkuJson": "{}",
        "delGoodsJson": del_json_str,
        "curAuthMallId": str(mall_id),
        "batchType": "sku",
    }

    if batch_ids_str:
        payload["chooseType"] = "goodsIds"
        payload["inputGoodsIds"] = batch_ids_str
    else:
        payload["title[type]"] = "existOneKeyword"
        payload["title[value]"] = ""
        payload["outerGoodsId"] = ""
        payload["itemNum[type]"] = "accurate"
        payload["itemNum[value]"] = ""
        payload["outSkuSnSearchType"] = "accurate"
        payload["skuNameSearchType"] = "accurate"
        payload["pageSize"] = "20"
        payload["chooseType"] = "range"
        payload["outerGoodsIdSearchType"] = "accurate"

    if step == 1:
        payload["contentType"] = "multiContentType"
        payload["multiContentTypeConditions[0][contentType]"] = "filterSkuSpecName"
        payload["multiContentTypeConditions[0][inputFilter]"] = "【正品】"
        payload["multiContentTypeConditions[1][contentType]"] = "addSkuSpecName"
        payload["multiContentTypeConditions[1][inputPrefix]"] = ""
        payload["multiContentTypeConditions[1][inputSuffix]"] = "【正品】"
    else:
        payload["contentType"] = "filterSkuSpecName"
        payload["inputFilter"] = "【正品】"

    try:
        r = http.post(
            API_SAVE_TASK,
            data=payload,
            timeout=30,
        )
        if not r.ok:
            log(shop_name, f"  ⚠️ 提交失败: HTTP {r.status_code} - {r.text[:100]}")
            return False
        data = r.json()
        if data.get("result") == "success":
            return True
        log(shop_name, f"  ⚠️ 提交失败: {data}")
        return False
    except Exception as e:
        log(shop_name, f"  ⚠️ 提交异常: {e}")
        return False

# ============================================================
# 接口封装
# ============================================================
def _get_latest_task_id(http):
    try:
        r = http.get(
            f"{API_TASK_LIST}?page=1&pageSize=1&batchType=sku",
            timeout=15,
        )
        if not r.ok:
            return None
        data = r.json()
        if data.get("result") != "success":
            return None
        tasks = data.get("taskList", [])
        if not isinstance(tasks, list):
            return None
        if tasks:
            return str(tasks[0].get("batchTaskId", "")).strip()
    except Exception:
        pass
    return None


def _fetch_task_success_goods_ids(shop_name, http, task_id):
    """拉取任务成功商品；返回 (ids, complete, error)。任何分页失败都不能视作完整名单。"""
    all_ids = []
    seen = set()
    page_no = 1
    page_size = 100
    max_pages = 50

    while page_no <= max_pages:
        try:
            r = http.get(
                f"{API_TASK_GOODS}?optFilterModifyStatus=success"
                f"&optFilterType=byGoodsId"
                f"&taskId={task_id}"
                f"&batchType=sku"
                f"&page={page_no}&pageSize={page_size}",
                timeout=20,
            )
            if not r.ok:
                return all_ids, False, f"第 {page_no} 页 HTTP {r.status_code}"
            data = r.json()
            if data.get("result") != "success":
                return all_ids, False, f"第 {page_no} 页接口返回失败"
            if "total" not in data:
                return all_ids, False, f"第 {page_no} 页缺少 total"
            goods_list = data.get("goodsList", []) or []
            for g in goods_list:
                gid = str(g.get("goodsId", "")).strip()
                if gid and gid not in seen:
                    seen.add(gid)
                    all_ids.append(gid)

            total = int(data.get("total", 0))
            if len(all_ids) >= total:
                return all_ids, True, None
            if not goods_list:
                return all_ids, False, f"第 {page_no} 页为空，但仅拿到 {len(all_ids)}/{total} 个"
            page_no += 1
        except Exception as e:
            log(shop_name, f"  ⚠️ 拉取商品异常: {e}")
            return all_ids, False, f"第 {page_no} 页异常: {type(e).__name__}: {e}"

    return all_ids, False, f"超过最大分页限制 {max_pages} 页"


def _get_task_success_goods_ids(shop_name, http, task_id):
    """兼容旧调用方：返回已取得的商品 ID 列表。"""
    ids, _complete, _error = _fetch_task_success_goods_ids(shop_name, http, task_id)
    return ids


def _get_wait_check_count(http, task_id):
    try:
        r = http.get(
            f"{API_TASK_GOODS}?optFilterModifyStatus=wait_check"
            f"&optFilterType=byGoodsId"
            f"&taskId={task_id}"
            f"&batchType=sku"
            f"&page=1&pageSize=1",
            timeout=15,
        )
        if not r.ok:
            return -1
        data = r.json()
        if data.get("result") != "success" or "total" not in data:
            return -1
        return int(data.get("total", 0))
    except Exception:
        return -1


def _get_task_success_count(http, task_id):
    try:
        r = http.get(
            f"{API_TASK_GOODS}?optFilterModifyStatus=success"
            f"&optFilterType=byGoodsId"
            f"&taskId={task_id}"
            f"&batchType=sku"
            f"&page=1&pageSize=1",
            timeout=15,
        )
        if not r.ok:
            return -1
        data = r.json()
        if data.get("result") != "success" or "total" not in data:
            return -1
        return int(data.get("total", 0))
    except Exception:
        return -1



def _finalize(shop_name):
    log(shop_name, f"🏁 店铺 [{shop_name}] 结束")
    _step2_triggered.pop(shop_name, None)
    state_mod.remove(shop_name)
    cb.notify_finished(shop_name)
