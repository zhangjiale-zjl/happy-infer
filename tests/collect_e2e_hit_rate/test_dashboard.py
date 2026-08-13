import os
import socket
import tempfile
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import Mock, patch
from datetime import datetime, timezone

from collect_e2e_hit_rate.collect_e2e_hit_rate import (
    MetricsFetchError,
    DashboardView,
    MetricsSnapshot,
    build_dashboard_rows,
    build_distributed_metrics_snapshot,
    build_distributed_npu_engine_aliases,
    build_report_sample,
    counter_delta,
    parse_duration,
    parse_engine_npu_map,
    parse_metrics,
    parse_npu_smi_info,
    parse_prompt_token_stats,
    parse_request_queue_depths,
    parse_request_counts,
    merge_distributed_npu_snapshot,
    render_dashboard,
    render_html_report,
    render_session_summary,
    run_watch,
    select_npu_load_window,
    select_window_baseline,
    summarize_npu_load_history,
    fetch_distributed_npu_snapshot,
    start_distributed_npu_master_process,
    stop_distributed_npu_master_process,
)


class TestPrometheusParsing(unittest.TestCase):
    def test_engine_label_can_appear_after_other_labels(self):
        text = '\n'.join([
            'vllm:prefix_cache_queries{model_name="qwen",engine="2"} 100',
            'vllm:prefix_cache_hits{model_name="qwen",engine="2"} 40',
        ])
        prefix, _ = parse_metrics(text)
        self.assertEqual(prefix["2"], {"queries": 100, "hits": 40})

    def test_request_count_is_attributed_for_a_single_engine(self):
        text = '\n'.join([
            'vllm:request_success_total{finished_reason="stop"} 3',
            'vllm:request_success_total{finished_reason="length"} 2',
        ])
        by_engine, total = parse_request_counts(text, {"0"})
        self.assertEqual(by_engine, {"0": 5})
        self.assertEqual(total, 5)

    def test_unlabelled_request_count_is_not_split_across_engines(self):
        text = 'vllm:request_success_total{finished_reason="stop"} 5'
        by_engine, total = parse_request_counts(text, {"0", "1"})
        self.assertEqual(by_engine, {})
        self.assertEqual(total, 5)

    def test_engine_labelled_request_count_is_aggregated(self):
        text = '\n'.join([
            'vllm:request_success_total{model="qwen",engine="0",finished_reason="stop"} 4',
            'vllm:request_success_total{model="qwen",engine="1",finished_reason="stop"} 6',
        ])
        by_engine, total = parse_request_counts(text, {"0", "1"})
        self.assertEqual(by_engine, {"0": 4, "1": 6})
        self.assertEqual(total, 10)

    def test_queue_gauges_are_attributed_for_a_single_engine(self):
        text = '\n'.join([
            'vllm:num_requests_waiting 3',
            'vllm:num_requests_running 2',
        ])
        by_engine, total = parse_request_queue_depths(text, {"0"})
        self.assertEqual(by_engine, {"0": {"waiting": 3, "running": 2}})
        self.assertEqual(total, {"waiting": 3, "running": 2})

    def test_unlabelled_queue_gauges_are_not_split_across_engines(self):
        text = '\n'.join([
            'vllm:num_requests_waiting 3',
            'vllm:num_requests_running 2',
        ])
        by_engine, total = parse_request_queue_depths(text, {"0", "1"})
        self.assertEqual(by_engine, {})
        self.assertEqual(total, {"waiting": 3, "running": 2})


    def test_prompt_histogram_is_attributed_for_a_single_engine(self):
        text = '\n'.join([
            'vllm:request_prompt_tokens_sum{model_name="qwen"} 12000',
            'vllm:request_prompt_tokens_count{model_name="qwen"} 10',
        ])
        by_engine, total_tokens, total_count = parse_prompt_token_stats(text, {"0"})
        self.assertEqual(by_engine, {"0": {"tokens": 12000, "count": 10}})
        self.assertEqual(total_tokens, 12000)
        self.assertEqual(total_count, 10)

    def test_prompt_histogram_is_not_split_across_engines(self):
        text = '\n'.join([
            'vllm:request_prompt_tokens_sum{model_name="qwen"} 12000',
            'vllm:request_prompt_tokens_count{model_name="qwen"} 10',
        ])
        by_engine, total_tokens, total_count = parse_prompt_token_stats(
            text, {"0", "1"}
        )
        self.assertEqual(by_engine, {})
        self.assertEqual(total_tokens, 12000)
        self.assertEqual(total_count, 10)

