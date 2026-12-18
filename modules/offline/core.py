# -*- coding: utf-8 -*-
"""活动下线"""

import time
from common import state as state_mod
from common import callbacks as cb
from common import browser as browser_mod
from common.control import wait_if_paused


def log(shop_name, msg): cb.log(shop_name, msg)


# ============================================================
# 主入口
# ============================================================
def run(shop_name, port, act_url=None, batch_type="全量"):
    st = state_mod.get(shop_name)
    if not st:
        return
    log(shop_name, f"===== [活动下线] 开始 [{shop_name}] =====")
    log(shop_name, f"  批次选择: {batch_type}")

    p, browser, context, page = browser_mod.connect_edge(shop_name, port)
    if not p:
        cb.notify_result(shop_name, "连接Edge失败")
        _finalize(shop_name)
        return

    try:
        # ===== 新增：判断是全量还是指定批次 =====
        if batch_type != "全量":
            from utils import get_product_ids_str_by_batch
            ids_str = get_product_ids_str_by_batch(shop_name, batch_type)
            if not ids_str:
                log(shop_name, f"❌ 配置中没有批次[{batch_type}]的商品")
                cb.notify_result(shop_name, "批次为空，下线失败")
                return
            product_ids = ids_str.split(",")
            log(shop_name, f"✅ 启用[{batch_type}]：直接获取 {len(product_ids)} 个商品ID去执行")
        else:
            # 老逻辑：从大促页抓数据
            if not act_url:
                act_url = (
                    "https://mms.pinduoduo.com/act/enroll/promotionEnroll"
                    "?theme_activity_id=10141&SourceType=PROMO-Theme&SceneType=Theme"
                )
            # 第一步：提取未打标商品ID
            try:
                product_ids = extract_unmarked_product_ids(
                    shop_name, page, act_url, raise_on_error=True
                )
            except Exception as e:
                log(shop_name, f"❌ 提取未打标商品失败: {type(e).__name__}: {e}")
                cb.notify_result(shop_name, f"下线失败：提取未打标商品异常 {type(e).__name__}")
                return
            if st.should_exit:
                cb.notify_result(shop_name, "已停止")
                return
            if not product_ids:
                log(shop_name, "ℹ️ 没有需要下线的未打标商品")
                cb.notify_result(shop_name, "无需下线")
                return
            log(shop_name, f"📋 待处理商品ID: {product_ids[:5]}...（共 {len(product_ids)} 个）")
        # ======================================

        # 第二步：分批处理
        GOODS_URL = "https://mms.pinduoduo.com/goods/goods_list?msfrom=mms_sidenav"
        BATCH_SIZE = 50

        batches = [product_ids[i:i+BATCH_SIZE] for i in range(0, len(product_ids), BATCH_SIZE)]
        log(shop_name, f"📦 共 {len(batches)} 批，每批最多 {BATCH_SIZE} 个")

        if not open_goods_page(shop_name, page, GOODS_URL):
            cb.notify_result(shop_name, "打开商品页失败")
            return

        if not set_page_size(shop_name, page, "50"):
            log(shop_name, "  ⚠️ 设置每页 50 条失败，等 2 秒后重试...")
            page.wait_for_timeout(2000)
            if not set_page_size(shop_name, page, "50"):
                log(shop_name, "  ❌ 设置每页 50 条两次都失败，终止流程")
                cb.notify_result(shop_name, "设置页数失败")
                return
            
        failed_batches = []
        interrupted = False
        for batch_idx, batch in enumerate(batches, 1):
            if wait_if_paused(shop_name):
                interrupted = True
                break
            log(shop_name, f"\n=== 第 {batch_idx}/{len(batches)} 批，共 {len(batch)} 个商品 ===")
            ok = process_batch(shop_name, page, batch)
            if not ok:
                failed_batches.append(batch_idx)
                log(shop_name, f"⚠️ 第 {batch_idx} 批处理失败，稍后兜底检查")
                continue
            log(shop_name, f"✅ 第 {batch_idx} 批完成")
            if st.should_exit:
                interrupted = True
                break

        if interrupted or st.should_exit:
            log(shop_name, "⏹ 已停止下线流程")
            cb.notify_result(shop_name, "已停止")
            return

        # ==========================================================
        # ★ 全部批次跑完，等 60 秒后统一兜底检查上架
        # ==========================================================
        log(shop_name, "\n⏳ 所有批次执行完毕，等待 60 秒后进行全量上架兜底检查...")
        for _ in range(60):
            if wait_if_paused(shop_name):
                interrupted = True
                break
            time.sleep(1)
        if interrupted or st.should_exit:
            log(shop_name, "⏹ 兜底等待被停止")
            cb.notify_result(shop_name, "已停止")
            return

        log(shop_name, "→ 重新打开商品管理页，清理页面状态...")
        if not open_goods_page(shop_name, page, GOODS_URL):
            log(shop_name, "⚠️ 兜底重开商品页失败")
        else:
            # 顺手清一下可能的弹窗
            try:
                page.keyboard.press("Escape")
                page.wait_for_timeout(500)
            except Exception:
                pass
            if not set_page_size(shop_name, page, "50"):
                log(shop_name, "  ⚠️ 兜底设置每页 50 条失败，尝试继续")

        fallback_failed = []
        for batch_idx, batch in enumerate(batches, 1):
            if wait_if_paused(shop_name):
                interrupted = True
                break
            ids_str = ",".join(batch)
            log(shop_name, f"  [兜底检查] 第 {batch_idx}/{len(batches)} 批，共 {len(batch)} 个商品...")

            try:
                # 切到已下架并查询
                page.locator("text=/^已下架/").first.click()
                page.wait_for_timeout(1500)

                search_input = page.locator(
                    "input[placeholder*='商品ID'][placeholder*='逗号'], "
                    "input[placeholder*='多个查询']"
                ).first
                search_input.fill("")
                search_input.fill(ids_str)
                page.wait_for_timeout(300)
                page.locator("button:has-text('查询')").first.click()
                page.wait_for_timeout(2500)

                # 用 checkbox 数量判断是否有数据行，更准
                has_rows = page.evaluate("""
                    () => {
                        const rows = document.querySelectorAll("tbody tr");
                        for (const tr of rows) {
                            if (tr.offsetParent === null) continue;
                            if (tr.querySelector("input[type='checkbox']")) return true;
                        }
                        return false;
                    }
                """)

                if not has_rows:
                    log(shop_name, f"    ✅ 第 {batch_idx} 批兜底检查通过：全部已上架")
                    continue
                else:
                    log(shop_name, f"    ⚠️ 第 {batch_idx} 批仍有未上架商品，执行补上架...")
                    if not _relist_in_off_shelf(shop_name, page, ids_str):
                        fallback_failed.append(batch_idx)
                        log(shop_name, f"    ❌ 第 {batch_idx} 批兜底补上架失败")
            except Exception as e:
                fallback_failed.append(batch_idx)
                log(shop_name, f"    ⚠️ 第 {batch_idx} 批兜底检查异常: {e}")

        if interrupted or st.should_exit:
            log(shop_name, "⏹ 兜底检查被停止")
            cb.notify_result(shop_name, "已停止")
            return

        # ===== 第三步：复查（只有全量模式才复查） =====
        if batch_type == "全量":
            log(shop_name, "\n→ 复查是否还有剩余未下线商品...")
            try:
                remaining = extract_unmarked_product_ids(
                    shop_name, page, act_url, raise_on_error=True
                )
                n = len(remaining) if remaining else 0
                if n == 0:
                    log(shop_name, "✅ 复查完成：已全部下线")
                    cb.notify_result(shop_name, "下线完成")
                else:
                    log(shop_name, f"⚠️ 复查：仍有 {n} 个未下线，尝试兜底补上架...")
                    # 重新打开商品管理页
                    if open_goods_page(shop_name, page, GOODS_URL):
                        set_page_size(shop_name, page, "50")
                        rem_batches = [remaining[i:i+BATCH_SIZE] for i in range(0, len(remaining), BATCH_SIZE)]
                        for rb in rem_batches:
                            if wait_if_paused(shop_name):
                                interrupted = True
                                break
                            if not _relist_in_off_shelf(shop_name, page, ",".join(rb)):
                                fallback_failed.append("recheck")
                    if interrupted or st.should_exit:
                        cb.notify_result(shop_name, "已停止")
                    else:
                        cb.notify_result(shop_name, f"下线失败：仍有 {n} 个未下线")
            except Exception as e:
                log(shop_name, f"⚠️ 复查异常: {e}")
                cb.notify_result(shop_name, "下线失败：复查异常")
        else:
            if failed_batches or fallback_failed:
                msg = f"下线失败：批次处理异常 {sorted(set(failed_batches))}，兜底失败 {sorted(set(fallback_failed))}"
                log(shop_name, f"❌ {msg}")
                cb.notify_result(shop_name, msg)
            else:
                log(shop_name, f"✅ [{batch_type}] 批量下线执行完成")
                cb.notify_result(shop_name, "下线完成")

    except Exception as e:
        log(shop_name, f"❌ 下线流程异常: {type(e).__name__}: {e}")
        cb.notify_result(shop_name, f"下线异常: {type(e).__name__}: {e}")
    finally:
        browser_mod.close_edge(shop_name, p, page)
        _finalize(shop_name)

