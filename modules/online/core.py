# -*- coding: utf-8 -*-
"""
活动上线 - V1/V2 核心逻辑
"""

import json
import re

from common import state as state_mod
from common import callbacks as cb
from common import browser as browser_mod


# ============================================================
# 常量
# ============================================================
ACTIVITY_URL_TEMPLATE = (
    "https://mms.pinduoduo.com/act/choose_goods/v2"
    "?id={act_id}&SourceType=PROMO-SuggestCard&SceneType=PROMO-SuggestCard"
)

ACTIVITY_URL_V2_TEMPLATE = (
    "https://mms.pinduoduo.com/act/goods_price/confirm"
    "?activityId={act_id}&activityType=27&from=all&module=promotion"
    "&SourceType=PROMO-OwnHome&SceneType=ActivityCard"
)

SEL_SEARCH_INPUT      = "input[placeholder*='输入商品名称或ID搜索商品'], input[placeholder*='商品ID']"
SEL_MODAL             = ".MDL_outerWrapper_5-183-0, .ant-modal, div[class*='modal']"
SEL_MODAL_INPUT       = "input[type='text']:visible"
SEL_QUERY_BTN         = "div[class*='IPT_suffixCell'] a"
SEL_LOAD_MORE         = "span:has-text('点击加载更多'):visible"
SEL_CONFIRM_IN_MODAL  = "button:has-text('确认'), div[class*='BTN_primary']:has-text('确认')"
SEL_CONFIRM_SELECTION = "button:has-text('确认选择'), div[class*='BTN_primary']:has-text('确认选择')"
SEL_CONFIRM_SUBMIT    = "button:has-text('确认选择'), button:has-text('确认提交')"
SEL_SORT_INPUT        = "input[data-testid='beast-core-select-htmlInput']"

PRICE_THRESHOLD_YUAN = 147.0
DISCOUNT_THRESHOLD   = 9.0
REMAIN_THRESHOLD     = 5

CAPTURE_THRESHOLDS = {
    "V1": {"b_divisor": 2.0, "c_threshold": 40},
    "V2": {"b_divisor": 2.5, "c_threshold": 30},
}

MAX_OUTER_LOOPS   = 100
MAX_LOAD_MORE     = 100
MAX_REFRESH_LOOPS = 50
MAX_SCROLL_ROUNDS = 200
MAX_SUBMIT_LOOPS  = 50


# ============================================================
# 快捷访问
# ============================================================
def log(shop_name, msg):       cb.log(shop_name, msg)
def notify_success(s, t):      cb.notify_success(s, t)
def notify_remain(s, r):       cb.notify_remain(s, r)
def notify_activity(s, a, st): cb.notify_activity(s, a, st)
def notify_phase(s, p, c, t):  cb.notify_phase(s, p, c, t)

get_shop_state = state_mod.get
connect_edge   = browser_mod.connect_edge

# wait_if_paused 从 control 引入
from common.control import wait_if_paused as _wait_if_paused
def wait_if_paused(shop_name):
    return _wait_if_paused(shop_name)


# ============================================================
# 通用：等待响应稳定
# ============================================================
def _wait_response_stable(page, response_body_list, st, max_seconds=15):
    """
    等响应稳定。
    规则：
      1. 至少要等到 min_expected 个响应（默认 5 个）后才开始判断稳定
      2. 连续 3 秒无新增才算稳定
      3. 最多等 max_seconds 秒
    """
    MIN_EXPECTED = 5        # 最少要几个响应才认为"抓够了"
    IDLE_STABLE  = 3        # 连续多少秒无新增算稳定

    stable_seconds = 0
    last_count = len(response_body_list)
    for _ in range(max_seconds):
        if st.should_exit or st.skip_next:
            break
        page.wait_for_timeout(1000)
        cur = len(response_body_list)

        # 未达到最小数量 → 必须继续等，不算稳定
        if cur < MIN_EXPECTED:
            stable_seconds = 0
            last_count = cur
            continue

        if cur == last_count:
            stable_seconds += 1
            if stable_seconds >= IDLE_STABLE:
                break
        else:
            stable_seconds = 0
            last_count = cur


def _judge_capture_result(shop_name, response_body_list, stop_num, version="V1"):
    target_ids, target_ids_original = [], []
    seen = set()
    parsed_responses = 0
    for resp in response_body_list:
        try:
            data = json.loads(resp["body"])
            result = data.get('result')
            if not isinstance(result, dict):
                continue
            vos = result.get('enroll_goods_rule_vos')
            if not isinstance(vos, list):
                continue
            parsed_responses += 1
            for goods in vos:
                gid = str(goods.get('goods_id', '')).strip()
                if not gid or gid in seen:
                    continue
                sku_list = (
                    (goods.get('enroll_rule_param', {}) or {})
                    .get('enroll_goods_big_sale_price', {})
                    .get('sku_info_list', [])
                ) or []
                if not sku_list:
                    continue
                sku = sku_list[0]
                pf = sku.get('filling_sku_price')
                cf = sku.get('current_price')
                if pf is None and cf is None:
                    continue
                seen.add(gid)
                if pf is not None and (pf / 100.0) > PRICE_THRESHOLD_YUAN:
                    target_ids.append(gid)
                if cf is not None and (cf / 100.0) > PRICE_THRESHOLD_YUAN:
                    target_ids_original.append(gid)
        except Exception:
            continue

    log(shop_name, f"  响应 {len(response_body_list)}（有效 {parsed_responses}） | 高价 {len(target_ids)} | 高原 {len(target_ids_original)}")

    # 没有任何结构有效的业务响应时，不能把“0 个商品”当成条件 A 达标。
    if parsed_responses == 0:
        log(shop_name, "  ❌ 未解析到有效商品数据，采集结果记为失败")
        return "fail", 0

    conf = CAPTURE_THRESHOLDS.get(version, CAPTURE_THRESHOLDS["V1"])
    b_divisor = conf["b_divisor"]
    c_threshold = conf["c_threshold"]

    if len(target_ids_original) <= stop_num:
        log(shop_name, f"  ✅ 条件A：高原 {len(target_ids_original)} <= stop_num {stop_num}")
        return "skip", len(target_ids)

    b_threshold = len(target_ids_original) / b_divisor
    if len(target_ids) >= b_threshold:
        log(shop_name, f"  ✅ 条件B：高价 {len(target_ids)} >= 高原/{b_divisor} ({b_threshold:.1f})")
        return "checkout", len(target_ids)

    if len(target_ids) >= c_threshold:
        log(shop_name, f"  ✅ 条件C：高价 {len(target_ids)} >= {c_threshold}")
        return "checkout", len(target_ids)

    return None, len(target_ids)
