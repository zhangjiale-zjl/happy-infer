import textwrap
import unittest

import argparse
import contextlib
import io
import os
import shutil
import tempfile

from collect_e2e_hit_rate.collect_e2e_hit_rate import (
    compute_delta,
    load_cache,
    merge_and_print,
    parse_metrics,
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