#!/usr/bin/env python3
"""
从 vLLM 服务的 /metrics 端点获取指标，支持累积统计和增量统计（多次 benchmark）。
增量模式会缓存上次的 metrics，计算两次之间的差值，得到本次 benchmark 的真实命中率。
用法:
    # 单次累积统计（默认，不保存状态）
    python collect_e2e_hit_rate.py -H localhost -p 8000

    # 增量模式：自动保存/读取缓存文件，计算本次增量
    python collect_e2e_hit_rate.py -H localhost -p 8000 --inc

    # 增量模式并指定缓存文件路径
    python collect_e2e_hit_rate.py -H localhost -p 8000 --inc -c my_cache.json

    # 重置缓存（下次运行从零开始）
    python collect_e2e_hit_rate.py -H localhost -p 8000 --inc --reset

    # 多个独立 DP Engine（可重复指定 --endpoint）
    python collect_e2e_hit_rate.py \
        --endpoint 10.0.0.1:8000 \
        --endpoint 10.0.0.2:8001

    # 从指定文件中的 Proxy 启动命令解析并仅统计 P 实例
    python collect_e2e_hit_rate.py --config ./start_proxy.sh
"""

import argparse
import json
import os
import re
import shlex
import sys
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional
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


class MetricsFetchError(RuntimeError):
    """Raised when a metrics endpoint cannot be scraped."""


def fetch_metrics(host: str, port: int) -> str:
    url = f"http://{format_endpoint(host, port)}/metrics"
    try:
        with urlopen(url, timeout=10) as resp:
            return resp.read().decode("utf-8")
    except URLError as exc:
        raise MetricsFetchError(f"cannot connect to {url}: {exc}") from exc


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

METRIC_SAMPLE_PATTERN = re.compile(
    r"^\s*(vllm:[A-Za-z_:][A-Za-z0-9_:]*)"
    r"(?:\{([^}]*)\})?\s+([-\d.eE+]+)(?:\s+\d+)?\s*$"
)
ENGINE_LABEL_PATTERN = re.compile(
    r'(?:^|,)\s*engine="((?:\\.|[^"])*)"\s*(?:,|$)'
)
CACHE_METRIC_NAMES = {
    "vllm:prefix_cache_queries": ("prefix", "queries"),
    "vllm:prefix_cache_queries_total": ("prefix", "queries"),
    "vllm:prefix_cache_hits": ("prefix", "hits"),
    "vllm:prefix_cache_hits_total": ("prefix", "hits"),
    "vllm:external_prefix_cache_queries": ("external", "queries"),
    "vllm:external_prefix_cache_queries_total": ("external", "queries"),
    "vllm:external_prefix_cache_hits": ("external", "hits"),
    "vllm:external_prefix_cache_hits_total": ("external", "hits"),
}
REQUEST_METRIC_NAMES = {
    "vllm:request_success",
    "vllm:request_success_total",
}
PROMPT_TOKEN_METRIC_NAMES = {
    "vllm:request_prompt_tokens_sum": "tokens",
    "vllm:request_prompt_tokens_count": "count",
}


def engine_sort_key(engine):
    return (0, int(engine)) if engine.isdigit() else (1, engine)


def iter_metric_samples(text):
    """Yield numeric samples from the Prometheus exposition text."""
    for line in text.splitlines():
        match = METRIC_SAMPLE_PATTERN.match(line)
        if not match:
            continue
        name, labels, value_text = match.groups()
        engine_match = ENGINE_LABEL_PATTERN.search(labels or "")
        engine = engine_match.group(1) if engine_match else None
        yield name, engine, int(float(value_text))


def parse_request_counts(text, engines):
    """Return per-engine and endpoint totals for finished requests."""
    by_engine = defaultdict(int)
    endpoint_total = 0
    has_engine_samples = False
    has_endpoint_samples = False

    for name, engine, value in iter_metric_samples(text):
        if name not in REQUEST_METRIC_NAMES:
            continue
        if engine is None:
            endpoint_total += value
            has_endpoint_samples = True
        else:
            by_engine[engine or "0"] += value
            has_engine_samples = True

    if has_engine_samples:
        result = dict(by_engine)
        return result, sum(result.values())
    if not has_endpoint_samples:
        return {}, None

    engine_names = sorted(engines, key=engine_sort_key)
    if len(engine_names) == 1:
        return {engine_names[0]: endpoint_total}, endpoint_total
    return {}, endpoint_total


