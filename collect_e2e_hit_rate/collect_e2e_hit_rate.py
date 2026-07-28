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

    # 多个独立 DP Engine（可重复指定 --endpoint）
    python cache_hit_rate.py \
        --endpoint 10.0.0.1:8000 \
        --endpoint 10.0.0.2:8001

    # 从指定文件中的 Proxy 启动命令解析并仅统计 P 实例
    python cache_hit_rate.py --config ./start_proxy.sh
"""

import argparse
import json
import os
import re
import shlex
import sys
from collections import defaultdict
from pathlib import Path
from urllib.request import urlopen
from urllib.error import URLError


def parse_endpoint(value: str):
    """解析 HOST:PORT 或 [IPv6]:PORT。"""
    if value.startswith("["):
        match = re.fullmatch(r"\[([^\]]+)\]:(\d+)", value)
        if not match:
            raise argparse.ArgumentTypeError(
                f"无效 endpoint: {value!r}，格式应为 [IPv6]:PORT"
            )
        host, port_text = match.groups()
    else:
        host, separator, port_text = value.rpartition(":")
        if not separator or not host or not port_text:
            raise argparse.ArgumentTypeError(
                f"无效 endpoint: {value!r}，格式应为 HOST:PORT"
            )

    try:
        port = int(port_text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"无效 endpoint 端口: {port_text!r}"
        ) from exc
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError(
            f"endpoint 端口必须在 1-65535 之间: {port}"
        )
    return host, port


def format_endpoint(host: str, port: int) -> str:
    if host.startswith("[") and host.endswith("]"):
        formatted_host = host
    else:
        formatted_host = f"[{host}]" if ":" in host else host
    return f"{formatted_host}:{port}"


def fetch_metrics(host: str, port: int) -> str:
    url = f"http://{format_endpoint(host, port)}/metrics"
    try:
        with urlopen(url, timeout=10) as resp:
            return resp.read().decode("utf-8")
    except URLError as e:
        print(f"错误: 无法连接 {url} - {e}", file=sys.stderr)
        sys.exit(1)


SHELL_ASSIGNMENT_PATTERN = re.compile(
    r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$"
)
SHELL_VARIABLE_PATTERN = re.compile(
    r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))"
)


def parse_shell_assignments(text: str):
    """收集静态 Shell 变量赋值，不执行脚本。"""
    assignments = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("#"):
            line = line[1:].lstrip()
        if not line:
            continue
        match = SHELL_ASSIGNMENT_PATTERN.match(line)
        if match:
            assignments[match.group(1)] = match.group(2).strip()
    return assignments


def expand_shell_value(value: str, assignments):
    """使用文件内静态赋值和当前环境变量展开 Shell 变量。"""
    resolved = {}

    def resolve_variable(name, stack):
        if name in resolved:
            return resolved[name]
        if name in stack:
            cycle = " -> ".join([*stack, name])
            raise ValueError(f"Shell 变量循环引用: {cycle}")

        if name in assignments:
            raw_value = assignments[name]
            if "$(" in raw_value or "`" in raw_value:
                raise ValueError(
                    f"变量 ${name} 使用了不支持的动态命令表达式"
                )
            try:
                parts = shlex.split(raw_value, comments=True, posix=True)
            except ValueError as exc:
                raise ValueError(f"变量 ${name} 解析失败: {exc}") from exc
            if not parts:
                variable_value = ""
            elif len(parts) == 1:
                variable_value = parts[0]
            else:
                raise ValueError(f"变量 ${name} 不是单个静态值")
        elif name in os.environ:
            variable_value = os.environ[name]
        else:
            raise ValueError(f"未定义 Shell 变量: ${name}")

        next_stack = [*stack, name]
        expanded = SHELL_VARIABLE_PATTERN.sub(
            lambda match: resolve_variable(
                match.group(1) or match.group(2), next_stack
            ),
            variable_value,
        )
        if "$(" in expanded or "`" in expanded:
            raise ValueError(f"变量 ${name} 包含不支持的动态命令表达式")
        resolved[name] = expanded
        return expanded

    return SHELL_VARIABLE_PATTERN.sub(
        lambda match: resolve_variable(match.group(1) or match.group(2), []),
        value,
    )

def parse_proxy_config_text(text: str):
    """从 Proxy 启动命令中解析 --prefiller-hosts/ports。"""
    command_parts = []
    collecting = False

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("#"):
            line = line[1:].lstrip()

        if not collecting:
            if "load_balance_proxy_server_example.py" not in line:
                continue
            collecting = True

        continued = line.endswith("\\")
        if continued:
            line = line[:-1].rstrip()
        command_parts.append(line)
        if not continued:
            break

    if not command_parts:
        raise ValueError("未找到 load_balance_proxy_server_example.py 启动命令")

    try:
        tokens = shlex.split(" ".join(command_parts), comments=True, posix=True)
    except ValueError as exc:
        raise ValueError(f"Proxy 启动命令解析失败: {exc}") from exc

    def option_values(option):
        try:
            index = tokens.index(option) + 1
        except ValueError as exc:
            raise ValueError(f"启动命令缺少 {option}") from exc

        values = []
        while index < len(tokens) and not tokens[index].startswith("--"):
            values.append(tokens[index])
            index += 1
        if not values:
            raise ValueError(f"{option} 没有配置值")
        return values

    assignments = parse_shell_assignments(text)
    hosts = [
        expand_shell_value(value, assignments)
        for value in option_values("--prefiller-hosts")
    ]
    port_values = [
        expand_shell_value(value, assignments)
        for value in option_values("--prefiller-ports")
    ]
    if len(hosts) != len(port_values):
        raise ValueError("--prefiller-hosts 与 --prefiller-ports 数量不一致")

    endpoints = []
    for host, port_text in zip(hosts, port_values):
        try:
            port = int(port_text)
        except ValueError as exc:
            raise ValueError(f"无效 P 实例端口: {port_text!r}") from exc
        if not 1 <= port <= 65535:
            raise ValueError(f"P 实例端口必须在 1-65535 之间: {port}")
        endpoints.append((host, port))
    return endpoints


def parse_proxy_config_file(config_file):
    text = Path(config_file).read_text(encoding="utf-8-sig")
    return parse_proxy_config_text(text)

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


def namespace_metrics(data, endpoint):
    """为多端点指标添加来源，避免不同端点的 Engine ID 相互覆盖。"""
    return {
        f"{endpoint}/Engine{engine}": values.copy()
        for engine, values in data.items()
    }


def collect_metrics(endpoints):
    """抓取一个或多个 vLLM /metrics 端点并合并指标。"""
    prefix = {}
    external = {}
    multiple_endpoints = len(endpoints) > 1

    for host, port in endpoints:
        endpoint = format_endpoint(host, port)
        print(f"正在从 http://{endpoint}/metrics 获取数据...", file=sys.stderr)
        metrics_text = fetch_metrics(host, port)
        endpoint_prefix, endpoint_external = parse_metrics(metrics_text)

        if multiple_endpoints:
            endpoint_prefix = namespace_metrics(endpoint_prefix, endpoint)
            endpoint_external = namespace_metrics(endpoint_external, endpoint)

        prefix.update(endpoint_prefix)
        external.update(endpoint_external)

    return prefix, external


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
    for engine in sorted(
        data.keys(),
        key=lambda x: (0, int(x)) if x.isdigit() else (1, x),
    ):
        q = data[engine]["queries"]
        h = data[engine]["hits"]
        rate = (h / q * 100) if q else 0
        engine_name = f"Engine{engine}" if engine.isdigit() else engine
        print(f"  {engine_name}: queries={q}, hits={h}, hit_rate={rate:.2f}%")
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
    for engine in sorted(
        engines,
        key=lambda x: (0, int(x)) if x.isdigit() else (1, x),
    ):
        p_q = prefix.get(engine, {}).get("queries", 0)
        p_h = prefix.get(engine, {}).get("hits", 0)
        e_q = external.get(engine, {}).get("queries", 0)
        e_h = external.get(engine, {}).get("hits", 0)
        actual_queries = p_h + e_q
        combined_hits = p_h + e_h
        rate = (combined_hits / actual_queries * 100) if actual_queries else 0
        engine_name = f"Engine{engine}" if engine.isdigit() else engine
        print(
            f"  {engine_name}: prefix_queries={p_q}, prefix_hits={p_h}, "
            f"external_queries={e_q}, actual_queries={actual_queries}, "
            f"total_hits={combined_hits}, hit_rate={rate:.2f}%"
        )
        total_queries += actual_queries
        total_hits += combined_hits
    overall = (total_hits / total_queries * 100) if total_queries else 0
    print(f"  Total: actual_queries={total_queries}, total_hits={total_hits}, hit_rate={overall:.2f}%")


def build_parser():
    parser = argparse.ArgumentParser(description="vLLM Prefix Cache 命中率统计（支持增量模式）")
    parser.add_argument('-H', '--host', default='localhost', help='vLLM 服务地址，默认 localhost')
    parser.add_argument('-p', '--port', type=int, default=8000, help='vLLM 服务端口，默认 8000')
    parser.add_argument(
        '-e',
        '--endpoint',
        dest='endpoints',
        action='append',
        type=parse_endpoint,
        metavar='HOST:PORT',
        help='vLLM metrics 端点，可重复指定；设置后忽略 -H/--host 和 -p/--port',
    )
    parser.add_argument(
        '--config',
        dest='proxy_config',
        type=Path,
        metavar='FILE',
        help='从指定文件的 Proxy 启动命令解析 --prefiller-hosts/ports，仅统计 P 实例',
    )
    parser.add_argument('--inc', '--incremental', dest='incremental', action='store_true', help='增量模式：与上次运行结果做差，计算本次 benchmark 的命中率')
    parser.add_argument('-c', '--cache-file', default='.vllm_metrics_cache.json', help='增量模式下缓存文件路径，默认 .vllm_metrics_cache.json')
    parser.add_argument('--reset', '--reset-cache', dest='reset_cache', action='store_true', help='重置缓存（仅增量模式有效）')
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    if args.proxy_config and args.endpoints:
        parser.error("--config 不能与 --endpoint 同时使用")

    if args.proxy_config:
        try:
            endpoints = parse_proxy_config_file(args.proxy_config)
        except (OSError, ValueError) as exc:
            parser.error(f"Proxy 配置文件解析失败: {exc}")
    else:
        endpoints = args.endpoints or [(args.host, args.port)]

    if len(endpoints) != len(set(endpoints)):
        parser.error("发现重复的 P 实例地址")

    curr_prefix, curr_external = collect_metrics(endpoints)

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