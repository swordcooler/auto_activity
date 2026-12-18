# -*- coding: utf-8 -*-
"""收单平台对接：同步商品、查收货价、批量改价"""

import re
import json
import time
from pathlib import Path

import requests

from paths import BASE_DIR


CONFIG_FILE = BASE_DIR / "config.json"
PRICE_CONFIG_FILE = BASE_DIR / "price_config.json"
PRICE_CACHE_FILE = BASE_DIR / "shoucan_price_cache.json"
IMG_EXTS = [".jpeg", ".jpg", ".png"]
PATH_UPLOAD = "/admin/upload.php"
PATH_UPDATE = "/api/admin/shangpingxiangqingxiugai.php"
PATH_LIST = "/api/admin/index3-api.php"
PATH_CREATE = "/api/admin/lurushangping.php"
PATH_BATCH_PRICE = "/api/admin/pilianggaijia.php"

TIMEOUT = 30
DELAY = 0.3


# ============================================================
# 基础
# ============================================================
def _load_config():
    with open(CONFIG_FILE, encoding="utf-8") as f:
        return json.load(f)


def _load_price_config():
    with open(PRICE_CONFIG_FILE, encoding="utf-8") as f:
        return json.load(f)


def norm_id(v):
    if v is None:
        return None
    s = str(v).strip()
    if not s or s.lower() == "nan":
        return None
    if s.endswith(".0"):
        s = s[:-2]
    return s if s.isdigit() else None


def build_session(cookie=None, base_url=None):
    cfg = _load_config()
    sc = cfg.get("shoucan", {})
    if cookie is None:
        cookie = sc.get("cookie", "")
    if base_url is None:
        base_url = sc.get("base_url", "").rstrip("/")
    if not cookie or not base_url:
        raise Exception("config.json 缺 shoucan.cookie / base_url")

    session = requests.Session()
    session.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Referer": f"{base_url}/",
        "Cookie": cookie,
    })
    return session, base_url


# ============================================================
# 商品组工具
# ============================================================
def get_ranbao_first_id(price_cfg, group_name):
    """拿商品组下然宝的第一个商品ID"""
    group = price_cfg.get(group_name, {})
    shops = group.get("店铺", {}) or {}
    ranbao = shops.get("然宝", {}) or {}
    pids = ranbao.get("product_ids", []) or []
    for p in pids:
        n = norm_id(p)
        if n:
            return n
    return None


def get_group_all_ids(price_cfg, group_name):
    """拿商品组下所有店铺的所有商品ID"""
    group = price_cfg.get(group_name, {})
    shops = group.get("店铺", {}) or {}
    all_ids = []
    for shop_name, shop_data in shops.items():
        if not isinstance(shop_data, dict):
            continue
        pids = shop_data.get("product_ids", []) or []
        for p in pids:
            n = norm_id(p)
            if n:
                all_ids.append(n)
    # 去重，保序
    seen = set()
    out = []
    for i in all_ids:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