class TestDashboard(unittest.TestCase):
    @staticmethod
    def snapshot(prefix_hits, external_queries, external_hits, requests):
        return MetricsSnapshot(
            prefix={"0": {"queries": 999, "hits": prefix_hits}},
            external={"0": {"queries": external_queries, "hits": external_hits}},
            requests={"0": requests},
            total_requests=requests,
        )

    def test_total_and_window_values(self):
        baseline = self.snapshot(20, 80, 40, 10)
        current = self.snapshot(50, 150, 90, 15)
        rows = build_dashboard_rows(current, baseline)

        engine = rows[0]
        self.assertEqual(engine["total"]["valid_tokens"], 200)
        self.assertEqual(engine["window"]["valid_tokens"], 100)
        self.assertEqual(engine["window"]["requests"], 5)
        self.assertAlmostEqual(engine["total_rate"], 70.0)
        self.assertAlmostEqual(engine["window_rate"], 80.0)

        total = rows[-1]
        self.assertEqual(total["engine"], "TOTAL")
        self.assertAlmostEqual(total["window_rate"], 80.0)

    def test_counter_reset_uses_current_value(self):
        self.assertEqual(counter_delta(3, 100), 3)

    def test_component_counter_reset_does_not_corrupt_window_sum(self):
        baseline = self.snapshot(100, 50, 25, 10)
        current = self.snapshot(3, 200, 30, 12)
        engine = build_dashboard_rows(current, baseline)[0]
        self.assertEqual(engine["window"]["valid_tokens"], 153)
        self.assertEqual(engine["window"]["hit_tokens"], 8)

    def test_missing_external_metrics_do_not_report_false_e2e_rate(self):
        snapshot = MetricsSnapshot(
            prefix={"0": {"queries": 100, "hits": 50}},
            external={},
            requests={"0": 5},
            total_requests=5,
        )
        rows = build_dashboard_rows(snapshot, snapshot)
        self.assertIsNone(rows[0]["total"]["valid_tokens"])
        self.assertIsNone(rows[0]["total_rate"])
        self.assertIsNone(rows[-1]["total_rate"])

    def test_prompt_length_total_and_window_values(self):
        baseline = MetricsSnapshot(
            prefix={"0": {"queries": 100, "hits": 20}},
            external={"0": {"queries": 80, "hits": 40}},
            requests={"0": 10},
            total_requests=10,
            prompt={"0": {"tokens": 10000, "count": 10}},
            total_prompt_tokens=10000,
            total_prompt_count=10,
        )
        current = MetricsSnapshot(
            prefix={"0": {"queries": 200, "hits": 50}},
            external={"0": {"queries": 150, "hits": 90}},
            requests={"0": 15},
            total_requests=15,
            prompt={"0": {"tokens": 18000, "count": 15}},
            total_prompt_tokens=18000,
            total_prompt_count=15,
        )
        rows = build_dashboard_rows(current, baseline)
        engine = rows[0]
        self.assertEqual(engine["window"]["prompt_tokens"], 8000)
        self.assertEqual(engine["window"]["prompt_count"], 5)
        self.assertEqual(engine["total"]["avg_prompt"], 1200)
        self.assertEqual(engine["window"]["avg_prompt"], 1600)
        self.assertEqual(rows[-1]["window"]["avg_prompt"], 1600)

    def test_queue_depths_are_current_values_not_window_deltas(self):
        baseline = self.snapshot(20, 80, 40, 10)
        baseline.queues = {"0": {"waiting": 9, "running": 1}}
        baseline.total_waiting = 9
        baseline.total_running = 1
        current = self.snapshot(50, 150, 90, 15)
        current.queues = {"0": {"waiting": 3, "running": 2}}
        current.total_waiting = 3
        current.total_running = 2
        rows = build_dashboard_rows(current, baseline)
        self.assertEqual(rows[0]["waiting"], 3)
        self.assertEqual(rows[0]["running"], 2)
        self.assertEqual(rows[-1]["waiting"], 3)
        self.assertEqual(rows[-1]["running"], 2)

    def test_renderer_contains_engine_and_total_rows(self):
        baseline = self.snapshot(20, 80, 40, 10)
        current = self.snapshot(50, 150, 90, 15)
        output = render_dashboard(current, baseline, 5.0, 5.0, 5.0)
        self.assertIn("Engine0", output)
        self.assertIn("TOTAL", output)
        self.assertIn("Avg Prompt T/W", output)
        self.assertIn("Prompt Tokens T/W", output)
        self.assertIn("Prompt Count T/W", output)
        self.assertNotIn("Requests T/W", output)
        self.assertIn("Waiting", output)
        self.assertIn("Running", output)
        header = next(line for line in output.splitlines() if line.startswith("| Engine"))
        expected_order = [
            "Prompt Tokens T/W",
            "Prompt Count T/W",
            "Avg Prompt T/W",
            "Valid Tokens T/W",
            "Prefix Hit T/W",
            "External Hit T/W",
            "E2E Hit T/W",
        ]
        positions = [header.index(column) for column in expected_order]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("70.00% / 80.00%", output)
        self.assertIn("200 / 100", output)

    def test_custom_view_controls_terminal_column_order(self):
        baseline = self.snapshot(20, 80, 40, 10)
        current = self.snapshot(50, 150, 90, 15)
        view = DashboardView(
            columns=("e2e_hit", "prompt_tokens"),
            charts=("avg_prompt",),
        )
        output = render_dashboard(
            current,
            baseline,
            5.0,
            5.0,
            5.0,
            view=view,
        )
        header = next(line for line in output.splitlines() if line.startswith("| Engine"))
        self.assertLess(header.index("Engine"), header.index("E2E Hit T/W"))
        self.assertLess(header.index("E2E Hit T/W"), header.index("Prompt Tokens T/W"))
        self.assertNotIn("Valid Tokens T/W", header)

    def test_npu_only_view_falls_back_to_engine_when_npu_is_unavailable(self):
        baseline = self.snapshot(20, 80, 40, 10)
        current = self.snapshot(50, 150, 90, 15)
        output = render_dashboard(
            current,
            baseline,
            5.0,
            5.0,
            5.0,
            view=DashboardView(columns=("npu_load",), charts=()),
        )
        header = next(line for line in output.splitlines() if line.startswith("| Engine"))
        self.assertNotIn("NPU Load", header)

    def test_window_baseline_uses_closest_sample_before_boundary(self):
        history = deque([(0.0, "zero"), (5.0, "five"), (10.0, "ten")])
        timestamp, value = select_window_baseline(history, 12.0, 6.0)
        self.assertEqual((timestamp, value), (5.0, "five"))


    def test_report_sample_retains_window_process_values(self):
        baseline = self.snapshot(20, 80, 40, 10)
        current = self.snapshot(50, 150, 90, 15)
        sample = build_report_sample(
            current,
            baseline,
            datetime(2026, 7, 28, 10, 0, tzinfo=timezone.utc),
            5.0,
            5.0,
        )
        engine = next(row for row in sample["rows"] if row["engine"] == "Engine0")
        self.assertEqual(engine["window"]["valid_tokens"], 100)
        self.assertEqual(engine["window"]["prefix_hits"], 30)
        self.assertEqual(engine["window"]["external_hits"], 50)
        self.assertAlmostEqual(engine["window_rate"], 80.0)
        self.assertEqual(sample["elapsed_seconds"], 5.0)

    def test_ctrl_c_summary_uses_first_to_last_sample_delta(self):
        baseline = self.snapshot(20, 80, 40, 10)
        current = self.snapshot(50, 150, 90, 15)
        output = render_session_summary(baseline, current, 5.0)
        self.assertIn("Watch Session Summary", output)
        self.assertIn("Engine0", output)
        self.assertIn("80.00%", output)
        self.assertIn("Values cover the interval", output)

    def test_default_watch_keeps_session_summary_in_memory(self):
        snapshot = self.snapshot(50, 150, 90, 15)
        with tempfile.TemporaryDirectory() as directory:
            report_dir = Path(directory) / "artifacts"
            with (
                patch(
                    "collect_e2e_hit_rate.collect_e2e_hit_rate."
                    "collect_metrics_snapshot",
                    return_value=snapshot,
                ),
                patch(
                    "collect_e2e_hit_rate.collect_e2e_hit_rate.time.sleep",
                    side_effect=KeyboardInterrupt,
                ),
                patch("builtins.print") as printed,
            ):
                run_watch(
                    [("localhost", 8000)],
                    window_seconds=10.0,
                    refresh_seconds=5.0,
                    report_dir=report_dir,
                )

            self.assertFalse(report_dir.exists())
            self.assertTrue(
                any(
                    "HTML report disabled" in str(call.args[0])
                    for call in printed.call_args_list
                    if call.args
                )
            )

    def test_html_report_embeds_charts_summary_and_raw_process_data(self):
        first = MetricsSnapshot(
            prefix={"0": {"queries": 100, "hits": 20}},
            external={"0": {"queries": 80, "hits": 40}},
            requests={"0": 10},
            total_requests=10,
            prompt={"0": {"tokens": 10000, "count": 10}},
            total_prompt_tokens=10000,
            total_prompt_count=10,
        )
        last = MetricsSnapshot(
            prefix={"0": {"queries": 200, "hits": 50}},
            external={"0": {"queries": 150, "hits": 90}},
            requests={"0": 15},
            total_requests=15,
            prompt={"0": {"tokens": 18000, "count": 15}},
            total_prompt_tokens=18000,
            total_prompt_count=15,
        )
        for snapshot, load in ((first, 20.0), (last, 80.0)):
            snapshot.npu_load_enabled = True
            snapshot.npu_cards = {"Engine0": ("0",), "TOTAL": ("0",)}
            snapshot.npu_loads = {"Engine0": load, "TOTAL": load}
            snapshot.npu_load_window_avg = {"Engine0": load, "TOTAL": load}
            snapshot.npu_load_window_min = {"Engine0": load, "TOTAL": load}
            snapshot.npu_load_window_max = {"Engine0": load, "TOTAL": load}
        started = datetime(2026, 7, 28, 10, 0, tzinfo=timezone.utc)
        samples = [
            build_report_sample(first, first, started, 0.0, 0.0),
            build_report_sample(last, first, started, 5.0, 5.0),
        ]
        report = render_html_report(
            samples,
            first,
            last,
            [("localhost", 8000)],
            5.0,
            5.0,
            started,
            datetime(2026, 7, 28, 10, 0, 5, tzinfo=timezone.utc),
            "session.jsonl",
        )
        self.assertIn("<!doctype html>", report)
        self.assertIn("Window E2E hit rate", report)
        self.assertGreaterEqual(report.count("<svg"), 3)
        self.assertIn("80.00%", report)
        self.assertIn("session.jsonl", report)
        self.assertIn('id="report-data"', report)
        self.assertIn("NPU AI Core compute load", report)
        self.assertIn("NPU Load Avg/Min/Max", report)
        self.assertGreater(
            report.index("<th>NPU Load Avg/Min/Max</th>"),
            report.index("<th>E2E Hit</th>"),
        )
        self.assertIn("50.0% / 20.0% / 80.0%", report)

    def test_html_report_respects_custom_view_and_chart_toggles(self):
        first = self.snapshot(20, 80, 40, 10)
        last = self.snapshot(50, 150, 90, 15)
        started = datetime(2026, 7, 28, 10, 0, tzinfo=timezone.utc)
        samples = [
            build_report_sample(first, first, started, 0.0, 0.0),
            build_report_sample(last, first, started, 5.0, 5.0),
        ]
        view = DashboardView(
            columns=("e2e_hit", "valid_tokens"),
            charts=("avg_prompt",),
        )
        report = render_html_report(
            samples,
            first,
            last,
            [("localhost", 8000)],
            5.0,
            5.0,
            started,
            datetime(2026, 7, 28, 10, 0, 5, tzinfo=timezone.utc),
            "session.jsonl",
            view=view,
        )
        self.assertIn("Average prompt length per window", report)
        self.assertNotIn("Window E2E hit rate", report)
        self.assertNotIn("TOTAL token flow per window", report)
        self.assertIn("<th>Engine</th><th>E2E Hit</th><th>Valid Tokens</th>", report)
        self.assertNotIn("<th>Prompt Count</th>", report)