def parse_prompt_token_stats(text, engines):
    """Return request prompt-token histogram sums/counts by Engine and endpoint."""
    by_engine = defaultdict(lambda: {"tokens": None, "count": None})
    endpoint = {"tokens": None, "count": None}
    has_engine_samples = False
    has_endpoint_samples = False

    def add_value(target, field_name, value):
        if target[field_name] is None:
            target[field_name] = 0
        target[field_name] += value

    for name, engine, value in iter_metric_samples(text):
        field_name = PROMPT_TOKEN_METRIC_NAMES.get(name)
        if field_name is None:
            continue
        if engine is None:
            add_value(endpoint, field_name, value)
            has_endpoint_samples = True
        else:
            add_value(by_engine[engine or "0"], field_name, value)
            has_engine_samples = True

    if has_engine_samples:
        result = {engine: values.copy() for engine, values in by_engine.items()}

        def aggregate(field_name):
            values = [stats[field_name] for stats in result.values()]
            return None if any(value is None for value in values) else sum(values)

        return result, aggregate("tokens"), aggregate("count")
    if not has_endpoint_samples:
        return {}, None, None

    engine_names = sorted(engines, key=engine_sort_key)
    if len(engine_names) == 1:
        return (
            {engine_names[0]: endpoint.copy()}, endpoint["tokens"], endpoint["count"]
        )
    return {}, endpoint["tokens"], endpoint["count"]


def parse_metrics(text: str):
    prefix = defaultdict(lambda: {"queries": 0, "hits": 0})
    external = defaultdict(lambda: {"queries": 0, "hits": 0})

    targets = {"prefix": prefix, "external": external}
    for name, engine, value in iter_metric_samples(text):
        metric = CACHE_METRIC_NAMES.get(name)
        if metric is None:
            continue
        cache_name, field = metric
        targets[cache_name][engine or "0"][field] += value

    return dict(prefix), dict(external)


def namespace_metrics(data, endpoint):
    """为多端点指标添加来源，避免不同端点的 Engine ID 相互覆盖。"""
    return {
        f"{endpoint}/Engine{engine}": values.copy()
        for engine, values in data.items()
    }


def namespace_counts(data, endpoint):
    return {
        f"{endpoint}/Engine{engine}": value
        for engine, value in data.items()
    }


@dataclass
class MetricsSnapshot:
    prefix: dict
    external: dict
    requests: dict
    total_requests: Optional[int]
    prompt: dict = field(default_factory=dict)
    total_prompt_tokens: Optional[int] = None
    total_prompt_count: Optional[int] = None


def collect_metrics_snapshot(endpoints, quiet=False):
    """Fetch and combine cache and request counters from all endpoints."""
    prefix = {}
    external = {}
    requests = {}
    total_requests = 0
    all_request_totals_available = True
    prompt = {}
    total_prompt_tokens = 0
    total_prompt_count = 0
    all_prompt_token_totals_available = True
    all_prompt_count_totals_available = True
    multiple_endpoints = len(endpoints) > 1

    for host, port in endpoints:
        endpoint = format_endpoint(host, port)
        if not quiet:
            print(f"Fetching http://{endpoint}/metrics ...", file=sys.stderr)
        metrics_text = fetch_metrics(host, port)
        endpoint_prefix, endpoint_external = parse_metrics(metrics_text)
        endpoint_engines = set(endpoint_prefix) | set(endpoint_external)
        endpoint_requests, endpoint_total_requests = parse_request_counts(
            metrics_text, endpoint_engines
        )
        endpoint_prompt, endpoint_prompt_tokens, endpoint_prompt_count = (
            parse_prompt_token_stats(metrics_text, endpoint_engines)
        )

        if multiple_endpoints:
            endpoint_prefix = namespace_metrics(endpoint_prefix, endpoint)
            endpoint_external = namespace_metrics(endpoint_external, endpoint)
            endpoint_requests = namespace_counts(endpoint_requests, endpoint)
            endpoint_prompt = namespace_metrics(endpoint_prompt, endpoint)

        prefix.update(endpoint_prefix)
        external.update(endpoint_external)
        requests.update(endpoint_requests)
        prompt.update(endpoint_prompt)
        if endpoint_total_requests is None:
            all_request_totals_available = False
        else:
            total_requests += endpoint_total_requests
        if endpoint_prompt_tokens is None:
            all_prompt_token_totals_available = False
        else:
            total_prompt_tokens += endpoint_prompt_tokens
        if endpoint_prompt_count is None:
            all_prompt_count_totals_available = False
        else:
            total_prompt_count += endpoint_prompt_count

    if not all_request_totals_available:
        total_requests = None
    if not all_prompt_token_totals_available:
        total_prompt_tokens = None
    if not all_prompt_count_totals_available:
        total_prompt_count = None
    return MetricsSnapshot(
        prefix=prefix,
        external=external,
        requests=requests,
        total_requests=total_requests,
        prompt=prompt,
        total_prompt_tokens=total_prompt_tokens,
        total_prompt_count=total_prompt_count,
    )


