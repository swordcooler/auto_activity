# -*- coding: utf-8 -*-
"""活动改价 - 导出改价 + 查询改价"""

import time
import json
import random
from datetime import datetime
from pathlib import Path

import pandas as pd
from openpyxl import load_workbook
from openpyxl.styles import Alignment

from common import state as state_mod
from common import callbacks as cb
from common import browser as browser_mod
from common.control import wait_if_paused

from paths import PRICE_CONFIG_FILE, TEMPLATE_FILE, WORK_DIR


# ============================================================
# 常量
# ============================================================
REGISTER_URL = "https://mms.pinduoduo.com/act/register_record?tab=3"
GOODS_LIST_URL = "https://mms.pinduoduo.com/goods/goods_list?msfrom=mms_sidenav"

SEL_BATCH_OP = "text='批量操作'"
SEL_EXPORT_ITEM = "text='批量导出报名记录'"
SEL_IMPORT_ITEM = "text='批量导入商品改价'"
SEL_CONFIRM_EXPORT = "button:has-text('确认导出')"
SEL_REFRESH = "button:has-text('刷新'), text='刷新'"
SEL_IMPORT_ENTRY_TEXT = "批量导入商品改价"
SEL_IMPORT_BTN = "button:has-text('导入商品并改价')"
SEL_CLOSE_MODAL = "[data-testid='beast-core-modal-icon-close']"

# 高价阈值
HIGH_PRICE_THRESHOLD = 147.0
MAX_UPLOAD_ROWS = 4500

RANDOM_PRICE_SHOPS = []


def log(shop_name, msg): cb.log(shop_name, msg)


# ============================================================
# 主入口（按模式分发）
# ============================================================
def run(shop_name, port, mode="export", discount=0):
    """
    mode: "export"=导出改价, "query"=查询改价
    discount: 折扣（0/1/2/3），最终价 = 配置价 - discount
    """
    if mode == "query":
        run_query_adjust(shop_name, port, discount)
    else:
        run_export_adjust(shop_name, port, discount)


# ============================================================
# 导出改价（原有流程）
# ============================================================
def run_export_adjust(shop_name, port, discount=0):
    st = state_mod.get(shop_name)
    if not st:
        return
    log(shop_name, f"===== [导出改价] 开始 [{shop_name}] 折扣={discount} =====")

    p, browser, context, page = browser_mod.connect_edge(shop_name, port)
    if not p:
        cb.notify_result(shop_name, "连接Edge失败")
        _finalize(shop_name)
        return

    try:
        # ★ 改动：每个店铺独立的文件夹
        shop_work_dir = WORK_DIR / shop_name
        shop_work_dir.mkdir(parents=True, exist_ok=True)
        
        log(shop_name, f"📁 工作目录: {shop_work_dir}")
        set_download_path(shop_name, context, page, shop_work_dir)

        # 1. 打开报名记录页
        if not open_register_page(shop_name, page):
            cb.notify_result(shop_name, "打开页面失败")
            return

        # 2. 悬停"批量操作" → 批量导出报名记录
        if not export_register(shop_name, page):
            cb.notify_result(shop_name, "导出失败")
            return

        # 3. 确认导出
        if not confirm_export(shop_name, page):
            cb.notify_result(shop_name, "确认导出失败")
            return

        # 4. 等下载
        downloaded = wait_and_download(shop_name, page, shop_work_dir)
        if not downloaded:
            if st.should_exit:
                log(shop_name, "⏹ 用户停止")
                cb.notify_result(shop_name, "已停止")
                return
            log(shop_name, "❌ 未获取到下载文件")
            cb.notify_result(shop_name, "下载失败")
            return
        log(shop_name, f"✅ 已下载: {downloaded.name}")

        # 5. 改价
        new_files = adjust_price(shop_name, downloaded, shop_work_dir, discount)
        if not new_files:
            log(shop_name, "❌ 改价失败")
            cb.notify_result(shop_name, "改价失败")
            return
        
        log(shop_name, f"✅ 改价完成，共生成 {len(new_files)} 个文件")

        if st.should_exit:
            log(shop_name, "⏹ 用户停止，不再上传改价文件")
            cb.notify_result(shop_name, "已停止")
            return

        # 6. 关闭"批量操作记录"弹窗
        close_record_dialog(shop_name, page)

        # 7. 循环导入多批文件
        total_batches = len(new_files)
        log(shop_name, f"→ 共 {total_batches} 批需要导入")
        
        for i, file_path in enumerate(new_files, 1):
            if st.should_exit:
                log(shop_name, "⏹ 用户停止，终止后续批次上传")
                cb.notify_result(shop_name, "已停止")
                return
            log(shop_name, f"\n--- 导入第 {i}/{total_batches} 批 ({file_path.name}) ---")
            
            if not open_import_dialog(shop_name, page):
                cb.notify_result(shop_name, "打开导入失败")
                return

            if not upload_price_file(shop_name, page, file_path):
                cb.notify_result(shop_name, "上传失败")
                return

            if i < total_batches:
                close_all_modals(shop_name, page)
                page.wait_for_timeout(3000)
            else:
                close_success_modal(shop_name, page)

        # 8. 等结果
        check_result(shop_name, page)

    except Exception as e:
        log(shop_name, f"❌ 导出改价异常: {type(e).__name__}: {e}")
        cb.notify_result(shop_name, f"改价异常: {type(e).__name__}: {e}")
    finally:
        browser_mod.close_edge(shop_name, p, page)
        _finalize(shop_name)