class TestDistributedNpuDashboard(unittest.TestCase):
    @staticmethod
    def metrics_snapshot():
        engines = [
            "10.0.0.11:8000/Engine0",
            "10.0.0.12:8001/Engine0",
        ]
        return MetricsSnapshot(
            prefix={
                engine: {"queries": 100, "hits": 40}
                for engine in engines
            },
            external={
                engine: {"queries": 60, "hits": 30}
                for engine in engines
            },
            requests={engine: 5 for engine in engines},
            total_requests=10,
        )

    @staticmethod
    def distributed_snapshot():
        return {
            "rows": [
                {
                    "node_ip": "10.0.0.11",
                    "engine": "Engine0",
                    "npu_cards": ["0", "1"],
                    "now": 30.0,
                    "avg": 25.0,
                    "min": 10.0,
                    "max": 40.0,
                    "metrics": {
                        "prefix": {"queries": 100, "hits": 40},
                        "external": {"queries": 60, "hits": 30},
                        "requests": 5,
                        "prompt": {"tokens": 5000, "count": 5},
                        "queue": {"waiting": 3, "running": 2},
                    },
                },
                {
                    "node_ip": "10.0.0.12",
                    "engine": "Engine0",
                    "npu_cards": ["0", "1"],
                    "now": 70.0,
                    "avg": 65.0,
                    "min": 50.0,
                    "max": 80.0,
                    "metrics": {
                        "prefix": {"queries": 200, "hits": 80},
                        "external": {"queries": 120, "hits": 60},
                        "requests": 10,
                        "prompt": {"tokens": 12000, "count": 10},
                        "queue": {"waiting": 4, "running": 5},
                    },
                },
            ],
            "nodes": [
                {
                    "node_ip": "10.0.0.11",
                    "state": "ok",
                    "error": "",
                    "metrics_error": "",
                },
                {
                    "node_ip": "10.0.0.12",
                    "state": "ok",
                    "error": "",
                    "metrics_error": "",
                },
            ],
            "active_nodes": 2,
            "expected_nodes": 2,
            "cluster_state": "ok",
            "total": {
                "now": 50.0,
                "avg": 45.0,
                "min": 30.0,
                "max": 60.0,
            },
        }

    def test_collect_starts_and_stops_independent_master_process(self):
        with socket.socket() as port_socket:
            port_socket.bind(("127.0.0.1", 0))
            port = port_socket.getsockname()[1]
        with tempfile.TemporaryDirectory(dir=os.getcwd()) as directory:
            config_file = os.path.join(directory, "start_proxy.sh")
            with open(config_file, "w", encoding="utf-8") as file:
                file.write(
                    "python arbitrary_proxy_entry.py "
                    "--prefiller-hosts 127.0.0.1 "
                    "--prefiller-ports 8000"
                )
            process = None
            try:
                process, api_base = start_distributed_npu_master_process(
                    config_file,
                    refresh_seconds=5.0,
                    listen="127.0.0.1",
                    port=port,
                )
                self.assertIsNone(process.poll())
                snapshot = fetch_distributed_npu_snapshot(api_base, 10.0)
                self.assertEqual(snapshot["expected_nodes"], 1)
                self.assertEqual(snapshot["cluster_state"], "partial")
            finally:
                stop_distributed_npu_master_process(process)
            self.assertIsNotNone(process.poll())
    def test_engine_aliases_follow_proxy_endpoint_order(self):
        aliases = build_distributed_npu_engine_aliases([
            ("10.0.0.11", 8000),
            ("10.0.0.11", 8001),
        ])
        self.assertEqual(
            aliases[("10.0.0.11", "Engine0:8000")],
            "10.0.0.11:8000/Engine0",
        )
        self.assertEqual(
            aliases[("10.0.0.11", "Engine1:8001")],
            "10.0.0.11:8001/Engine0",
        )

    def test_builds_hit_rate_snapshot_only_from_agent_metrics(self):
        snapshot = build_distributed_metrics_snapshot(
            self.distributed_snapshot(),
            [("10.0.0.11", 8000), ("10.0.0.12", 8001)],
        )
        self.assertEqual(
            snapshot.prefix["10.0.0.11:8000/Engine0"]["hits"],
            40,
        )
        self.assertEqual(
            snapshot.external["10.0.0.12:8001/Engine0"]["queries"],
            120,
        )
        self.assertEqual(snapshot.total_requests, 15)
        self.assertEqual(snapshot.total_prompt_tokens, 17000)
        self.assertEqual(snapshot.total_prompt_count, 15)
        self.assertEqual(
            snapshot.queues["10.0.0.11:8000/Engine0"],
            {"waiting": 3, "running": 2},
        )
        self.assertEqual(snapshot.total_waiting, 7)
        self.assertEqual(snapshot.total_running, 7)

    def test_rejects_incomplete_agent_metrics_without_polluting_window(self):
        distributed = self.distributed_snapshot()
        distributed["rows"][1]["metrics"] = None
        with self.assertRaisesRegex(MetricsFetchError, "metrics incomplete"):
            build_distributed_metrics_snapshot(
                distributed,
                [("10.0.0.11", 8000), ("10.0.0.12", 8001)],
            )

    def test_distributed_watch_never_polls_remote_metrics_directly(self):
        recorder = Mock()
        recorder.samples = []
        with (
            patch(
                "collect_e2e_hit_rate.collect_e2e_hit_rate."
                "start_distributed_npu_master_process",
                return_value=(Mock(), "http://127.0.0.1:9108"),
            ),
            patch(
                "collect_e2e_hit_rate.collect_e2e_hit_rate."
                "fetch_distributed_npu_snapshot",
                return_value=self.distributed_snapshot(),
            ),
            patch(
                "collect_e2e_hit_rate.collect_e2e_hit_rate."
                "collect_metrics_snapshot"
            ) as direct_fetch,
            patch(
                "collect_e2e_hit_rate.collect_e2e_hit_rate."
                "WatchReportRecorder",
                return_value=recorder,
            ),
            patch(
                "collect_e2e_hit_rate.collect_e2e_hit_rate.time.sleep",
                side_effect=KeyboardInterrupt,
            ),
            patch("builtins.print"),
        ):
            run_watch(
                [("10.0.0.11", 8000), ("10.0.0.12", 8001)],
                window_seconds=10.0,
                refresh_seconds=5.0,
                npu_master=True,
                npu_master_config="start_proxy.sh",
                metrics_source="agent",
            )
        direct_fetch.assert_not_called()

    def test_distributed_watch_default_master_source_polls_metrics_directly(self):
        recorder = Mock()
        recorder.samples = []
        with (
            patch(
                "collect_e2e_hit_rate.collect_e2e_hit_rate."
                "start_distributed_npu_master_process",
                return_value=(Mock(), "http://127.0.0.1:9108"),
            ),
            patch(
                "collect_e2e_hit_rate.collect_e2e_hit_rate."
                "fetch_distributed_npu_snapshot",
                return_value=self.distributed_snapshot(),
            ),
            patch(
                "collect_e2e_hit_rate.collect_e2e_hit_rate."
                "collect_metrics_snapshot",
                return_value=self.metrics_snapshot(),
            ) as direct_fetch,
            patch(
                "collect_e2e_hit_rate.collect_e2e_hit_rate."
                "WatchReportRecorder",
                return_value=recorder,
            ),
            patch(
                "collect_e2e_hit_rate.collect_e2e_hit_rate.time.sleep",
                side_effect=KeyboardInterrupt,
            ),
            patch("builtins.print"),
        ):
            run_watch(
                [("10.0.0.11", 8000), ("10.0.0.12", 8001)],
                window_seconds=10.0,
                refresh_seconds=5.0,
                npu_master=True,
                npu_master_config="start_proxy.sh",
            )
        direct_fetch.assert_called_once_with(
            [("10.0.0.11", 8000), ("10.0.0.12", 8001)],
            quiet=True,
        )

    def test_distributed_loads_merge_into_dashboard_and_report_fields(self):
        current = self.metrics_snapshot()
        warning = merge_distributed_npu_snapshot(
            current,
            self.distributed_snapshot(),
            [("10.0.0.11", 8000), ("10.0.0.12", 8001)],
        )
        self.assertIsNone(warning)
        self.assertTrue(current.npu_load_enabled)
        self.assertEqual(
            current.npu_loads["10.0.0.11:8000/Engine0"],
            30.0,
        )
        self.assertEqual(current.npu_loads["TOTAL"], 50.0)
        self.assertEqual(current.npu_cards["TOTAL"], ("4 devices",))
        rows = build_dashboard_rows(current, current)
        first = rows[0]
        self.assertEqual(first["npu_load_now"], 30.0)
        self.assertEqual(first["npu_load_max"], 40.0)
        report = build_report_sample(
            current,
            current,
            datetime(2026, 7, 31, 10, 0, tzinfo=timezone.utc),
            5.0,
            5.0,
        )
        self.assertEqual(report["rows"][0]["npu_load_now"], 30.0)

