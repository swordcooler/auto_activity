# -*- coding: utf-8 -*-
r"""
比对 price_config.json 与 D:\pdd_product 下的店铺商品文件

输出：
  1. 每个店铺：Excel vs price_config 的商品ID 差异
  2. price_config.json 里的商品ID 归属是否正确
  3. price_config.json 里的重复商品ID
"""

import json
from pathlib import Path
from collections import defaultdict

import pandas as pd


BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "config.json"
PRICE_CONFIG_FILE = BASE_DIR / "price_config.json"


# ---------- 工具 ----------

def norm_id(v):
    """规范化商品ID：去空白、去 .0，非纯数字返回 None"""
    if v is None:
        return None
    s = str(v).strip()
    if not s or s.lower() == "nan":
        return None
    if s.endswith(".0"):
        s = s[:-2]
    return s if s.isdigit() else None


def load_excel_ids(path: Path):
    """读 Excel 第一列商品ID。返回 (set, err)"""
    if not path.exists():
        return None, f"文件不存在: {path}"
    try:
        df = pd.read_excel(path, dtype=str)
    except Exception as e:
        return None, f"读取失败: {e}"
    if df.empty or len(df.columns) < 1:
        return set(), None
    col = df.columns[0]
    ids = set()
    for v in df[col]:
        n = norm_id(v)
        if n:
            ids.add(n)
    return ids, None


# ---------- 主流程 ----------