# ============================================================
# 查询改价（新增）
# ============================================================
def run_query_adjust(shop_name, port, discount=0):
    st = state_mod.get(shop_name)
    if not st:
        return
    log(shop_name, f"===== [查询改价] 开始 [{shop_name}] 折扣={discount} =====")

    p, browser, context, page = browser_mod.connect_edge(shop_name, port)
    if not p:
        cb.notify_result(shop_name, "连接Edge失败")
        _finalize(shop_name)
        return

    try:
        # ★ 改动：每个店铺独立文件夹
        shop_work_dir = WORK_DIR / shop_name
        shop_work_dir.mkdir(parents=True, exist_ok=True)
        set_download_path(shop_name, context, page, shop_work_dir)

        # ---------- 1. 确保当天商品列表文件存在 ----------
        goods_file = _ensure_goods_file(shop_name, page, shop_work_dir) # 传入 work_dir
        if not goods_file:
            log(shop_name, "❌ 商品列表文件准备失败")
            cb.notify_result(shop_name, "商品文件失败")
            return
        log(shop_name, f"✅ 商品文件: {goods_file.name}")

        # ---------- 2. 读 activity_ids ----------
        try:
            from utils import load_config
            cfg = load_config()
            activity_ids = cfg.get("activity_ids", [])
        except Exception as e:
            log(shop_name, f"❌ 读取 config.json 失败: {e}")
            cb.notify_result(shop_name, "读取配置失败")
            return

        if not activity_ids:
            log(shop_name, "❌ 没有 activity_ids")
            cb.notify_result(shop_name, "无活动ID")
            return

        # ---------- 3. 打开活动记录页 ----------
        log(shop_name, "→ 打开活动记录页")
        try:
            page.goto(REGISTER_URL, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)
        except Exception as e:
            log(shop_name, f"❌ 打开活动记录页失败: {e}")
            cb.notify_result(shop_name, "打开页面失败")
            return

        # ---------- 4. 依次抓取每个活动的高价商品 ----------
        activity_map = {}
        query_failed = False
        for act_id in activity_ids:
            if wait_if_paused(shop_name):
                break
            log(shop_name, f"\n=== 查询活动 {act_id} ===")
            high_ids = _scrape_activity_high_price(shop_name, page, act_id)
            if st.should_exit:
                break
            if high_ids is None:
                log(shop_name, f"❌ 查询活动 {act_id} 失败")
                query_failed = True
                break
            if not high_ids:
                log(shop_name, f"  ℹ️ 活动 {act_id} 无高价商品")
                continue
            activity_map[act_id] = high_ids
            log(shop_name, f"  ✅ 活动 {act_id} 抓到 {len(high_ids)} 个高价商品")

        if st.should_exit:
            log(shop_name, "⏹ 用户停止")
            cb.notify_result(shop_name, "已停止")
            return
        if query_failed:
            cb.notify_result(shop_name, "查询失败")
            return
        if not activity_map:
            log(shop_name, "ℹ️ 所有活动都没有高价商品")
            cb.notify_result(shop_name, "无需改价")
            return

        # ---------- 5. 合并生成一个改价文件 ----------
        total = sum(len(v) for v in activity_map.values())
        log(shop_name, f"\n→ 合并生成改价文件（共 {total} 个商品，{len(activity_map)} 个活动）...")
        adjust_files = _generate_query_adjust_file(
            shop_name, goods_file, activity_map, discount, shop_work_dir  # 传入 work_dir
        )
        if not adjust_files:
            log(shop_name, "❌ 生成改价文件失败")
            cb.notify_result(shop_name, "生成文件失败")
            return
        log(shop_name, f"✅ 已生成 {len(adjust_files)} 个文件")

        # ---------- 6. 一次性上传 ----------
        total_batches = len(adjust_files)
        log(shop_name, f"→ 共 {total_batches} 批需要导入")
        
        for i, file_path in enumerate(adjust_files, 1):
            if st.should_exit:
                log(shop_name, "⏹ 用户停止，终止后续批次上传")
                cb.notify_result(shop_name, "已停止")
                return
            log(shop_name, f"\n--- 导入第 {i}/{total_batches} 批 ({file_path.name}) ---")
            
            if not _upload_from_activity_page(shop_name, page, file_path):
                log(shop_name, "❌ 上传失败")
                cb.notify_result(shop_name, "上传失败")
                return

            close_success_modal(shop_name, page)
            if i < total_batches:
                page.wait_for_timeout(3000)

        # ---------- 7. 等结果 ----------
        log(shop_name, "→ 所有批次导入请求已发送，开始等待最终结果...")
        check_result(shop_name, page)

    except Exception as e:
        log(shop_name, f"❌ 查询改价异常: {type(e).__name__}: {e}")
        cb.notify_result(shop_name, f"改价异常: {type(e).__name__}: {e}")
    finally:
        browser_mod.close_edge(shop_name, p, page)
        _finalize(shop_name)

def _finalize(shop_name):
    log(shop_name, f"🏁 店铺 [{shop_name}] 结束")
    state_mod.remove(shop_name)
    cb.notify_finished(shop_name)


# ============================================================
# 下载目录
# ============================================================
def set_download_path(shop_name, context, page, download_dir):
    path_str = str(download_dir.resolve())
    try:
        cdp = context.new_cdp_session(page)
        try:
            cdp.send("Browser.setDownloadBehavior", {
                "behavior": "allow",
                "downloadPath": path_str,
                "eventsEnabled": True,
            })
        except Exception:
            cdp.send("Page.setDownloadBehavior", {
                "behavior": "allow",
                "downloadPath": path_str,
            })
        log(shop_name, f"✅ 下载目录已设为: {path_str}")
    except Exception as e:
        log(shop_name, f"⚠️ 设置下载目录失败: {e}")


