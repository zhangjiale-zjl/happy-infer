#!/usr/bin/env python3
"""
从 vLLM 服务的 /metrics 端点获取指标，支持累积统计和增量统计（多次 benchmark）。
增量模式会缓存上次的 metrics，计算两次之间的差值，得到本次 benchmark 的真实命中率。
用法:
    # 单次累积统计（默认，不保存状态）
    python cache_hit_rate.py -H localhost -p 8000

    # 增量模式：自动保存/读取缓存文件，计算本次增量
    python cache_hit_rate.py -H localhost -p 8000 --inc

    # 增量模式并指定缓存文件路径
    python cache_hit_rate.py -H localhost -p 8000 --inc -c my_cache.json

    # 重置缓存（下次运行从零开始）
    python cache_hit_rate.py -H localhost -p 8000 --inc --reset
"""

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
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
        "prefix_queries": re.compile(r'vllm:prefix_cache_queries_total\{engine="([^"]*)"[^}]*\}\s+([-\d\.eE\+]+)'),
        "prefix_hits": re.compile(r'vllm:prefix_cache_hits_total\{engine="([^"]*)"[^}]*\}\s+([-\d\.eE\+]+)'),
        "ext_queries": re.compile(r'vllm:external_prefix_cache_queries_total\{engine="([^"]*)"[^}]*\}\s+([-\d\.eE\+]+)'),
        "ext_hits": re.compile(r'vllm:external_prefix_cache_hits_total\{engine="([^"]*)"[^}]*\}\s+([-\d\.eE\+]+)'),
    }

    for line in text.splitlines():
        m = patterns["prefix_queries"].search(line)
        if m:
            engine = m.group(1) if m.group(1) else "0"
            prefix[engine]["queries"] += int(float(m.group(2)))
            continue
        m = patterns["prefix_hits"].search(line)
        if m:
            engine = m.group(1) if m.group(1) else "0"
            prefix[engine]["hits"] += int(float(m.group(2)))
            continue
        m = patterns["ext_queries"].search(line)
        if m:
            engine = m.group(1) if m.group(1) else "0"
            external[engine]["queries"] += int(float(m.group(2)))
            continue
        m = patterns["ext_hits"].search(line)
        if m:
            engine = m.group(1) if m.group(1) else "0"
            external[engine]["hits"] += int(float(m.group(2)))
            continue

    return dict(prefix), dict(external)


def save_cache(prefix, external, cache_file):
    data = {
        "prefix": {k: v for k, v in prefix.items()},
        "external": {k: v for k, v in external.items()}
    }
    with open(cache_file, "w") as f:
        json.dump(data, f, indent=2)


def load_cache(cache_file):
    if not Path(cache_file).exists():
        return None, None
    with open(cache_file, "r") as f:
        data = json.load(f)
    prefix = defaultdict(lambda: {"queries": 0, "hits": 0})
    external = defaultdict(lambda: {"queries": 0, "hits": 0})
    for k, v in data.get("prefix", {}).items():
        prefix[k] = v
    for k, v in data.get("external", {}).items():
        external[k] = v
    return dict(prefix), dict(external)


def compute_delta(current, previous):
    """计算增量：当前值 - 上一次值"""
    if previous is None:
        return current
    delta = {}
    all_keys = set(current.keys()) | set(previous.keys())
    for k in all_keys:
        cur = current.get(k, {"queries": 0, "hits": 0})
        prev = previous.get(k, {"queries": 0, "hits": 0})
        delta[k] = {
            "queries": cur["queries"] - prev["queries"],
            "hits": cur["hits"] - prev["hits"]
        }
    return delta


def print_stats(data, title):
    if not data:
        print(f"\n{title}: 无数据")
        return
    total_q = total_h = 0
    print(f"\n{title}:")
    for engine in sorted(data.keys(), key=lambda x: int(x) if x.isdigit() else 0):
        q = data[engine]["queries"]
        h = data[engine]["hits"]
        rate = (h / q * 100) if q else 0
        print(f"  Engine{engine}: queries={q}, hits={h}, hit_rate={rate:.2f}%")
        total_q += q
        total_h += h
    overall = (total_h / total_q * 100) if total_q else 0
    print(f"  Total: queries={total_q}, hits={total_h}, hit_rate={overall:.2f}%")