def main():
    # ---- 读 config.json ----
    with open(CONFIG_FILE, encoding="utf-8") as f:
        config = json.load(f)
    shops = config.get("shops", {})
    print(f"config.json 店铺数: {len(shops)}\n")

    # ---- 读每个店铺的 Excel ----
    excel_ids_by_shop = {}
    for short_name, cfg in shops.items():
        path_str = cfg.get("product_path")
        if not path_str:
            print(f"  ⚠️ [{short_name}] 未配置 product_path")
            continue
        path = Path(path_str)
        ids, err = load_excel_ids(path)
        if err:
            print(f"  ⚠️ [{short_name}] {err}")
            continue
        excel_ids_by_shop[short_name] = ids

    print(f"成功读取 Excel: {len(excel_ids_by_shop)} 个店铺")

    # ---- 读 price_config.json ----
    with open(PRICE_CONFIG_FILE, encoding="utf-8") as f:
        price_cfg = json.load(f)

    config_ids_by_shop = defaultdict(set)   # {shop: set(id)}
    id_occurrences = defaultdict(list)      # {id: [(group, shop), ...]}

    for group_name, group in price_cfg.items():
        if not isinstance(group, dict):
            continue
        shops_in_group = group.get("店铺", {})
        if not isinstance(shops_in_group, dict):
            continue
        for shop_name, shop_data in shops_in_group.items():
            if not isinstance(shop_data, dict):
                continue
            pids = shop_data.get("product_ids", []) or []
            for pid in pids:
                n = norm_id(pid)
                if not n:
                    continue
                config_ids_by_shop[shop_name].add(n)
                id_occurrences[n].append((group_name, shop_name))

    print(f"price_config.json 店铺数: {len(config_ids_by_shop)}")

    # 店铺名对不上
    excel_shops = set(excel_ids_by_shop.keys())
    config_shops = set(config_ids_by_shop.keys())
    if excel_shops != config_shops:
        only_excel = excel_shops - config_shops
        only_config = config_shops - excel_shops
        if only_excel:
            print(f"\n⚠️ 只在 config.json 有: {only_excel}")
        if only_config:
            print(f"⚠️ 只在 price_config.json 有: {only_config}")

    # ============================================================
    # 检查 1
    # ============================================================
    print("\n" + "=" * 70)
    print("【检查 1】Excel vs price_config 的商品ID 差异")
    print("=" * 70)

    all_shops = sorted(excel_shops | config_shops)
    for shop_name in all_shops:
        excel_set = excel_ids_by_shop.get(shop_name, set())
        config_set = config_ids_by_shop.get(shop_name, set())

        only_excel = excel_set - config_set
        only_config = config_set - excel_set

        if not only_excel and not only_config:
            print(f"\n✅ [{shop_name}] 一致（{len(excel_set)} 个）")
            continue

        print(f"\n⚠️ [{shop_name}]  Excel={len(excel_set)}  price_config={len(config_set)}")
        if only_excel:
            print(f"  A. 仅在 Excel 不在 price_config（{len(only_excel)} 个）:")
            for pid in sorted(only_excel):
                print(f"     {pid}")
        if only_config:
            print(f"  B. 仅在 price_config 不在 Excel（{len(only_config)} 个）:")
            for pid in sorted(only_config):
                print(f"     {pid}")

    # ============================================================
    # 检查 2
    # ============================================================
    print("\n" + "=" * 70)
    print("【检查 2】price_config.json 里的商品ID 归属")
    print("=" * 70)

    id_in_excel_shops = defaultdict(list)
    for shop_name, ids in excel_ids_by_shop.items():
        for pid in ids:
            id_in_excel_shops[pid].append(shop_name)

    wrong_owner = []
    not_found = []

    for pid, occurrences in id_occurrences.items():
        actual_shops = id_in_excel_shops.get(pid, [])
        if not actual_shops:
            not_found.append((pid, occurrences))
            continue
        for group_name, shop_name in occurrences:
            if shop_name not in actual_shops:
                wrong_owner.append((pid, group_name, shop_name, actual_shops))

    if not_found:
        print(f"\n⚠️ Excel 里找不到（{len(not_found)} 个）:")
        for pid, occ in sorted(not_found):
            locs = "、".join(f"《{g}》/{s}" for g, s in occ)
            print(f"  {pid}  ← 出现在: {locs}")

    if wrong_owner:
        print(f"\n⚠️ 归属错误（{len(wrong_owner)} 处）:")
        for pid, group_name, shop_name, actual in sorted(wrong_owner):
            print(f"\n  {pid}")
            print(f"    写在: 商品组《{group_name}》 / 店铺《{shop_name}》")
            print(f"    实际属于: {'、'.join(actual)}")
    elif not not_found:
        print("\n✅ 所有商品ID 归属都正确")
    else:
        print("\n⚠️ 未能完全验证归属：Excel 中找不到的商品ID 未计入归属校验")

    # ============================================================
    # 检查 3
    # ============================================================
    print("\n" + "=" * 70)
    print("【检查 3】price_config.json 里的重复商品ID")
    print("=" * 70)

    dups = {pid: occ for pid, occ in id_occurrences.items() if len(occ) > 1}

    if not dups:
        print("\n✅ 没有重复")
    else:
        same_shop_dups = []
        cross_shop_dups = []
        for pid, occ in dups.items():
            shops_in_occ = [s for _, s in occ]
            if len(set(shops_in_occ)) < len(shops_in_occ):
                same_shop_dups.append((pid, occ))
            else:
                cross_shop_dups.append((pid, occ))

        print(f"\n共 {len(dups)} 个重复商品ID：")
        print(f"  同店铺内重复: {len(same_shop_dups)} 个")
        print(f"  跨店铺/跨商品组重复: {len(cross_shop_dups)} 个")

        if same_shop_dups:
            print("\n--- 同店铺内重复（明显异常）---")
            for pid, occ in sorted(same_shop_dups):
                print(f"\n  {pid}（{len(occ)} 次）:")
                for g, s in occ:
                    print(f"    商品组《{g}》 / 店铺《{s}》")

        if cross_shop_dups:
            print("\n--- 跨店铺 / 跨商品组重复（需人工确认）---")
            for pid, occ in sorted(cross_shop_dups):
                print(f"\n  {pid}（{len(occ)} 次）:")
                for g, s in occ:
                    print(f"    商品组《{g}》 / 店铺《{s}》")

    # ============================================================
    # 汇总
    # ============================================================
    print("\n" + "=" * 70)
    print("汇总")
    print("=" * 70)
    print(f"店铺数（Excel）: {len(excel_ids_by_shop)}")
    print(f"店铺数（price_config）: {len(config_ids_by_shop)}")
    print(f"商品ID 合计（Excel，去重）: {sum(len(s) for s in excel_ids_by_shop.values())}")
    print(f"商品ID 合计（price_config，去重）: {sum(len(s) for s in config_ids_by_shop.values())}")
    print(f"归属错误: {len(wrong_owner)} 处")
    print(f"Excel 里找不到: {len(not_found)} 个")
    print(f"重复配置: {len(dups)} 个")


if __name__ == "__main__":
    main()