# ============================================================
# 打开活动页
# ============================================================
def open_activity_page(shop_name, page, act_id):
    """
    V1：打开活动选择页，并清空上一个活动残留的勾选
    """
    url = ACTIVITY_URL_TEMPLATE.format(act_id=act_id)
    log(shop_name, f"→ 打开活动页 [{act_id}]")
    try:
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
    except Exception as e:
        log(shop_name, f"❌ 打开活动页失败: {e}")
        return False

    # 清空残留勾选（首次进入无按钮，静默跳过）
    clear_attempted = False
    clear_ok = True
    try:
        btn = page.locator("span:has-text('清空')").last
        if btn.count() > 0 and btn.is_visible():
            clear_attempted = True
            clear_ok = False
            bbox = btn.bounding_box()
            if bbox:
                page.mouse.click(bbox['x'] + bbox['width']/2, bbox['y'] + bbox['height']/2)
                log(shop_name, "→ 已点击【清空】，等待确认弹窗")

                # 等"确认"按钮出现（text='确认' 精确匹配，不会命中"确认选择"）
                try:
                    page.wait_for_selector(
                        "span:text-is('确认')",
                        timeout=3000,
                        state="visible"
                    )
                except Exception:
                    log(shop_name, "  ⚠️ 3 秒内未出现【确认】按钮")

                # 点击"确认"
                confirm_btn = page.locator("span:text-is('确认')").last
                if confirm_btn.count() > 0 and confirm_btn.is_visible():
                    cbox = confirm_btn.bounding_box()
                    if cbox:
                        page.mouse.click(cbox['x'] + cbox['width']/2, cbox['y'] + cbox['height']/2)
                        log(shop_name, "✅ 已确认清空")
                        clear_ok = True

                        # 等确认弹窗消失，避免和搜索弹窗重叠
                        try:
                            page.wait_for_selector(
                                "span:text-is('确认')",
                                timeout=3000,
                                state="detached"
                            )
                        except Exception:
                            page.wait_for_timeout(1000)
                        page.wait_for_timeout(500)
                else:
                    log(shop_name, "  ⚠️ 未找到【确认】按钮")
                    try:
                        page.keyboard.press("Escape")
                        page.wait_for_timeout(500)
                    except Exception:
                        pass
    except Exception as e:
        log(shop_name, f"  ⚠️ 清空流程异常: {e}")
        if clear_attempted:
            clear_ok = False

    if not clear_ok:
        log(shop_name, "❌ 清空残留勾选未完成，终止本轮以避免基于脏状态全选")
    return clear_ok


def open_activity_page_v2(shop_name, page, act_id):
    url = ACTIVITY_URL_V2_TEMPLATE.format(act_id=act_id)
    log(shop_name, f"→ 打开报名页 [{act_id}]")
    try:
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        return True
    except Exception as e:
        log(shop_name, f"❌ 打开报名页失败: {e}")
        return False


# ============================================================
# 搜索商品
# ============================================================
def search_products(shop_name, page, product_ids_str):
    try:
        search_input = page.locator(SEL_SEARCH_INPUT).first
        search_input.click()
        page.wait_for_timeout(1500)

        modal = page.locator(SEL_MODAL).last
        modal_input = modal.locator(SEL_MODAL_INPUT).first
        modal_input.fill("")
        modal_input.fill(product_ids_str)
        page.wait_for_timeout(500)

        query_btn = modal.locator(SEL_QUERY_BTN).first
        if query_btn.count() > 0:
            query_btn.click()
        else:
            modal.locator("button:has-text('查'), div:has-text('查')").last.click()

        log(shop_name, f"✅ 已搜索 {len(product_ids_str.split(','))} 个商品ID")
        page.wait_for_timeout(3000)
        return True
    except Exception as e:
        log(shop_name, f"❌ 搜索商品失败: {e}")
        return False


# ============================================================
# 加载更多
# ============================================================
def load_more_until_done(shop_name, page, modal):
    count = 0
    while count < MAX_LOAD_MORE:
        st = get_shop_state(shop_name)
        if not st or st.should_exit or st.skip_next:
            break
        if wait_if_paused(shop_name):
            break

        try:
            box = modal.bounding_box()
            if box:
                page.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
                page.mouse.wheel(0, 1500)
                page.wait_for_timeout(1000)
        except Exception:
            pass

        more_btn = modal.locator(SEL_LOAD_MORE).last
        if more_btn.count() > 0:
            try:
                more_btn.click(timeout=3000)
                count += 1
                page.wait_for_timeout(2000)
            except Exception:
                break
        else:
            break
    log(shop_name, f"✅ 加载完成（共点击 {count} 次）")
    return count


# ============================================================
# 全选 + 确认
# ============================================================
def select_all_and_confirm(shop_name, page, modal):
    """V1：全选 -> 弹窗确认 -> 主页面确认选择"""
    try:
        first_th = modal.locator("thead th").first
        if first_th.count() > 0:
            th_box = first_th.bounding_box()
            if th_box:
                page.mouse.click(th_box['x'] + 20, th_box['y'] + th_box['height'] / 2)
                page.wait_for_timeout(1000)
    except Exception as e:
        log(shop_name, f"⚠️ 全选失败: {e}")

    if wait_if_paused(shop_name):
        return False

    try:
        confirm_btn = modal.locator(SEL_CONFIRM_IN_MODAL).last
        if confirm_btn.count() > 0:
            confirm_btn.click()
            try:
                modal.wait_for(state="hidden", timeout=5000)
            except Exception:
                pass
    except Exception as e:
        log(shop_name, f"❌ 弹窗确认失败: {e}")
        return False

    page.wait_for_timeout(2000)
    try:
        next_btn = page.locator(SEL_CONFIRM_SELECTION).last
        if next_btn.count() > 0:
            next_btn.click()
            log(shop_name, "✅ 已点击【确认选择】")
            page.wait_for_timeout(5000)
            return True
        log(shop_name, "❌ 找不到【确认选择】按钮")
        return False
    except Exception as e:
        log(shop_name, f"❌ 点击【确认选择】失败: {e}")
        return False


