# -*- coding: utf-8 -*-
import os
import json
import pandas as pd
import threading
import time
from pathlib import Path
from paths import PRICE_CONFIG_FILE
from paths import CONFIG_FILE
from datetime import datetime
from paths import BASE_DIR


def load_config():
    if not CONFIG_FILE.exists():
        raise FileNotFoundError(f"配置文件不存在: {CONFIG_FILE}")
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        return json.load(f)

# utils.py 中的 get_joined_product_ids 修改如下：

def get_joined_product_ids(product_path, limit=200):
    """
    读取指定的 Excel 文件，提取第一列商品ID，并以逗号拼接。
    :param product_path: 商品文件的完整路径（如 'D:\\pdd_product\\然宝.xlsx'）
    :param limit: 拼多多单次限制最多200个
    :return: (拼接好的字符串, 状态信息)  如果失败则字符串为 None
    """
    if not os.path.exists(product_path):
        return None, f"找不到商品文件：{product_path}"

    try:
        df = pd.read_excel(product_path, dtype=str)
    except Exception as e:
        return None, f"读取Excel失败：{e}"

    if df.empty or len(df.columns) < 1:
        return None, "Excel为空或没有列"

    first_col = df.columns[0]
    ids = []

    for val in df[first_col]:
        if pd.isna(val) or str(val).strip() == "" or str(val).lower() == "nan":
            continue
        
        val_str = str(val).strip()
        if val_str.endswith(".0"):
            val_str = val_str[:-2]
            
        if val_str.isdigit():
            ids.append(val_str)

    ids = list(dict.fromkeys(ids))

    if not ids:
        return None, "文件中未提取到有效的商品ID"

    if len(ids) > limit:
        ids = ids[:limit]
        msg = f"商品ID数量超过 {limit} 个，当前只截取前 {limit} 个用于本次搜索。"
    else:
        msg = f"成功提取 {len(ids)} 个商品ID。"

    return ",".join(ids), msg



def load_price_config():
    """加载 price_config.json（项目根目录）"""
    path =  PRICE_CONFIG_FILE
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_price_config(config):
    """
    写回 price_config.json。
    保持 product_ids 等数组不换行，其它字段正常缩进。
    """
    path = PRICE_CONFIG_FILE
    text = _format_price_config(config)
    _atomic_write_text(path, text)


def _format_price_config(value, level=0):
    """稳定格式化 JSON：纯标量数组压成一行，嵌套对象/数组正常缩进。"""
    pad = "  " * level
    if isinstance(value, dict):
        if not value:
            return "{}"
        lines = [
            f"{pad}  {json.dumps(str(k), ensure_ascii=False)}: {_format_price_config(v, level + 1)}"
            for k, v in value.items()
        ]
        return "{\n" + ",\n".join(lines) + f"\n{pad}}}"
    if isinstance(value, list):
        if all(not isinstance(v, (dict, list)) for v in value):
            return "[" + ", ".join(json.dumps(v, ensure_ascii=False) for v in value) + "]"
        lines = [f"{pad}  {_format_price_config(v, level + 1)}" for v in value]
        return "[\n" + ",\n".join(lines) + f"\n{pad}]"
    return json.dumps(value, ensure_ascii=False)


def _atomic_write_text(path, text):
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        # Windows 上杀毒/索引器可能短暂占用目标文件，替换失败时短暂重试。
        for attempt in range(8):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(0.05)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass

def get_all_product_ids_by_shop(shop_name):
    """从 price_config.json 中读取某店铺的所有商品ID"""
    from paths import PRICE_CONFIG_FILE
    if not PRICE_CONFIG_FILE.exists():
        return set()
    with open(PRICE_CONFIG_FILE, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    
    ids = set()
    for group_name, group in cfg.items():
        shop_data = group.get("店铺", {}).get(shop_name, {})
        pids = shop_data.get("product_ids", []) or []
        for p in pids:
            s = str(p).strip()
            if s.isdigit():
                ids.add(s)
    return ids


def get_product_ids_str_by_batch(shop_name, batch_type):
    """
    从 price_config.json 获取指定批次的商品ID。
    核心逻辑：遍历每个商品组内的 ID 列表，按索引取模（0->A, 1->B, 2->C）。
    """
    if batch_type == "全量" or not batch_type:
        return None
        
    from paths import PRICE_CONFIG_FILE
    if not PRICE_CONFIG_FILE.exists():
        return ""
        
    with open(PRICE_CONFIG_FILE, "r", encoding="utf-8") as f:
        cfg = json.load(f)
        
    target_ids = []
    
    for group_name, group in cfg.items():
        shop_data = group.get("店铺", {}).get(shop_name, {})
        pids = shop_data.get("product_ids", []) or []
        valid_pids = [str(p).strip() for p in pids if str(p).strip().isdigit()]
        
        # 核心改变：按索引取模分配
        for idx, pid in enumerate(valid_pids):
            current_batch = ["批次A", "批次B", "批次C"][idx % 3]
            if current_batch == batch_type:
                target_ids.append(pid)
                
    return ",".join(target_ids)

BATCH_STATUS_FILE = BASE_DIR / "batch_status.json"
_batch_status_lock = threading.Lock()

def load_batch_status():
    if not BATCH_STATUS_FILE.exists():
        return {}
    try:
        with open(BATCH_STATUS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print(f"读取状态文件失败: {e}")
        return {}

def save_batch_status(shop_name, task_type, batch_val):
    # 多店铺是并发线程，必须串行化“读-改-写”，否则会互相覆盖状态。
    with _batch_status_lock:
        data = load_batch_status()
        if shop_name not in data:
            data[shop_name] = {}
        data[shop_name][task_type] = batch_val

        time_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        data[shop_name][f"{task_type}_time"] = time_str
        data[shop_name]["updated_at"] = time_str
        _atomic_write_text(
            BATCH_STATUS_FILE, json.dumps(data, ensure_ascii=False, indent=2)
        )
    print(f"✅ 状态已保存到: {BATCH_STATUS_FILE}")
