import json
import os
import threading
import time
import unittest
from contextlib import redirect_stderr
from io import StringIO
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from collect_e2e_hit_rate.collect_e2e_hit_rate import MetricsFetchError
from collect_e2e_hit_rate.distributed_npu_monitor.agent import (
    build_mapping,
    build_parser as build_agent_parser,
    collect_local_metrics,
    detect_node_ip,
    parse_endpoint_metrics,
)
from collect_e2e_hit_rate.distributed_npu_monitor.common import (
    ProtocolError,
    normalize_sample,
    parse_npu_smi_info,
)
from collect_e2e_hit_rate.distributed_npu_monitor.server import (
    ClusterStore,
    build_parser as build_server_parser,
    build_engine_layout,
    create_server,
    render_prometheus_metrics,
    render_terminal,
)


def sample(node_ip, load, sequence=0, engine="Engine0", card="0"):
    return {
        "schema_version": 1,
        "node_ip": node_ip,
        "captured_at": time.time(),
        "sequence": sequence,
        "status": "ok",
        "npu_loads": {card: load},
        "engine_npu_map": {engine: [card]},
        "error": "",
    }


class TestAgentDefaults(unittest.TestCase):
    def test_agent_can_start_without_server_or_node_ip_arguments(self):
        with patch.dict(os.environ, {}, clear=True):
            args = build_agent_parser().parse_args([])
        self.assertEqual(args.server, "http://happy-infer-master:9108")
        self.assertIsNone(args.node_ip)

    def test_node_ip_is_detected_from_collector_route(self):
        self.assertEqual(
            detect_node_ip("http://127.0.0.1:9108"),
            "127.0.0.1",
        )


class TestServerDefaults(unittest.TestCase):
    def test_watch_flags_are_removed(self):
        parser = build_server_parser()
        for option in ("--watch", "--no-watch"):
            with self.subTest(option=option), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit):
                    parser.parse_args([option])


class TestAgentMetrics(unittest.TestCase):
    METRICS = """
vllm:prefix_cache_queries{engine="0"} 100
vllm:prefix_cache_hits{engine="0"} 40
vllm:external_prefix_cache_queries_total{engine="0"} 60
vllm:external_prefix_cache_hits_total{engine="0"} 30
vllm:request_success_total{finished_reason="stop"} 5
vllm:request_prompt_tokens_sum 5000
vllm:request_prompt_tokens_count 5
vllm:num_requests_waiting 3
vllm:num_requests_running 2
"""

    def test_rejects_endpoint_without_prefix_cache_metrics(self):
        with self.assertRaisesRegex(MetricsFetchError, "prefix cache metrics not found"):
            parse_endpoint_metrics("vllm:request_success_total 5")

    def test_parses_local_endpoint_counters(self):
        self.assertEqual(
            parse_endpoint_metrics(self.METRICS),
            {
                "metric_engines": {
                    "Engine0": {
                        "prefix": {"queries": 100, "hits": 40},
                        "external": {"queries": 60, "hits": 30},
                        "requests": 5,
                        "prompt": {"tokens": 5000, "count": 5},
                        "queue": {"waiting": 3, "running": 2},
                    }
                },
                "prefix": {"queries": 100, "hits": 40},
                "external": {"queries": 60, "hits": 30},
                "requests": 5,
                "prompt": {"tokens": 5000, "count": 5},
                "queue": {"waiting": 3, "running": 2},
            },
        )

    def test_reports_all_metrics_engine_ids(self):
        metrics = '''
vllm:prefix_cache_queries{engine="0"} 100
vllm:prefix_cache_hits{engine="0"} 40
vllm:prefix_cache_queries{engine="1"} 200
vllm:prefix_cache_hits{engine="1"} 80
'''
        parsed = parse_endpoint_metrics(metrics)
        self.assertEqual(list(parsed["metric_engines"]), ["Engine0", "Engine1"])
        self.assertEqual(
            parsed["metric_engines"]["Engine1"]["prefix"],
            {"queries": 200, "hits": 80},
        )

    @patch(
        "collect_e2e_hit_rate.distributed_npu_monitor.agent.fetch_metrics"
    )
    def test_collects_only_assigned_local_ports(self, fetch):
        fetch.return_value = self.METRICS
        metrics, errors = collect_local_metrics(
            [{"host": "10.0.0.11", "port": 8000, "engine": "Engine0"}]
        )
        fetch.assert_called_once_with("10.0.0.11", 8000)
        self.assertEqual(errors, [])
        self.assertEqual(metrics["8000"]["prompt"]["count"], 5)


