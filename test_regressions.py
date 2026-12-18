# -*- coding: utf-8 -*-
"""关键缺陷回归测试。运行：python -B -m unittest -v test_regressions"""
import json
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

import pandas as pd
from openpyxl import load_workbook

import utils
from common import browser as browser_mod
from common import control
from common import orchestrator
from common import state as state_mod
from modules.offline import core as offline
from modules.online import core as online
from modules.price import core as price
from modules.shoucan import core as shoucan
from modules.wash import core as wash


ROOT = Path(__file__).resolve().parent


class WaitIfPausedTests(unittest.TestCase):
    def setUp(self):
        self.shop = f"_test_wait_{uuid.uuid4().hex}"
        self.st = state_mod.create(self.shop, "online")
        self.addCleanup(state_mod.remove, self.shop)

    def test_not_paused_returns_false(self):
        self.assertFalse(control.wait_if_paused(self.shop))

    def test_resume_returns_false(self):
        self.st.is_paused = True
        result = []
        t = threading.Thread(target=lambda: result.append(control.wait_if_paused(self.shop)))
        t.start()
        time.sleep(0.05)
        self.st.is_paused = False
        t.join(1)
        self.assertFalse(t.is_alive())
        self.assertEqual(result, [False])

    def test_stop_while_paused_returns_true(self):
        self.st.is_paused = True
        result = []
        t = threading.Thread(target=lambda: result.append(control.wait_if_paused(self.shop)))
        t.start()
        time.sleep(0.05)
        self.st.should_exit = True
        self.st.is_paused = False
        t.join(1)
        self.assertFalse(t.is_alive())
        self.assertEqual(result, [True])
        self.assertTrue(control.wait_if_paused(self.shop))


class BrowserCleanupTests(unittest.TestCase):
    def test_connect_failure_stops_playwright(self):
        fake_p = mock.Mock()
        fake_p.chromium.connect_over_cdp.side_effect = RuntimeError("connection refused")
        fake_manager = mock.Mock()
        fake_manager.start.return_value = fake_p
        with mock.patch.object(browser_mod, "sync_playwright", return_value=fake_manager):
            p, browser, context, page = browser_mod.connect_edge("_test_browser", 1)
        self.assertIsNone(p)
        self.assertIsNone(browser)
        self.assertIsNone(context)
        self.assertIsNone(page)
        fake_p.stop.assert_called_once()


class OnlineLogicTests(unittest.TestCase):
    def test_parse_popup_result_unknown_fail_never_becomes_zero(self):
        self.assertEqual(online.parse_popup_result("3 个商品报名成功，其余商品报名失败"), (3, -1))
        self.assertEqual(online.parse_popup_result("报名失败，请稍后重试"), (0, -1))
        self.assertEqual(online.parse_popup_result("2 个商品报名成功，1 个商品报名失败"), (2, 1))

    def test_invalid_response_is_not_treated_as_done(self):
        bad = [{"body": json.dumps({"error": "not logged in"})}]
        self.assertEqual(online._judge_capture_result("_test_online", bad, 10), ("fail", 0))
        valid_empty = [{"body": json.dumps({"result": {"enroll_goods_rule_vos": []}})}]
        self.assertEqual(online._judge_capture_result("_test_online", valid_empty, 10), ("skip", 0))

    def test_incomplete_duplicate_does_not_hide_later_valid_goods(self):
        gid = "123456789012"
        incomplete = {
            "goods_id": gid,
            "enroll_rule_param": {
                "enroll_goods_big_sale_price": {"sku_info_list": []}
            },
        }
        complete = {
            "goods_id": gid,
            "enroll_rule_param": {
                "enroll_goods_big_sale_price": {
                    "sku_info_list": [
                        {"filling_sku_price": 20000, "current_price": 20000}
                    ]
                }
            },
        }
        bodies = [
            {"body": json.dumps({"result": {"enroll_goods_rule_vos": [incomplete]}})},
            {"body": json.dumps({"result": {"enroll_goods_rule_vos": [complete]}})},
        ]
        result, count = online._judge_capture_result("_test_online", bodies, 0)
        self.assertEqual(result, "checkout")
        self.assertEqual(count, 1)


