import textwrap
import unittest

from collect_e2e_hit_rate.collect_e2e_hit_rate import parse_metrics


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


if __name__ == "__main__":
    unittest.main()