class TestNpuProtocol(unittest.TestCase):
    def test_parses_aicore_instead_of_hbm(self):
        output = """
| NPU Name | Health | Power(W) Temp(C) | Bus-Id | AICore(%) | HBM-Usage(MB) |
| 0 910B | OK | 90.0 42 | | | |
| | 0 | 0 | 0000:81:00.0 | 37 | 50000 / 65536 |
| 1 910B | OK | 91.0 43 | | | |
| | 0 | 0 | 0000:82:00.0 | 61 | 60000 / 65536 |
"""
        self.assertEqual(parse_npu_smi_info(output), {"0": 37.0, "1": 61.0})

    def test_parses_global_device_ids_for_multi_die_cards(self):
        output = """
| NPU Name | Health | Power(W) Temp(C) | | | |
| Chip | Device | Bus-Id | AICore(%) | HBM-Usage(MB) |
| 0 910B | OK | 180.0 42 | | | |
| | 0 | 0 | 0000:81:00.0 | 11 | 50000 / 65536 |
| | 1 | 1 | 0000:82:00.0 | 22 | 50000 / 65536 |
| 1 910B | OK | 181.0 43 | | | |
| | 0 | 2 | 0000:83:00.0 | 33 | 50000 / 65536 |
| | 1 | 3 | 0000:84:00.0 | 44 | 50000 / 65536 |
"""
        self.assertEqual(
            parse_npu_smi_info(output),
            {"0": 11.0, "1": 22.0, "2": 33.0, "3": 44.0},
        )

    def test_synthesizes_die_ids_when_device_column_is_absent(self):
        output = """
| NPU Name | Health | Power(W) Temp(C) | Bus-Id | AICore(%) | HBM-Usage(MB) |
| 0 910B | OK | 180.0 42 | | | |
| | 0 | 0000:81:00.0 | 11 | 50000 / 65536 |
| | 1 | 0000:82:00.0 | 22 | 50000 / 65536 |
| 1 910B | OK | 181.0 43 | | | |
| | 0 | 0000:83:00.0 | 33 | 50000 / 65536 |
| | 1 | 0000:84:00.0 | 44 | 50000 / 65536 |
"""
        self.assertEqual(
            parse_npu_smi_info(output),
            {"0": 11.0, "1": 22.0, "2": 33.0, "3": 44.0},
        )

    def test_default_engine_uses_all_reported_cards(self):
        payload = sample("10.0.0.11", 20.0)
        payload["npu_loads"]["1"] = 30.0
        payload["engine_npu_map"] = {}
        normalized = normalize_sample(payload)
        self.assertEqual(normalized["engine_npu_map"], {"Engine0": ["0", "1"]})

    def test_normalizes_optional_metrics_payload(self):
        payload = sample("10.0.0.11", 20.0)
        payload["metrics"] = {
            "8000": {
                "metric_engines": {
                    "Engine0": {
                        "prefix": {"queries": 100, "hits": 40},
                        "external": {"queries": 60, "hits": 30},
                        "requests": 5,
                        "prompt": {"tokens": 5000, "count": 5},
                        "queue": {"waiting": 3, "running": 2},
                    }
                },
                "prefix": {"queries": 100, "hits": 40},
                "external": {"queries": 60, "hits": 30},
                "requests": 5,
                "prompt": {"tokens": 5000, "count": 5},
                "queue": {"waiting": 3, "running": 2},
            }
        }
        normalized = normalize_sample(payload)
        self.assertEqual(normalized["metrics"]["8000"]["prompt"]["count"], 5)
        self.assertEqual(normalized["metrics"]["8000"]["queue"]["waiting"], 3)

    def test_rejects_incomplete_prefix_counter_pair(self):
        payload = sample("10.0.0.11", 20.0)
        payload["metrics"] = {"8000": {"prefix": {"queries": 100}}}
        with self.assertRaisesRegex(ProtocolError, "must include queries and hits"):
            normalize_sample(payload)

    def test_same_card_cannot_be_shared_on_one_ip(self):
        payload = sample("10.0.0.11", 20.0)
        payload["engine_npu_map"] = {"Engine0": ["0"], "Engine1": ["0"]}
        with self.assertRaises(ProtocolError):
            normalize_sample(payload)
        with self.assertRaises(ValueError):
            build_mapping([("Engine0", ("0",)), ("Engine1", ("0",))])