def select_all_and_confirm_v2(shop_name, page, modal):
    """V2：全选 -> 弹窗确认（不跳转）"""
    try:
        first_th = modal.locator("thead th").first
        if first_th.count() > 0:
            th_box = first_th.bounding_box()
            if th_box:
                page.mouse.click(th_box['x'] + 20, th_box['y'] + th_box['height'] / 2)
                page.wait_for_timeout(1000)
    except Exception as e:
        log(shop_name, f"⚠️ V2 全选失败: {e}")

    if wait_if_paused(shop_name):
        return False

    try:
        confirm_btn = modal.locator(SEL_CONFIRM_IN_MODAL).last
        if confirm_btn.count() > 0:
            confirm_btn.click()
            try:
                modal.wait_for(state="hidden", timeout=5000)
            except Exception:
                pass
            try:
                if modal.is_visible():
                    log(shop_name, "❌ V2 确认弹窗未关闭，本轮失败")
                    return False
            except Exception:
                pass
            log(shop_name, "✅ V2 已确认弹窗")
            page.wait_for_timeout(2000)
            return True
    except Exception as e:
        log(shop_name, f"❌ V2 弹窗确认失败: {e}")
    return False


# ============================================================
# 刷新抓包循环
# ============================================================
def refresh_and_capture(shop_name, page, context, act_id, stop_num):
    st = get_shop_state(shop_name)
    if not st:
        return "fail", 0

    try:
        page.wait_for_selector(SEL_CONFIRM_SUBMIT, timeout=15000, state="visible")
    except Exception:
        pass

    response_body_list = []

    def handle_response(response):
        if "rule_suggest_price" in response.url.lower():
            try:
                if response.status != 200:
                    return
                text = response.text()
                if not text.strip():
                    return
                json.loads(text)
                response_body_list.append({"body": text})
            except Exception:
                pass

    context.on("response", handle_response)

    final_result = "fail"
    final_count = 0
    try:
        for loop_index in range(1, MAX_REFRESH_LOOPS + 1):
            if st.should_exit or st.skip_next:
                break
            if wait_if_paused(shop_name):
                break

            notify_phase(shop_name, "采集阶段", loop_index, MAX_REFRESH_LOOPS)
            response_body_list.clear()

            try:
                page.goto(page.url, wait_until="domcontentloaded")
            except Exception:
                continue

            for _ in range(15):
                if st.should_exit or st.skip_next:
                    break
                if len(response_body_list) > 0:
                    break
                page.wait_for_timeout(1000)

            if len(response_body_list) == 0:
                continue

            _wait_response_stable(page, response_body_list, st)

            result, high_count = _judge_capture_result(shop_name, response_body_list, stop_num, version="V1")
            if result:
                final_result = result
                final_count = high_count
                break
    finally:
        try:
            context.remove_listener("response", handle_response)
        except Exception:
            pass

    return final_result, final_count
def refresh_and_capture_v2(shop_name, page, context, act_id, product_ids_str, stop_num):
    st = get_shop_state(shop_name)
    if not st:
        return "fail", 0

    response_body_list = []

    def handle_response(response):
        if "rule_suggest_price" in response.url.lower():
            try:
                if response.status != 200:
                    return
                text = response.text()
                if not text.strip():
                    return
                json.loads(text)
                response_body_list.append({"body": text})
            except Exception:
                pass

    context.on("response", handle_response)

    final_result = "fail"
    final_count = 0

    try:
        for loop_index in range(1, MAX_REFRESH_LOOPS + 1):
            if st.should_exit or st.skip_next:
                break
            if wait_if_paused(shop_name):
                break

            notify_phase(shop_name, "采集阶段", loop_index, MAX_REFRESH_LOOPS)
            response_body_list.clear()

            try:
                if loop_index == 1:
                    url = ACTIVITY_URL_V2_TEMPLATE.format(act_id=act_id)
                    log(shop_name, f"→ 打开报名页 [{act_id}]")
                    page.goto(url, wait_until="domcontentloaded")
                else:
                    page.goto(page.url, wait_until="domcontentloaded")
            except Exception:
                continue
            page.wait_for_timeout(3000)
            _wait_response_stable(page, response_body_list, st)
            if st.should_exit or st.skip_next:
                break
            initial_count = len(response_body_list)
            # 首屏响应并非按当前批次搜索得到，不能混入后面的搜索判定。
            response_body_list.clear()
            log(shop_name, f"  页面加载后已捕获 {initial_count} 个响应（首屏仅用于等待加载，不参与批次判定）")

            if not search_products(shop_name, page, product_ids_str):
                continue
            if st.should_exit or st.skip_next:
                break

            modal = page.locator(SEL_MODAL).last
            load_more_until_done(shop_name, page, modal)
            if st.should_exit or st.skip_next:
                break

            if not select_all_and_confirm_v2(shop_name, page, modal):
                continue
            if st.should_exit or st.skip_next:
                break

            _wait_response_stable(page, response_body_list, st)
            log(shop_name, f"  搜索后共捕获 {len(response_body_list)} 个响应")

            result, high_count = _judge_capture_result(shop_name, response_body_list, stop_num, version="V2")
            if result:
                final_result = result
                final_count = high_count
                break
    finally:
        try:
            context.remove_listener("response", handle_response)
        except Exception:
            pass

    return final_result, final_count