def _finalize(shop_name):
    log(shop_name, f"🏁 店铺 [{shop_name}] 结束")
    state_mod.remove(shop_name)
    cb.notify_finished(shop_name)


# ============================================================
# 第一步：提取未打标商品ID
# ============================================================
def extract_unmarked_product_ids(shop_name, page, act_url, require_enroll_link=True, limit=None,
                                 status_filter="未打标", raise_on_error=False):
    """
    打开大促活动页，筛选"未打标"，翻页提取商品ID。
    - require_enroll_link=True：只提取操作列带"活动报名信息"的行（下线用）
    - require_enroll_link=False：提取所有含商品ID的行（洗货/上线用）
    - limit：最多返回前 N 个
    """
    log(shop_name, "→ 打开大促活动页")
    try:
        page.goto(act_url, wait_until="domcontentloaded")
    except Exception as e:
        log(shop_name, f"❌ 打开大促活动页失败: {e}")
        if raise_on_error:
            raise RuntimeError(f"打开大促活动页失败: {e}") from e
        return []

    try:
        page.wait_for_selector(
            "xpath=//*[contains(text(),'大促打标状态')]/following::input[@data-testid='beast-core-select-htmlInput'][1]",
            timeout=30000,
            state="visible"
        )
        log(shop_name, "  ✅ 页面已加载完成")
    except Exception as e:
        log(shop_name, f"  ⚠️ 30 秒内未检测到'大促打标状态'下拉: {e}")

    page.wait_for_timeout(500)
    if wait_if_paused(shop_name):
        return []

    try:
        dropdown = page.locator(
            "xpath=//*[contains(text(),'大促打标状态')]/following::input[@data-testid='beast-core-select-htmlInput'][1]"
        ).first

        if dropdown.count() == 0:
            VALID = {"全部", "未打标", "已打标", "请选择"}
            status_inputs = page.locator("input[data-testid='beast-core-select-htmlInput']")
            for i in range(status_inputs.count()):
                inp = status_inputs.nth(i)
                val = (inp.input_value() or "").strip()
                if val in VALID:
                    dropdown = inp
                    break

        if not dropdown or dropdown.count() == 0:
            log(shop_name, "⚠️ 未找到'大促打标状态'下拉框")
            if raise_on_error:
                raise RuntimeError("未找到'大促打标状态'下拉框")
            return []

        dropdown.click()
        page.wait_for_timeout(600)
        page.locator(f"li[role='option'] span:text-is('{status_filter}')").last.click()
        page.wait_for_timeout(500)
        page.locator("button:has-text('查询')").first.click()
        log(shop_name, f"✅ 已筛选【{status_filter}】并查询")

        try:
            page.wait_for_selector(
                "tr[data-testid='beast-core-table-body-tr']",
                timeout=15000,
                state="visible"
            )
            log(shop_name, "  ✅ 表格数据已加载")
        except Exception:
            log(shop_name, "  ⚠️ 15 秒内表格未出现数据行（可能无数据）")
        page.wait_for_timeout(500)
    except Exception as e:
        log(shop_name, f"⚠️ 筛选未打标失败: {e}")
        if raise_on_error:
            raise RuntimeError(f"筛选【{status_filter}】失败: {e}") from e
        return []

    if wait_if_paused(shop_name):
        return []

    all_ids = []
    seen = set()
    page_no = 1

    def read_status_page():
        try:
            s = page.evaluate("""
                () => {
                    const el = document.querySelector("[data-testid='beast-core-pagination']");
                    return el ? (el.getAttribute('data-status') || '') : '';
                }
            """)
            return s.split("-")[-1] if s else ""
        except Exception:
            return ""

    while page_no <= 30:
        if wait_if_paused(shop_name):
            break

        target = str(page_no)
        for _ in range(30):
            if read_status_page() == target:
                break
            page.wait_for_timeout(200)

        page.wait_for_timeout(500)

        # 根据开关决定提取规则
        if require_enroll_link:
            page_ids = page.evaluate("""
                () => {
                    const ids = [];
                    const seen_tr = new Set();
                    document.querySelectorAll("a").forEach(a => {
                        if ((a.innerText || "").trim() !== "活动报名信息") return;
                        const tr = a.closest("tr");
                        if (!tr || seen_tr.has(tr)) return;
                        seen_tr.add(tr);
                        const m = (tr.innerText || "").match(/ID[:：]\\s*(\\d{8,})/);
                        if (m) ids.push(m[1]);
                    });
                    return ids;
                }
            """)
        else:
            page_ids = page.evaluate("""
                () => {
                    const ids = [];
                    const seen_tr = new Set();
                    document.querySelectorAll("tbody tr").forEach(tr => {
                        if (tr.offsetParent === null) return;
                        if (seen_tr.has(tr)) return;
                        const text = tr.innerText || "";
                        const m = text.match(/ID[:：]\\s*(\\d{8,})/);
                        if (m) {
                            seen_tr.add(tr);
                            ids.push(m[1]);
                        }
                    });
                    return ids;
                }
            """)

        page_unique = []
        for pid in page_ids:
            if pid not in seen:
                seen.add(pid)
                page_unique.append(pid)

        all_ids.extend(page_unique)
        log(shop_name, f"  第 {page_no} 页：本页 {len(page_ids)} 个，新增 {len(page_unique)} 个，累计 {len(all_ids)} 个")

        if limit and len(all_ids) >= limit:
            all_ids = all_ids[:limit]
            log(shop_name, f"  已达到上限 {limit}，停止翻页")
            break

        if page.locator("li[data-testid='beast-core-pagination-next'].PGT_disabled_5-183-0").count() > 0:
            log(shop_name, "✅ 已到最后一页")
            break

        next_btn = page.locator("li[data-testid='beast-core-pagination-next']").first
        if next_btn.count() == 0:
            log(shop_name, "⚠️ 找不到下一页按钮")
            break

        next_btn.click()
        page_no += 1

    if limit and len(all_ids) > limit:
        all_ids = all_ids[:limit]

    log(shop_name, f"✅ 共提取 {len(all_ids)} 个未打标商品ID")
    return all_ids


