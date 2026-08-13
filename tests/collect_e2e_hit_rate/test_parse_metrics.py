import textwrap
import unittest
from unittest.mock import patch

import argparse
import contextlib
import io
import json
import os
import tempfile
from pathlib import Path

from collect_e2e_hit_rate.collect_e2e_hit_rate import (
    DashboardConfig,
    DashboardView,
    build_parser,
    collect_metrics_snapshot,
    main,
    parse_dashboard_config_data,
    parse_dashboard_config_file,
    format_endpoint,
    namespace_metrics,
    parse_config_file,
    parse_endpoint,
    parse_json_config_text,
    parse_metrics,
    parse_proxy_config_file,
    parse_proxy_config_text,
)


class TestParseMetrics(unittest.TestCase):
    def test_plain_integers(self):
        text = textwrap.dedent("""
            vllm:prefix_cache_queries_total{engine="0"} 100
            vllm:prefix_cache_hits_total{engine="0"} 50
        """).strip()
        prefix, external = parse_metrics(text)
        self.assertEqual(prefix["0"]["queries"], 100)
        self.assertEqual(prefix["0"]["hits"], 50)
        self.assertEqual(external, {})

    def test_plain_floats(self):
        text = textwrap.dedent("""
            vllm:prefix_cache_queries_total{engine="0"} 42.5
            vllm:prefix_cache_hits_total{engine="0"} 3.14
        """).strip()
        prefix, _ = parse_metrics(text)
        self.assertEqual(prefix["0"]["queries"], 42)
        self.assertEqual(prefix["0"]["hits"], 3)

    def test_scientific_uppercase_e_plus(self):
        text = 'vllm:prefix_cache_queries_total{engine="0"} 1.234E+06'
        prefix, _ = parse_metrics(text)
        self.assertEqual(prefix["0"]["queries"], 1234000)

    def test_scientific_lowercase_e_plus(self):
        text = 'vllm:prefix_cache_hits_total{engine="0"} 2.5e+03'
        prefix, _ = parse_metrics(text)
        self.assertEqual(prefix["0"]["hits"], 2500)

    def test_scientific_lowercase_e_minus(self):
        text = 'vllm:prefix_cache_hits_total{engine="0"} 5e-2'
        prefix, _ = parse_metrics(text)
        self.assertEqual(prefix["0"]["hits"], 0)

    def test_large_number(self):
        text = textwrap.dedent("""
            vllm:prefix_cache_queries_total{engine="0"} 999999999
            vllm:prefix_cache_hits_total{engine="0"} 888888888
        """).strip()
        prefix, _ = parse_metrics(text)
        self.assertEqual(prefix["0"]["queries"], 999999999)
        self.assertEqual(prefix["0"]["hits"], 888888888)

    def test_multiple_engines(self):
        text = textwrap.dedent("""
            vllm:prefix_cache_queries_total{engine="0"} 100
            vllm:prefix_cache_queries_total{engine="0"} 200
            vllm:prefix_cache_queries_total{engine="1"} 50
            vllm:prefix_cache_hits_total{engine="0"} 30
            vllm:prefix_cache_hits_total{engine="1"} 10
        """).strip()
        prefix, _ = parse_metrics(text)
        self.assertEqual(prefix["0"]["queries"], 300)
        self.assertEqual(prefix["0"]["hits"], 30)
        self.assertEqual(prefix["1"]["queries"], 50)
        self.assertEqual(prefix["1"]["hits"], 10)

    def test_external_metrics(self):
        text = textwrap.dedent("""
            vllm:external_prefix_cache_queries_total{engine="0"} 1000
            vllm:external_prefix_cache_hits_total{engine="0"} 500
        """).strip()
        _, external = parse_metrics(text)
        self.assertEqual(external["0"]["queries"], 1000)
        self.assertEqual(external["0"]["hits"], 500)

    def test_mixed_all(self):
        text = textwrap.dedent("""
            vllm:prefix_cache_queries_total{engine="0"} 1.5e+05
            vllm:prefix_cache_queries_total{engine="0"} 500
            vllm:prefix_cache_hits_total{engine="0",model_name="qwen"} 7.5e+04
            vllm:external_prefix_cache_queries_total{engine="0"} 3000
            vllm:external_prefix_cache_hits_total{engine="0",model_name="qwen"} 200.7
        """).strip()
        prefix, external = parse_metrics(text)
        self.assertEqual(prefix["0"]["queries"], 150500)
        self.assertEqual(prefix["0"]["hits"], 75000)
        self.assertEqual(external["0"]["queries"], 3000)
        self.assertEqual(external["0"]["hits"], 200)

    def test_empty_input(self):
        prefix, external = parse_metrics("")
        self.assertEqual(prefix, {})
        self.assertEqual(external, {})

    def test_no_match_lines(self):
        text = textwrap.dedent("""
            # HELP some_other_metric
            # TYPE some_other_metric counter
            some_other_metric 42
        """).strip()
        prefix, external = parse_metrics(text)
        self.assertEqual(prefix, {})
        self.assertEqual(external, {})