# ============================================================
# 商品列表文件准备
# ============================================================
def _ensure_goods_file(shop_name, page, work_dir):
    """
    确保当天商品列表文件存在。
    存在 → 直接返回
    不存在 → 去商品列表页导出，下载后改名。
    """
    today = datetime.now().strftime("%Y%m%d")
    goods_file = work_dir / f"商品列表_{shop_name}_{today}.xlsx"

    if goods_file.exists():
        log(shop_name, f"  ✅ 当天商品文件已存在，跳过导出: {goods_file.name}")
        return goods_file

    log(shop_name, "→ 打开商品列表页导出商品...")
    try:
        page.goto(GOODS_LIST_URL, wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
    except Exception as e:
        log(shop_name, f"❌ 打开商品列表页失败: {e}")
        return None

    # ★ 进门先清理弹窗
    force_clear_popups(shop_name, page)

    # ★ 等"更多"按钮出现（最多 30 秒）
    log(shop_name, "→ 等待【更多】按钮出现...")
    try:
        page.wait_for_selector(
            "span:text-is('更多')",
            timeout=30000,
            state="visible"
        )
        log(shop_name, "  ✅ 更多按钮已出现")
    except Exception:
        log(shop_name, "  ⚠️ 30 秒内未出现【更多】按钮，尝试继续")

    page.wait_for_timeout(500)

    # ★ 悬停"更多"
    log(shop_name, "→ 悬停【更多】")
    try:
        more_btn = page.locator("span:text-is('更多')").first
        if more_btn.count() == 0:
            log(shop_name, "❌ 找不到【更多】按钮")
            return None
        more_btn.hover()
        page.wait_for_timeout(1000)
    except Exception as e:
        log(shop_name, f"❌ hover 更多失败: {e}")
        return None

    # ★ 等菜单项 "Excel批量修改" 出现
    try:
        page.wait_for_selector(
            "text='Excel批量修改'",
            timeout=5000,
            state="visible"
        )
    except Exception:
        log(shop_name, "  ⚠️ 悬停后未出现菜单项")

    # ★ 点击菜单项"Excel批量修改"
    log(shop_name, "→ 点击【Excel批量修改】")
    try:
        page.locator("text='Excel批量修改'").first.click(timeout=5000)
        page.wait_for_timeout(1500)
    except Exception as e:
        log(shop_name, f"❌ 点击 Excel批量修改 失败: {e}")
        return None

    # 等弹窗里的"批量修改价格"tab出现
    try:
        page.wait_for_selector(
            "text='批量修改价格'",
            timeout=5000,
            state="visible"
        )
    except Exception:
        log(shop_name, "  ⚠️ 未出现'批量修改价格'tab")

    # 切"批量修改价格"tab
    log(shop_name, "→ 切到【批量修改价格】")
    try:
        page.locator("text='批量修改价格'").last.click(timeout=5000)
        page.wait_for_timeout(1500)
    except Exception as e:
        log(shop_name, f"❌ 切 tab 失败: {e}")
        return None

    # 点"导出商品"
    log(shop_name, "→ 点击【导出商品】")
    export_started_at = time.time()
    try:
        page.locator("text=/导出商品/").first.click(timeout=5000)
        page.wait_for_timeout(3000)
    except Exception as e:
        log(shop_name, f"❌ 点击导出商品失败: {e}")
        return None

    # 等下载文件
    log(shop_name, "  → 等待下载...")
    for _ in range(30):
        page.wait_for_timeout(1000)
        files = sorted(
            (p for p in work_dir.glob("导出商品价格_*.xlsx")
             if p.is_file() and p.stat().st_mtime >= export_started_at - 2),
            key=lambda x: x.stat().st_mtime, reverse=True
        )
        if files:
            latest = files[0]
            try:
                latest.rename(goods_file)
                log(shop_name, f"  ✅ 已下载并改名: {goods_file.name}")
                return goods_file
            except Exception as e:
                log(shop_name, f"  ⚠️ 改名失败: {e}，返回原文件")
                return latest

    log(shop_name, "  ❌ 30 秒内未检测到下载文件")
    return None

def force_close_upload_modal(shop_name, page):
    """精准关掉【导入成功提示】和【上传面板】，绝不误伤其他窗口"""
    log(shop_name, "→ 正在关闭弹窗...")
    
    # 1. 先点掉最顶层的“导入成功”提示框
    for _ in range(3):
        try:
            btn = page.locator("button:has-text('知道了')").last
            if btn.count() > 0 and btn.is_visible():
                btn.click(force=True, timeout=2000)
                log(shop_name, "  -> 点击了 [知道了]")
                page.wait_for_timeout(800)
        except Exception:
            pass

    # 2. 再关掉背景的“批量导入商品改价”大面板
    try:
        modal = page.locator("div[data-testid='beast-core-modal']").filter(has_text="批量导入商品改价").first
        if modal.count() > 0 and modal.is_visible():
            x_btn = modal.locator("[data-testid='beast-core-modal-icon-close']").first
            if x_btn.count() > 0 and x_btn.is_visible():
                x_btn.click(force=True, timeout=2000)
                log(shop_name, "  -> 关闭了 [上传面板]")
                page.wait_for_timeout(800)
    except Exception:
        pass

    # 3. 兜底按 ESC
    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(500)
    except Exception:
        pass

def force_clear_popups(shop_name, page):
    """强力清理页面上可能存在的各种引导/推荐弹窗"""
    # 1. 尝试按 ESC
    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
    except Exception:
        pass

    # 2. 尝试点击右上角的通用 X（最多尝试关2个叠在一起的弹窗）
    for _ in range(2):
        try:
            # 拼多多弹窗右上角的 X 通常带有这个 testid 或者 class
            x_btn = page.locator("[data-testid='beast-core-modal-icon-close'], .MDL_headerCloseIcon_5-183-0").last
            if x_btn.count() > 0 and x_btn.is_visible():
                x_btn.click(force=True, timeout=1000)
                page.wait_for_timeout(400)
        except Exception:
            pass

# ============================================================
# 活动页抓高价商品
# ============================================================
def _scrape_activity_high_price(shop_name, page, act_id):
    """
    在活动记录页查询指定活动，翻页抓取高价商品ID。
    返回 [商品ID...]
    """

    # ===== 新增：等待活动ID输入框出现 =====
    log(shop_name, f"  → 等待活动查询表单加载...")
    try:
        page.wait_for_selector(
            "[data-tracking-viewid='el_event_id_input_shared']",
            timeout=15000,
            state="visible"
        )
    except Exception:
        # 如果超时，顺便检查一下页面标题或特征，确认是不是被弹窗挡住了
        log(shop_name, "  ⚠️ 15秒内未等到活动ID输入框，尝试继续查找")
    # ===================================

    # ★ 新增：填 ID 前先清理弹窗
    force_clear_popups(shop_name, page)

    # 1. 在"活动ID"输入框填入活动ID
    try:
        input_el = page.locator(
            "[data-tracking-viewid='el_event_id_input_shared']"
        ).first
        if input_el.count() == 0:
            log(shop_name, "  ❌ 找不到活动ID输入框")
            return None
        input_el.fill("")
        input_el.fill(str(act_id))
        page.wait_for_timeout(300)
        log(shop_name, f"  ✅ 已填入活动ID: {act_id}")
    except Exception as e:
        log(shop_name, f"  ❌ 填活动ID失败: {e}")
        return None

    # 2. 点查询
    try:
        page.locator("button:has-text('查询')").first.click()
        page.wait_for_timeout(3000)
        try:
            page.wait_for_selector(
                "tr[data-testid='beast-core-table-body-tr']",
                timeout=15000,
                state="visible"
            )
        except Exception:
            pass
        page.wait_for_timeout(500)
    except Exception as e:
        log(shop_name, f"  ❌ 查询失败: {e}")
        return None

    # 3. 翻页抓取
    high_ids = []
    seen = set()
    page_no = 1
    max_pages = 50

    while page_no <= max_pages:
        if wait_if_paused(shop_name):
            break

        rows_info = page.evaluate("""
            () => {
                const out = [];
                document.querySelectorAll("tr[data-testid='beast-core-table-body-tr']").forEach(tr => {
                    if (tr.offsetParent === null) return;
                    const text = tr.innerText || "";
                    const m_id = text.match(/ID[:：]\\s*(\\d{8,})/);
                    if (!m_id) return;
                    // 提取"活动价：xxx"
                    const m1 = text.match(/活动价[：:]\\s*([\\d.]+)/);
                    // 提取"外场活动价：不低于 xxx"
                    const m2 = text.match(/外场活动价[：:]\\s*不低于\\s*([\\d.]+)/);
                    const p1 = m1 ? parseFloat(m1[1]) : 0;
                    const p2 = m2 ? parseFloat(m2[1]) : 0;
                    out.push({
                        id: m_id[1],
                        max_price: Math.max(p1, p2)
                    });
                });
                return out;
            }
        """)

        if not rows_info:
            log(shop_name, f"  第 {page_no} 页无数据")
            break

        # 判断本页是否全低价
        page_has_high = False
        new_high = 0
        for item in rows_info:
            gid = item["id"]
            if item["max_price"] > HIGH_PRICE_THRESHOLD:
                page_has_high = True
            if gid in seen:
                continue
            seen.add(gid)
            if item["max_price"] > HIGH_PRICE_THRESHOLD:
                high_ids.append(gid)
                new_high += 1

        log(shop_name, f"  第 {page_no} 页：本页 {len(rows_info)} 行，新增高价 {new_high} 个，累计 {len(high_ids)}")

        if not page_has_high:
            log(shop_name, "  ✅ 本页无高价，停止翻页")
            break

        # 下一页
        disabled = page.locator(
            "li[data-testid='beast-core-pagination-next'].PGT_disabled_5-183-0"
        ).count()
        if disabled > 0:
            log(shop_name, "  ✅ 已到最后一页")
            break

        next_btn = page.locator("li[data-testid='beast-core-pagination-next']").first
        if next_btn.count() == 0:
            break

        try:
            next_btn.click()
            page.wait_for_timeout(1500)
        except Exception as e:
            log(shop_name, f"  ⚠️ 翻页失败: {e}")
            break

        page_no += 1

    return high_ids


# ============================================================
# 生成查询改价的改价文件
# ============================================================
def _generate_query_adjust_file(shop_name, goods_file, activity_map, discount, work_dir):
    """
    合并生成一个改价文件。
    activity_map: {activity_id: [商品ID...]}
    """
    try:
        df_goods = pd.read_excel(str(goods_file), dtype=str)
    except Exception as e:
        log(shop_name, f"  ❌ 读商品文件失败: {e}")
        return None

    required = ["商品ID（必填）", "SKUID（必填，注意不是SKU编码）"]
    for col in required:
        if col not in df_goods.columns:
            log(shop_name, f"  ❌ 商品文件缺少列: {col}")
            return None

    pid_col = "商品ID（必填）"
    sku_col = "SKUID（必填，注意不是SKU编码）"

    # {商品ID: [SKUID,...]}
    sku_map = {}
    for _, row in df_goods.iterrows():
        pid = str(row.get(pid_col, "")).strip()
        sku = str(row.get(sku_col, "")).strip()
        if not pid or not sku:
            continue
        sku_map.setdefault(pid, []).append(sku)

    # 读 price_config
    with open(PRICE_CONFIG_FILE, "r", encoding="utf-8") as f:
        price_cfg = json.load(f)

    if df_goods.empty:
        log(shop_name, "  ❌ 商品文件为空")
        return None
    short_shop = _resolve_shop_name(
        shop_name, df_goods[pid_col].dropna().astype(str).tolist(), price_cfg
    )
    if short_shop is None:
        log(shop_name, "  ❌ 商品文件中的商品ID均未匹配到店铺")
        return None

    # {商品ID: 单价}
    price_map = {}
    for _g, pg in price_cfg.items():
        pids, price = _get_shop_config(pg, short_shop)
        if not pids or not price:
            continue
        for pid in pids:
            price_map[str(pid)] = price

    # ★ 遍历所有活动，每个活动下的每个商品都生成行
    output_rows = []
    total_high = 0
    matched_sku = 0
    matched_price = 0
    skipped_price = 0
    
    for act_id, high_ids in activity_map.items():
        for pid in high_ids:
            total_high += 1
            
            # 去 Excel 的 SKU 映射里找
            if pid not in sku_map:
                continue
            matched_sku += 1
            
            # 去 price_config 里找
            if pid not in price_map:
                continue
            matched_price += 1
            
            sku_list = sku_map[pid]
            final_price = round(price_map[pid] - discount, 2)
            if final_price <= 0:
                skipped_price += 1
                continue
            for sku in sku_list:
                output_rows.append({
                    "商品ID": pid,
                    "商品规格（skuID）": sku,
                    "活动ID": str(act_id),
                    "调价后活动价": final_price
                })

    if not output_rows:
        log(shop_name, "  ❌ 没有可生成的改价行")
        log(shop_name, f"     [诊断] 抓取到高价总数: {total_high}")
        log(shop_name, f"     [诊断] 在Excel商品列表里找到: {matched_sku}")
        log(shop_name, f"     [诊断] 在price_config里找到: {matched_price}")
        log(shop_name, f"     [诊断] 系统识别的店铺: {short_shop}")
        
        # 打印前 3 个抓到的 ID 和 Excel 里的 ID，对比一下
        sample_high = list(activity_map.values())[0][:3]
        sample_sku = list(sku_map.keys())[:3]
        log(shop_name, f"     [对比] 活动抓取ID: {sample_high}")
        log(shop_name, f"     [对比] Excel内ID: {sample_sku}")
        return None

    log(shop_name, f"  ✅ 生成 {len(output_rows)} 行")
    if skipped_price:
        log(shop_name, f"  ⚠️ 已跳过 {skipped_price} 个调价后价格不大于 0 的商品")

    df_output = pd.DataFrame(output_rows)

    # 使用 work_dir
    base_name = f"{shop_name}-活动价批量修改结果"
    return _write_excel_chunks(shop_name, df_output, work_dir, base_name)
# ============================================================
# 活动页上传（兼容两种入口）
# ============================================================
def _upload_from_activity_page(shop_name, page, file_path):
    """
    兼容两种入口，都进入同一个弹窗，由 upload_price_file 完成上传。
      A. 悬停"批量操作" → 菜单点"批量导入商品改价"
      B. 外层直接有"批量导入商品改价"按钮
    """
    entered = False

    # 入口 A：菜单
    if _hover_batch_op(shop_name, page):
        try:
            menu_item = page.locator(f"text='{SEL_IMPORT_ENTRY_TEXT}'").last
            if menu_item.count() > 0 and menu_item.is_visible():
                log(shop_name, "  [上传] 走菜单入口")
                menu_item.click(timeout=5000)
                page.wait_for_timeout(1500)
                entered = True
        except Exception:
            pass

    # 入口 B：外层按钮
    if not entered:
        try:
            outer_btn = page.locator(
                f"button:has-text('{SEL_IMPORT_ENTRY_TEXT}')"
            ).first
            if outer_btn.count() > 0 and outer_btn.is_visible():
                log(shop_name, "  [上传] 走直接按钮入口")
                outer_btn.click(timeout=5000)
                page.wait_for_timeout(1500)
                entered = True
        except Exception:
            pass

    if not entered:
        log(shop_name, "  ❌ 找不到上传入口")
        return False

    # 弹窗里点"导入商品并改价"
    return upload_price_file(shop_name, page, file_path)

# ============================================================
# 改价核心逻辑
# ============================================================
def _jitter_price(base_price):
    delta = random.uniform(-0.1, 0.1)
    return round(float(base_price) + delta, 2)


def _get_shop_config(product_group, shop_name):
    shops = product_group.get("店铺", {})
    shop_data = shops.get(shop_name)
    if shop_data is None:
        return [], 0.0
    product_ids = shop_data.get("product_ids", [])
    if not product_ids:
        return [], 0.0
    price = shop_data.get("price")
    if price is None or price == 0:
        price = product_group.get("default_price", 0.0)
    return product_ids, price


def _find_shop_by_product_id(product_id, config):
    pid_str = str(product_id).strip()
    if not pid_str:
        return None
    for _group_name, product_group in config.items():
        shops = product_group.get("店铺", {})
        for shop_name, shop_data in shops.items():
            product_ids = shop_data.get("product_ids", [])
            if any(str(pid).strip() == pid_str for pid in product_ids):
                return shop_name
    return None


def _resolve_shop_name(preferred_shop, product_ids, config):
    """优先使用当前任务所属店铺，避免因首行商品未配置而整单失败。"""
    for product_group in config.values():
        if not isinstance(product_group, dict):
            continue
        if preferred_shop in (product_group.get("店铺") or {}):
            return preferred_shop
    for pid in product_ids:
        found = _find_shop_by_product_id(pid, config)
        if found:
            return found
    return None

def _write_excel_chunks(shop_name, df_output, output_dir, base_name):
    """将 DataFrame 拆分并写入多个 Excel，返回文件列表"""
    files = []
    total_rows = len(df_output)
    if total_rows == 0:
        return []

    total_batches = (total_rows - 1) // MAX_UPLOAD_ROWS + 1

    for idx in range(0, total_rows, MAX_UPLOAD_ROWS):
        chunk = df_output.iloc[idx : idx + MAX_UPLOAD_ROWS]
        batch_idx = idx // MAX_UPLOAD_ROWS + 1

        if total_batches == 1:
            filename = f"{base_name}.xlsx"
        else:
            filename = f"{base_name}_{batch_idx}.xlsx"

        output_file = Path(output_dir) / filename

        try:
            wb_out = load_workbook(str(TEMPLATE_FILE))
            ws_out = wb_out.active

            max_r = ws_out.max_row
            if max_r > 2:
                ws_out.delete_rows(3, max_r - 2)

            instruction_text = ws_out["A1"].value or ""
            ws_out["A1"] = instruction_text
            if "A1:D1" not in [str(rng) for rng in ws_out.merged_cells.ranges]:
                ws_out.merge_cells("A1:D1")
            ws_out["A1"].alignment = Alignment(wrap_text=True, horizontal="left", vertical="center")

            headers = ["商品ID", "商品规格（skuID）", "活动ID", "调价后活动价"]
            for c_idx, h in enumerate(headers, 1):
                ws_out.cell(row=2, column=c_idx, value=h)
            for r_idx, row in enumerate(chunk.itertuples(index=False), start=3):
                for c_idx, value in enumerate(row, 1):
                    if c_idx <= 3:
                        # 模板要求商品ID / SKU / 活动ID 为整数数字格式。
                        text = str(value).strip()
                        if text.endswith(".0"):
                            text = text[:-2]
                        if not text.isdigit():
                            raise ValueError(f"第 {r_idx} 行第 {c_idx} 列不是有效整数: {value!r}")
                        ws_out.cell(row=r_idx, column=c_idx, value=int(text))
                    else:
                        # 价格写成数值并保留两位小数，不能作为文本上传。
                        price_val = round(float(value), 2)
                        if price_val <= 0:
                            raise ValueError(f"第 {r_idx} 行价格必须大于 0: {value!r}")
                        cell = ws_out.cell(row=r_idx, column=c_idx, value=price_val)
                        cell.number_format = "0.00"

            wb_out.save(str(output_file))
            files.append(output_file)
            log(shop_name, f"  ✅ 已生成: {output_file.name} ({len(chunk)}行)")
        except Exception as e:
            log(shop_name, f"  ❌ 生成输出文件失败: {e}")
            return []

    return files

def adjust_price(shop_name, record_file, output_dir, discount=0):
    """
    导出改价：处理报名记录文件，生成 {shop_name}-活动价批量修改结果.xlsx
    """
    record_file = Path(record_file)
    output_dir = Path(output_dir)

    if not TEMPLATE_FILE.exists():
        log(shop_name, f"❌ 模板文件不存在: {TEMPLATE_FILE}")
        return None
    if not PRICE_CONFIG_FILE.exists():
        log(shop_name, f"❌ 商品配置不存在: {PRICE_CONFIG_FILE}")
        return None

    with open(PRICE_CONFIG_FILE, "r", encoding="utf-8") as f:
        config = json.load(f)

    try:
        df_records = pd.read_excel(str(record_file), dtype=str)
    except Exception as e:
        log(shop_name, f"❌ 读取报名记录失败: {e}")
        return None

    for col in ["活动ID", "商品ID", "规格ID"]:
        if col not in df_records.columns:
            log(shop_name, f"❌ 文件缺少列: {col}")
            return None

    if df_records.empty:
        log(shop_name, "❌ 报名记录为空")
        return None

    record_ids = df_records["商品ID"].dropna().astype(str).str.strip().tolist()
    short_shop = _resolve_shop_name(shop_name, record_ids, config)
    if short_shop is None:
        log(shop_name, "❌ 报名记录中的商品ID均未匹配到店铺")
        return None
    log(shop_name, f"  📄 识别为店铺: {short_shop}")

    use_random = short_shop in RANDOM_PRICE_SHOPS

    price_map = {}
    for _g, pg in config.items():
        pids, price = _get_shop_config(pg, short_shop)
        if not pids or not price:
            continue
        for pid in pids:
            price_map[str(pid)] = _jitter_price(price) if use_random else price

    if not price_map:
        log(shop_name, f"⚠️ 店铺 {short_shop} 无价格配置")
        return None

    df_records["商品ID_str"] = df_records["商品ID"].astype(str)
    df_matched = df_records[df_records["商品ID_str"].isin(price_map.keys())].copy()
    if df_matched.empty:
        log(shop_name, f"⚠️ 没有匹配到任何商品")
        return None

    df_matched = df_matched.drop_duplicates(
        subset=["商品ID", "规格ID", "活动ID"], keep="first"
    )
    log(shop_name, f"  ✅ 匹配 {len(df_matched)} 条（去重后）")

    df_output = pd.DataFrame()
    df_output["商品ID"] = df_matched["商品ID"]
    df_output["商品规格（skuID）"] = df_matched["规格ID"]
    df_output["活动ID"] = df_matched["活动ID"]
    target_prices = df_matched["商品ID_str"].map(price_map).apply(
        lambda x: round(float(x) - discount, 2) if isinstance(x, (int, float)) else None
    )
    valid_mask = target_prices.notna() & (target_prices > 0)
    skipped_prices = int((~valid_mask).sum())
    if skipped_prices:
        log(shop_name, f"  ⚠️ 已跳过 {skipped_prices} 条调价后价格不大于 0 的记录")
    df_output = df_output[valid_mask].copy()
    df_output["调价后活动价"] = target_prices[valid_mask].astype(float)
    if df_output.empty:
        log(shop_name, "❌ 没有有效调价记录")
        return None

    # 使用传入的 output_dir
    base_name = f"{shop_name}-活动价批量修改结果"
    return _write_excel_chunks(shop_name, df_output, output_dir, base_name)


# ============================================================
# 浏览器操作
# ============================================================
def open_register_page(shop_name, page):
    log(shop_name, "→ 打开活动报名记录页")
    try:
        page.goto(REGISTER_URL, wait_until="domcontentloaded")
    except Exception as e:
        log(shop_name, f"❌ 打开页面失败: {e}")
        return False

    # 等页面的主搜索区渲染出来（用"查询"按钮做信号）
    try:
        page.wait_for_selector(
            "button:has-text('查询')",
            timeout=30000,
            state="visible"
        )
        log(shop_name, "  ✅ 页面已加载完成")
    except Exception:
        log(shop_name, "  ⚠️ 30 秒内未检测到查询按钮")

   # ★ 新增：进门先清理可能弹出的推荐窗
    force_clear_popups(shop_name, page)

    page.wait_for_timeout(500)
    return True

def _hover_batch_op(shop_name, page):
    """循环重试找"批量操作"按钮并 hover，最多 10 秒"""
    for _ in range(20):
        try:
            # 每次尝试前按一下 ESC，清理可能存在的隐形遮罩
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)

            trigger = page.locator(SEL_BATCH_OP).first
            if trigger.count() > 0 and trigger.is_visible():
                trigger.hover()
                page.wait_for_timeout(800)
                return True
        except Exception:
            pass
        page.wait_for_timeout(500)

    log(shop_name, "  ⚠️ 10 秒内未找到可见的【批量操作】按钮")
    return False