# ============================================================
# 工具：打开商品管理页
# ============================================================
def open_goods_page(shop_name, page, goods_url):
    log(shop_name, "→ 打开商品管理页")
    try:
        page.goto(goods_url, wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        return True
    except Exception as e:
        log(shop_name, f"❌ 打开商品管理页失败: {e}")
        return False


# ============================================================
# 工具：设置每页条数
# ============================================================
def set_page_size(shop_name, page, size="50"):
    log(shop_name, f"设置每页 {size} 条...")

    # ---------- 1. 先等分页器出现（最多 15 秒） ----------
    try:
        page.wait_for_selector(
            "[data-testid='beast-core-pagination']",
            timeout=15000,
            state="visible"
        )
        log(shop_name, "  ✅ 分页器已出现")
    except Exception:
        log(shop_name, "  ⚠️ 15 秒内未出现分页器，尝试继续")

    # ---------- 2. 找"每页数量"下拉（value 是纯数字） ----------
    size_input = None
    try:
        all_inputs = page.locator("input[data-testid='beast-core-select-htmlInput']")
        n = all_inputs.count()
        log(shop_name, f"  [debug] 找到 {n} 个 beast-core-select 下拉")
        for i in range(n):
            inp = all_inputs.nth(i)
            try:
                vis = inp.is_visible()
                v = (inp.input_value() or "").strip()
                # ★ 加日志：每个下拉的 value
                log(shop_name, f"  [debug] 下拉[{i}]: value='{v}' visible={vis}")
                if not vis:
                    continue
                if v.isdigit():
                    size_input = inp
                    log(shop_name, f"  [诊断] 命中分页下拉（value={v}）")
                    break
            except Exception as e:
                log(shop_name, f"  [debug] 下拉[{i}] 读取异常: {e}")
                continue
    except Exception as e:
        log(shop_name, f"  ⚠️ 枚举下拉失败: {e}")

    if size_input is None:
        log(shop_name, "  ❌ 找不到分页下拉")
        return False

    # ---------- 3. 设置 ----------
    try:
        cur = (size_input.input_value() or "").strip()
        if cur == size:
            log(shop_name, f"  ✅ 已是 {size} 条")
            return True

        size_input.click()
        page.wait_for_timeout(800)

        option = page.locator(f"li[role='option'] span:text-is('{size}')").last
        opt_cnt = option.count()
        log(shop_name, f"  [debug] '{size}' 选项 count={opt_cnt}")
        if opt_cnt == 0:
            log(shop_name, f"  ⚠️ 找不到 {size} 选项")
            page.keyboard.press("Escape")
            return False

        option.click()
        page.wait_for_timeout(1500)

        # ★ 加日志：设置后校验
        try:
            new_val = (size_input.input_value() or "").strip()
            log(shop_name, f"  [debug] 设置后下拉 value='{new_val}'")
            if new_val != str(size):
                log(shop_name, f"  ❌ 期望每页 {size} 条，实际为 {new_val!r}")
                return False
        except Exception as e:
            log(shop_name, f"  ❌ 校验每页条数失败: {e}")
            return False

        log(shop_name, f"  ✅ 已设置 {size} 条")
        return True
    except Exception as e:
        log(shop_name, f"  ⚠️ 设置失败: {e}")
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        return False

# ============================================================
# 工具：全选
# ============================================================
def _select_all(page, shop_name):
    """点击表头全选复选框，返回是否成功（本轮只加日志，不改逻辑）"""
    try:
        # 候选选择器：从最通用到最具体
        selectors = [
            "thead input[type='checkbox']",
            "thead .CBX_outerWrapper_5-183-0",
            "th input[type='checkbox']",
            "th .CBX_outerWrapper_5-183-0",
            "[data-testid='beast-core-table-header'] input[type='checkbox']",
            "table thead tr th:first-child input[type='checkbox']",
        ]
        header_cb = None
        for sel in selectors:
            try:
                loc = page.locator(sel).first
                cnt = loc.count()
                vis = False
                if cnt > 0:
                    try:
                        vis = loc.is_visible()
                    except Exception:
                        vis = False
                # ★ 加日志：每个选择器命中情况
                log(shop_name, f"  [debug] 尝试 {sel[:50]} | count={cnt} visible={vis}")
                if cnt > 0 and vis:
                    header_cb = loc
                    log(shop_name, f"  [诊断] 命中全选: {sel}")
                    break
            except Exception as e:
                log(shop_name, f"  [debug] {sel[:50]} 异常: {e}")
                continue

        # ★ 加日志：全选前状态
        try:
            before_info = page.evaluate("""
                () => {
                    const thead = document.querySelector('thead');
                    const tbody = document.querySelector('tbody');
                    let header_checked = 0;
                    let body_checked = 0;
                    if (thead) {
                        thead.querySelectorAll("input[type='checkbox']").forEach(i => {
                            if (i.checked) header_checked++;
                        });
                    }
                    if (tbody) {
                        tbody.querySelectorAll("input[type='checkbox']").forEach(i => {
                            if (i.checked) body_checked++;
                        });
                    }
                    return { header_checked, body_checked };
                }
            """)
            log(shop_name, f"  [debug] 全选前: 表头checked={before_info.get('header_checked')} 表格checked={before_info.get('body_checked')}")
        except Exception:
            pass

        if header_cb is None:
            # JS 兜底：从 thead 找 checkbox 并点击
            clicked = page.evaluate("""
                () => {
                    const thead = document.querySelector('thead');
                    if (!thead) return 'no_thead';
                    const cb = thead.querySelector("input[type='checkbox']");
                    if (!cb) return 'no_checkbox';
                    if (!cb.checked) {
                        cb.click();
                        return 'clicked';
                    }
                    return 'already_checked';
                }
            """)
            log(shop_name, f"  [诊断] JS 兜底结果: {clicked}")
            if clicked in ("clicked", "already_checked"):
                page.wait_for_timeout(800)
                # ★ 加日志：兜底后状态
                try:
                    after_info = page.evaluate("""
                        () => {
                            const tbody = document.querySelector('tbody');
                            let body_checked = 0;
                            if (tbody) {
                                tbody.querySelectorAll("input[type='checkbox']").forEach(i => {
                                    if (i.checked) body_checked++;
                                });
                            }
                            return { body_checked };
                        }
                    """)
                    log(shop_name, f"  [debug] JS兜底后: 表格checked={after_info.get('body_checked')}")
                except Exception:
                    pass
                return True
            return False

        # 检查是否已勾选
        is_checked = False
        try:
            inner = header_cb.locator("input[type='checkbox']")
            if inner.count() > 0:
                is_checked = inner.is_checked()
            else:
                try:
                    is_checked = header_cb.is_checked()
                except Exception:
                    pass
        except Exception:
            pass

        log(shop_name, f"  [debug] 定位到的全选框 is_checked={is_checked}")

        if not is_checked:
            try:
                header_cb.click(timeout=3000)
            except Exception:
                try:
                    header_cb.click(force=True, timeout=3000)
                except Exception:
                    # 最后兜底：JS 点击
                    page.evaluate("""
                        () => {
                            const thead = document.querySelector('thead');
                            const cb = thead ? thead.querySelector("input[type='checkbox']") : null;
                            if (cb && !cb.checked) cb.click();
                        }
                    """)
        page.wait_for_timeout(800)

        # ★ 加日志：点击后状态
        try:
            after_info = page.evaluate("""
                () => {
                    const thead = document.querySelector('thead');
                    const tbody = document.querySelector('tbody');
                    let header_checked = 0;
                    let body_checked = 0;
                    if (thead) {
                        thead.querySelectorAll("input[type='checkbox']").forEach(i => {
                            if (i.checked) header_checked++;
                        });
                    }
                    if (tbody) {
                        tbody.querySelectorAll("input[type='checkbox']").forEach(i => {
                            if (i.checked) body_checked++;
                        });
                    }
                    return { header_checked, body_checked };
                }
            """)
            log(shop_name, f"  [debug] 全选后: 表头checked={after_info.get('header_checked')} 表格checked={after_info.get('body_checked')}")
        except Exception:
            pass

        log(shop_name, "✅ 已全选")
        return True
    except Exception as e:
        log(shop_name, f"❌ 全选失败: {e}")
        return False


def _relist_in_off_shelf(shop_name, page, ids_str):
    """
    当前在商品管理页，执行：切到已下架 → 按 ids 查询 → 全选 → 批量上架 → 关弹窗。
    返回是否成功走完上架流程。
    """
    # 1. 切到"已下架"tab
    try:
        page.locator("text=/^已下架/").first.click(no_wait_after=True, timeout=8000)
        page.wait_for_timeout(1500)
        log(shop_name, "✅ 已切到【已下架】")
    except Exception:
        # JS 兜底
        page.evaluate("""
            () => {
                const els = document.querySelectorAll('[data-tracking-impr-viewid]');
                for (const el of els) {
                    if ((el.innerText || '').trim().startsWith('已下架')) {
                        el.click();
                        break;
                    }
                }
            }
        """)
        page.wait_for_timeout(1500)
        log(shop_name, "✅ 已切到【已下架】（JS兜底）")

    # 2. 输入商品ID查询
    try:
        search_input = page.locator(
            "input[placeholder*='商品ID'][placeholder*='逗号'], "
            "input[placeholder*='多个查询']"
        ).first
        search_input.fill("")
        search_input.fill(ids_str)
        page.wait_for_timeout(300)
        page.locator("button:has-text('查询')").first.click()
        page.wait_for_timeout(2500)
        log(shop_name, "✅ 已点击查询")
    except Exception as e:
        log(shop_name, f"❌ 查询失败: {e}")
        return False

    # 3. 全选
    if not _select_all(page, shop_name):
        return False

    # 4. 点击批量上架
    try:
        page.locator("button:has-text('批量上架')").first.click()
        page.wait_for_timeout(800)
        log(shop_name, "→ 已点击【批量上架】")
    except Exception as e:
        log(shop_name, f"❌ 点击批量上架失败: {e}")
        return False

    # 5. 确认弹窗（数据量少时可能没有，短等；没有就直接当已执行）
    try:
        page.wait_for_selector(
            "button:has-text('确认'):visible, div[class*='BTN_primary']:has-text('确认'):visible",
            timeout=3000
        )
        page.locator(
            "button:has-text('确认'):visible, div[class*='BTN_primary']:has-text('确认'):visible"
        ).last.click()
        page.wait_for_timeout(2000)
        log(shop_name, "✅ 已确认上架")
    except Exception:
        log(shop_name, "ℹ️ 未出现确认弹窗（数据量少可能直接执行），继续")

    # 6. 关弹窗
    page.wait_for_timeout(1500)
    try:
        ack_btn = page.locator("button:has-text('我知道了')").last
        if ack_btn.count() > 0 and ack_btn.is_visible():
            ack_btn.click()
            page.wait_for_timeout(800)
            log(shop_name, "✅ 已点击【我知道了】")
    except Exception:
        pass

    try:
        x_btn = page.locator("[data-testid='beast-core-modal-icon-close']").last
        if x_btn.count() > 0 and x_btn.is_visible():
            x_btn.click(force=True)
            page.wait_for_timeout(500)
    except Exception:
        pass

    return True

# ============================================================
# 第二步：处理单批商品
# ============================================================
def process_batch(shop_name, page, batch_ids):
    """
    处理一批商品（每批最多 50 个）：
      1. 切回"在售中"tab
      2. 输入商品ID 查询
      3. 全选 -> 批量下架 -> 确认（确认框可能没有）
      4. 调用 _relist_in_off_shelf 完成重新上架
    """
    ids_str = ",".join(batch_ids)

    # ---------- 1. 切回"在售中"tab ----------
    try:
        page.locator("text=/^在售中/").first.click()
        page.wait_for_timeout(800)
    except Exception:
        pass

    if wait_if_paused(shop_name):
        return False

    # ---------- 2. 输入商品ID并查询 ----------
    try:
        search_input = page.locator(
            "input[placeholder*='商品ID'][placeholder*='逗号'], "
            "input[placeholder*='多个查询']"
        ).first
        search_input.fill("")
        search_input.fill(ids_str)
        page.wait_for_timeout(300)
        log(shop_name, f"✅ 已填入 {len(batch_ids)} 个商品ID")

        page.locator("button:has-text('查询')").first.click()
        page.wait_for_timeout(2500)
        log(shop_name, "✅ 已点击查询")
    except Exception as e:
        log(shop_name, f"❌ 输入商品ID/查询失败: {e}")
        return False

    if wait_if_paused(shop_name):
        return False

    # ---------- 3. 全选 -> 批量下架 ----------
    if not _select_all(page, shop_name):
        return False

    try:
        page.locator("button:has-text('批量下架')").first.click(no_wait_after=True, timeout=8000)
        page.wait_for_timeout(800)
        log(shop_name, "→ 已点击【批量下架】")
    except Exception:
        # JS 兜底
        page.evaluate("""
            () => {
                const btns = document.querySelectorAll('button');
                for (const b of btns) {
                    if ((b.innerText || '').includes('批量下架')) {
                        b.click();
                        break;
                    }
                }
            }
        """)
        page.wait_for_timeout(800)
        log(shop_name, "→ 已点击【批量下架】（JS兜底）")

    # 下架确认弹窗（同样可能没有，短等）
    try:
        page.wait_for_selector("button:has-text('确认'):visible", timeout=3000)
        page.locator("button:has-text('确认'):visible").last.click()
        page.wait_for_timeout(2000)
        log(shop_name, "✅ 已确认下架")
    except Exception:
        log(shop_name, "ℹ️ 未出现下架确认弹窗（可能直接执行），继续")

    if wait_if_paused(shop_name):
        return False

    # ---------- 4. 切到已下架并重新上架 ----------
    log(shop_name, "  → 等 2 秒让下架生效...")
    page.wait_for_timeout(2000)

    return _relist_in_off_shelf(shop_name, page, ids_str)