# ============================================================
# 查商品列表（翻页）
# ============================================================
def _list_shop_products(session, base_url, shop_id, log_fn=None, stop_flag=None):
    """翻页拉取某店铺所有商品编号，返回 set"""
    all_ids = set()
    page = 1
    fenyei = 100
    max_pages = 1

    while True:
        if stop_flag and stop_flag():
            raise RuntimeError("用户停止")
        data = {
            "p": page,
            "fenyei": fenyei,
            "sousuo": "",
            "dianming": str(shop_id),
            "quanbushangping": "全部商品",
            "paixufangshi": "默认排序",
        }
        try:
            r = session.post(base_url + PATH_LIST, data=data, timeout=TIMEOUT)
        except Exception as e:
            if log_fn:
                log_fn(f"    ⚠️ 第 {page} 页失败: {type(e).__name__}: {e}")
            raise RuntimeError(f"第 {page} 页请求失败: {type(e).__name__}: {e}") from e

        if not r.ok:
            if log_fn:
                log_fn(f"    ⚠️ 第 {page} 页 HTTP {r.status_code}")
            raise RuntimeError(f"第 {page} 页 HTTP {r.status_code}")

        html = r.text
        if "未登录" in html or "请登录" in html:
            raise Exception("cookie 失效（未登录）")

        # 抓"共N条/M页"
        m = re.search(r'共\s*(\d+)\s*条\s*/\s*(\d+)\s*页', html)
        if m:
            total_count = int(m.group(1))
            max_pages = int(m.group(2))
            if page == 1 and log_fn:
                log_fn(f"    平台报告: 共 {total_count} 条 / {max_pages} 页")

        ids = re.findall(r'name="optionGroup"\s+value="(\d+)"', html)
        if not ids:
            ids = re.findall(r'value="(\d{8,})"\s+name="optionGroup"', html)

        for i in ids:
            all_ids.add(i)

        if log_fn:
            log_fn(f"    第 {page} 页: 本页 {len(ids)} 条（累计 {len(all_ids)}）")

        # 判断终止
        if m and page >= max_pages:
            break
        if not m and len(ids) < fenyei:
            # 抓不到"共N页"时，退回老逻辑
            break
        if m and page < max_pages and not ids:
            raise RuntimeError(f"第 {page} 页为空，但平台报告共 {max_pages} 页，列表不完整")

        page += 1
        time.sleep(DELAY)

    return all_ids
# ============================================================
# 创建商品
# ============================================================
def _create_product(session, base_url, shop_id, name, bianhao):
    data = {
        "dianpu": str(shop_id),
        "shangpingmingcheng": name,
        "shangpingbianhao": str(bianhao),
        "jiage": "0",
    }
    try:
        r = session.post(base_url + PATH_CREATE, data=data, timeout=TIMEOUT)
        if not r.ok:
            return False, f"HTTP {r.status_code}"
        text = (r.text or "").strip()
        if text == "" or "成功" in text:
            return True, "成功"
        return False, text[:100]
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"

def _get_image_dir():
    cfg = _load_config()
    d = cfg.get("shoucan", {}).get("image_dir", "")
    if not d:
        return None
    return Path(d)


def _find_local_image(product_name):
    """找本地图片，返回 Path 或 None"""
    base = _get_image_dir()
    if not base:
        return None
    for ext in IMG_EXTS:
        p = base / f"{product_name}{ext}"
        if p.exists():
            return p
    return None


def _find_record_id(session, base_url, shop_id, bianhao):
    """用编号搜列表，返回 (record_id, price) 或 (None, None)"""
    data = {
        "p": "1",
        "fenyei": "20",
        "sousuo": str(bianhao),
        "dianming": str(shop_id),
        "quanbushangping": "全部商品",
        "paixufangshi": "默认排序",
    }
    try:
        r = session.post(base_url + PATH_LIST, data=data, timeout=TIMEOUT)
    except Exception:
        return None, None
    if not r.ok:
        return None, None

    html = r.text
    row = _find_row_by_bianhao(html, bianhao)
    if row is None:
        return None, None
    m_id = re.search(r'class="bianji"\s+id="(\d+)"', row)
    if not m_id:
        m_id = re.search(r'id="(\d+)"[^>]*class="bianji"', row)
    record_id = m_id.group(1) if m_id else None

    m_price = re.search(r'color:\s*#0d6efd[^>]*>\s*([\d.]+)\s*<', row)
    price = m_price.group(1) if m_price else "0"
    return record_id, price


def _find_row_by_bianhao(html, bianhao):
    """在列表页 HTML 中精确匹配商品编号所在行，避免误用其它行的价格。"""
    target = str(bianhao).strip()
    rows = re.findall(r'<tr id="haha".*?</tr>', html or "", re.S)
    for row in rows:
        m_bh = re.search(r'<td>\s*(\d{8,})\s*</td>', row)
        if m_bh and m_bh.group(1) == target:
            return row
    return None