class TestClusterStore(unittest.TestCase):
    def test_ip_is_part_of_engine_and_npu_identity(self):
        store = ClusterStore(expected_ips=["10.0.0.11", "10.0.0.12"])
        store.submit(sample("10.0.0.11", 20.0))
        store.submit(sample("10.0.0.12", 80.0))
        snapshot = store.snapshot(window_seconds=10.0)
        self.assertEqual(snapshot["active_nodes"], 2)
        self.assertEqual(snapshot["expected_nodes"], 2)
        self.assertEqual(snapshot["cluster_state"], "ok")
        self.assertEqual(
            {row["engine_key"] for row in snapshot["rows"]},
            {"10.0.0.11/Engine0", "10.0.0.12/Engine0"},
        )
        self.assertAlmostEqual(snapshot["total"]["now"], 50.0)
        self.assertAlmostEqual(snapshot["total"]["avg"], 50.0)

    def test_window_stats_keep_average_minimum_and_maximum(self):
        store = ClusterStore()
        store.submit(sample("10.0.0.11", 20.0, sequence=0))
        store.submit(sample("10.0.0.11", 60.0, sequence=1))
        row = store.snapshot(window_seconds=10.0)["rows"][0]
        self.assertEqual(row["samples"], 2)
        self.assertAlmostEqual(row["avg"], 40.0)
        self.assertAlmostEqual(row["min"], 20.0)
        self.assertAlmostEqual(row["max"], 60.0)

    def test_missing_expected_node_makes_cluster_partial(self):
        store = ClusterStore(expected_ips=["10.0.0.11", "10.0.0.12"])
        store.submit(sample("10.0.0.11", 20.0))
        snapshot = store.snapshot(window_seconds=10.0)
        self.assertEqual(snapshot["cluster_state"], "partial")
        states = {node["node_ip"]: node["state"] for node in snapshot["nodes"]}
        self.assertEqual(states["10.0.0.11"], "ok")
        self.assertEqual(states["10.0.0.12"], "missing")


