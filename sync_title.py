# -*- coding: utf-8 -*-
"""
妙手 - 全店标题一键更新（数据源：title.json，带严格预检）
功能：
  1. 遍历 price_config.json 所有商品组，提取【指定店铺】的商品 ID
  2. 严格预检 title.json（缺失、超长、同店不重复、数量是否足够）
  3. 预检通过后，在内存中生成总 Excel
  4. 自动连接该店铺的端口，上传并提交任务

用法：
  python sync_title.py --shop "迪宝"
"""

import sys
import re
import json
import time
import uuid
import random
import argparse
import requests
import io
from pathlib import Path
from playwright.sync_api import sync_playwright

try:
    from openpyxl import Workbook
except ImportError:
    print("❌ 缺少依赖，请先执行: pip install openpyxl")
    exit(1)

# ============================================================
# 配置区
# ============================================================
PROJECT_DIR = Path(__file__).resolve().parent
CONFIG_FILE = PROJECT_DIR / "config.json"
PRICE_CONFIG_FILE = PROJECT_DIR / "price_config.json"
TITLE_JSON_FILE = PROJECT_DIR / "title.json"
BASE_URL = "https://v2-cpdd-sp.chengji-inc.com"

MAX_TITLE_BYTES = 60
# ============================================================

def create_excel_bytes(all_rows):
    """在内存中生成 Excel"""
    wb = Workbook()
    ws = wb.active
    ws.title = "标题"
    ws.append(["商品ID", "标题"])

    for pid, title in all_rows:
        ws.append([str(pid), title])

    ws.column_dimensions["A"].number_format = "@"
    ws.column_dimensions["A"].width = 22
    ws.column_dimensions["B"].width = 60

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return output

def get_cookie_from_browser(port):
    """连接指定端口的 Edge 获取妙手 Cookie"""
    print(f"[登录态] 正在连接 Edge 端口 {port} ...")
    try:
        p = sync_playwright().start()
        browser = p.chromium.connect_over_cdp(f"http://localhost:{port}")
        context = browser.contexts[0]
        
        page = context.new_page()
        page.goto(f"{BASE_URL}/product/batch/edit?batchType=title&key=title", 
                  wait_until="domcontentloaded", timeout=15000)
        page.wait_for_timeout(2000)
        
        cookies = context.cookies(f"{BASE_URL}")
        cookie_str = "; ".join([f"{c['name']}={c['value']}" for c in cookies])
        
        page.close()
        p.stop()
        return cookie_str
    except Exception as e:
        print(f"❌ 连接端口 {port} 失败: {e}")
        return None