def merge_and_print(prefix, external, title_prefix=""):
    """
    端到端命中率计算：
        实际总查询次数 = prefix_hits + external_queries
        总命中次数 = prefix_hits + external_hits
        端到端命中率 = 总命中次数 / 实际总查询次数

    多 DP 场景下 prefix_queries_total 可能重复计数，因此不能直接作为分母。
    """
    engines = set(prefix.keys()) | set(external.keys())
    if not engines:
        print(f"\n{title_prefix}========== End-to-End Combined Cache ==========\n无数据")
        return

    print(f"\n{title_prefix}========== End-to-End Combined Cache ==========")
    print("# 计算公式: (prefix_hits + external_hits) / (prefix_hits + external_queries)")
    total_queries = 0
    total_hits = 0
    for engine in sorted(engines, key=lambda x: int(x) if x.isdigit() else 0):
        p_q = prefix.get(engine, {}).get("queries", 0)
        p_h = prefix.get(engine, {}).get("hits", 0)
        e_q = external.get(engine, {}).get("queries", 0)
        e_h = external.get(engine, {}).get("hits", 0)
        actual_queries = p_h + e_q
        combined_hits = p_h + e_h
        rate = (combined_hits / actual_queries * 100) if actual_queries else 0
        print(
            f"  Engine{engine}: prefix_queries={p_q}, prefix_hits={p_h}, "
            f"external_queries={e_q}, actual_queries={actual_queries}, "
            f"total_hits={combined_hits}, hit_rate={rate:.2f}%"
        )
        total_queries += actual_queries
        total_hits += combined_hits
    overall = (total_hits / total_queries * 100) if total_queries else 0
    print(f"  Total: actual_queries={total_queries}, total_hits={total_hits}, hit_rate={overall:.2f}%")


def main():
    parser = argparse.ArgumentParser(description="vLLM Prefix Cache 命中率统计（支持增量模式）")
    parser.add_argument('-H', '--host', default='localhost', help='vLLM 服务地址，默认 localhost')
    parser.add_argument('-p', '--port', type=int, default=8000, help='vLLM 服务端口，默认 8000')
    parser.add_argument('--inc', '--incremental', dest='incremental', action='store_true', help='增量模式：与上次运行结果做差，计算本次 benchmark 的命中率')
    parser.add_argument('-c', '--cache-file', default='.vllm_metrics_cache.json', help='增量模式下缓存文件路径，默认 .vllm_metrics_cache.json')
    parser.add_argument('--reset', '--reset-cache', dest='reset_cache', action='store_true', help='重置缓存（仅增量模式有效）')
    args = parser.parse_args()

    print(f"正在从 http://{args.host}:{args.port}/metrics 获取数据...", file=sys.stderr)
    metrics_text = fetch_metrics(args.host, args.port)
    curr_prefix, curr_external = parse_metrics(metrics_text)

    if not args.incremental:
        print_stats(curr_prefix, "========== Prefix Cache ==========")
        print_stats(curr_external, "========== External Prefix Cache ==========")
        merge_and_print(curr_prefix, curr_external)
        return

    # 增量模式
    if args.reset_cache:
        save_cache(curr_prefix, curr_external, args.cache_file)
        print(f"缓存已重置，保存当前 metrics 到 {args.cache_file}", file=sys.stderr)
        print("请再次运行脚本（不带 --reset）以计算第一次 benchmark 增量", file=sys.stderr)
        print("\n当前累积值（作为初始基线）:")
        print_stats(curr_prefix, "========== Prefix Cache ==========")
        print_stats(curr_external, "========== External Prefix Cache ==========")
        merge_and_print(curr_prefix, curr_external)
        return

    prev_prefix, prev_external = load_cache(args.cache_file)
    if prev_prefix is None:
        print("未找到缓存文件，将当前 metrics 保存为基线。下次运行将计算增量。", file=sys.stderr)
        save_cache(curr_prefix, curr_external, args.cache_file)
        print_stats(curr_prefix, "========== Prefix Cache ==========")
        print_stats(curr_external, "========== External Prefix Cache ==========")
        merge_and_print(curr_prefix, curr_external)
        return

    delta_prefix = compute_delta(curr_prefix, prev_prefix)
    delta_external = compute_delta(curr_external, prev_external)

    print("\n========== 本次 benchmark 增量统计 ==========")
    print_stats(delta_prefix, "Prefix Cache (增量)")
    print_stats(delta_external, "External Prefix Cache (增量)")
    merge_and_print(delta_prefix, delta_external, title_prefix="(增量) ")

    print("\n========== 累积值（自 vLLM 启动以来） ==========")
    print_stats(curr_prefix, "Prefix Cache (累积)")
    print_stats(curr_external, "External Prefix Cache (累积)")
    merge_and_print(curr_prefix, curr_external, title_prefix="(累积) ")

    save_cache(curr_prefix, curr_external, args.cache_file)
    print(f"\n已更新缓存到 {args.cache_file}，下次运行将继续增量", file=sys.stderr)


if __name__ == "__main__":
    main()