def collect_metrics(endpoints):
    """Keep the original two-value API for existing callers."""
    snapshot = collect_metrics_snapshot(endpoints)
    return snapshot.prefix, snapshot.external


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


def parse_duration(value):
    """Parse durations such as 500ms, 5s, 1.5m, or 1h."""
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h)?\s*", str(value).lower())
    if not match:
        raise argparse.ArgumentTypeError(
            f"invalid duration {value!r}; use forms such as 500ms, 5s, 1m"
        )
    amount = float(match.group(1))
    factor = {None: 1.0, "ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}[
        match.group(2)
    ]
    seconds = amount * factor
    if seconds <= 0:
        raise argparse.ArgumentTypeError("duration must be greater than zero")
    return seconds


def format_duration(seconds):
    if seconds < 1:
        return f"{seconds * 1000:g}ms"
    if seconds < 60:
        return f"{seconds:g}s"
    if seconds % 60 == 0 and seconds < 3600:
        return f"{seconds / 60:g}m"
    if seconds % 3600 == 0:
        return f"{seconds / 3600:g}h"
    return f"{seconds:g}s"


def counter_delta(current, previous):
    """Compute a counter delta and treat a lower value as a process reset."""
    if current is None or previous is None:
        return None
    return current - previous if current >= previous else current


def _add_optional(left, right):
    return None if left is None or right is None else left + right


def _average(total, count):
    return (total / count) if total is not None and count else None


def _engine_values(snapshot, engine):
    prefix = snapshot.prefix.get(engine, {})
    external = snapshot.external.get(engine)
    prompt = snapshot.prompt.get(engine, {})
    prompt_tokens = prompt.get("tokens")
    prompt_count = prompt.get("count")
    prefix_hits = prefix.get("hits", 0)
    external_queries = None if external is None else external.get("queries", 0)
    external_hits = None if external is None else external.get("hits", 0)
    valid_tokens = _add_optional(prefix_hits, external_queries)
    hit_tokens = _add_optional(prefix_hits, external_hits)
    return {
        "requests": snapshot.requests.get(engine),
        "prompt_tokens": prompt_tokens,
        "prompt_count": prompt_count,
        "avg_prompt": _average(prompt_tokens, prompt_count),
        "valid_tokens": valid_tokens,
        "prefix_hits": prefix_hits,
        "external_queries": external_queries,
        "external_hits": external_hits,
        "hit_tokens": hit_tokens,
    }


def _rate(hits, queries):
    return (hits / queries * 100) if hits is not None and queries else None


