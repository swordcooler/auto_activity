# -*- coding: utf-8 -*-
"""
新增店铺脚本
功能：
  1. 在 config.json 的 shops 节点中新增店铺（复制第一个店铺的模板）。
  2. 在 price_config.json 的所有商品组下，为这些新店铺添加空的 product_ids。
  3. 保持 price_config.json 中的数组格式为单行不换行。
"""

import json
import copy
import re
from pathlib import Path

# ============================================================
# 配置区
# ============================================================
PROJECT_DIR = Path(__file__).resolve().parent
CONFIG_FILE = PROJECT_DIR / "config.json"
PRICE_CONFIG_FILE = PROJECT_DIR / "price_config.json"

# 需要新增的店铺名
NEW_SHOPS = ["萌宝", "云宝", "朵宝"]
# ============================================================

def main():
    if not CONFIG_FILE.exists() or not PRICE_CONFIG_FILE.exists():
        print("❌ 找不到 config.json 或 price_config.json")
        return

    # ==========================================
    # 1. 处理 config.json
    # ==========================================
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        config = json.load(f)

    shops = config.get("shops", {})
    
    # 拿第一个现有店铺作为模板
    template_shop = list(shops.values())[0] if shops else {
        "shop_id": 1,
        "full_shop_name": "",
        "port": 9223,
        "product_path": "",
        "version": "V1"
    }

    added_count = 0
    for new_shop in NEW_SHOPS:
        if new_shop in shops:
            print(f"⚠️ config.json 中已存在店铺【{new_shop}】，跳过。")
            continue
            
        # 复制模板并修改基础信息
        new_shop_cfg = copy.deepcopy(template_shop)
        new_shop_cfg["full_shop_name"] = new_shop  # 临时用名字占位
        new_shop_cfg["port"] = 9999  # 占位，提醒你改
        new_shop_cfg["shop_id"] = 0  # 占位，提醒你改
        new_shop_cfg["product_path"] = f"D:\\pdd_product\\{new_shop}.xlsx"
        
        shops[new_shop] = new_shop_cfg
        added_count += 1
        print(f"✅ config.json: 已添加店铺【{new_shop}】")

    if added_count > 0:
        config["shops"] = shops
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)

    # ==========================================
    # 2. 处理 price_config.json
    # ==========================================
    with open(PRICE_CONFIG_FILE, "r", encoding="utf-8") as f:
        price_cfg = json.load(f)

    price_added = 0
    for group_name, group in price_cfg.items():
        if "店铺" not in group:
            group["店铺"] = {}
            
        for new_shop in NEW_SHOPS:
            if new_shop not in group["店铺"]:
                # 添加空的商品 ID 列表
                group["店铺"][new_shop] = {
                    "product_ids": []
                }
                price_added += 1

    if price_added > 0:
        # 1. 标准缩进序列化
        text = json.dumps(price_cfg, ensure_ascii=False, indent=2)

        # 2. 把数组压回一行（product_ids 等都是纯字符串数组）
        def merge_array(m):
            inner = m.group(1)
            # 提取所有字符串元素
            items = re.findall(r'"[^"]*"', inner)
            if not items:
                return m.group(0)
            return "[" + ", ".join(items) + "]"

        text = re.sub(r"\[([^\[\]]*)\]", merge_array, text)

        with open(PRICE_CONFIG_FILE, "w", encoding="utf-8") as f:
            f.write(text)
            
        print(f"✅ price_config.json: 已在所有商品组中挂载这三个新店铺（数组已保持单行不换行）。")

    print("\n🎉 处理完毕！请手动去 config.json 里修改这三个新店铺的 shop_id、port 和 full_shop_name。")

if __name__ == "__main__":
    main()