def export_register(shop_name, page):
    log(shop_name, "→ 悬停【批量操作】")
    if not _hover_batch_op(shop_name, page):
        log(shop_name, "❌ 找不到【批量操作】")
        return False

    log(shop_name, "→ 点击【批量导出报名记录】")
    try:
        page.locator(SEL_EXPORT_ITEM).first.click()
        page.wait_for_timeout(1500)
        return True
    except Exception as e:
        log(shop_name, f"❌ 点击导出失败: {e}")
        return False


def confirm_export(shop_name, page):
    log(shop_name, "→ 点击【确认导出】")
    try:
        page.locator(SEL_CONFIRM_EXPORT).first.click(timeout=8000)
        page.wait_for_timeout(2000)
        return True
    except Exception as e:
        log(shop_name, f"❌ 确认导出失败: {e}")
        return False


def wait_and_download(shop_name, page, save_dir):
    log(shop_name, "→ 等待导出完成...")
    download_started_at = time.time()

    for attempt in range(150):
        if not state_mod.get(shop_name):
            return None
        if wait_if_paused(shop_name):
            return None

        clicked = _click_refresh(page)
        if attempt == 0:
            log(shop_name, f"  [诊断] 第一次刷新: {clicked}")

        page.wait_for_timeout(2000)

        try:
            modal = page.locator(
                "div[data-testid='beast-core-modal']:has-text('批量操作记录')"
            ).first
            if modal.count() == 0:
                continue

            first_row = modal.locator("tr[data-testid='beast-core-table-body-tr']").first
            if first_row.count() == 0:
                continue

            row_text = first_row.inner_text().replace("\n", " | ")
            if attempt == 0:
                log(shop_name, f"  [诊断] 弹窗第一行: {row_text[:120]}")

            if "导出成功" in row_text:
                download_link = first_row.locator(
                    "a[data-tracking-impr-viewid='record_download']"
                )
                if download_link.count() > 0 and download_link.is_visible():
                    download_link.click()
                    log(shop_name, f"  ✅ 第 {attempt+1} 次刷新后点到了【下载】")
                    break
        except Exception as e:
            if attempt == 0:
                log(shop_name, f"  [诊断] 异常: {e}")

        if attempt % 5 == 4:
            log(shop_name, f"  ⏳ 第 {attempt+1} 次刷新...")
    else:
        log(shop_name, "❌ 300 秒内导出未完成")
        return None

    downloaded = _wait_for_new_download(
        save_dir, "报名记录信息-*.xlsx", download_started_at, timeout_sec=30
    )
    if downloaded:
        log(shop_name, f"  📁 最新文件: {downloaded.name}")
        return downloaded
    log(shop_name, "  ⚠️ 30 秒内未找到本次新下载的文件")
    return None


