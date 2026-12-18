# -*- coding: utf-8 -*-
"""
收单平台商品同步脚本

对每个店铺：
  1. 从收单平台翻页拉取该店铺所有商品编号
  2. price_config.json 里该店铺的商品ID - 已存在 = 待创建
  3. 逐个创建
  4. 结果写入 sync_cache.json

用法：
  python sync_shoucan.py            # 只同步（跳缓存里已创建的）
  python sync_shoucan.py --force    # 忽略缓存，全量重建（不常用）
"""

import re
import json
import time
import argparse
from pathlib import Path

import requests


BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "config.json"
PRICE_CONFIG_FILE = BASE_DIR / "price_config.json"
CACHE_FILE = BASE_DIR / "sync_cache.json"

# 请求间隔（秒）
DELAY = 0.3
TIMEOUT = 20

# 收单平台接口
PATH_LIST = "/api/admin/index3-api.php"
PATH_CREATE = "/api/admin/lurushangping.php"


# ============================================================
# 工具
# ============================================================
def log(msg):
    print(msg, flush=True)


def norm_id(v):
    if v is None:
        return None
    s = str(v).strip()
    if not s or s.lower() == "nan":
        return None
    if s.endswith(".0"):
        s = s[:-2]
    return s if s.isdigit() else None


def build_headers(cookie):
    return {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Referer": "https://nu8.lingmoucx.com/",
        "Cookie": cookie,
    }

# ============================================================
# 收单平台接口
# ============================================================
def list_shop_products(session, base_url, shop_id):
    """翻页拉取某店铺在收单平台的所有商品编号"""
    all_ids = set()
    page = 1
    fenyei = 100

    while True:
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
            log(f"    ⚠️ 第 {page} 页请求失败: {type(e).__name__}: {e}")
            raise RuntimeError(f"第 {page} 页请求失败: {type(e).__name__}: {e}") from e

        if not r.ok:
            log(f"    ⚠️ 第 {page} 页 HTTP {r.status_code}")
            raise RuntimeError(f"第 {page} 页 HTTP {r.status_code}")

        html = r.text
        if "未登录" in html or "请登录" in html:
            raise RuntimeError("cookie 失效（未登录）")
        m = re.search(r'共\s*(\d+)\s*条\s*/\s*(\d+)\s*页', html)
        max_pages = int(m.group(2)) if m else None
        # 提商品编号：<input ... name="optionGroup" value="987675769194">
        ids = re.findall(
            r'name="optionGroup"\s+value="(\d+)"',
            html
        )
        if not ids:
            # 换一种写法兜底（属性顺序可能不同）
            ids = re.findall(
                r'value="(\d{8,})"\s+name="optionGroup"',
                html
            )

        for i in ids:
            all_ids.add(i)

        log(f"    第 {page} 页: 本页 {len(ids)} 条")

        if max_pages is not None and page >= max_pages:
            break
        if max_pages is not None and page < max_pages and not ids:
            raise RuntimeError(f"第 {page} 页为空，但平台报告共 {max_pages} 页，列表不完整")

        # 抓不到总页数时，才用“不足一页”判断到底
        if max_pages is None and len(ids) < fenyei:
            break

        page += 1
        time.sleep(DELAY)

    return all_ids


def create_product(session, base_url, shop_id, product_name, product_id):
    data = {
        "dianpu": str(shop_id),
        "shangpingmingcheng": product_name,
        "shangpingbianhao": str(product_id),
        "jiage": "0",
    }
    try:
        r = session.post(base_url + PATH_CREATE, data=data, timeout=TIMEOUT)
        if not r.ok:
            return False, f"HTTP {r.status_code}"
        text = (r.text or "").strip()
        if text == "":
            return True, "成功"
        if "成功" in text:
            return True, text
        return False, text[:100]
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"

# ============================================================
# 缓存
# ============================================================
def load_cache():
    if not CACHE_FILE.exists():
        return {"created": {}, "last_sync": ""}
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"created": {}, "last_sync": ""}


