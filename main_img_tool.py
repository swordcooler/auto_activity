# -*- coding: utf-8 -*-
"""
妙手 - 主图批量替换工具（一体化）
功能：本地打包 -> 上传任务
用法：
  # 默认：本地生成本地包，并立即逐个上传
  python main_img_tool.py --shop "迪宝"
  
  # 仅本地打包
  python main_img_tool.py --shop "迪宝" --mode make
  
  # 仅上传（默认去 C:/Users/wzp/Desktop/主图包 找）
  python main_img_tool.py --shop "迪宝" --mode upload
  
  # 仅上传（指定具体的 ZIP 文件或包含 ZIP 的目录）
  python main_img_tool.py --shop "迪宝" --mode upload --zip-path "D:/下载/某个包.zip"
  python main_img_tool.py --shop "迪宝" --mode upload --zip-path "D:/下载/我的包文件夹"
"""

import json
import time
import random
import argparse
import zipfile
import io
import re
import sys
import requests
from pathlib import Path
from playwright.sync_api import sync_playwright

# ============================================================
# 配置区
# ============================================================
ZIP_ROOT_DIR = Path.home() / "Desktop" / "主图"
ZIP_OUTPUT_DIR = Path.home() / "Desktop" / "主图包"
PROJECT_DIR = Path(__file__).resolve().parent
CONFIG_FILE = PROJECT_DIR / "config.json"
PRICE_CONFIG_FILE = PROJECT_DIR / "price_config.json"
BASE_URL = "https://v2-cpdd-sp.chengji-inc.com"

IMG_EXTS = ['.jpg', '.jpeg', '.png', '.webp']
BATCH_SIZE = 20
# ============================================================

def get_cookie_and_mallid(port):
    print(f"  [登录态] 正在连接 Edge 端口 {port} ...")
    try:
        p = sync_playwright().start()
        browser = p.chromium.connect_over_cdp(f"http://localhost:{port}")
        context = browser.contexts[0]
        
        page = context.new_page()
        page.goto(f"{BASE_URL}/design/poster/system", wait_until="domcontentloaded", timeout=15000)
        page.wait_for_timeout(2000)
        
        cookies = context.cookies(f"{BASE_URL}")
        cookie_str = "; ".join([f"{c['name']}={c['value']}" for c in cookies])
        
        headers = {"Cookie": cookie_str}
        r = page.request.get(f"{BASE_URL}/api/v2/user/user/userInfo", headers=headers)
        mall_id = None
        if r.ok:
            data = r.json()
            if data.get("result") == "success":
                mall_id = data.get("mallId")
                
        page.close()
        p.stop()
        return cookie_str, mall_id
    except Exception as e:
        print(f"  ❌ 连接端口 {port} 失败: {e}")
        return None, None

# ============================================================
# 1. 打包功能
# ============================================================
def create_zip_in_memory(pid_to_img):
    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
        for pid, img_path in pid_to_img.items():
            ext = img_path.suffix.lower()
            zf.write(img_path, arcname=f"{pid}{ext}")
    zip_buffer.seek(0)
    return zip_buffer