def _wait_for_new_download(save_dir, pattern, since, timeout_sec=30):
    """只接受本次导出开始后生成且大小稳定的新文件，避免复用上次下载结果。"""
    deadline = time.monotonic() + timeout_sec
    last_size = None
    stable_rounds = 0
    while time.monotonic() < deadline:
        candidates = []
        for p in Path(save_dir).glob(pattern):
            try:
                if p.is_file() and p.stat().st_size > 0 and p.stat().st_mtime >= since - 2:
                    candidates.append(p)
            except OSError:
                continue
        if candidates:
            latest = max(candidates, key=lambda x: x.stat().st_mtime)
            size = latest.stat().st_size
            if size == last_size:
                stable_rounds += 1
                if stable_rounds >= 2:
                    return latest
            else:
                last_size = size
                stable_rounds = 0
        time.sleep(0.5)
    return None


def _click_refresh(page):
    for sel in [
        "span[class*='record-export-list-modal_refresh']",
        "span:has(svg[data-testid='beast-core-icon-refresh'])",
        "span:has-text('刷新')",
    ]:
        try:
            loc = page.locator(sel).last
            if loc.count() > 0 and loc.is_visible():
                loc.click()
                return f"locator:{sel}"
        except Exception:
            continue

    try:
        result = page.evaluate("""
            () => {
                const modals = document.querySelectorAll("[data-testid='beast-core-modal'], .MDL_outerWrapper_5-183-0");
                for (const modal of modals) {
                    if (!modal.offsetParent) continue;
                    const text = modal.innerText || "";
                    if (!text.includes("批量操作记录")) continue;
                    const els = modal.querySelectorAll("span");
                    for (const el of els) {
                        const t = (el.innerText || "").trim();
                        if (t === "刷新" && el.offsetParent !== null) {
                            el.click();
                            return "js_clicked";
                        }
                    }
                }
                return "not_found";
            }
        """)
        return f"js:{result}"
    except Exception as e:
        return f"js_error:{e}"