# ============================================================
# 取消全选 / 排序 / 勾选
# ============================================================
def cancel_select_all(shop_name, page):
    """
    彻底取消全选（只看 tbody 里的商品行复选框）
    """
    log(shop_name, "取消全选...")

    for attempt in range(1, 4):
        try:
            # 1. 点表头复选框
            state = page.evaluate("""
                () => {
                    const thead = document.querySelector('thead');
                    if (!thead) return 'no_thead';
                    const wrappers = thead.querySelectorAll('.CBX_outerWrapper_5-183-0');
                    for (const w of wrappers) {
                        const inp = w.querySelector("input[type='checkbox']");
                        if (inp && inp.checked) {
                            w.click();
                            return 'clicked_header';
                        }
                    }
                    const inputs = thead.querySelectorAll("input[type='checkbox']");
                    for (const inp of inputs) {
                        if (inp.checked) {
                            inp.click();
                            return 'clicked_header_input';
                        }
                    }
                    return 'header_ok';
                }
            """)
            log(shop_name, f"  [诊断] 第 {attempt} 轮 - 表头: {state}")
            page.wait_for_timeout(800)

            # 2. 逐行扫一遍
            unchecked = page.evaluate("""
                () => {
                    let n = 0;
                    document.querySelectorAll("tbody tr").forEach(tr => {
                        if (tr.offsetParent === null) return;
                        const wrappers = tr.querySelectorAll('.CBX_outerWrapper_5-183-0');
                        for (const w of wrappers) {
                            const inp = w.querySelector("input[type='checkbox']");
                            if (inp && inp.checked) {
                                w.click();
                                n++;
                            }
                        }
                    });
                    return n;
                }
            """)
            if unchecked > 0:
                log(shop_name, f"  [诊断] 逐行取消 {unchecked} 个")
                page.wait_for_timeout(500)

            # 3. ★ 只校验 tbody 里的商品行复选框
            remaining = page.evaluate("""
                () => {
                    let n = 0;
                    document.querySelectorAll("tbody tr input[type='checkbox']").forEach(inp => {
                        if (inp.checked) n++;
                    });
                    return n;
                }
            """)
            log(shop_name, f"  [诊断] tbody 剩余勾选: {remaining}")

            if remaining == 0:
                log(shop_name, "  ✅ 已彻底取消全选")
                return True

            # 有残留 → 滚到顶试试
            try:
                page.evaluate("""
                    () => {
                        const rows = document.querySelectorAll('tbody tr');
                        if (rows.length > 0) {
                            rows[0].scrollIntoView({block: 'start', behavior: 'instant'});
                        }
                    }
                """)
                page.wait_for_timeout(500)
            except Exception:
                pass
        except Exception as e:
            log(shop_name, f"  ⚠️ 第 {attempt} 轮取消异常: {e}")

    log(shop_name, "  ⚠️ 3 轮后 tbody 内仍有勾选残留")
    return False


def set_sort_high_discount(shop_name, page):
    try:
        sort_input = page.locator(SEL_SORT_INPUT).first
        if sort_input.count() == 0:
            log(shop_name, "  [排序] ❌ 找不到排序下拉框")
            return False
        cur = (sort_input.input_value() or "").strip()
        log(shop_name, f"  [排序] 当前值: {cur!r}")
        if "高折扣" in cur:
            log(shop_name, "  [排序] ✅ 已是高折扣，跳过")
            return True
        sort_input.click(timeout=3000)
        page.wait_for_timeout(800)
        option = page.locator("span:has-text('高折扣(基于建议价)优先')").last
        if option.count() == 0:
            log(shop_name, "  [排序] ❌ 找不到'高折扣'选项")
            page.keyboard.press("Escape")
            return False
        option.click(timeout=3000)
        page.wait_for_timeout(2500)
        new_val = (sort_input.input_value() or "").strip()
        ok = "高折扣" in new_val
        log(shop_name, f"  [排序] 切换后: {new_val!r}  成功={ok}")
        return ok
    except Exception as e:
        log(shop_name, f"  [排序] ❌ 异常: {e}")
        return False

# ============================================================
# 观察辅助（只为排查，不改变行为）
# ============================================================
def _count_checked(page):
    """统计 tbody 里实际勾选的行数"""
    try:
        return page.evaluate("""
            () => {
                let n = 0;
                document.querySelectorAll("tbody tr input[type='checkbox']").forEach(inp => {
                    if (inp.checked) n++;
                });
                return n;
            }
        """)
    except Exception:
        return -1


def _read_selected_count(page):
    """读页面上'已选商品 XX 个'的 XX，读不到返回 -1"""
    try:
        return page.evaluate("""
            () => {
                const body = document.body.innerText || "";
                let m = body.match(/已选商品\\s*(\\d+)\\s*个/);
                if (m) return parseInt(m[1], 10);
                return -1;
            }
        """)
    except Exception:
        return -1

def _wait_selected_ready(shop_name, page, timeout_sec=30):
    """等'已选商品 XX 个'出现且 > 0，返回数量，超时返回 -1"""
    for i in range(timeout_sec):
        n = _read_selected_count(page)
        if n > 0:
            log(shop_name, f"  [就绪] 已选商品 = {n}（第 {i+1} 秒）")
            return n
        page.wait_for_timeout(1000)
    log(shop_name, f"  ⚠️ {timeout_sec} 秒内未等到'已选商品 > 0'")
    return -1


