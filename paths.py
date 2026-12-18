# -*- coding: utf-8 -*-
"""统一的路径工具：区分打包/开发环境"""
import sys
from pathlib import Path


def get_base_dir() -> Path:
    """返回程序根目录：
      - 打包后：exe 所在目录
      - 开发时：项目根目录
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


BASE_DIR = get_base_dir()

CONFIG_FILE        = BASE_DIR / "config.json"
PRICE_CONFIG_FILE  = BASE_DIR / "price_config.json"
TEMPLATE_FILE      = BASE_DIR / "活动价批量修改模版.xlsx"
WORK_DIR           = BASE_DIR / "活动批量改价"