def close_record_dialog(shop_name, page):
    log(shop_name, "→ 关闭【批量操作记录】弹窗")
    try:
        x_btn = page.locator(SEL_CLOSE_MODAL).last
        if x_btn.count() > 0 and x_btn.is_visible():
            x_btn.click(force=True)
            page.wait_for_timeout(1000)
            return True
    except Exception:
        pass
    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(800)
    except Exception:
        pass
    return True


def open_import_dialog(shop_name, page):
    log(shop_name, "→ 悬停【批量操作】")
    if not _hover_batch_op(shop_name, page):
        log(shop_name, "❌ 找不到【批量操作】")
        return False

    log(shop_name, "→ 点击【批量导入商品改价】")
    try:
        page.locator(SEL_IMPORT_ITEM).first.click()
        page.wait_for_timeout(1500)
        return True
    except Exception as e:
        log(shop_name, f"❌ 点击导入菜单失败: {e}")
        return False


def upload_price_file(shop_name, page, file_path):
    log(shop_name, f"→ 上传: {file_path.name}")

    # 弹窗里的"导入商品并改价"按钮
    btn = page.locator(
        "div[data-testid='beast-core-modal'] button:has-text('导入商品并改价')"
    ).last
    if btn.count() == 0 or not btn.is_visible():
        btn = page.locator("button:has-text('导入商品并改价')").last

    try:
        with page.expect_file_chooser(timeout=15000) as fc_info:
            btn.click(timeout=8000)
        fc_info.value.set_files(str(file_path))
        log(shop_name, "  ✅ 已选择文件，等待处理...")
        page.wait_for_timeout(2500)
        return True
    except Exception as e:
        log(shop_name, f"❌ 上传失败: {e}")
        return False