def check_products_by_condition(shop_name, page):
    """
    从上往下滚动勾选：
      - 折扣 >= 9折 且 建议价 >= 150元 -> 勾选
      - 折扣 < 9折 -> 停止
    """
    st = get_shop_state(shop_name)
    if not st:
        return 0

    log(shop_name, f"开始勾选（折扣 ≥ {DISCOUNT_THRESHOLD}折 且 建议价 ≥ {PRICE_THRESHOLD_YUAN}元）...")

    checked_ids = set()
    last_visible_last_id = None
    no_change_count = 0

    for round_no in range(1, MAX_SCROLL_ROUNDS + 1):
        if st.should_exit or st.skip_next:
            break
        if wait_if_paused(shop_name):
            break

        rows = page.locator("tbody tr").all()
        if not rows:
            page.wait_for_timeout(500)
            if round_no > 5:
                break
            continue

        first_id = None
        last_id = None
        stop_flag = False

        for row in rows:
            try:
                # 读商品ID（用于去重 + 到底判断）
                row_goods_id = None
                try:
                    row_text_all = row.inner_text(timeout=1500) or ""
                    m_id = re.search(r"ID[:：]\s*(\d{8,})", row_text_all)
                    if m_id:
                        row_goods_id = m_id.group(1)
                except Exception:
                    pass

                if not row_goods_id:
                    continue
                if first_id is None:
                    first_id = row_goods_id
                last_id = row_goods_id

                # 读 td4：价格 / 折扣
                td4 = row.locator("td:nth-child(4)").first
                if td4.count() == 0:
                    continue
                td4_text = (td4.inner_text(timeout=1500) or "").strip()
                m_price = re.search(r"(\d+\.?\d*)", td4_text)
                m_discount = re.search(r"约\s*(\d+\.?\d*)\s*折", td4_text)
                if not m_price or not m_discount:
                    continue

                price = float(m_price.group(1))
                discount = float(m_discount.group(1))

                if discount < DISCOUNT_THRESHOLD:
                    log(shop_name, f"  🛑 遇到折扣 {discount}折 < {DISCOUNT_THRESHOLD}折，停止")
                    stop_flag = True
                    break

                if price < PRICE_THRESHOLD_YUAN:
                    continue

                if row_goods_id in checked_ids:
                    continue

                # 定位勾选框（Playwright locator，不用 JS）
                cb_wrapper = row.locator(".CBX_outerWrapper_5-183-0").first
                if cb_wrapper.count() == 0:
                    continue

                is_checked = False
                try:
                    inner = cb_wrapper.locator("input[type='checkbox']")
                    if inner.count() > 0:
                        is_checked = inner.is_checked()
                except Exception:
                    pass

                if is_checked:
                    checked_ids.add(row_goods_id)
                    continue

                # 点击（Playwright 会派发完整鼠标事件）
                try:
                    cb_wrapper.click(timeout=3000)
                    page.wait_for_timeout(200)
                except Exception:
                    try:
                        cb_wrapper.click(force=True, timeout=2000)
                    except Exception:
                        continue

                # 点击后校验
                try:
                    inner = cb_wrapper.locator("input[type='checkbox']")
                    if inner.count() > 0 and inner.is_checked():
                        checked_ids.add(row_goods_id)
                        log(shop_name, f"  ✅ 勾选 ¥{price} ({discount}折) ID={row_goods_id}")
                except Exception:
                    pass
            except Exception:
                pass

        if stop_flag:
            break

        if last_id is None:
            page.wait_for_timeout(500)
            if round_no > 5:
                break
            continue

        # 到底判断
        if last_id == last_visible_last_id:
            no_change_count += 1
            if no_change_count >= 3:
                break
        else:
            no_change_count = 0
        last_visible_last_id = last_id

        # 滚动
        try:
            page.evaluate("""
                () => {
                    const rows = document.querySelectorAll('tbody tr');
                    if (rows.length === 0) return;
                    rows[rows.length - 1].scrollIntoView({block: 'start', behavior: 'instant'});
                }
            """)
            page.wait_for_timeout(1500)
        except Exception:
            break

    # ===== 观察：等待稳定，对比三种口径 =====
    page.wait_for_timeout(2000)

    tbody_actual = _count_checked(page)
    page_selected = _read_selected_count(page)
    code_count = len(checked_ids)

    log(shop_name, f"  [校验] 代码记录: {code_count} | tbody实际勾选: {tbody_actual} | 页面已选商品: {page_selected}")

    # ===== 只拦多不拦少 =====
    # 以"页面已选商品"为准；读不到时，才退回用 tbody 判断
    danger = False
    reasons = []

    if page_selected >= 0:
        # 首选：页面已选商品数
        if page_selected > code_count:
            danger = True
            reasons.append(f"页面已选多 {page_selected - code_count} 个")
    else:
        # 兜底：读不到"已选商品"，才用 tbody
        log(shop_name, "  [提示] 未能读取'已选商品'，退回用 tbody 判断")
        if tbody_actual < 0:
            danger = True
            reasons.append("页面已选数和 tbody 勾选数都无法读取，状态未知")
        elif tbody_actual > code_count:
            danger = True
            reasons.append(f"tbody多勾 {tbody_actual - code_count} 个")

    if danger:
        log(shop_name, f"  🛑 检测到多勾：{'；'.join(reasons)}，为避免误上活动，本轮跳过提交")
        return -1

    if page_selected >= 0 and page_selected < code_count:
        log(shop_name, f"  ⚠️ 页面已选少 {code_count - page_selected} 个，不影响安全，继续")

    log(shop_name, f"✅ 勾选完成，共 {code_count} 个")
    return code_count


# ============================================================
# 提交
# ============================================================
def parse_popup_result(popup_text):
    success = 0
    fail = 0

    m1 = re.search(r"(\d+)\s*个商品[\s\r\n]*?报名成功", popup_text)
    if m1:
        success = int(m1.group(1))

    m2 = re.search(r"(\d+)\s*个商品[\s\r\n]*?报名失败", popup_text)
    if m2:
        fail = int(m2.group(1))
    elif success != 0 and "报名失败" in popup_text:
        # 有成功数但没有明确的失败数量时，不能把未知失败数当成 0。
        fail = len(re.findall(r"ID[:：]\s*\d{8,}", popup_text))
        if fail == 0:
            fail = -1
    elif "报名失败" in popup_text and success == 0:
        fail = len(re.findall(r"ID[:：]\s*\d{8,}", popup_text))
        if fail == 0:
            fail = -1
    elif success == 0 and "报名成功" in popup_text:
        # 弹窗有业务文案但成功数量解析不到，不能当作“0 失败、已完成”。
        fail = -1

    return success, fail


def click_submit_and_handle_result(shop_name, page):
    log(shop_name, "→ 点击【确认提交】...")

    submit_btn = page.locator("button:has-text('确认提交')").last
    if submit_btn.count() == 0:
        raise Exception("找不到【确认提交】按钮")
    box = submit_btn.bounding_box()
    if not box:
        raise Exception("【确认提交】按钮不可见")
    page.mouse.click(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)

    result_text = ""
    found = False
    for _ in range(120):
        page.wait_for_timeout(500)
        try:
            popup = page.locator("div[data-testid='beast-core-modal']").last
            if popup.count() > 0:
                text = popup.inner_text() or ""
                if "报名成功" in text or "报名失败" in text:
                    result_text = text
                    found = True
                    break
        except Exception:
            pass

    if not found:
        raise Exception("60 秒内未出现结果弹窗")
    short_text = result_text.replace("\n", " | ")
    m = re.search(r"(.*?报名失败.*?)(?:流量保护|商品信息|$)", short_text)
    if m:
        short_text = m.group(1)
    else:
        short_text = short_text[:200]
    log(shop_name, f"  [弹窗] {short_text}")
    success, fail = parse_popup_result(result_text)
    log(shop_name, f"  → 成功 {success} / 失败 {fail}")

    try:
        close_btn = page.locator("[data-testid='beast-core-modal-icon-close']").last
        if close_btn.count() > 0 and close_btn.is_visible():
            close_btn.click(force=True, timeout=5000)
            log(shop_name, "  → 点击 X 关闭弹窗")
        else:
            page.keyboard.press("Escape")
    except Exception:
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass

    for _ in range(20):
        page.wait_for_timeout(500)
        try:
            popup = page.locator("div[data-testid='beast-core-modal']").last
            if popup.count() == 0 or not popup.is_visible():
                break
            text = popup.inner_text() or ""
            if "报名成功" not in text and "报名失败" not in text:
                break
        except Exception:
            break

    return success, fail