class TestMultipleEndpoints(unittest.TestCase):
    def test_parse_ipv4_endpoint(self):
        self.assertEqual(parse_endpoint("10.0.0.1:8000"), ("10.0.0.1", 8000))

    def test_parse_ipv6_endpoint(self):
        endpoint = parse_endpoint("[2001:db8::1]:9000")
        self.assertEqual(endpoint, ("2001:db8::1", 9000))
        self.assertEqual(format_endpoint(*endpoint), "[2001:db8::1]:9000")

    def test_parse_endpoint_rejects_invalid_port(self):
        with self.assertRaises(argparse.ArgumentTypeError):
            parse_endpoint("10.0.0.1:70000")

    def test_parser_accepts_repeated_endpoints(self):
        args = build_parser().parse_args([
            "--endpoint", "10.0.0.1:8000",
            "--endpoint", "10.0.0.2:8001",
        ])
        self.assertEqual(
            args.endpoints,
            [("10.0.0.1", 8000), ("10.0.0.2", 8001)],
        )

    def test_namespace_prevents_engine_id_collisions(self):
        metrics = {"0": {"queries": 100, "hits": 20}}
        namespaced = namespace_metrics(metrics, "10.0.0.1:8000")
        self.assertEqual(
            namespaced,
            {"10.0.0.1:8000/Engine0": {"queries": 100, "hits": 20}},
        )

    @patch("collect_e2e_hit_rate.collect_e2e_hit_rate.fetch_metrics")
    def test_collects_and_keeps_multiple_endpoints_separate(self, fetch):
        fetch.side_effect = [
            "\n".join([
                'vllm:prefix_cache_queries_total{engine="0"} 100',
                'vllm:prefix_cache_hits_total{engine="0"} 20',
                'vllm:external_prefix_cache_queries_total{engine="0"} 80',
                'vllm:external_prefix_cache_hits_total{engine="0"} 40',
                'vllm:num_requests_waiting 3',
                'vllm:num_requests_running 2',
            ]),
            "\n".join([
                'vllm:prefix_cache_queries_total{engine="0"} 200',
                'vllm:prefix_cache_hits_total{engine="0"} 30',
                'vllm:external_prefix_cache_queries_total{engine="0"} 70',
                'vllm:external_prefix_cache_hits_total{engine="0"} 35',
                'vllm:num_requests_waiting 4',
                'vllm:num_requests_running 5',
            ]),
        ]

        snapshot = collect_metrics_snapshot(
            [
                ("10.0.0.1", 8000),
                ("10.0.0.2", 8001),
            ],
            quiet=True,
        )

        self.assertEqual(
            set(snapshot.prefix),
            {"10.0.0.1:8000/Engine0", "10.0.0.2:8001/Engine0"},
        )
        self.assertEqual(
            snapshot.external["10.0.0.2:8001/Engine0"]["hits"],
            35,
        )
        self.assertEqual(
            snapshot.queues["10.0.0.1:8000/Engine0"],
            {"waiting": 3, "running": 2},
        )
        self.assertEqual(snapshot.total_waiting, 7)
        self.assertEqual(snapshot.total_running, 7)
        self.assertEqual(fetch.call_count, 2)

    def test_parse_json_config_single_endpoint(self):
        config = '{"ip": "10.0.0.1", "port": 8000}'

        endpoints = parse_json_config_text(config)

        self.assertEqual(endpoints, [("10.0.0.1", 8000)])

    def test_parse_json_config_multiple_endpoints(self):
        config = json.dumps({
            "endpoints": [
                {"ip": "10.0.0.1", "port": 8000},
                {"ip": "2001:db8::1", "port": 8001},
            ]
        })

        endpoints = parse_json_config_text(config)

        self.assertEqual(
            endpoints,
            [("10.0.0.1", 8000), ("2001:db8::1", 8001)],
        )

    def test_parse_json_config_rejects_missing_port(self):
        with self.assertRaisesRegex(ValueError, "missing fields.*port"):
            parse_json_config_text('{"ip": "10.0.0.1"}')

    def test_parse_json_config_rejects_invalid_port(self):
        with self.assertRaisesRegex(ValueError, "between 1 and 65535"):
            parse_json_config_text('{"ip": "10.0.0.1", "port": 70000}')

    def test_parse_config_file_auto_detects_json(self):
        config = '{"ip": "10.0.0.8", "port": 8080}'
        with tempfile.TemporaryDirectory(dir=os.getcwd()) as tmpdir:
            config_file = os.path.join(tmpdir, "endpoints.json")
            with open(config_file, "w", encoding="utf-8") as file:
                file.write(config)
            endpoints = parse_config_file(config_file)

        self.assertEqual(endpoints, [("10.0.0.8", 8080)])

    def test_parse_proxy_config_uses_prefill_instances_only(self):
        config = "\n".join([
            "# python custom_proxy_launcher.py \\",
            "#   --host 0.0.0.0 --port 9000 --workers 2 \\",
            "#   --prefiller-hosts 127.0.0.1 127.0.0.2 \\",
            "#   --prefiller-ports 8100 8101 \\",
            "#   --decoder-hosts 127.0.0.3 127.0.0.4 \\",
            "#   --decoder-ports 8200 8201",
        ])

        endpoints = parse_proxy_config_text(config)

        self.assertEqual(
            endpoints,
            [("127.0.0.1", 8100), ("127.0.0.2", 8101)],
        )

    def test_parse_proxy_config_rejects_ambiguous_prefiller_commands(self):
        config = "\n".join([
            "python first_proxy.py --prefiller-hosts 10.0.0.1 --prefiller-ports 8000",
            "python second_proxy.py --prefiller-hosts 10.0.0.2 --prefiller-ports 8001",
        ])

        with self.assertRaisesRegex(ValueError, "找到多个"):
            parse_proxy_config_text(config)

    def test_parse_proxy_config_expands_static_shell_variables(self):
        config = "\n".join([
            "# node_p0_0_ip=10.0.0.1",
            'export node_p0_1_ip="10.0.0.2"',
            "node_p0_0_port=6700",
            "# node_p0_1_port=6701",
            "# python arbitrary_proxy_entry.py \\",
            "#   --prefiller-hosts $node_p0_0_ip ${node_p0_1_ip} \\",
            "#   --prefiller-ports ${node_p0_0_port} $node_p0_1_port \\",
            "#   --decoder-hosts 10.0.0.3 --decoder-ports 6800",
        ])

        endpoints = parse_proxy_config_text(config)

        self.assertEqual(
            endpoints,
            [("10.0.0.1", 6700), ("10.0.0.2", 6701)],
        )

    def test_parse_proxy_config_uses_environment_variables(self):
        config = " ".join([
            "python arbitrary_proxy_entry.py",
            "--prefiller-hosts $PREFILL_TEST_IP",
            "--prefiller-ports 6700",
        ])
        with patch.dict(os.environ, {"PREFILL_TEST_IP": "10.0.0.9"}):
            endpoints = parse_proxy_config_text(config)
        self.assertEqual(endpoints, [("10.0.0.9", 6700)])

    def test_parse_proxy_config_rejects_unresolved_shell_variable(self):
        config = " ".join([
            "python arbitrary_proxy_entry.py",
            "--prefiller-hosts $UNDEFINED_PREFILL_IP",
            "--prefiller-ports 6700",
        ])
        with self.assertRaisesRegex(ValueError, r"\$UNDEFINED_PREFILL_IP"):
            parse_proxy_config_text(config)

    def test_parse_proxy_config_rejects_dynamic_shell_expression(self):
        config = "\n".join([
            "node_p0_0_ip=$(hostname -I)",
            "python arbitrary_proxy_entry.py \\",
            "  --prefiller-hosts $node_p0_0_ip \\",
            "  --prefiller-ports 6700",
        ])
        with self.assertRaisesRegex(ValueError, "动态命令表达式"):
            parse_proxy_config_text(config)
    def test_parse_proxy_config_rejects_mismatched_prefill_values(self):
        config = " ".join([
            "python arbitrary_proxy_entry.py",
            "--prefiller-hosts 127.0.0.1 127.0.0.2",
            "--prefiller-ports 8100",
        ])
        with self.assertRaises(ValueError):
            parse_proxy_config_text(config)

    def test_parse_proxy_config_file(self):
        config = " ".join([
            "python arbitrary_proxy_entry.py",
            "--prefiller-hosts 10.0.0.1 10.0.0.2",
            "--prefiller-ports 8000 8001",
        ])
        with tempfile.TemporaryDirectory(dir=os.getcwd()) as tmpdir:
            config_file = os.path.join(tmpdir, "proxy-command.txt")
            with open(config_file, "w", encoding="utf-8") as file:
                file.write(config)
            relative_config_file = os.path.relpath(config_file, os.getcwd())
            endpoints = parse_proxy_config_file(relative_config_file)

        self.assertEqual(
            endpoints,
            [("10.0.0.1", 8000), ("10.0.0.2", 8001)],
        )

    def test_parser_accepts_proxy_config_file(self):
        args = build_parser().parse_args(["--config", "start_proxy.sh"])
        self.assertEqual(str(args.config_file), "start_proxy.sh")

    def test_dashboard_is_the_default_execution_mode(self):
        args = build_parser().parse_args([])
        self.assertTrue(args.watch)
        self.assertIsNone(args.window)
        self.assertIsNone(args.refresh)
        self.assertIsNone(args.report_dir)
        self.assertIsNone(args.html_report)

    def test_legacy_incremental_options_are_removed(self):
        for argv in (
            ("--inc",),
            ("--incremental",),
            ("--cache-file", "cache.json"),
            ("--reset",),
            ("--reset-cache",),
        ):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    build_parser().parse_args(argv)

    def test_html_report_flags_override_the_default(self):
        self.assertTrue(build_parser().parse_args(["--html-report"]).html_report)
        self.assertFalse(build_parser().parse_args(["--no-html-report"]).html_report)

    def test_dashboard_config_controls_order_and_watch_settings(self):
        config = parse_dashboard_config_data(
            {
                "metrics_source": "agent",
                "html_report": "on",
                "window": "10s",
                "refresh": "5s",
                "columns": {
                    "e2e_hit": "on",
                    "waiting": "on",
                    "prompt_tokens": "off",
                    "running": "on",
                    "valid_tokens": "on",
                },
                "charts": {
                    "avg_prompt": "on",
                    "e2e_hit": "off",
                    "npu_load": "off",
                },
            }
        )
        self.assertEqual(config.metrics_source, "agent")
        self.assertTrue(config.html_report)
        self.assertEqual(config.window_seconds, 10.0)
        self.assertEqual(config.refresh_seconds, 5.0)
        self.assertEqual(
            config.view.columns,
            ("engine", "e2e_hit", "waiting", "running", "valid_tokens"),
        )
        self.assertEqual(config.view.charts, ("avg_prompt",))

    def test_engine_column_cannot_be_configured(self):
        with self.assertRaisesRegex(ValueError, "fixed as the first column"):
            parse_dashboard_config_data(
                {"columns": {"engine": "off", "e2e_hit": "on"}}
            )

    def test_main_applies_dashboard_config_to_watch(self):
        view = DashboardView(
            columns=("engine", "e2e_hit"),
            charts=("e2e_hit",),
        )
        config = DashboardConfig(
            view=view,
            metrics_source="agent",
            html_report=True,
            window_seconds=12.0,
            refresh_seconds=4.0,
            report_dir=Path("configured_reports"),
        )
        with (
            patch(
                "collect_e2e_hit_rate.collect_e2e_hit_rate.parse_dashboard_config_file",
                return_value=config,
            ),
            patch(
                "collect_e2e_hit_rate.collect_e2e_hit_rate.parse_config_file",
                return_value=[("10.0.0.11", 8000)],
            ),
            patch(
                "collect_e2e_hit_rate.collect_e2e_hit_rate.run_watch",
            ) as watch,
            patch.object(
                __import__("sys"),
                "argv",
                [
                    "collect_e2e_hit_rate.py",
                    "--config",
                    "start_proxy.sh",
                    "--npu-master",
                    "--dashboard-config",
                    "dashboard.yaml",
                ],
            ),
        ):
            main()

        args, kwargs = watch.call_args
        self.assertEqual(args[:4], (
            [("10.0.0.11", 8000)],
            12.0,
            4.0,
            Path("configured_reports"),
        ))
        self.assertEqual(kwargs["metrics_source"], "agent")
        self.assertTrue(kwargs["html_report"])
        self.assertIs(kwargs["view"], view)

    def test_dashboard_yaml_config_resolves_relative_report_dir(self):
        with tempfile.TemporaryDirectory() as directory:
            config_file = Path(directory) / "dashboard.yaml"
            config_file.write_text(
                "\n".join(
                    [
                        "metrics_source: master",
                        "html_report: on",
                        "window: 15s",
                        "refresh: 3s",
                        "report_dir: reports",
                        "columns:",
                        "  npu_load: on",
                        "  e2e_hit: on",
                        "charts:",
                        "  e2e_hit: on",
                        "  npu_load: on",
                    ]
                ),
                encoding="utf-8",
            )
            config = parse_dashboard_config_file(config_file)

        self.assertEqual(config.metrics_source, "master")
        self.assertTrue(config.html_report)
        self.assertEqual(config.window_seconds, 15.0)
        self.assertEqual(config.refresh_seconds, 3.0)
        self.assertEqual(config.report_dir, Path(directory) / "reports")
        self.assertEqual(config.view.columns, ("engine", "npu_load", "e2e_hit"))
        self.assertEqual(config.view.charts, ("e2e_hit", "npu_load"))

    def test_parser_accepts_npu_master_process(self):
        args = build_parser().parse_args([
            "--config",
            "start_proxy.sh",
            "--watch",
            "--npu-master",
        ])
        self.assertTrue(args.npu_master)
        self.assertEqual(args.npu_master_port, 9108)
        self.assertEqual(args.npu_master_stale_after, 15.0)



if __name__ == "__main__":
    unittest.main()