def _upload_and_update_image(session, base_url, shop_id, product_name, bianhao):
    """
    新建商品后：上传图片 + 更新商品。
    返回 (ok, msg)
    """
    img_path = _find_local_image(product_name)
    if not img_path:
        return False, "本地无图"

    record_id, price = _find_record_id(session, base_url, shop_id, bianhao)
    if not record_id:
        return False, "搜不到刚创建的记录"

    # 上传
    f = open(img_path, "rb")
    try:
        files = {"image": (img_path.name, f, "image/jpeg")}
        data = {"id": str(record_id), "type": "shangping"}
        r = session.post(base_url + PATH_UPLOAD, files=files, data=data, timeout=60)
    except Exception as e:
        return False, f"上传异常: {type(e).__name__}"
    finally:
        f.close()

    if not r.ok or "成功" not in (r.text or ""):
        return False, f"上传失败: {(r.text or '')[:80]}"

    # 更新
    chima = json.dumps([["", record_id], [price or "0", record_id]], ensure_ascii=False)
    data = {
        "id": str(record_id),
        "shangping": product_name,
        "guige": "",
        "jiage": "",
        "chima": chima,
        "paixu": "0",
        "shouhouyongjin": "0",
        "xianshi": "0",
        "shangpingleixing": "0",
        "dianpu": str(shop_id),
        "spbianhao": str(bianhao),
    }
    try:
        r = session.post(base_url + PATH_UPDATE, data=data, timeout=30)
    except Exception as e:
        return False, f"更新异常: {type(e).__name__}"

    if not r.ok:
        return False, f"更新失败: HTTP {r.status_code}"
    resp = (r.text or "").strip()
    fail_kw = ["失败", "错误", "无效", "不存在", "已存在", "参数错误"]
    if any(k in resp for k in fail_kw):
        return False, f"更新失败: {resp[:80]}"
    return True, "OK"

# ============================================================
# 同步商品（增量）
# ============================================================
def sync_products(log_fn, stop_flag=None):
    """
    同步商品：对每个店铺，拉取收单平台已有商品，和 price_config 对比，创建缺的。
    返回汇总 dict。
    """
    cfg = _load_config()
    shops_cfg = cfg.get("shops", {})
    price_cfg = _load_price_config()
    session, base_url = build_session()

    # 收集每个店铺的目标商品：{short_name: {pid: group_name}}
    shop_pids = {}
    for group_name, group in price_cfg.items():
        if not isinstance(group, dict):
            continue
        shops_in_group = group.get("店铺", {})
        if not isinstance(shops_in_group, dict):
            continue
        for short_name, shop_data in shops_in_group.items():
            if not isinstance(shop_data, dict):
                continue
            pids = shop_data.get("product_ids", []) or []
            bucket = shop_pids.setdefault(short_name, {})
            for pid in pids:
                n = norm_id(pid)
                if n:
                    bucket[n] = group_name

    total_created = 0
    total_skipped = 0
    total_failed = 0

    for short_name, sc in shops_cfg.items():
        if stop_flag and stop_flag():
            log_fn("⏹ 用户停止")
            break
        shop_id = sc.get("shop_id")
        if not shop_id:
            log_fn(f"\n⏭ [{short_name}] 未配置 shop_id，跳过")
            continue

        display = sc.get("full_shop_name", short_name)
        log_fn(f"\n{'=' * 50}")
        log_fn(f"店铺: {short_name} ({display})  shop_id={shop_id}")
        log_fn(f"{'=' * 50}")

        target = shop_pids.get(short_name, {})
        log_fn(f"  price_config 中商品数: {len(target)}")

        log_fn(f"  → 拉取收单平台已有商品...")
        try:
            existing = _list_shop_products(session, base_url, shop_id, log_fn, stop_flag)
        except Exception as e:
            log_fn(f"  ❌ 拉取失败: {e}，跳过该店铺")
            continue
        log_fn(f"  收单平台已有: {len(existing)} 个（对比：price_config 中 {len(target)} 个）")

        to_create = []
        for pid, gname in target.items():
            if pid in existing:
                total_skipped += 1
                continue
            to_create.append((pid, gname))

        log_fn(f"  待创建: {len(to_create)} 个")
        if not to_create:
            continue

        consecutive_fail = 0
        for idx, (pid, gname) in enumerate(to_create, 1):
            if stop_flag and stop_flag():
                log_fn("  ⏹ 用户停止")
                break
            ok, msg = _create_product(session, base_url, shop_id, gname, pid)
            if not ok:
                total_failed += 1
                consecutive_fail += 1
                log_fn(f"    [{idx}/{len(to_create)}] ❌ {pid}: {msg}")
                if consecutive_fail >= 5:
                    log_fn(f"  ⚠️ 连续失败 {consecutive_fail} 次，中止该店铺")
                    break
                time.sleep(DELAY)
                continue

            consecutive_fail = 0
            total_created += 1

            # 创建成功后，尝试上传图片
            img_ok, img_msg = _upload_and_update_image(
                session, base_url, shop_id, gname, pid
            )
            if img_ok:
                log_fn(f"    [{idx}/{len(to_create)}] ✅ {pid}  «{gname}»  +图")
            else:
                log_fn(f"    [{idx}/{len(to_create)}] ✅ {pid}  «{gname}»  ⚠️图: {img_msg}")

            time.sleep(DELAY)

    log_fn(f"\n{'=' * 50}")
    log_fn(f"新建: {total_created} | 跳过: {total_skipped} | 失败: {total_failed}")
    log_fn(f"{'=' * 50}")
    return {"created": total_created, "skipped": total_skipped, "failed": total_failed}