def submit_loop(shop_name, page, activity_id):
    st = get_shop_state(shop_name)
    if not st:
        return 0, False

    log(shop_name, f"进入提交循环 [{activity_id}]")

    # ===== 观察：提交前再抓一次 =====
    pre_submit_tbody = _count_checked(page)
    pre_submit_page = _read_selected_count(page)
    log(shop_name, f"  [提交前] tbody实际: {pre_submit_tbody} | 页面已选: {pre_submit_page}")

    activity_success = 0
    consecutive_fail = 0

    for i in range(1, MAX_SUBMIT_LOOPS + 1):
        if st.should_exit or st.skip_next:
            log(shop_name, f"  提交循环被中断（剩余 {st.remain_count}）")
            return activity_success, False

        if wait_if_paused(shop_name):
            return activity_success, False
        if st.should_exit or st.skip_next:
            log(shop_name, "  等待结束后检测到停止/跳过请求，本轮不提交")
            return activity_success, False
        notify_phase(shop_name, "上架阶段", i, MAX_SUBMIT_LOOPS)

        try:
            success, fail = click_submit_and_handle_result(shop_name, page)
            consecutive_fail = 0
        except Exception as e:
            consecutive_fail += 1
            log(shop_name, f"  ⚠️ 第 {i} 轮提交异常（{consecutive_fail}/3）: {e}")
            if consecutive_fail >= 3:
                log(shop_name, "  ❌ 连续 3 次异常，退出提交循环")
                return activity_success, False
            page.wait_for_timeout(2000)
            continue

        activity_success += max(success, 0)
        st.total_success += max(success, 0)
        notify_success(shop_name, st.total_success)

        if fail < 0:
            log(shop_name, "  ⚠️ 弹窗中存在报名失败文案，但无法解析失败数量，本轮按未完成处理")
            return activity_success, False

        remain = fail
        st.remain_count = remain
        notify_remain(shop_name, remain)

        log(shop_name, f"  第 {i} 轮：本活动 {activity_success} | 店铺 {st.total_success} | 剩余 {remain}")

        if remain <= REMAIN_THRESHOLD:
            log(shop_name, f"  ✅ 剩余 {remain} <= {REMAIN_THRESHOLD}，提交完成")
            return activity_success, True

        page.wait_for_timeout(1000)

    log(shop_name, "  达到 MAX_SUBMIT_LOOPS 上限，退出")
    return activity_success, False


# ============================================================
# 单活动流程
# ============================================================
def process_single_activity(shop_name, page, context, act_id, product_ids_str, stop_num):
    st = get_shop_state(shop_name)
    if not st:
        return False

    log(shop_name, f"\n=== [V1] 处理活动 {act_id} ===")
    notify_phase(shop_name, "初始阶段", 0, 0)

    if not open_activity_page(shop_name, page, act_id):
        return False
    if st.should_exit or st.skip_next:
        return False

    if not search_products(shop_name, page, product_ids_str):
        return False
    if st.should_exit or st.skip_next:
        return False

    modal = page.locator(SEL_MODAL).last
    load_more_until_done(shop_name, page, modal)
    if st.should_exit or st.skip_next:
        return False

    if not select_all_and_confirm(shop_name, page, modal):
        return False
    if st.should_exit or st.skip_next:
        return False

    capture_result, high_count = refresh_and_capture(shop_name, page, context, act_id, stop_num)
    if st.should_exit or st.skip_next:
        return False

    if capture_result == "fail":
        log(shop_name, f"❌ [V1] 活动 {act_id} 采集失败")
        return False

    if capture_result == "skip":
        log(shop_name, f"🎯 [V1] 活动 {act_id} 达到停止数量，活动完成")
        return True

    # ===== 等"已选商品 > 0"（页面就绪） =====
    sel_before = _wait_selected_ready(shop_name, page, timeout_sec=30)
    if sel_before <= 0:
        log(shop_name, "❌ 页面未就绪（已选商品未出现），本轮跳过")
        return False

    notify_phase(shop_name, "上架阶段", 0, MAX_SUBMIT_LOOPS)
    if not cancel_select_all(shop_name, page):
        log(shop_name, "❌ 无法彻底取消全选，为避免提交低价商品，终止该活动")
        return False
    if not set_sort_high_discount(shop_name, page):
        log(shop_name, "❌ 无法设置【高折扣优先】排序，终止本轮以避免漏选/错选")
        return False
    checked_count = check_products_by_condition(shop_name, page)

    if st.should_exit or st.skip_next:
        return False

    # ===== 勾选后对比：已选商品 > 接口数量 → 中止 =====
    sel_after = _read_selected_count(page)
    log(shop_name, f"  [校验] 页面已选: {sel_after} | 接口数量: {high_count}")
    if sel_after < 0:
        log(shop_name, "🛑 无法读取页面已选商品数，状态未知，本轮不提交")
        return False
    if sel_after >= 0 and sel_after > high_count:
        log(shop_name, f"  🛑 已选商品({sel_after}) > 接口数量({high_count})，本轮跳过提交")
        return False

    if checked_count > 0:
        _, submit_completed = submit_loop(shop_name, page, act_id)
        if not submit_completed and not (st.should_exit or st.skip_next):
            log(shop_name, f"⚠️ [V1] 活动 {act_id} 提交异常")
            return False

    if st.should_exit or st.skip_next:
        return False

    log(shop_name, f"↻ [V1] 活动 {act_id} 上架完成，等待下一轮重新采集")
    return False