class TestProxyEngineLayout(unittest.TestCase):
    def test_single_proxy_endpoint_owns_all_cards_reported_by_ip(self):
        layout = build_engine_layout([("10.0.0.11", 8000)])
        store = ClusterStore(engine_layout=layout)
        payload = sample("10.0.0.11", 20.0, engine="ignored")
        payload["npu_loads"]["1"] = 40.0
        store.submit(payload)

        snapshot = store.snapshot(window_seconds=10.0)
        self.assertEqual(snapshot["expected_nodes"], 1)
        self.assertEqual(snapshot["rows"][0]["engine"], "Engine0")
        self.assertEqual(snapshot["rows"][0]["npu_cards"], ["0", "1"])
        self.assertAlmostEqual(snapshot["rows"][0]["now"], 30.0)

    def test_multiple_proxy_endpoints_on_one_ip_split_sorted_cards(self):
        layout = build_engine_layout(
            [("10.0.0.11", 8000), ("10.0.0.11", 8001)]
        )
        store = ClusterStore(engine_layout=layout)
        payload = sample("10.0.0.11", 10.0)
        payload["npu_loads"].update({"1": 30.0, "2": 50.0, "3": 70.0})
        store.submit(payload)

        snapshot_rows = store.snapshot(window_seconds=10.0)["rows"]
        self.assertEqual(
            [row["engine"] for row in snapshot_rows],
            ["Engine0:8000", "Engine1:8001"],
        )
        rows = {row["engine"]: row for row in snapshot_rows}
        self.assertEqual(rows["Engine0:8000"]["npu_cards"], ["0", "1"])
        self.assertAlmostEqual(rows["Engine0:8000"]["now"], 20.0)
        self.assertEqual(rows["Engine1:8001"]["npu_cards"], ["2", "3"])
        self.assertAlmostEqual(rows["Engine1:8001"]["now"], 60.0)

    def test_splits_sixteen_dies_across_two_proxy_engines(self):
        layout = build_engine_layout(
            [("10.0.0.11", 8000), ("10.0.0.11", 8001)]
        )
        store = ClusterStore(engine_layout=layout)
        payload = sample("10.0.0.11", 0.0)
        payload["npu_loads"] = {
            str(device): float(device)
            for device in range(16)
        }
        payload["engine_npu_map"] = {}
        store.submit(payload)

        rows = {
            row["engine"]: row
            for row in store.snapshot(window_seconds=10.0)["rows"]
        }
        self.assertEqual(
            rows["Engine0:8000"]["npu_cards"],
            [str(device) for device in range(8)],
        )
        self.assertEqual(
            rows["Engine1:8001"]["npu_cards"],
            [str(device) for device in range(8, 16)],
        )

    def test_rejects_card_count_that_cannot_be_evenly_divided(self):
        layout = build_engine_layout(
            [("10.0.0.11", 8000), ("10.0.0.11", 8001)]
        )
        store = ClusterStore(engine_layout=layout)
        payload = sample("10.0.0.11", 10.0)
        payload["npu_loads"].update({"1": 20.0, "2": 30.0})

        with self.assertRaisesRegex(ProtocolError, "cannot be evenly divided"):
            store.submit(payload)