def process_make(shop_name, product_key, price_cfg):
    target_dirs = []
    if product_key:
        target_dir = ZIP_ROOT_DIR / product_key
        if target_dir.exists() and target_dir.is_dir():
            target_dirs = [target_dir]
    else:
        if not ZIP_ROOT_DIR.exists():
            print(f"  ⚠️ 主图目录不存在: {ZIP_ROOT_DIR}")
            return False
        target_dirs = [d for d in ZIP_ROOT_DIR.iterdir() if d.is_dir()]

    if not target_dirs:
        print(f"  ⚠️ 找不到要打包的商品文件夹")
        return False

    pid_to_img = {}
    for prod_dir in target_dirs:
        p_key = prod_dir.name
        if p_key not in price_cfg:
            continue
        
        shop_data = price_cfg[p_key].get("店铺", {}).get(shop_name, {})
        pids = [str(p).strip() for p in shop_data.get("product_ids", []) if str(p).strip()]
        if not pids:
            continue
            
        images = [f for f in prod_dir.iterdir() if f.is_file() and f.suffix.lower() in IMG_EXTS]
        if not images:
            continue
            
        random.shuffle(images)
        for i, pid in enumerate(pids):
            pid_to_img[pid] = images[i % len(images)]

    if not pid_to_img:
        print(f"  ⚠️ 没有需要打包的商品数据")
        return False

    ZIP_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    pid_items = list(pid_to_img.items())
    total_batches = (len(pid_items) - 1) // BATCH_SIZE + 1
    generated_names = set()
    
    print(f"  [打包] 共 {len(pid_items)} 个商品，分 {total_batches} 个 ZIP 包")
    
    for batch_idx in range(total_batches):
        start = batch_idx * BATCH_SIZE
        end = start + BATCH_SIZE
        batch_pids = dict(pid_items[start:end])
        
        zip_buffer = create_zip_in_memory(batch_pids)
        
        if product_key:
            zip_filename = f"{product_key}_{shop_name}_批{batch_idx+1}.zip"
        else:
            zip_filename = f"{shop_name}_全量_批{batch_idx+1}.zip"
            
        out_path = ZIP_OUTPUT_DIR / zip_filename
        with open(out_path, "wb") as f_out:
            f_out.write(zip_buffer.getvalue())
        generated_names.add(out_path.name)
            
        print(f"    ✅ 已生成: {out_path.name} ({len(batch_pids)}个商品)")
        
    # 清理上次遗留的多余分片，避免本次减少批次后仍上传旧包。
    old_pattern = (
        f"{product_key}_{shop_name}_批*.zip" if product_key
        else f"{shop_name}_全量_批*.zip"
    )
    for old_path in ZIP_OUTPUT_DIR.glob(old_pattern):
        if old_path.name not in generated_names:
            try:
                old_path.unlink()
                print(f"    🧹 已清理旧包: {old_path.name}")
            except OSError as e:
                print(f"    ⚠️ 清理旧包失败: {old_path.name}: {e}")
    return True

# ============================================================
# 2. 上传功能
# ============================================================
def upload_zip(shop_name, mall_id, zip_path, cookie):
    print(f"  → 正在上传 {zip_path.name} ...")
    
    # 强制禁用代理，防止网络断连
    session = requests.Session()
    session.trust_env = False

    headers_base = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Origin": BASE_URL,
        "Referer": f"{BASE_URL}/product/batch/edit?batchType=carousel_gallery&key=carousel_gallery",
        "Cookie": cookie,
    }

    url_upload = f"{BASE_URL}/api/v2/goods/goods_batch/importMainImg"
    
    try:
        files = {"psdFile": (zip_path.name, open(zip_path, "rb"), "application/x-zip-compressed")}
        data_upload = {"uploadType": "zip", "contentType": "importImageReplace"}
        r1 = session.post(url_upload, headers=headers_base, files=files, data=data_upload, timeout=120)
        files["psdFile"][1].close()
        
        if not r1.ok:
            print(f"    ❌ 上传失败: HTTP {r1.status_code}")
            return False
            
        res1 = r1.json()
        if res1.get("result") != "success":
            print(f"    ❌ 解析失败: {res1.get('msg', res1)}")
            return False
            
        post_data = res1.get("postData", {})
        goods_info_map = post_data.get("goodsImageInfoMap")
        preview_count = post_data.get("previewGoodsCount", 0)
        
        if not goods_info_map or preview_count == 0:
            print(f"    ⚠️ 妙手未识别到有效商品")
            return False

        print(f"    ✅ 识别到 {preview_count} 个商品，提交中...")
    except Exception as e:
        print(f"    ❌ 上传异常: {e}")
        return False

    url_save = f"{BASE_URL}/api/v2/goods/goods_batch/saveBatchTask"
    headers_save = headers_base.copy()
    headers_save["Content-Type"] = "application/x-www-form-urlencoded"
    data_save = {
        "authMallIds": str(mall_id),
        "chooseType": "image",
        "contentType": "importImageReplace",
        "goodsImageInfoMap": goods_info_map,
        "editGoodsJson": "{}",
        "delGoodsJson": "{}",
        "previewGoodsCount": str(preview_count),
        "batchType": "carousel_gallery",
    }

    max_retries = 5
    for attempt in range(max_retries):
        try:
            r2 = session.post(url_save, headers=headers_save, data=data_save, timeout=30)
            res2 = r2.json()
            
            if res2.get("result") == "success":
                print(f"    🎉 任务提交成功！")
                return True
                
            reason = str(res2.get("reason", res2.get("msg", "")))
            if "未完成的处理列表" in reason or "处理完成" in reason:
                print(f"    ⏳ 妙手排队中，等待 15 秒后重试 (第 {attempt+1}/{max_retries} 次)...")
                time.sleep(15)
            else:
                print(f"    ❌ 提交失败: {reason}")
                return False
        except requests.exceptions.ConnectionError:
            print(f"    ⚠️ 网络断连，等待 5 秒后重试 (第 {attempt+1}/{max_retries} 次)...")
            time.sleep(5)
        except Exception as e:
            print(f"    ❌ 提交异常: {e}")
            return False
            
    print(f"    ❌ 达到最大重试次数，该包上传失败")
    return False

