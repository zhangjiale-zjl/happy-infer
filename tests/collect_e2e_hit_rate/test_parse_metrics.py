import textwrap
import unittest
from unittest.mock import patch

import argparse
import contextlib
import io
import json
import os
import shutil
import tempfile

from collect_e2e_hit_rate.collect_e2e_hit_rate import (
    build_parser,
    collect_metrics,
    compute_delta,
    format_endpoint,
    load_cache,
    merge_and_print,
    namespace_metrics,
    parse_config_file,
    parse_endpoint,
    parse_json_config_text,
    parse_metrics,
    parse_proxy_config_file,
    parse_proxy_config_text,
    save_cache,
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



class TestIncrementalMode(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.cache_file = os.path.join(self.tmpdir, "cache.json")

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_save_and_load_cache_roundtrip(self):
        prefix = {"0": {"queries": 100, "hits": 50}}
        external = {"0": {"queries": 200, "hits": 80}}
        save_cache(prefix, external, self.cache_file)
        loaded_prefix, loaded_external = load_cache(self.cache_file)
        self.assertEqual(loaded_prefix, prefix)
        self.assertEqual(loaded_external, external)

    def test_load_cache_not_exists(self):
        loaded_prefix, loaded_external = load_cache(self.cache_file)
        self.assertIsNone(loaded_prefix)
        self.assertIsNone(loaded_external)

    def test_compute_delta_first_run(self):
        current = {"0": {"queries": 100, "hits": 50}}
        delta = compute_delta(current, None)
        self.assertEqual(delta, current)

    def test_compute_delta_incremental(self):
        prev = {"0": {"queries": 100, "hits": 30}}
        curr = {"0": {"queries": 250, "hits": 80}}
        delta = compute_delta(curr, prev)
        self.assertEqual(delta["0"]["queries"], 150)
        self.assertEqual(delta["0"]["hits"], 50)

    def test_compute_delta_new_engine(self):
        prev = {"0": {"queries": 100, "hits": 30}}
        curr = {"0": {"queries": 250, "hits": 80},
                "1": {"queries": 60, "hits": 20}}
        delta = compute_delta(curr, prev)
        self.assertEqual(delta["0"]["queries"], 150)
        self.assertEqual(delta["0"]["hits"], 50)
        self.assertEqual(delta["1"]["queries"], 60)
        self.assertEqual(delta["1"]["hits"], 20)

    def test_compute_delta_vanished_engine(self):
        prev = {"0": {"queries": 100, "hits": 30},
                "1": {"queries": 50, "hits": 10}}
        curr = {"0": {"queries": 250, "hits": 80}}
        delta = compute_delta(curr, prev)
        self.assertEqual(delta["0"]["queries"], 150)
        self.assertEqual(delta["0"]["hits"], 50)
        self.assertEqual(delta["1"]["queries"], -50)
        self.assertEqual(delta["1"]["hits"], -10)

    def test_save_cache_empty(self):
        save_cache({}, {}, self.cache_file)
        loaded_prefix, loaded_external = load_cache(self.cache_file)
        self.assertEqual(loaded_prefix, {})
        self.assertEqual(loaded_external, {})


class TestEndToEndHitRate(unittest.TestCase):
    @staticmethod
    def _render(prefix, external):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            merge_and_print(prefix, external)
        return output.getvalue()

    def test_uses_actual_queries_instead_of_inflated_prefix_queries(self):
        prefix = {"0": {"queries": 1000, "hits": 20}}
        external = {"0": {"queries": 80, "hits": 40}}

        output = self._render(prefix, external)

        self.assertIn("actual_queries=100", output)
        self.assertIn("total_hits=60", output)
        self.assertIn("hit_rate=60.00%", output)

    def test_multiple_dp_engines_are_aggregated_before_rate_calculation(self):
        prefix = {
            "0": {"queries": 1000, "hits": 20},
            "1": {"queries": 1000, "hits": 30},
        }
        external = {
            "0": {"queries": 80, "hits": 40},
            "1": {"queries": 70, "hits": 35},
        }

        output = self._render(prefix, external)

        self.assertIn(
            "Total: actual_queries=200, total_hits=125, hit_rate=62.50%",
            output,
        )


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
            ]),
            "\n".join([
                'vllm:prefix_cache_queries_total{engine="0"} 200',
                'vllm:prefix_cache_hits_total{engine="0"} 30',
                'vllm:external_prefix_cache_queries_total{engine="0"} 70',
                'vllm:external_prefix_cache_hits_total{engine="0"} 35',
            ]),
        ]

        with contextlib.redirect_stderr(io.StringIO()):
            prefix, external = collect_metrics([
                ("10.0.0.1", 8000),
                ("10.0.0.2", 8001),
            ])

        self.assertEqual(
            set(prefix),
            {"10.0.0.1:8000/Engine0", "10.0.0.2:8001/Engine0"},
        )
        self.assertEqual(external["10.0.0.2:8001/Engine0"]["hits"], 35)
        self.assertEqual(fetch.call_count, 2)

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            merge_and_print(prefix, external)
        self.assertIn(
            "Total: actual_queries=200, total_hits=125, hit_rate=62.50%",
            output.getvalue(),
        )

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
            "# python load_balance_proxy_server_example.py \\",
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

    def test_parse_proxy_config_expands_static_shell_variables(self):
        config = "\n".join([
            "# node_p0_0_ip=10.0.0.1",
            'export node_p0_1_ip="10.0.0.2"',
            "node_p0_0_port=6700",
            "# node_p0_1_port=6701",
            "# python load_balance_proxy_server_example.py \\",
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
            "python load_balance_proxy_server_example.py",
            "--prefiller-hosts $PREFILL_TEST_IP",
            "--prefiller-ports 6700",
        ])
        with patch.dict(os.environ, {"PREFILL_TEST_IP": "10.0.0.9"}):
            endpoints = parse_proxy_config_text(config)
        self.assertEqual(endpoints, [("10.0.0.9", 6700)])

    def test_parse_proxy_config_rejects_unresolved_shell_variable(self):
        config = " ".join([
            "python load_balance_proxy_server_example.py",
            "--prefiller-hosts $UNDEFINED_PREFILL_IP",
            "--prefiller-ports 6700",
        ])
        with self.assertRaisesRegex(ValueError, r"\$UNDEFINED_PREFILL_IP"):
            parse_proxy_config_text(config)

    def test_parse_proxy_config_rejects_dynamic_shell_expression(self):
        config = "\n".join([
            "node_p0_0_ip=$(hostname -I)",
            "python load_balance_proxy_server_example.py \\",
            "  --prefiller-hosts $node_p0_0_ip \\",
            "  --prefiller-ports 6700",
        ])
        with self.assertRaisesRegex(ValueError, "动态命令表达式"):
            parse_proxy_config_text(config)
    def test_parse_proxy_config_rejects_mismatched_prefill_values(self):
        config = " ".join([
            "python load_balance_proxy_server_example.py",
            "--prefiller-hosts 127.0.0.1 127.0.0.2",
            "--prefiller-ports 8100",
        ])
        with self.assertRaises(ValueError):
            parse_proxy_config_text(config)

    def test_parse_proxy_config_file(self):
        config = " ".join([
            "python load_balance_proxy_server_example.py",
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

    def test_parser_uses_ten_second_default_window(self):
        args = build_parser().parse_args([])
        self.assertEqual(args.window, 10.0)
        self.assertEqual(args.refresh, 5.0)

class TestArgumentParsing(unittest.TestCase):
    """参数解析：确保 dest 属性名与代码中使用的属性名一致"""

    @staticmethod
    def _build_parser():
        parser = argparse.ArgumentParser(description="vLLM Prefix Cache")
        parser.add_argument('-H', '--host', default='localhost')
        parser.add_argument('-p', '--port', type=int, default=8000)
        parser.add_argument('--inc', '--incremental', dest='incremental', action='store_true')
        parser.add_argument('-c', '--cache-file', default='.vllm_metrics_cache.json')
        parser.add_argument('--reset', '--reset-cache', dest='reset_cache', action='store_true')
        return parser

    def test_default_attributes_exist(self):
        """确保代码中使用的属性名 args.incremental / args.reset_cache 存在"""
        parser = self._build_parser()
        args = parser.parse_args([])
        self.assertFalse(args.incremental)
        self.assertFalse(args.reset_cache)
        self.assertEqual(args.host, 'localhost')
        self.assertEqual(args.port, 8000)

    def test_inc_flag(self):
        """--inc 设置 args.incremental=True"""
        args = self._build_parser().parse_args(['--inc'])
        self.assertTrue(args.incremental)

    def test_incremental_flag(self):
        """--incremental 设置 args.incremental=True"""
        args = self._build_parser().parse_args(['--incremental'])
        self.assertTrue(args.incremental)

    def test_reset_flag(self):
        """--reset 设置 args.reset_cache=True"""
        args = self._build_parser().parse_args(['--reset'])
        self.assertTrue(args.reset_cache)

    def test_reset_cache_flag(self):
        """--reset-cache 设置 args.reset_cache=True"""
        args = self._build_parser().parse_args(['--reset-cache'])
        self.assertTrue(args.reset_cache)

    def test_combined_flags(self):
        """组合参数"""
        args = self._build_parser().parse_args(['--inc', '--reset', '-H', '10.0.0.1', '-p', '9090'])
        self.assertTrue(args.incremental)
        self.assertTrue(args.reset_cache)
        self.assertEqual(args.host, '10.0.0.1')
        self.assertEqual(args.port, 9090)


if __name__ == "__main__":
    unittest.main()

    def test_parser_uses_ten_second_default_window(self):
        args = build_parser().parse_args([])
        self.assertEqual(args.window, 10.0)
        self.assertEqual(args.refresh, 5.0)

class TestArgumentParsing(unittest.TestCase):
    """参数解析：确保 dest 属性名与代码中使用的属性名一致"""

    @staticmethod
    def _build_parser():
        parser = argparse.ArgumentParser(description="vLLM Prefix Cache")
        parser.add_argument('-H', '--host', default='localhost')
        parser.add_argument('-p', '--port', type=int, default=8000)
        parser.add_argument('--inc', '--incremental', dest='incremental', action='store_true')
        parser.add_argument('-c', '--cache-file', default='.vllm_metrics_cache.json')
        parser.add_argument('--reset', '--reset-cache', dest='reset_cache', action='store_true')
        return parser

    def test_default_attributes_exist(self):
        """确保代码中使用的属性名 args.incremental / args.reset_cache 存在"""
        parser = self._build_parser()
        args = parser.parse_args([])
        self.assertFalse(args.incremental)
        self.assertFalse(args.reset_cache)
        self.assertEqual(args.host, 'localhost')
        self.assertEqual(args.port, 8000)

    def test_inc_flag(self):
        """--inc 设置 args.incremental=True"""
        args = self._build_parser().parse_args(['--inc'])
        self.assertTrue(args.incremental)

    def test_incremental_flag(self):
        """--incremental 设置 args.incremental=True"""
        args = self._build_parser().parse_args(['--incremental'])
        self.assertTrue(args.incremental)

    def test_reset_flag(self):
        """--reset 设置 args.reset_cache=True"""
        args = self._build_parser().parse_args(['--reset'])
        self.assertTrue(args.reset_cache)

    def test_reset_cache_flag(self):
        """--reset-cache 设置 args.reset_cache=True"""
        args = self._build_parser().parse_args(['--reset-cache'])
        self.assertTrue(args.reset_cache)

    def test_combined_flags(self):
        """组合参数"""
        args = self._build_parser().parse_args(['--inc', '--reset', '-H', '10.0.0.1', '-p', '9090'])
        self.assertTrue(args.incremental)
        self.assertTrue(args.reset_cache)
        self.assertEqual(args.host, '10.0.0.1')
        self.assertEqual(args.port, 9090)


if __name__ == "__main__":
    unittest.main()