def build_dashboard_rows(current, baseline):
    """Build per-engine rows plus an aggregate row for the terminal UI."""
    engines = sorted(
        set(current.prefix) | set(current.external),
        key=engine_sort_key,
    )
    rows = []
    for engine in engines:
        total = _engine_values(current, engine)
        previous = _engine_values(baseline, engine)
        if engine not in baseline.prefix and engine not in baseline.external:
            previous = {
                "requests": 0 if total["requests"] is not None else None,
                "prompt_tokens": (
                    0 if total["prompt_tokens"] is not None else None
                ),
                "prompt_count": 0 if total["prompt_count"] is not None else None,
                "prefix_hits": 0,
                "external_queries": (
                    0 if total["external_queries"] is not None else None
                ),
                "external_hits": 0 if total["external_hits"] is not None else None,
            }
        window = {
            key: counter_delta(total[key], previous[key])
            for key in (
                "requests",
                "prompt_tokens",
                "prompt_count",
                "prefix_hits",
                "external_queries",
                "external_hits",
            )
        }
        window["avg_prompt"] = _average(
            window["prompt_tokens"], window["prompt_count"]
        )
        window["valid_tokens"] = _add_optional(
            window["prefix_hits"], window["external_queries"]
        )
        window["hit_tokens"] = _add_optional(
            window["prefix_hits"], window["external_hits"]
        )
        rows.append({
            "engine": f"Engine{engine}" if engine.isdigit() else engine,
            "total_rate": _rate(total["hit_tokens"], total["valid_tokens"]),
            "window_rate": _rate(window["hit_tokens"], window["valid_tokens"]),
            "total": total,
            "window": window,
        })

    def sum_available(period, key):
        values = [row[period][key] for row in rows]
        return None if any(value is None for value in values) else sum(values)

    aggregate_keys = ("valid_tokens", "prefix_hits", "external_hits", "hit_tokens")
    total_values = {
        key: sum_available("total", key)
        for key in aggregate_keys
    }
    window_values = {
        key: sum_available("window", key)
        for key in aggregate_keys
    }
    total_values["requests"] = current.total_requests
    window_values["requests"] = counter_delta(
        current.total_requests, baseline.total_requests
    )
    total_values["prompt_tokens"] = current.total_prompt_tokens
    total_values["prompt_count"] = current.total_prompt_count
    total_values["avg_prompt"] = _average(
        current.total_prompt_tokens, current.total_prompt_count
    )
    window_values["prompt_tokens"] = counter_delta(
        current.total_prompt_tokens, baseline.total_prompt_tokens
    )
    window_values["prompt_count"] = counter_delta(
        current.total_prompt_count, baseline.total_prompt_count
    )
    window_values["avg_prompt"] = _average(
        window_values["prompt_tokens"], window_values["prompt_count"]
    )
    rows.append({
        "engine": "TOTAL",
        "total_rate": _rate(total_values["hit_tokens"], total_values["valid_tokens"]),
        "window_rate": _rate(window_values["hit_tokens"], window_values["valid_tokens"]),
        "total": total_values,
        "window": window_values,
    })
    return rows


def _format_count(value):
    return "N/A" if value is None else f"{value:,}"


def _format_average(value):
    return "N/A" if value is None else f"{value:,.1f}"


def _format_rate(value):
    return "--" if value is None else f"{value:.2f}%"


def _format_pair(total, window, formatter):
    return f"{formatter(total)} / {formatter(window)}"


def render_dashboard(
    current, baseline, window_seconds, sample_span, refresh_seconds, error=None
):
    """Render an npu-smi-like, dependency-free terminal table."""
    headers = [
        "Engine",
        "Prompt Tokens T/W",
        "Prompt Count T/W",
        "Avg Prompt T/W",
        "Valid Tokens T/W",
        "Prefix Hit T/W",
        "External Hit T/W",
        "E2E Hit T/W",
    ]
    table_rows = []
    for row in build_dashboard_rows(current, baseline):
        total = row["total"]
        window = row["window"]
        table_rows.append([
            row["engine"],
            _format_pair(
                total["prompt_tokens"], window["prompt_tokens"], _format_count
            ),
            _format_pair(total["prompt_count"], window["prompt_count"], _format_count),
            _format_pair(total["avg_prompt"], window["avg_prompt"], _format_average),
            _format_pair(total["valid_tokens"], window["valid_tokens"], _format_count),
            _format_pair(total["prefix_hits"], window["prefix_hits"], _format_count),
            _format_pair(total["external_hits"], window["external_hits"], _format_count),
            _format_pair(row["total_rate"], row["window_rate"], _format_rate),
        ])

    widths = [len(header) for header in headers]
    for row in table_rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    widths[0] = min(widths[0], 38)

    def fit(cell, width):
        if len(cell) <= width:
            return cell.ljust(width)
        return (cell[: width - 3] + "...") if width > 3 else cell[:width]

    border = "+" + "+".join("-" * (width + 2) for width in widths) + "+"
    separator = border
    lines = [
        "Happy Infer - End-to-End Prefix Cache Monitor",
        (
            f"Updated: {datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')}  "
            f"Window: {format_duration(window_seconds)}  "
            f"Sampled: {sample_span:.1f}s  "
            f"Refresh: {format_duration(refresh_seconds)}"
        ),
    ]
    if sample_span + 1e-9 < window_seconds:
        lines.append("Status: warming up the configured window")
    if error:
        lines.append(f"Warning: {error}")
    lines.extend([
        "T/W = cumulative total / configured time window; -- = rate unavailable",
        border,
        "|" + "|".join(f" {fit(cell, widths[i])} " for i, cell in enumerate(headers)) + "|",
        border,
    ])
    for index, row in enumerate(table_rows):
        if index == len(table_rows) - 1:
            lines.append(separator)
        lines.append(
            "|" + "|".join(f" {fit(cell, widths[i])} " for i, cell in enumerate(row)) + "|"
        )
    lines.extend([
        border,
        "Prompt = vllm:request_prompt_tokens_sum/count; Avg Prompt = Tokens / Count.",
        "N/A means the endpoint metric cannot be attributed safely to an Engine.",
        "Press Ctrl+C to exit.",
    ])
    return "\n".join(lines)