class TestCollectorHttp(unittest.TestCase):
    def setUp(self):
        self.store = ClusterStore(
            expected_ips=["10.0.0.11"],
            engine_layout=build_engine_layout([("10.0.0.11", 8000)]),
        )
        self.server = create_server("127.0.0.1", 0, self.store, token="secret")
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2.0)

    def test_post_snapshot_dashboard_and_watch_output(self):
        payload = sample("10.0.0.11", 55.0)
        payload["metrics"] = {
            "8000": {
                "metric_engines": {
                    "Engine0": {
                        "prefix": {"queries": 100, "hits": 40},
                        "external": {"queries": 60, "hits": 30},
                        "requests": 5,
                        "prompt": {"tokens": 5000, "count": 5},
                        "queue": {"waiting": 3, "running": 2},
                    }
                },
                "prefix": {"queries": 100, "hits": 40},
                "external": {"queries": 60, "hits": 30},
                "requests": 5,
                "prompt": {"tokens": 5000, "count": 5},
                "queue": {"waiting": 3, "running": 2},
            }
        }
        body = json.dumps(payload).encode("utf-8")
        request = Request(
            self.base_url + "/api/v1/samples",
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer secret",
            },
        )
        with urlopen(request, timeout=2.0) as response:
            self.assertEqual(response.status, 202)
            accepted = json.load(response)
        self.assertEqual(
            accepted["metrics_targets"],
            [{"engine": "Engine0", "host": "10.0.0.11", "port": 8000}],
        )

        with urlopen(self.base_url + "/api/v1/snapshot?window=10s", timeout=2.0) as response:
            snapshot = json.load(response)
        self.assertEqual(snapshot["rows"][0]["engine_key"], "10.0.0.11/Engine0")
        self.assertAlmostEqual(snapshot["rows"][0]["now"], 55.0)
        self.assertEqual(snapshot["rows"][0]["metrics"]["prefix"]["hits"], 40)
        self.assertEqual(
            snapshot["rows"][0]["metrics"]["metric_engines"]["Engine0"]["prefix"]["hits"],
            40,
        )
        self.assertEqual(snapshot["rows"][0]["metric_engine_ids"], ["Engine0"])
        self.assertEqual(snapshot["rows"][0]["metrics"]["prompt"]["tokens"], 5000)
        self.assertEqual(snapshot["rows"][0]["metrics"]["queue"]["waiting"], 3)
        terminal = render_terminal(snapshot, "0.0.0.0", 9108, 5.0)
        self.assertIn("10.0.0.11", terminal)
        self.assertIn("55.0% / 55.0% / 55.0% / 55.0%", terminal)
        self.assertIn("NPU Load Now/Avg/Min/Max", terminal)
        self.assertIn("Waiting", terminal)
        self.assertIn("Running", terminal)

        metrics_request = Request(
            self.base_url + "/metrics",
            headers={"Authorization": "Bearer secret"},
        )
        with urlopen(metrics_request, timeout=2.0) as response:
            prometheus = response.read().decode("utf-8")
            self.assertIn("text/plain", response.headers["Content-Type"])
        self.assertIn("happy_infer_cluster_up 1", prometheus)
        self.assertIn(
            'happy_infer_npu_aicore_percent{engine="Engine0",node_ip="10.0.0.11",statistic="now"} 55',
            prometheus,
        )
        self.assertIn(
            'happy_infer_prefix_cache_queries_total{engine="Engine0",metric_engine="Engine0",node_ip="10.0.0.11"} 100',
            prometheus,
        )
        self.assertIn(
            'happy_infer_e2e_prefix_cache_hit_ratio{engine="Engine0",metric_engine="Engine0",node_ip="10.0.0.11"} 0.7',
            prometheus,
        )
        self.assertIn(
            'happy_infer_num_requests_waiting{engine="Engine0",metric_engine="Engine0",node_ip="10.0.0.11"} 3',
            prometheus,
        )

        with urlopen(self.base_url + "/", timeout=2.0) as response:
            page = response.read().decode("utf-8")
        self.assertIn("Distributed NPU Monitor", page)
        self.assertIn("Now / Avg / Min / Max", page)

    def test_agent_config_returns_only_the_node_local_metrics_ports(self):
        request = Request(
            self.base_url + "/api/v1/agent-config?node_ip=10.0.0.11",
            headers={"Authorization": "Bearer secret"},
        )
        with urlopen(request, timeout=2.0) as response:
            config = json.load(response)
        self.assertEqual(
            config["metrics_targets"],
            [{"engine": "Engine0", "host": "10.0.0.11", "port": 8000}],
        )

    def test_prometheus_endpoint_requires_token_when_configured(self):
        with self.assertRaises(HTTPError) as context:
            urlopen(self.base_url + "/metrics", timeout=2.0)
        self.assertEqual(context.exception.code, 401)
        context.exception.close()

    def test_prometheus_text_renderer_handles_empty_snapshot(self):
        text = render_prometheus_metrics(self.store.snapshot(window_seconds=10.0))
        self.assertIn("# TYPE happy_infer_cluster_up gauge", text)
        self.assertIn("happy_infer_cluster_up 0", text)

    def test_rejects_missing_token(self):
        request = Request(
            self.base_url + "/api/v1/samples",
            data=json.dumps(sample("10.0.0.11", 55.0)).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(HTTPError) as context:
            urlopen(request, timeout=2.0)
        self.assertEqual(context.exception.code, 401)
        context.exception.close()


if __name__ == "__main__":
    unittest.main()