def save_cache(cache):
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)


# ============================================================
# 主流程
# ============================================================
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true",
                        help="忽略缓存（本次运行不读缓存，但仍然写回）")
    args = parser.parse_args()

    # ---- 读 config ----
    with open(CONFIG_FILE, encoding="utf-8") as f:
        config = json.load(f)
    sc = config.get("shoucan", {})
    base_url = sc.get("base_url", "").rstrip("/")
    cookie = sc.get("cookie", "")
    if not base_url or not cookie:
        log("❌ config.json 缺 shoucan.base_url 或 shoucan.cookie")
        return

    shops_cfg = config.get("shops", {})

    # ---- 读 price_config ----
    with open(PRICE_CONFIG_FILE, encoding="utf-8") as f:
        price_cfg = json.load(f)

    # 收集每个店铺的所有商品ID → {short_name: {id: 商品组名}}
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
                    bucket[n] = group_name   # 记下这个 ID 属于哪个组（用于创建时填商品名）

    # ---- session ----
    session = requests.Session()
    session.headers.update(build_headers(cookie))

    # ---- 缓存 ----
    cache = load_cache()
    created_cache = cache.get("created", {})
    if args.force:
        log("⚠️ --force 模式：忽略缓存，全量重查")
        created_cache = {}

    # ---- 逐店铺处理 ----
    total_created = 0
    total_skipped = 0
    total_failed = 0

    for short_name, cfg in shops_cfg.items():
        shop_id = cfg.get("shop_id")
        if not shop_id:
            log(f"\n⏭ [{short_name}] 未配置 shop_id，跳过")
            continue

        display = cfg.get("full_shop_name", short_name)
        log(f"\n{'=' * 60}")
        log(f"店铺: {short_name} ({display})  shop_id={shop_id}")
        log(f"{'=' * 60}")

        target_ids = shop_pids.get(short_name, {})
        log(f"  price_config 中该店铺商品数: {len(target_ids)}")

        # 拉收单平台已有
        log(f"  → 拉取收单平台已有商品...")
        try:
            existing = list_shop_products(session, base_url, shop_id)
        except Exception as e:
            log(f"  ❌ 拉取已有商品失败: {e}，跳过该店铺（避免重复创建）")
            continue
        log(f"  收单平台已有: {len(existing)} 个")

        # 计算待创建
        to_create = []
        for pid, group_name in target_ids.items():
            if pid in existing:
                total_skipped += 1
                continue
            # 缓存里记过的也跳过
            if pid in created_cache.get(short_name, []):
                total_skipped += 1
                continue
            to_create.append((pid, group_name))

        log(f"  待创建: {len(to_create)} 个")

        if not to_create:
            continue

        # 逐个创建
        created_ok = []
        for idx, (pid, group_name) in enumerate(to_create, 1):
            ok, msg = create_product(session, base_url, shop_id, group_name, pid)
            if ok:
                created_ok.append(pid)
                total_created += 1
                log(f"    [{idx}/{len(to_create)}] ✅ 创建 {pid}  «{group_name}»")
            else:
                total_failed += 1
                log(f"    [{idx}/{len(to_create)}] ❌ 创建 {pid} 失败: {msg}")
            time.sleep(DELAY)

        # 写入缓存
        prev = set(created_cache.get(short_name, []))
        prev.update(created_ok)
        created_cache[short_name] = sorted(prev)

    # ---- 保存缓存 ----
    from datetime import datetime
    cache["created"] = created_cache
    cache["last_sync"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    save_cache(cache)

    # ---- 汇总 ----
    log(f"\n{'=' * 60}")
    log("汇总")
    log(f"{'=' * 60}")
    log(f"新建成功: {total_created}")
    log(f"跳过（已存在/缓存）: {total_skipped}")
    log(f"创建失败: {total_failed}")
    log(f"缓存: {CACHE_FILE}")
    log(f"时间: {cache['last_sync']}")


if __name__ == "__main__":
    main()