def select_window_baseline(history, now, window_seconds):
    """Keep the sampled baseline closest to the requested window boundary."""
    target = now - window_seconds
    while (
        len(history) > 1
        and abs(history[1][0] - target) <= abs(history[0][0] - target)
    ):
        history.popleft()
    return history[0]


def run_watch(endpoints, window_seconds, refresh_seconds):
    history = deque()
    last_snapshot = None
    last_baseline = None
    last_span = 0.0
    interactive = sys.stdout.isatty()
    if interactive:
        sys.stdout.write("\033[?25l")
        sys.stdout.flush()

    try:
        while True:
            started = time.monotonic()
            error = None
            try:
                snapshot = collect_metrics_snapshot(endpoints, quiet=True)
                sampled_at = time.monotonic()
                history.append((sampled_at, snapshot))
                baseline_at, baseline = select_window_baseline(
                    history, sampled_at, window_seconds
                )
                last_snapshot = snapshot
                last_baseline = baseline
                last_span = sampled_at - baseline_at
            except MetricsFetchError as exc:
                error = str(exc)

            if last_snapshot is None:
                frame = (
                    "Happy Infer - End-to-End Prefix Cache Monitor\n"
                    f"Error: {error}\nRetrying in {format_duration(refresh_seconds)}; Ctrl+C to exit."
                )
            else:
                frame = render_dashboard(
                    last_snapshot,
                    last_baseline,
                    window_seconds,
                    last_span,
                    refresh_seconds,
                    error=error,
                )

            if interactive:
                sys.stdout.write("\033[2J\033[H")
            print(frame, flush=True)
            sleep_for = max(0.0, refresh_seconds - (time.monotonic() - started))
            time.sleep(sleep_for)
    except KeyboardInterrupt:
        pass
    finally:
        if interactive:
            sys.stdout.write("\033[?25h\n")
            sys.stdout.flush()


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
    parser.add_argument(
        "--watch",
        action="store_true",
        help="终端可视化监控模式，持续刷新累计值和时间窗口值",
    )
    parser.add_argument(
        "--window",
        type=parse_duration,
        default=5.0,
        metavar="DURATION",
        help="命中率时间窗口，支持 500ms/5s/1m，默认 5s",
    )
    parser.add_argument(
        "--refresh",
        type=parse_duration,
        default=5.0,
        metavar="DURATION",
        help="可视化刷新间隔，默认 5s",
    )
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    if args.proxy_config and args.endpoints:
        parser.error("--config 不能与 --endpoint 同时使用")
    if args.watch and (args.incremental or args.reset_cache):
        parser.error("--watch 不能与 --incremental/--reset 同时使用")
    if args.watch and args.refresh > args.window:
        parser.error("--refresh 不能大于 --window，否则无法计算该时间窗口")

    if args.proxy_config:
        try:
            endpoints = parse_proxy_config_file(args.proxy_config)
        except (OSError, ValueError) as exc:
            parser.error(f"Proxy 配置文件解析失败: {exc}")
    else:
        endpoints = args.endpoints or [(args.host, args.port)]

    if len(endpoints) != len(set(endpoints)):
        parser.error("发现重复的 P 实例地址")

    if args.watch:
        run_watch(endpoints, args.window, args.refresh)
        return

    try:
        curr_prefix, curr_external = collect_metrics(endpoints)
    except MetricsFetchError as exc:
        parser.exit(1, f"错误: {exc}\n")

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