class OrchestratorTests(unittest.TestCase):
    def test_result_classification(self):
        for text in ["", "批次为空", "批次无商品", "无活动ID", "未完成（剩 2）",
                     "连接Edge失败", "异常: 测试", "上线失败：外层轮询超限", "结果超时", "未知文案"]:
            self.assertTrue(orchestrator._result_is_failure(text), text)
        for text in ["下线完成", "清洗完成", "改价成功", "无需下线", "无需改价", "无需上线"]:
            self.assertFalse(orchestrator._result_is_failure(text), text)

    def test_runner_natural_completion_status_done(self):
        shop = f"_test_orch_done_{uuid.uuid4().hex}"
        events = []
        orchestrator._task_results.pop(shop, None)
        self.addCleanup(state_mod.remove, shop)

        def execute(task):
            state_mod.create(shop, "offline")

            def finish():
                time.sleep(0.05)
                orchestrator.notify_result(shop, "下线完成")
                state_mod.remove(shop)

            threading.Thread(target=finish, daemon=True).start()

        runner = orchestrator.GroupRunner(
            {"id": "g_test_done", "name": "测试", "shop": shop,
             "time": "2000-01-01 00:00", "tasks": [{"type": "offline"}]},
            log_fn=lambda msg: None,
            execute_fn=execute,
            on_status_change=lambda gid, status: events.append(status),
        )
        self.assertTrue(runner.start())
        runner._thread.join(8)
        self.assertFalse(runner.is_running())
        self.assertEqual(events, ["waiting", "waiting", "running", "done"])

    def test_stop_propagates_to_shop_state_and_marks_stopped(self):
        shop = f"_test_orch_stop_{uuid.uuid4().hex}"
        events = []
        started = threading.Event()
        self.addCleanup(state_mod.remove, shop)

        def execute(task):
            state_mod.create(shop, "offline")
            started.set()

        runner = orchestrator.GroupRunner(
            {"id": "g_test_stop", "name": "测试", "shop": shop,
             "time": "2000-01-01 00:00", "tasks": [{"type": "offline"}]},
            log_fn=lambda msg: None,
            execute_fn=execute,
            on_status_change=lambda gid, status: events.append(status),
        )
        self.assertTrue(runner.start())
        self.assertTrue(started.wait(2))
        runner.stop()
        st = state_mod.get(shop)
        self.assertIsNotNone(st)
        self.assertTrue(st.should_exit)
        runner._thread.join(5)
        self.assertFalse(runner.is_running())
        self.assertEqual(events[-1], "stopped")

    def test_same_shop_running_group_is_rejected(self):
        orch = orchestrator.Orchestrator(lambda msg: None, lambda task: None)
        running = mock.Mock()
        running.is_running.return_value = True
        running.shop = "店铺A"
        orch.runners["old"] = running
        group = {"id": "new", "shop": "店铺A", "time": "2000-01-01 00:00", "tasks": [{"type": "wait"}]}
        self.assertFalse(orch.start_group(group))