def process_single_activity_v2(shop_name, page, context, act_id, product_ids_str, stop_num):
    st = get_shop_state(shop_name)
    if not st:
        return False

    log(shop_name, f"\n=== [V2] 处理活动 {act_id} ===")

    capture_result, high_count = refresh_and_capture_v2(
        shop_name, page, context, act_id, product_ids_str, stop_num
    )
    if st.should_exit or st.skip_next:
        return False

    if capture_result == "fail":
        log(shop_name, f"❌ [V2] 活动 {act_id} 采集失败")
        return False

    if capture_result == "skip":
        log(shop_name, f"🎯 [V2] 活动 {act_id} 达到停止数量，活动完成")
        return True

    # ===== 等"已选商品 > 0"（页面就绪） =====
    sel_before = _wait_selected_ready(shop_name, page, timeout_sec=30)
    if sel_before <= 0:
        log(shop_name, "❌ 页面未就绪（已选商品未出现），本轮跳过")
        return False

    notify_phase(shop_name, "上架阶段", 0, MAX_SUBMIT_LOOPS)
    if not cancel_select_all(shop_name, page):
        log(shop_name, "❌ 无法彻底取消全选，为避免提交低价商品，终止该活动")
        return False
    if not set_sort_high_discount(shop_name, page):
        log(shop_name, "❌ 无法设置【高折扣优先】排序，终止本轮以避免漏选/错选")
        return False
    checked_count = check_products_by_condition(shop_name, page)

    if st.should_exit or st.skip_next:
        return False

    # ===== 勾选后对比：已选商品 > 接口数量 → 中止 =====
    sel_after = _read_selected_count(page)
    log(shop_name, f"  [校验] 页面已选: {sel_after} | 接口数量: {high_count}")
    if sel_after < 0:
        log(shop_name, "🛑 无法读取页面已选商品数，状态未知，本轮不提交")
        return False
    if sel_after >= 0 and sel_after > high_count:
        log(shop_name, f"  🛑 已选商品({sel_after}) > 接口数量({high_count})，本轮跳过提交")
        return False

    if checked_count > 0:
        _, submit_completed = submit_loop(shop_name, page, act_id)
        if not submit_completed and not (st.should_exit or st.skip_next):
            log(shop_name, f"⚠️ [V2] 活动 {act_id} 提交异常")
            return False

    if st.should_exit or st.skip_next:
        return False

    log(shop_name, f"↻ [V2] 活动 {act_id} 上架完成，等待下一轮重新采集")
    return False
# ============================================================
# 主流程
# ============================================================
def rotate_activities(activity_ids, start_activity):
    if not start_activity or start_activity not in activity_ids:
        return list(activity_ids)
    idx = activity_ids.index(start_activity)
    return activity_ids[idx:] + activity_ids[:idx]


def run_v1_flow(shop_name, port, product_path, activity_ids, start_activity, stop_num, wash_task_id=None, batch_type="全量"):
    st = get_shop_state(shop_name)
    if not st:
        log(shop_name, "❌ 未找到店铺状态")
        return

    log(shop_name, f"===== [V1] 开始执行 [{shop_name}] =====")
    log(shop_name, f"起始活动 {start_activity} | stop_num {stop_num} | 批次: {batch_type}")

    p, browser, context, page = connect_edge(shop_name, port)
    if not p:
        cb.notify_result(shop_name, "连接Edge失败")
        _finalize(shop_name)
        return

    try:
        # ===== 取商品列表 =====
        if wash_task_id:
            from modules.wash import core as wash_core
            sess = wash_core.get_session(shop_name)
            if not sess:
                log(shop_name, "❌ 妙手未登录，无法从任务获取商品")
                cb.notify_result(shop_name, "异常: 妙手未登录")
                return
            http = sess["http"]
            log(shop_name, f"→ 从妙手任务 [{wash_task_id}] 拉取成功商品...")
            ids = wash_core._get_task_success_goods_ids(shop_name, http, wash_task_id)
            if not ids:
                log(shop_name, "❌ 任务里没有成功商品")
                cb.notify_result(shop_name, "异常: 任务里没有成功商品")
                return
            product_ids_str = ",".join(ids)
            log(shop_name, f"✅ 使用任务商品 {len(ids)} 个")

        elif batch_type != "全量":
            from utils import get_product_ids_str_by_batch
            product_ids_str = get_product_ids_str_by_batch(shop_name, batch_type)
            if not product_ids_str:
                log(shop_name, f"❌ 配置中没有批次[{batch_type}]的商品")
                cb.notify_result(shop_name, "批次为空，上线失败")
                return
            log(shop_name, f"✅ 使用[{batch_type}]商品: {len(product_ids_str.split(','))} 个")

        else:
            # 全量：大促页未打标所有行，最多200
            from modules.offline.core import extract_unmarked_product_ids
            act_url = (
                "https://mms.pinduoduo.com/act/enroll/promotionEnroll"
                "?theme_activity_id=10141&SourceType=PROMO-Theme&SceneType=Theme"
            )
            ids = extract_unmarked_product_ids(
                shop_name, page, act_url,
                require_enroll_link=False,
                limit=200,
                raise_on_error=True,
            )
            if st.should_exit:
                log(shop_name, "⏹ 用户停止")
                cb.notify_result(shop_name, "已停止")
                return
            if not ids:
                log(shop_name, "❌ 大促页没有未打标商品")
                cb.notify_result(shop_name, "无需上线")
                return
            product_ids_str = ",".join(ids)
            log(shop_name, f"✅ 全量使用未打标商品 {len(ids)} 个（上限200）")

        rotated = rotate_activities(activity_ids, start_activity)

        outer_loop = 0
        final_result = "上线失败：未得到最终结果"
        while True:
            all_done = all(st.activity_status[a] == "done" for a in activity_ids)
            if all_done:
                log(shop_name, "🎉 所有活动已完成")
                final_result = "上线完成"
                break
            if st.should_exit:
                log(shop_name, "⏹ 用户停止")
                final_result = "已停止"
                break
            outer_loop += 1
            if outer_loop > MAX_OUTER_LOOPS:
                log(shop_name, "⚠️ 外层轮询超限")
                final_result = "上线失败：外层轮询超限"
                break
            if wait_if_paused(shop_name):
                final_result = "已停止"
                break

            for act_id in rotated:
                if st.should_exit:
                    break
                if st.activity_status.get(act_id) == "done":
                    continue
                if wait_if_paused(shop_name):
                    break

                st.current_activity = act_id
                st.activity_status[act_id] = "running"
                notify_activity(shop_name, act_id, "running")

                try:
                    ok = process_single_activity(
                        shop_name, page, context, act_id, product_ids_str, stop_num
                    )
                except Exception as e:
                    log(shop_name, f"❌ [V1] 活动 {act_id} 异常: {e}")
                    ok = False

                if st.skip_next:
                    st.skip_next = False
                    st.activity_status[act_id] = "pending"
                    notify_activity(shop_name, act_id, "pending")
                    log(shop_name, f"⏭ 已跳过活动 {act_id}")
                    continue

                if ok:
                    st.activity_status[act_id] = "done"
                    notify_activity(shop_name, act_id, "done")
                else:
                    st.activity_status[act_id] = "pending"
                    notify_activity(shop_name, act_id, "pending")
        cb.notify_result(shop_name, final_result)
    except Exception as e:
        log(shop_name, f"❌ [V1] 上线异常: {type(e).__name__}: {e}")
        cb.notify_result(shop_name, f"上线异常: {type(e).__name__}: {e}")
    finally:
        browser_mod.close_edge(shop_name, p, page)
        _finalize(shop_name)