def upload_to_miaoshou(filename, excel_io, cookie):
    """上传总 Excel 到妙手"""
    print(f"\n[上传] 正在提交标题修改任务 ({filename})...")
    url = f"{BASE_URL}/api/v2/goods/goods_batch/processImportFile"
    
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Origin": BASE_URL,
        "Referer": f"{BASE_URL}/product/batch/edit?batchType=title&key=title",
        "Cookie": cookie,
    }

    files = {
        "itemNumFiled": (filename, excel_io, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    }
    data = {
        "batchType": "title",
        "authMallIds": "",
        "isSkipErrorGoods": "0",
        "code": str(uuid.uuid4()),
    }

    try:
        r = requests.post(url, headers=headers, files=files, data=data, timeout=90)
        if not r.ok:
            print(f"  ❌ 请求失败: HTTP {r.status_code}")
            return
            
        res = r.json()
        if res.get("result") == "success":
            print(f"  🎉 成功提交！({res.get('msg', '')})")
        else:
            print(f"  ❌ 导入失败: {res.get('msg', res)}")
    except Exception as e:
        print(f"  ❌ 异常: {e}")

def main():
    parser = argparse.ArgumentParser(description="妙手指定店铺的全量标题导入")
    parser.add_argument("--shop", required=True, help="需要处理的店铺名（如：迪宝）")
    args = parser.parse_args()

    shop_name = args.shop
    
    if not CONFIG_FILE.exists() or not PRICE_CONFIG_FILE.exists() or not TITLE_JSON_FILE.exists():
        print("❌ 缺少 config.json / price_config.json / title.json，请检查文件。")
        return
        
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        config = json.load(f)
    with open(PRICE_CONFIG_FILE, "r", encoding="utf-8") as f:
        price_cfg = json.load(f)
    with open(TITLE_JSON_FILE, "r", encoding="utf-8") as f:
        titles_db = json.load(f)

    shop_cfg = config.get("shops", {}).get(shop_name)
    if not shop_cfg:
        print(f"❌ config.json 中找不到店铺配置: {shop_name}")
        return
        
    port = shop_cfg.get("port")
    if not port:
        print(f"❌ 店铺 {shop_name} 未配置 port")
        return

    print(f"\n========== 开始预检店铺【{shop_name}】的数据 ==========")
    
    errors = []
    all_rows = []
    used_titles = set() # 用于全局去重，确保同店铺同标题只用一次

    for key, group in price_cfg.items():
        shop_data = group.get("店铺", {}).get(shop_name, {})
        product_ids = [str(pid).strip() for pid in shop_data.get("product_ids", []) if str(pid).strip()]
        
        # 如果这个商品在当前店铺没有 ID，直接跳过
        if not product_ids:
            continue
            
        # 清洗商品名取第一段
        clean_key = key.split()[0]
        
        # 1. 检查是否在 title.json 中存在
        if clean_key not in titles_db:
            errors.append(f"❌ 找不到标题配置：商品【{key}】对应的 key【{clean_key}】在 title.json 中不存在。")
            continue
            
        raw_pool = titles_db[clean_key]
        if not raw_pool:
            errors.append(f"❌ 标题池为空：商品【{key}】对应的 key【{clean_key}】标题列表为空。")
            continue
            
        # 2. 检查长度限制 (按 GBK 编码计算，汉字占 2 个字符，英文/数字占 1 个字符)
        for t in raw_pool:
            try:
                title_len = len(t.encode('gbk'))
            except UnicodeEncodeError:
                title_len = 999 # 有 GBK 不支持的特殊符号，直接当超长处理
                
            if title_len > MAX_TITLE_BYTES:
                errors.append(f"❌ 标题超长：商品【{key}】的标题超过 {MAX_TITLE_BYTES} 字符 -> \"{t}\" (当前长度 {title_len})")
                
        # 3. 去重 & 过滤掉已经分配给其他商品的标题
        # 先内部去重，再排除全局用过的
        unique_pool = list(dict.fromkeys(raw_pool))
        available_titles = [t for t in unique_pool if t not in used_titles]
        
        # 4. 检查可用数量是否足够
        if len(available_titles) < len(product_ids):
            errors.append(f"❌ 标题数量不足：商品【{key}】需要 {len(product_ids)} 个不重复标题，但可用标题仅剩 {len(available_titles)} 个。")
            continue
            
        # 预检无误，抽取并分配
        random.shuffle(available_titles)
        final_titles = available_titles[:len(product_ids)]
        
        for pid, title in zip(product_ids, final_titles):
            used_titles.add(title)
            all_rows.append((pid, title))

    # 如果预检发现错误，打印并终止
    if errors:
        print(f"\n发现 {len(errors)} 个错误，已终止执行：")
        for err in errors:
            print(f"  {err}")
        print("\n请修正 title.json 后重试。")
        return

    if not all_rows:
        print("❌ 没有任何匹配的商品数据，终止上传。")
        return

    print(f"✅ 预检通过！共收集 {len(all_rows)} 条商品数据，标题无重复且符合要求。")
    print(f"   正在生成总 Excel...")
    
    filename = f"{shop_name}_全量标题修改.xlsx"
    excel_io = create_excel_bytes(all_rows)

    # 预检全部通过后，才去连浏览器
    cookie = get_cookie_from_browser(port)
    if not cookie:
        print("❌ 获取登录态失败，终止执行。")
        return

    upload_to_miaoshou(filename, excel_io, cookie)
    print("\n全部执行完毕。")

if __name__ == "__main__":
    main()