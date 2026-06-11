#!/usr/bin/env python3
"""
从 vLLM 服务的 /metrics 端点获取指标，计算 Prefix Cache 命中率。
用法: python collect_e2e_hit_rate.py --host localhost --port 8000
"""

import argparse
import re
import sys
from collections import defaultdict
from urllib.request import urlopen
from urllib.error import URLError


def fetch_metrics(host: str, port: int) -> str:
    url = f"http://{host}:{port}/metrics"
    try:
        with urlopen(url, timeout=10) as resp:
            return resp.read().decode("utf-8")
    except URLError as e:
        print(f"错误: 无法连接 {url} - {e}", file=sys.stderr)
        sys.exit(1)


def parse_metrics(text: str):
    prefix = defaultdict(lambda: {"queries": 0, "hits": 0})
    external = defaultdict(lambda: {"queries": 0, "hits": 0})

    patterns = {
        "prefix_queries": re.compile(r'vllm:prefix_cache_queries_total\{engine="([^"]+)"[^}]*\}\s+([-\d\.eE\+]+)'),
        "prefix_hits": re.compile(r'vllm:prefix_cache_hits_total\{engine="([^"]+)"[^}]*\}\s+([-\d\.eE\+]+)'),
        "ext_queries": re.compile(r'vllm:external_prefix_cache_queries_total\{engine="([^"]+)"[^}]*\}\s+([-\d\.eE\+]+)'),
        "ext_hits": re.compile(r'vllm:external_prefix_cache_hits_total\{engine="([^"]+)"[^}]*\}\s+([-\d\.eE\+]+)'),
    }

    for line in text.splitlines():
        m = patterns["prefix_queries"].search(line)
        if m:
            prefix[m.group(1)]["queries"] += int(float(m.group(2)))
            continue
        m = patterns["prefix_hits"].search(line)
        if m:
            prefix[m.group(1)]["hits"] += int(float(m.group(2)))
            continue
        m = patterns["ext_queries"].search(line)
        if m:
            external[m.group(1)]["queries"] += int(float(m.group(2)))
            continue
        m = patterns["ext_hits"].search(line)
        if m:
            external[m.group(1)]["hits"] += int(float(m.group(2)))
            continue

    return dict(prefix), dict(external)


def print_stats(data, title):
    if not data:
        print(f"\n{title}: 无数据")
        return
    total_q = total_h = 0
    print(f"\n{title}:")
    for engine in sorted(data.keys(), key=lambda x: int(x)):
        q = data[engine]["queries"]
        h = data[engine]["hits"]
        rate = (h / q * 100) if q else 0
        # 修改此处：将 engine ID 加上 Engine 前缀
        print(f"  Engine{engine}: queries={q}, hits={h}, hit_rate={rate:.2f}%")
        total_q += q
        total_h += h
    overall = (total_h / total_q * 100) if total_q else 0
    print(f"  Total: queries={total_q}, hits={total_h}, hit_rate={overall:.2f}%")


def merge_and_print(prefix, external):
    """
    端到端命中率计算：
        总查询次数 = prefix_queries_total（所有请求都先查本地）
        总命中次数 = prefix_hits + external_hits（本地命中 + 外部命中）
        端到端命中率 = 总命中次数 / 总查询次数
    """
    engines = set(prefix.keys()) | set(external.keys())
    if not engines:
        print("\n========== End-to-End Combined Cache ==========\n无数据")
        return

    print("\n========== End-to-End Combined Cache ==========")
    print("# 计算公式: (prefix_hits + external_hits) / prefix_queries")
    total_queries = 0
    total_hits = 0
    for engine in sorted(engines, key=lambda x: int(x)):
        p_q = prefix.get(engine, {}).get("queries", 0)
        p_h = prefix.get(engine, {}).get("hits", 0)
        e_h = external.get(engine, {}).get("hits", 0)
        combined_hits = p_h + e_h
        rate = (combined_hits / p_q * 100) if p_q else 0
        print(f"  Engine{engine}: prefix_queries={p_q}, total_hits={combined_hits}, hit_rate={rate:.2f}%")
        total_queries += p_q
        total_hits += combined_hits
    overall = (total_hits / total_queries * 100) if total_queries else 0
    print(f"  Total: prefix_queries={total_queries}, total_hits={total_hits}, hit_rate={overall:.2f}%")


def main():
    parser = argparse.ArgumentParser(description="vLLM Prefix Cache 命中率统计")
    parser.add_argument("--host", default="localhost", help="vLLM 服务地址，默认 localhost")
    parser.add_argument("--port", type=int, default=8000, help="vLLM 服务端口，默认 8000")
    args = parser.parse_args()

    print(f"正在从 http://{args.host}:{args.port}/metrics 获取数据...", file=sys.stderr)
    metrics_text = fetch_metrics(args.host, args.port)

    prefix_data, external_data = parse_metrics(metrics_text)

    print_stats(prefix_data, "========== Prefix Cache ==========")
    print_stats(external_data, "========== External Prefix Cache ==========")
    merge_and_print(prefix_data, external_data)


if __name__ == "__main__":
    main()
