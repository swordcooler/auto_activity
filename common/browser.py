# -*- coding: utf-8 -*-
from playwright.sync_api import sync_playwright
from common import callbacks as cb


def connect_edge(shop_name, port):
    p = None
    try:
        p = sync_playwright().start()
        browser = p.chromium.connect_over_cdp(f"http://localhost:{port}")
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.new_page()
        page.set_default_timeout(15000)
        cb.log(shop_name, f"✅ 已连接 Edge（端口 {port}）")
        return p, browser, context, page
    except Exception as e:
        # 连接中途失败时也必须关闭 Playwright，否则会遗留后台驱动进程。
        if p is not None:
            try:
                p.stop()
            except Exception:
                pass
        cb.log(shop_name, f"❌ 连接 Edge 失败: {e}")
        return None, None, None, None

def close_edge(shop_name, p=None, page=None):
    """
    关闭本次任务自己开的 page，然后 stop Playwright。
    不关 Edge 浏览器本身，不关用户自己开的页面。
    """
    if page is not None:
        try:
            page.close()
        except Exception:
            pass
    if p is not None:
        try:
            p.stop()
        except Exception:
            pass