# ============================================================
# 查收货价
# ============================================================
def query_receipt_price(product_id):
    """用商品ID查收单平台，返回价格(float)；请求失败会抛异常，未找到返回 None。"""
    session, base_url = build_session()
    data = {
        "p": "1",
        "fenyei": "20",
        "sousuo": str(product_id),
        "dianming": "全部店铺",
        "quanbushangping": "全部商品",
        "paixufangshi": "默认排序",
    }
    try:
        r = session.post(base_url + PATH_LIST, data=data, timeout=TIMEOUT)
    except Exception as e:
        raise RuntimeError(f"查询请求失败: {type(e).__name__}: {e}") from e
    if not r.ok:
        raise RuntimeError(f"查询失败: HTTP {r.status_code}")
    html = r.text
    if "未登录" in html or "请登录" in html:
        raise RuntimeError("cookie 失效（未登录）")
    row = _find_row_by_bianhao(html, product_id)
    if row is None:
        return None
    m = re.search(r'color:\s*#0d6efd[^>]*>\s*([\d.]+)\s*<', row)
    if not m:
        return None
    try:
        return float(m.group(1))
    except (TypeError, ValueError):
        return None


def batch_set_price(product_ids, price):
    """
    批量改价：product_ids 列表，price 数值。
    每 100 个一批。返回 (ok_count, fail_msgs)
    """
    session, base_url = build_session()
    BATCH = 100
    ok_count = 0
    fails = []

    for i in range(0, len(product_ids), BATCH):
        batch = product_ids[i:i + BATCH]
        bianhao_json = json.dumps(batch, ensure_ascii=False)
        data = {
            "bianhao": bianhao_json,
            "piliangjiage": str(price),
        }
        try:
            r = session.post(base_url + PATH_BATCH_PRICE, data=data, timeout=TIMEOUT)
            if not r.ok:
                fails.append(f"批次{i//BATCH+1}: HTTP {r.status_code}")
                continue
            text = (r.text or "").strip()
            if "成功" in text:
                ok_count += len(batch)
            else:
                fails.append(f"批次{i//BATCH+1}: {text[:80]}")
        except Exception as e:
            fails.append(f"批次{i//BATCH+1}: {type(e).__name__}: {e}")
        time.sleep(DELAY)

    return ok_count, fails


# ============================================================
# 收货价缓存操作（供 GUI 用）
# ============================================================
# ============================================================
# 收货价本地缓存
# ============================================================
def load_price_cache():
    if not PRICE_CACHE_FILE.exists():
        return {}
    try:
        with open(PRICE_CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_price_cache(cache):
    with open(PRICE_CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)


def get_cached_price(group_name):
    cache = load_price_cache()
    entry = cache.get(group_name)
    if isinstance(entry, dict):
        return entry.get("price")
    return None


def set_cached_price(group_name, price, source_id=None):
    from datetime import datetime
    cache = load_price_cache()
    cache[group_name] = {
        "price": price,
        "source_id": source_id,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    save_price_cache(cache)