def run_v2_flow(shop_name, port, product_path, activity_ids, start_activity, stop_num, wash_task_id=None, batch_type="全量"):
    st = get_shop_state(shop_name)
    if not st:
        log(shop_name, "❌ 未找到店铺状态")
        return

    log(shop_name, f"===== [V2] 开始执行 [{shop_name}] =====")
    log(shop_name, f"起始活动 {start_activity} | stop_num {stop_num} | 批次: {batch_type}")

    p, browser, context, page = connect_edge(shop_name, port)
    if not p:
        cb.notify_result(shop_name, "连接Edge失败")
        _finalize(shop_name)
        return

    try:
        # ===== 取商品列表 =====
        if wash_task_id:
            from modules.wash import core as wash_core
            sess = wash_core.get_session(shop_name)
            if not sess:
                log(shop_name, "❌ 妙手未登录，无法从任务获取商品")
                cb.notify_result(shop_name, "异常: 妙手未登录")
                return
            http = sess["http"]
            log(shop_name, f"→ 从妙手任务 [{wash_task_id}] 拉取成功商品...")
            ids = wash_core._get_task_success_goods_ids(shop_name, http, wash_task_id)
            if not ids:
                log(shop_name, "❌ 任务里没有成功商品")
                cb.notify_result(shop_name, "异常: 任务里没有成功商品")
                return
            product_ids_str = ",".join(ids)
            log(shop_name, f"✅ 使用任务商品 {len(ids)} 个")

        elif batch_type != "全量":
            from utils import get_product_ids_str_by_batch
            product_ids_str = get_product_ids_str_by_batch(shop_name, batch_type)
            if not product_ids_str:
                log(shop_name, f"❌ 配置中没有批次[{batch_type}]的商品")
                cb.notify_result(shop_name, "批次为空，上线失败")
                return
            log(shop_name, f"✅ 使用[{batch_type}]商品: {len(product_ids_str.split(','))} 个")

        else:
            from modules.offline.core import extract_unmarked_product_ids
            act_url = (
                "https://mms.pinduoduo.com/act/enroll/promotionEnroll"
                "?theme_activity_id=10141&SourceType=PROMO-Theme&SceneType=Theme"
            )
            ids = extract_unmarked_product_ids(
                shop_name, page, act_url,
                require_enroll_link=False,
                limit=200,
                raise_on_error=True,
            )
            if st.should_exit:
                log(shop_name, "⏹ 用户停止")
                cb.notify_result(shop_name, "已停止")
                return
            if not ids:
                log(shop_name, "❌ 大促页没有未打标商品")
                cb.notify_result(shop_name, "无需上线")
                return
            product_ids_str = ",".join(ids)
            log(shop_name, f"✅ 全量使用未打标商品 {len(ids)} 个（上限200）")

        rotated = rotate_activities(activity_ids, start_activity)

        outer_loop = 0
        final_result = "上线失败：未得到最终结果"
        while True:
            all_done = all(st.activity_status[a] == "done" for a in activity_ids)
            if all_done:
                log(shop_name, "🎉 所有活动已完成")
                final_result = "上线完成"
                break
            if st.should_exit:
                log(shop_name, "⏹ 用户停止")
                final_result = "已停止"
                break
            outer_loop += 1
            if outer_loop > MAX_OUTER_LOOPS:
                log(shop_name, "⚠️ 外层轮询超限")
                final_result = "上线失败：外层轮询超限"
                break
            if wait_if_paused(shop_name):
                final_result = "已停止"
                break

            for act_id in rotated:
                if st.should_exit:
                    break
                if st.activity_status.get(act_id) == "done":
                    continue
                if wait_if_paused(shop_name):
                    break

                st.current_activity = act_id
                st.activity_status[act_id] = "running"
                notify_activity(shop_name, act_id, "running")

                try:
                    ok = process_single_activity_v2(
                        shop_name, page, context, act_id, product_ids_str, stop_num
                    )
                except Exception as e:
                    log(shop_name, f"❌ [V2] 活动 {act_id} 异常: {e}")
                    ok = False

                if st.skip_next:
                    st.skip_next = False
                    st.activity_status[act_id] = "pending"
                    notify_activity(shop_name, act_id, "pending")
                    log(shop_name, f"⏭ 已跳过活动 {act_id}")
                    continue

                if ok:
                    st.activity_status[act_id] = "done"
                    notify_activity(shop_name, act_id, "done")
                else:
                    st.activity_status[act_id] = "pending"
                    notify_activity(shop_name, act_id, "pending")
        cb.notify_result(shop_name, final_result)
    except Exception as e:
        log(shop_name, f"❌ [V2] 上线异常: {type(e).__name__}: {e}")
        cb.notify_result(shop_name, f"上线异常: {type(e).__name__}: {e}")
    finally:
        browser_mod.close_edge(shop_name, p, page)
        _finalize(shop_name)

def _finalize(shop_name):
    log(shop_name, f"🏁 店铺 [{shop_name}] 结束")
    state_mod.remove(shop_name)
    cb.notify_finished(shop_name)
