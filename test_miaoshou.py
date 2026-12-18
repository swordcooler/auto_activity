# -*- coding: utf-8 -*-
"""
妙手接口 - 结果列表查询 Demo
用法: 改 PORT 为你店铺的 CDP 端口，然后 python test_miaoshou.py
"""
from playwright.sync_api import sync_playwright


# ★ 改这里
PORT = 9233   # 店铺 Edge 的调试端口

# 妙手接口
TASK_LIST_URL = (
    "https://v2-cpdd-sp.chengji-inc.com/api/v2/goods/goods_batch/getGoodsBatchTaskList"
    "?page=1&pageSize=20&batchType=sku"
)
# 妙手工作台（用来确保登录态）
MIAOSHOU_HOME = "https://v2-cpdd-sp.chengji-inc.com/design/poster/system"


def main():
    print(f"→ 连接 Edge（端口 {PORT}）...")
    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(f"http://localhost:{PORT}")
        except Exception as e:
            print(f"❌ 连接失败: {e}")
            return

        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.new_page()

        try:
            # 1. 打开妙手工作台，确保登录态
            print(f"→ 打开妙手页面: {MIAOSHOU_HOME}")
            page.goto(MIAOSHOU_HOME, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(3000)
            print(f"  当前 URL: {page.url}")

            # 2. 用 page.request 调接口（自动带 Cookie）
            print(f"\n→ 调接口: {TASK_LIST_URL}")
            resp = page.request.get(TASK_LIST_URL, timeout=30000)
            print(f"  状态码: {resp.status}")

            if not resp.ok:
                print(f"❌ 请求失败: {resp.status}")
                print(f"  响应: {resp.text()[:500]}")
                return

            data = resp.json()

            # 3. 打印结果
            if data.get("result") != "success":
                print(f"❌ 接口返回非成功: {data}")
                return

            tasks = data.get("taskList", [])
            total = data.get("total", 0)
            print(f"\n✅ 共 {total} 条任务，本次返回 {len(tasks)} 条")
            print(f"\n最近 5 条任务:")

            for i, t in enumerate(tasks[:5], 1):
                print(f"\n  [{i}] 任务ID: {t.get('batchTaskId')}")
                print(f"      状态: {t.get('status')}")
                print(f"      商品数: {t.get('goodsCount')}")
                print(f"      成功: {t.get('successCount')}  失败: {t.get('failCount')}  跳过: {t.get('skipCount')}")
                print(f"      创建时间: {t.get('gmtCreate')}")
                print(f"      修改时间: {t.get('gmtModified')}")
                print(f"      类型: {t.get('type')}  选择方式: {t.get('chooseType')}")
                if t.get('reason'):
                    print(f"      失败原因: {t.get('reason')}")

        except Exception as e:
            print(f"❌ 异常: {e}")
            import traceback
            traceback.print_exc()
        finally:
            try:
                page.close()
            except Exception:
                pass


if __name__ == "__main__":
    main()