def process_upload(shop_name, product_key, port, custom_zip_path=None):
    zip_files = []
    
    # 如果指定了具体的 ZIP 路径
    if custom_zip_path:
        p = Path(custom_zip_path)
        if not p.exists():
            print(f"  ❌ 指定的路径不存在: {p}")
            return False
        if p.is_file() and p.suffix.lower() == '.zip':
            zip_files = [p]
        elif p.is_dir():
            zip_files = list(p.glob("*.zip"))
        else:
            print(f"  ❌ 指定的路径不是 ZIP 文件或目录: {p}")
            return False
    else:
        # 默认去生成目录找
        if product_key:
            zip_files = list(ZIP_OUTPUT_DIR.glob(f"{product_key}_{shop_name}_批*.zip"))
        else:
            zip_files = list(ZIP_OUTPUT_DIR.glob(f"{shop_name}_全量_批*.zip"))

    if not zip_files:
        print(f"  ⚠️ 找不到需上传的 ZIP 包")
        return False

    # 按批次数字排序，避免批10排在批2前面。
    def _batch_no(path):
        m = re.search(r"_批(\d+)", path.stem)
        return int(m.group(1)) if m else 0
    zip_files.sort(key=lambda x: (_batch_no(x), x.name))
    
    cookie, mall_id = get_cookie_and_mallid(port)
    if not cookie or not mall_id:
        print(f"  ❌ [{shop_name}] 获取登录态失败，跳过。")
        return False
        
    print(f"  [上传] 共发现 {len(zip_files)} 个包，准备依次上传...")
    
    failed = []
    for zip_path in zip_files:
        if not upload_zip(shop_name, mall_id, zip_path, cookie):
            failed.append(zip_path.name)
        time.sleep(5) # 每个包之间强制等待 5 秒，防止并发排队报错

    if failed:
        print(f"  ❌ 上传完成，但有 {len(failed)} 个包失败: {', '.join(failed)}")
        return False
    print(f"  ✅ 全部 {len(zip_files)} 个包上传成功")
    return True

# ============================================================
# 主流程
# ============================================================
def main():
    parser = argparse.ArgumentParser(description="妙手主图批量替换综合工具")
    parser.add_argument("--product", type=str, default=None, help="指定商品KEY")
    parser.add_argument("--shop", type=str, required=True, help="指定店铺名")
    parser.add_argument("--mode", type=str, choices=["make", "upload", "all"], default="all", help="执行模式")
    parser.add_argument("--zip-path", type=str, default=None, help="上传模式可指定具体的 ZIP 文件或包含 ZIP 的目录")
    args = parser.parse_args()
    
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        config = json.load(f)
    with open(PRICE_CONFIG_FILE, "r", encoding="utf-8") as f:
        price_cfg = json.load(f)
        
    shop_cfg = config.get("shops", {}).get(args.shop)
    if not shop_cfg:
        print(f"❌ config.json 中找不到店铺: {args.shop}")
        sys.exit(1)
        
    port = shop_cfg.get("port")
    if not port:
        print(f"❌ 店铺 {args.shop} 未配置 port")
        sys.exit(1)

    print(f"\n========== 店铺: {args.shop} | 模式: {args.mode} ==========")

    if args.mode in ("make", "all"):
        print("\n--- 阶段 1: 本地生成主图 ZIP ---")
        if not process_make(args.shop, args.product, price_cfg):
            print("❌ 主图打包失败，终止后续上传。")
            sys.exit(1)
        
    if args.mode in ("upload", "all"):
        print("\n--- 阶段 2: 连接浏览器上传 ---")
        if not process_upload(args.shop, args.product, port, args.zip_path):
            print("❌ 有主图包上传失败。")
            sys.exit(1)

    print("\n执行完毕。")

if __name__ == "__main__":
    main()