class UtilsTests(unittest.TestCase):
    def test_price_config_roundtrip_keeps_inline_arrays(self):
        tmp = ROOT / f".test_price_{uuid.uuid4().hex}.json"
        self.addCleanup(lambda: tmp.unlink(missing_ok=True))
        data = {
            "组A": {
                "店铺": {"然宝": {"product_ids": ["101", "102"]}},
                "default_price": 12.5,
                "note": '包含[括号]和"引号"的字符串',
            }
        }
        with mock.patch.object(utils, "PRICE_CONFIG_FILE", tmp):
            utils.save_price_config(data)
        raw = tmp.read_text(encoding="utf-8")
        self.assertIn('"product_ids": ["101", "102"]', raw)
        self.assertEqual(json.loads(raw), data)

    def test_concurrent_batch_status_saves_do_not_overwrite_each_other(self):
        tmp = ROOT / f".test_batch_{uuid.uuid4().hex}.json"
        self.addCleanup(lambda: tmp.unlink(missing_ok=True))
        count = 12
        barrier = threading.Barrier(count)

        def worker(i):
            barrier.wait()
            utils.save_batch_status(f"店铺{i}", "offline", "批次A")

        with mock.patch.object(utils, "BATCH_STATUS_FILE", tmp):
            threads = [threading.Thread(target=worker, args=(i,)) for i in range(count)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(5)
            data = utils.load_batch_status()
        self.assertEqual(len(data), count)
        self.assertEqual(data["店铺0"]["offline"], "批次A")


class PriceCoreTests(unittest.TestCase):
    def tearDown(self):
        for p in getattr(self, "_cleanup_files", []):
            p.unlink(missing_ok=True)

    def test_resolve_shop_prefers_current_shop_and_scans_ids(self):
        cfg = {"组A": {"店铺": {"迪宝": {"product_ids": ["1"]}}, "default_price": 1}}
        self.assertEqual(price._resolve_shop_name("迪宝", ["999"], cfg), "迪宝")
        self.assertEqual(price._resolve_shop_name("未知", ["999", "1"], cfg), "迪宝")
        self.assertIsNone(price._resolve_shop_name("未知", ["999"], cfg))

    def test_excel_output_uses_numeric_cells_and_two_decimal_format(self):
        base = f".test_price_out_{uuid.uuid4().hex}"
        df = pd.DataFrame([
            {"商品ID": "1015840027402", "商品规格（skuID）": "1975785261710",
             "活动ID": "20981", "调价后活动价": 77.8}
        ])
        files = price._write_excel_chunks("_test", df, ROOT, base)
        self._cleanup_files = files
        self.assertEqual(len(files), 1)
        wb = load_workbook(files[0])
        ws = wb.active
        self.assertEqual(ws.cell(3, 1).value, 1015840027402)
        self.assertEqual(ws.cell(3, 1).data_type, "n")
        self.assertEqual(ws.cell(3, 2).value, 1975785261710)
        self.assertEqual(ws.cell(3, 3).value, 20981)
        self.assertAlmostEqual(ws.cell(3, 4).value, 77.8)
        self.assertEqual(ws.cell(3, 4).data_type, "n")
        self.assertEqual(ws.cell(3, 4).number_format, "0.00")
        wb.close()

    def test_excel_output_rejects_non_positive_price(self):
        base = f".test_price_bad_{uuid.uuid4().hex}"
        df = pd.DataFrame([
            {"商品ID": "1015840027402", "商品规格（skuID）": "1975785261710",
             "活动ID": "20981", "调价后活动价": 0}
        ])
        files = price._write_excel_chunks("_test", df, ROOT, base)
        self.assertEqual(files, [])
        self.assertFalse((ROOT / f"{base}.xlsx").exists())


class WashCoreTests(unittest.TestCase):
    def test_step_timeout_is_not_success(self):
        shop = f"_test_wash_{uuid.uuid4().hex}"
        state_mod.create(shop, "wash")
        self.addCleanup(state_mod.remove, shop)
        with mock.patch.object(wash, "_get_latest_task_id", side_effect=["old", "new"]), \
             mock.patch.object(wash, "_submit_wash_task", return_value=True), \
             mock.patch.object(wash, "_poll_wait_check", return_value=False), \
             mock.patch.object(wash.time, "sleep", return_value=None):
            ok, normal = wash._run_one_step_chunks(shop, object(), "mall", {}, 1, "123")
        self.assertFalse(ok)
        self.assertFalse(normal)

    def test_task_goods_pagination_reports_partial_failure(self):
        class Resp:
            def __init__(self, status, data=None):
                self.status_code = status
                self.ok = 200 <= status < 300
                self._data = data

            def json(self):
                return self._data

        class Http:
            def __init__(self, responses):
                self.responses = list(responses)

            def get(self, url, timeout=None):
                return self.responses.pop(0)

        first = {"result": "success", "total": 150,
                 "goodsList": [{"goodsId": str(100000000000 + i)} for i in range(100)]}
        ids, complete, err = wash._fetch_task_success_goods_ids(
            "_test_wash", Http([Resp(200, first), Resp(500)]), "task1"
        )
        self.assertEqual(len(ids), 100)
        self.assertFalse(complete)
        self.assertIn("HTTP 500", err)

        all_ids = [{"goodsId": "100000000001"}, {"goodsId": "100000000002"}]
        ids, complete, err = wash._fetch_task_success_goods_ids(
            "_test_wash", Http([Resp(200, {"result": "success", "total": 2, "goodsList": all_ids})]), "task1"
        )
        self.assertEqual(ids, ["100000000001", "100000000002"])
        self.assertTrue(complete)
        self.assertIsNone(err)


class OfflineCoreTests(unittest.TestCase):
    def _run_with_mocks(self, process_batch, notify_mock):
        shop = f"_test_offline_{uuid.uuid4().hex}"
        state_mod.create(shop, "offline")
        self.addCleanup(state_mod.remove, shop)
        fake_page = mock.Mock()
        fake_page.wait_for_timeout.return_value = None
        fake_page.evaluate.return_value = False
        with mock.patch.object(offline.browser_mod, "connect_edge",
                               return_value=(mock.Mock(), mock.Mock(), mock.Mock(), fake_page)), \
             mock.patch.object(offline.browser_mod, "close_edge"), \
             mock.patch("utils.get_product_ids_str_by_batch", return_value="100000000001,100000000002"), \
             mock.patch.object(offline, "open_goods_page", return_value=True), \
             mock.patch.object(offline, "set_page_size", return_value=True), \
             mock.patch.object(offline, "process_batch", side_effect=process_batch), \
             mock.patch.object(offline, "_relist_in_off_shelf", return_value=True), \
             mock.patch.object(offline.time, "sleep", return_value=None):
            offline.run(shop, 1, batch_type="批次A")
        return shop

    def test_batch_failure_is_reported_as_failure(self):
        with mock.patch.object(offline.cb, "notify_result") as notify:
            self._run_with_mocks(lambda *a, **k: False, notify)
        texts = [c.args[1] for c in notify.call_args_list]
        self.assertTrue(texts)
        self.assertIn("失败", texts[-1])
        self.assertNotIn("下线完成", texts[-1])

    def test_stop_mid_batches_reports_stopped_without_success(self):
        with mock.patch.object(offline.cb, "notify_result") as notify:
            shop_ref = {}

            def process_batch(shop_name, page, batch):
                st = state_mod.get(shop_name)
                st.should_exit = True
                shop_ref["stop"] = True
                return True

            shop = self._run_with_mocks(process_batch, notify)
            self.assertTrue(shop_ref.get("stop"))
        texts = [c.args[1] for c in notify.call_args_list]
        self.assertEqual(texts[-1], "已停止")
        self.assertNotIn("下线完成", texts)


class ShoucanCoreTests(unittest.TestCase):
    ROW1 = ('<tr id="haha"><td>111111111111</td>'
            '<td><span style="color:#0d6efd">10.0</span></td></tr>')
    ROW2 = ('<tr id="haha"><td>222222222222</td>'
            '<td><span style="color:#0d6efd">99.0</span></td></tr>')

    class Resp:
        def __init__(self, status, text=""):
            self.status_code = status
            self.ok = 200 <= status < 300
            self.text = text

    def test_query_receipt_price_matches_target_row(self):
        class Session:
            def post(self, *args, **kwargs):
                return ShoucanCoreTests.Resp(200, ShoucanCoreTests.ROW1 + ShoucanCoreTests.ROW2)

        with mock.patch.object(shoucan, "build_session", return_value=(Session(), "http://example")):
            self.assertEqual(shoucan.query_receipt_price("222222222222"), 99.0)
            self.assertIsNone(shoucan.query_receipt_price("333333333333"))

    def test_query_receipt_price_raises_on_http_failure(self):
        class Session:
            def post(self, *args, **kwargs):
                return ShoucanCoreTests.Resp(500)

        with mock.patch.object(shoucan, "build_session", return_value=(Session(), "http://example")):
            with self.assertRaises(RuntimeError):
                shoucan.query_receipt_price("222222222222")

    def test_incomplete_shop_product_list_raises(self):
        class Session:
            def __init__(self):
                self.calls = 0

            def post(self, *args, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    html = ('<div>共 200 条 / 2 页</div>'
                            '<input name="optionGroup" value="123456789012">')
                    return ShoucanCoreTests.Resp(200, html)
                raise RuntimeError("network down")

        with self.assertRaises(RuntimeError):
            shoucan._list_shop_products(Session(), "http://example", 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