def close_success_modal(shop_name, page):
    """只关掉前台的小提示框（导入成功/知道了）"""
    log(shop_name, "→ 关闭【导入成功】提示")
    try:
        ack = page.locator("button:has-text('知道了')").last
        if ack.count() > 0 and ack.is_visible():
            ack.click()
            page.wait_for_timeout(1000)
            return True
    except Exception:
        pass
    
    # 兜底按一下 Esc，但不要强关大面积遮罩
    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(500)
    except Exception:
        pass
    return False


def close_all_modals(shop_name, page):
    """暴力关闭所有弹窗（用于中间批次释放页面）"""
    close_success_modal(shop_name, page)
    
    log(shop_name, "→ 强制清理所有遮罩弹窗")
    for _ in range(3):
        try:
            x_btn = page.locator("[data-testid='beast-core-modal-icon-close']").last
            if x_btn.count() > 0 and x_btn.is_visible():
                x_btn.click(force=True, timeout=3000)
                page.wait_for_timeout(500)
        except Exception:
            pass
        try:
            page.keyboard.press("Escape")
            page.wait_for_timeout(500)
        except Exception:
            pass

def check_result(shop_name, page):
    log(shop_name, "→ 等待改价结果...")

    # ==========================================
    # 1. 确保【批量操作记录】弹窗存在
    # ==========================================
    for _ in range(5):
        try:
            modal = page.locator("div[data-testid='beast-core-modal']").filter(has_text="批量操作记录").first
            # 如果弹窗不存在或者不可见，直接点页面上的按钮呼出
            if modal.count() == 0 or not modal.is_visible():
                log(shop_name, "  → 未发现记录弹窗，点击页面【批量操作记录】按钮...")
                btn = page.locator("button:has-text('批量操作记录')").first
                if btn.count() == 0:
                    btn = page.locator("text='批量操作记录'").first
                
                if btn.count() > 0 and btn.is_visible():
                    btn.click(timeout=3000)
                    page.wait_for_timeout(1500)
            
            # 再次检查，如果出来了就跳出循环
            if page.locator("div[data-testid='beast-core-modal']").filter(has_text="批量操作记录").count() > 0:
                break
        except Exception as e:
            log(shop_name, f"  ⚠️ 呼出记录弹窗异常: {e}")
            page.wait_for_timeout(1000)

    # ==========================================
    # 2. 确保在“批量导入商品改价”Tab 下
    # ==========================================
    try:
        modal = page.locator("div[data-testid='beast-core-modal']").filter(has_text="批量操作记录").first
        import_tab = modal.locator("text='批量导入商品改价'").last
        if import_tab.count() > 0 and import_tab.is_visible():
            import_tab.click()
            page.wait_for_timeout(1000)
            log(shop_name, "  → 已切到【批量导入商品改价】tab")
    except Exception as e:
        log(shop_name, f"  ⚠️ 切换 Tab 异常: {e}")

    # ==========================================
    # 3. 循环刷新等待结果 (150次 * 2秒 = 300秒)
    # ==========================================
    for attempt in range(150):
        if not state_mod.get(shop_name):
            return
        if wait_if_paused(shop_name):
            cb.notify_result(shop_name, "已停止")
            return False

        # 每次刷新前，兜底清理可能迟到的“知道了”提示
        try:
            ack = page.locator("button:has-text('知道了')").last
            if ack.count() > 0 and ack.is_visible():
                ack.click(force=True, timeout=2000)
                page.wait_for_timeout(500)
        except Exception:
            pass

        # 点击刷新
        clicked = _click_refresh(page)
        if attempt == 0:
            log(shop_name, f"  [诊断] 第一次刷新: {clicked}")

        page.wait_for_timeout(2000)

        try:
            # 每次读取前，确保弹窗还在（防止弹窗被意外刷没）
            modal = page.locator("div[data-testid='beast-core-modal']").filter(has_text="批量操作记录").first
            if modal.count() == 0 or not modal.is_visible():
                # 如果没在，重新点一下按钮
                btn = page.locator("button:has-text('批量操作记录')").first
                if btn.count() == 0:
                    btn = page.locator("text='批量操作记录'").first
                if btn.count() > 0:
                    btn.click(timeout=3000)
                    page.wait_for_timeout(1000)
                modal = page.locator("div[data-testid='beast-core-modal']").filter(has_text="批量操作记录").first

            first_row = modal.locator("tr[data-testid='beast-core-table-body-tr']").first
            if first_row.count() == 0:
                continue

            # 读取表格第一行的文本状态
            row_text = first_row.inner_text().replace("\n", " | ")
            if attempt == 0:
                log(shop_name, f"  [诊断] 弹窗第一行: {row_text[:120]}")

            # 判断结果
            if "改价操作完成" in row_text or "改价操作成功" in row_text:
                log(shop_name, "✅ 改价成功")
                cb.notify_result(shop_name, "改价成功")
                return True
                
            if "改价操作失败" in row_text:
                log(shop_name, f"❌ 改价失败: {row_text[:200]}")
                cb.notify_result(shop_name, "改价失败")
                return False
                
        except Exception as e:
            if attempt == 0:
                log(shop_name, f"  [诊断] 检查异常: {e}")

        if attempt % 5 == 4:
            log(shop_name, f"  ⏳ 第 {attempt+1} 次刷新...")

    log(shop_name, "⚠️ 300 秒内未得到改价结果")
    cb.notify_result(shop_name, "结果超时")
    return False
