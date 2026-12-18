# -*- coding: utf-8 -*-
import json
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
PRICE_CONFIG_FILE = PROJECT_DIR / "price_config.json"

def main():
    with open(PRICE_CONFIG_FILE, "r", encoding="utf-8") as f:
        cfg = json.load(f)
        
    shop_name = "燕宝" # 你刚刚跑的店铺
    
    a_ids = []
    b_ids = []
    c_ids = []
    
    print(f"=== 开始分析店铺【{shop_name}】的独立取模分配 (idx % 3) ===\n")
    print("以下是所有【不是3的倍数】的商品组，它们是导致 A 和 C 数量差异的根本原因：\n")
    
    invalid_group_count = 0
    
    for group_name, group in cfg.items():
        shop_data = group.get("店铺", {}).get(shop_name, {})
        pids = shop_data.get("product_ids", []) or []
        valid_pids = [str(p).strip() for p in pids if str(p).strip().isdigit()]
        
        total = len(valid_pids)
        if total == 0:
            continue
            
        # 无论是不是3的倍数，都要按全局逻辑分配
        for idx, pid in enumerate(valid_pids):
            if idx % 3 == 0:
                a_ids.append(pid)
            elif idx % 3 == 1:
                b_ids.append(pid)
            elif idx % 3 == 2:
                c_ids.append(pid)
                
        # 如果是 3 的倍数，就不打印了，免得刷屏
        if total % 3 != 0:
            invalid_group_count += 1
            print(f"【商品组】: {group_name}")
            print(f"  总数量: {total} (余 {total % 3})")
            
            # 模拟这个组内部是怎么分的
            g_a = sum(1 for i in range(total) if i % 3 == 0)
            g_b = sum(1 for i in range(total) if i % 3 == 1)
            g_c = sum(1 for i in range(total) if i % 3 == 2)
            print(f"  -> 本组分配: A拿 {g_a} 个, B拿 {g_b} 个, C拿 {g_c} 个")
            
            # 打印这组里所有分配给 A 的 ID，方便你查
            group_a_ids = [valid_pids[i] for i in range(total) if i % 3 == 0]
            print(f"  -> 分给A的ID: {group_a_ids}\n")

    print(f"==========================================")
    print(f"统计结果：")
    print(f"共有 {invalid_group_count} 个商品组的数量不是 3 的倍数。")
    print(f"正是这 {invalid_group_count} 个组的多余索引（0, 3, 6...），反复砸给了 A 组。")
    print(f"==========================================\n")
    
    print(f"最终结果：")
    print(f"A组: {len(a_ids)} 个")
    print(f"B组: {len(b_ids)} 个")
    print(f"C组: {len(c_ids)} 个")

if __name__ == "__main__":
    main()