class TestNpuComputeLoad(unittest.TestCase):
    def test_parse_basic_npu_smi_aicore_and_process_rows(self):
        output = """
| NPU Name | Health | Power(W) Temp(C) | Bus-Id | AICore(%) | HBM-Usage(MB) |
| 0 910B | OK | 90.0 42 | | | |
| | 0 | 0 | 0000:81:00.0 | 37 | 1024 / 65536 |
| 1 910B | OK | 91.0 43 | | | |
| | 0 | 0 | 0000:82:00.0 | 61 | 2048 / 65536 |
| NPU | Process id | Process name | Process memory(MB) |
| 0 | 1234 | vllm | 1000 |
| 1 | 5678 | vllm | 1200 |
"""
        loads, pids = parse_npu_smi_info(output)
        self.assertEqual(loads, {"0": 37.0, "1": 61.0})
        self.assertEqual(pids, {"0": {1234}, "1": {5678}})

    def test_parse_multi_die_npu_smi_uses_global_device_ids(self):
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
        loads, pids = parse_npu_smi_info(output)
        self.assertEqual(
            loads,
            {"0": 11.0, "1": 22.0, "2": 33.0, "3": 44.0},
        )
        self.assertEqual(pids, {})

    def test_parse_explicit_engine_card_mapping(self):
        self.assertEqual(
            parse_engine_npu_map("Engine0=0,1"),
            ("Engine0", ("0", "1")),
        )
        self.assertEqual(parse_engine_npu_map("1=2"), ("Engine1", ("2",)))

    def test_window_stats_include_average_minimum_and_maximum(self):
        history = deque([
            (0.0, {"Engine0": 10.0, "TOTAL": 10.0}),
            (5.0, {"Engine0": 70.0, "TOTAL": 70.0}),
            (10.0, {"Engine0": 40.0, "TOTAL": 40.0}),
        ])
        stats = select_npu_load_window(history, 10.0, 10.0)
        self.assertEqual(
            stats["Engine0"],
            {"avg": 40.0, "min": 10.0, "max": 70.0},
        )
        self.assertEqual(summarize_npu_load_history(history)["TOTAL"]["max"], 70.0)

    def test_dashboard_shows_now_average_minimum_and_maximum(self):
        snapshot = MetricsSnapshot(
            prefix={"0": {"queries": 100, "hits": 40}},
            external={"0": {"queries": 80, "hits": 20}},
            requests={"0": 5},
            total_requests=5,
            npu_loads={"Engine0": 60.0, "TOTAL": 60.0},
            npu_load_window_avg={"Engine0": 50.0, "TOTAL": 50.0},
            npu_load_window_min={"Engine0": 30.0, "TOTAL": 30.0},
            npu_load_window_max={"Engine0": 80.0, "TOTAL": 80.0},
            npu_cards={"Engine0": ("0", "1"), "TOTAL": ("0", "1")},
            npu_load_enabled=True,
        )
        output = render_dashboard(snapshot, snapshot, 10.0, 10.0, 5.0)
        self.assertIn("NPU Load Now/Avg/Min/Max", output)
        self.assertIn("60.0% / 50.0% / 30.0% / 80.0%", output)
        self.assertIn("0,1", output)
        header = next(
            line for line in output.splitlines() if line.startswith("| Engine")
        )
        self.assertGreater(
            header.index("NPU Load Now/Avg/Min/Max"),
            header.index("E2E Hit T/W"),
        )

class TestDuration(unittest.TestCase):
    def test_duration_units(self):
        self.assertEqual(parse_duration("500ms"), 0.5)
        self.assertEqual(parse_duration("5s"), 5.0)
        self.assertEqual(parse_duration("1.5m"), 90.0)


if __name__ == "__main__":
    unittest.main()
