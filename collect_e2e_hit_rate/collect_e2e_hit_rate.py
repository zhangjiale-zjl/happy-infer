#!/usr/bin/env python3
import argparse
import json
import html
import os
import re
import shlex
import sys
import time
import subprocess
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


def parse_json_config_data(config):
    """Parse one or more metrics endpoints from a JSON configuration."""
    if not isinstance(config, dict):
        raise ValueError("the top-level JSON value must be an object")

    if "endpoints" in config:
        unexpected = set(config) - {"endpoints"}
        if unexpected:
            fields = ", ".join(sorted(unexpected))
            raise ValueError(f"unsupported top-level JSON fields: {fields}")
        endpoint_configs = config["endpoints"]
        if not isinstance(endpoint_configs, list) or not endpoint_configs:
            raise ValueError("endpoints must be a non-empty array")
    else:
        endpoint_configs = [config]

    endpoints = []
    for index, endpoint_config in enumerate(endpoint_configs):
        label = f"endpoints[{index}]" if "endpoints" in config else "root object"
        if not isinstance(endpoint_config, dict):
            raise ValueError(f"{label} must be an object")

        unexpected = set(endpoint_config) - {"ip", "port"}
        if unexpected:
            fields = ", ".join(sorted(unexpected))
            raise ValueError(f"unsupported fields in {label}: {fields}")
        missing = {"ip", "port"} - set(endpoint_config)
        if missing:
            fields = ", ".join(sorted(missing))
            raise ValueError(f"missing fields in {label}: {fields}")

        ip = endpoint_config["ip"]
        port = endpoint_config["port"]
        if not isinstance(ip, str) or not ip.strip():
            raise ValueError(f"{label}.ip must be a non-empty string")
        if isinstance(port, bool) or not isinstance(port, int):
            raise ValueError(f"{label}.port must be an integer")
        if not 1 <= port <= 65535:
            raise ValueError(f"{label}.port must be between 1 and 65535")
        endpoints.append((ip.strip(), port))

    return endpoints


def parse_json_config_text(text: str):
    try:
        config = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc
    return parse_json_config_data(config)


def parse_config_file(config_file):
    config_path = Path(config_file)
    text = config_path.read_text(encoding="utf-8-sig")
    is_json = config_path.suffix.lower() == ".json"
    if is_json or text.lstrip().startswith(("{", "[")):
        return parse_json_config_text(text)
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



class NpuSmiError(RuntimeError):
    pass


def parse_engine_npu_map(value):
    """Parse ENGINE=NPU[,NPU...] into a normalized explicit mapping."""
    engine, separator, cards_text = str(value).partition("=")
    engine = engine.strip()
    if not separator or not engine or not cards_text.strip():
        raise argparse.ArgumentTypeError(
            "Engine/NPU 映射格式应为 Engine0=0,1"
        )
    if engine.isdigit():
        engine = f"Engine{engine}"
    cards = []
    for card in cards_text.split(","):
        card = card.strip()
        if not re.fullmatch(r"\d+", card):
            raise argparse.ArgumentTypeError(
                f"无效 NPU ID {card!r}；映射格式应为 Engine0=0,1"
            )
        if card not in cards:
            cards.append(card)
    return engine, tuple(cards)


def parse_npu_smi_info(text):
    """Parse logical-device (Die) load and device/PID ownership."""
    device_loads = {}
    device_pids = defaultdict(set)
    mode = None
    current_npu = None
    usage_npu = None
    has_device_column = False
    bus_pattern = re.compile(
        r"\b[0-9A-Fa-f]{4}:[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}\.[0-9A-Fa-f]\b"
    )

    for raw_line in text.splitlines():
        npu_match = re.match(r"\s*NPU ID\s*:\s*(\d+)\s*$", raw_line)
        if npu_match:
            usage_npu = npu_match.group(1)
            continue
        usage_match = re.match(
            r"\s*Aicore Usage Rate\(%\)\s*:\s*(\d+(?:\.\d+)?)\s*$",
            raw_line,
            re.IGNORECASE,
        )
        if usage_match and usage_npu is not None:
            device_loads[usage_npu] = float(usage_match.group(1))
            continue

        stripped = raw_line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        joined = " ".join(cells)
        if "AICore(%)" in joined and "Bus-Id" in joined:
            mode = "device"
            current_npu = None
            has_device_column = bool(
                re.search(r"\bDevice\b", joined, re.IGNORECASE)
            )
            continue
        if "Process id" in joined and "Process name" in joined:
            mode = "process"
            continue
        if not cells or all(not cell for cell in cells):
            continue

        if mode == "device":
            bus_index = next(
                (index for index, cell in enumerate(cells) if bus_pattern.search(cell)),
                None,
            )
            if bus_index is None:
                npu_match = re.match(r"(\d+)\b", cells[0])
                if npu_match:
                    current_npu = npu_match.group(1)
                continue
            if current_npu is None or bus_index + 1 >= len(cells):
                continue
            load_match = re.match(r"\s*(\d+(?:\.\d+)?)\b", cells[bus_index + 1])
            if load_match:
                device_id = current_npu
                if has_device_column:
                    identifiers = re.findall(r"\d+", " ".join(cells[:bus_index]))
                    if identifiers:
                        # Device is the global logical ID used by the process
                        # table; Chip is only local to the physical card.
                        device_id = identifiers[-1]
                device_loads[device_id] = float(load_match.group(1))
            continue

        if mode == "process" and len(cells) >= 2:
            npu_match = re.match(r"\s*(\d+)\b", cells[0])
            pid_match = re.match(r"\s*(\d+)\b", cells[1])
            if npu_match and pid_match:
                device_pids[npu_match.group(1)].add(int(pid_match.group(1)))

    return device_loads, dict(device_pids)


def fetch_npu_smi_info(npu_smi_bin="npu-smi", timeout=10.0):
    try:
        result = subprocess.run(
            [str(npu_smi_bin), "info"],
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise NpuSmiError(f"npu-smi info failed: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        if detail:
            detail = detail.splitlines()[-1]
        raise NpuSmiError(
            f"npu-smi info exited with {result.returncode}"
            + (f": {detail}" if detail else "")
        )
    return result.stdout


def read_process_dp_rank(pid, proc_root=Path("/proc")):
    """Read vLLM's global/local DP rank from a process environment or cmdline."""
    process_dir = Path(proc_root) / str(pid)
    try:
        environ = (process_dir / "environ").read_bytes().split(b"\0")
    except OSError:
        environ = []
    values = {}
    for entry in environ:
        key, separator, value = entry.partition(b"=")
        if separator:
            values[key.decode("utf-8", "replace")] = value.decode(
                "utf-8", "replace"
            )
    for name in ("VLLM_DP_RANK", "VLLM_DP_RANK_LOCAL"):
        value = values.get(name)
        if value is not None and re.fullmatch(r"\d+", value):
            return int(value)

    try:
        cmdline = (process_dir / "cmdline").read_bytes().replace(b"\0", b" ").decode(
            "utf-8", "replace"
        )
    except OSError:
        return None
    match = re.search(r"--data-parallel-rank(?:=|\s+)(\d+)", cmdline)
    return int(match.group(1)) if match else None


def discover_dp_rank_cards(card_pids, proc_root=Path("/proc")):
    rank_cards = defaultdict(set)
    for card, pids in card_pids.items():
        for pid in pids:
            rank = read_process_dp_rank(pid, proc_root=proc_root)
            if rank is not None:
                rank_cards[rank].add(str(card))
    return {rank: tuple(sorted(cards, key=int)) for rank, cards in rank_cards.items()}

def _display_engine_name(engine):
    return f"Engine{engine}" if engine.isdigit() else engine


def resolve_engine_npu_mapping(snapshot, rank_cards, explicit_mapping=None):
    """Resolve dashboard Engine names to NPU IDs; explicit values take priority."""
    engine_names = [
        _display_engine_name(engine)
        for engine in sorted(
            set(snapshot.prefix) | set(snapshot.external),
            key=engine_sort_key,
        )
    ]
    explicit_mapping = explicit_mapping or {}
    mapping = {
        engine: tuple(str(card) for card in cards)
        for engine, cards in explicit_mapping.items()
        if engine in engine_names
    }
    for rank, cards in rank_cards.items():
        suffix = f"Engine{rank}"
        candidates = [
            engine
            for engine in engine_names
            if engine == suffix or engine.endswith("/" + suffix)
        ]
        if len(candidates) == 1 and candidates[0] not in mapping:
            mapping[candidates[0]] = tuple(cards)
    unmatched_engines = [engine for engine in engine_names if engine not in mapping]
    unknown_explicit = [engine for engine in explicit_mapping if engine not in engine_names]
    return mapping, unmatched_engines, unknown_explicit


def collect_engine_npu_loads(
    snapshot,
    explicit_mapping=None,
    npu_smi_bin="npu-smi",
    proc_root=Path("/proc"),
):
    """Collect AICore load and aggregate the cards assigned to each DP Engine."""
    output = fetch_npu_smi_info(npu_smi_bin=npu_smi_bin)
    card_loads, card_pids = parse_npu_smi_info(output)
    if not card_loads:
        raise NpuSmiError("npu-smi info returned no AICore(%) card data")
    rank_cards = discover_dp_rank_cards(card_pids, proc_root=proc_root)
    mapping, unmatched_engines, unknown_explicit = resolve_engine_npu_mapping(
        snapshot,
        rank_cards,
        explicit_mapping=explicit_mapping,
    )

    card_owners = defaultdict(list)
    for engine, cards in mapping.items():
        for card in cards:
            card_owners[str(card)].append(engine)
    conflicts = {
        card: owners for card, owners in card_owners.items() if len(owners) > 1
    }
    if conflicts:
        detail = "; ".join(f"NPU {card}: {', '.join(owners)}" for card, owners in conflicts.items())
        raise NpuSmiError(f"NPU mapping conflict: {detail}")
    engine_loads = {}
    engine_cards = {}
    missing_cards = set()
    for engine, cards in mapping.items():
        loads = []
        for card in cards:
            load = card_loads.get(str(card))
            if load is None:
                missing_cards.add(str(card))
            else:
                loads.append(load)
        engine_cards[engine] = tuple(cards)
        if loads:
            engine_loads[engine] = sum(loads) / len(loads)

    unique_cards = sorted(
        {str(card) for cards in mapping.values() for card in cards},
        key=int,
    )
    total_loads = [card_loads[card] for card in unique_cards if card in card_loads]
    if total_loads:
        engine_loads["TOTAL"] = sum(total_loads) / len(total_loads)
        engine_cards["TOTAL"] = tuple(unique_cards)

    warnings = []
    if unmatched_engines:
        warnings.append(
            "NPU mapping unavailable for "
            + ", ".join(unmatched_engines)
            + "; use --engine-npu-map"
        )
    if unknown_explicit:
        warnings.append(
            "NPU mapping references unknown Engine(s): "
            + ", ".join(unknown_explicit)
        )
    if missing_cards:
        warnings.append(
            "npu-smi returned no AICore load for NPU(s): "
            + ", ".join(sorted(missing_cards, key=int))
        )
    return engine_loads, engine_cards, " | ".join(warnings) or None

def summarize_npu_load_history(history):
    values = defaultdict(list)
    for _, loads in history:
        for engine, load in loads.items():
            if load is not None:
                values[engine].append(float(load))
    return {
        engine: {
            "avg": sum(samples) / len(samples),
            "min": min(samples),
            "max": max(samples),
        }
        for engine, samples in values.items()
        if samples
    }


def average_npu_load_history(history):
    return {
        engine: values["avg"]
        for engine, values in summarize_npu_load_history(history).items()
    }


def select_npu_load_window(history, now, window_seconds):
    boundary = now - window_seconds
    while len(history) > 1 and history[0][0] < boundary:
        history.popleft()
    return summarize_npu_load_history(history)
@dataclass
class MetricsSnapshot:
    prefix: dict
    external: dict
    requests: dict
    total_requests: Optional[int]
    prompt: dict = field(default_factory=dict)
    total_prompt_tokens: Optional[int] = None
    total_prompt_count: Optional[int] = None
    npu_loads: dict = field(default_factory=dict)
    npu_load_window_avg: dict = field(default_factory=dict)
    npu_load_window_min: dict = field(default_factory=dict)
    npu_load_window_max: dict = field(default_factory=dict)
    npu_cards: dict = field(default_factory=dict)
    npu_load_enabled: bool = False


def _npu_master_api_base(listen, port):
    connect_host = listen
    if listen == "0.0.0.0":
        connect_host = "127.0.0.1"
    elif listen == "::":
        connect_host = "::1"
    return f"http://{format_endpoint(connect_host, port)}"


def fetch_distributed_npu_snapshot(api_base, window_seconds, timeout=2.0):
    url = (
        api_base.rstrip("/")
        + "/api/v1/snapshot?window="
        + format_duration(window_seconds)
    )
    try:
        with urlopen(url, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except (OSError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
        raise MetricsFetchError(f"cannot fetch distributed NPU snapshot: {exc}") from exc


def start_distributed_npu_master_process(
    config_file,
    refresh_seconds,
    listen="0.0.0.0",
    port=9108,
    stale_after=15.0,
    token=None,
    verify_source_ip=False,
    startup_timeout=5.0,
):
    """Launch the standalone Master script and wait for its HTTP API."""
    script = Path(__file__).with_name("distributed_npu_server.py")
    command = [
        sys.executable,
        str(script),
        "--config",
        str(Path(config_file).resolve()),
        "--listen",
        str(listen),
        "--port",
        str(port),
        "--refresh",
        format_duration(refresh_seconds),
        "--stale-after",
        format_duration(stale_after),
    ]
    if verify_source_ip:
        command.append("--verify-source-ip")
    child_environment = os.environ.copy()
    if token:
        child_environment["HAPPY_INFER_NPU_TOKEN"] = token
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=child_environment,
    )
    api_base = _npu_master_api_base(listen, port)
    health_url = api_base + "/healthz"
    deadline = time.monotonic() + startup_timeout
    while time.monotonic() < deadline:
        exit_code = process.poll()
        if exit_code is not None:
            detail = process.stderr.read().strip() if process.stderr else ""
            if process.stderr:
                process.stderr.close()
            raise OSError(
                f"distributed NPU Master exited with {exit_code}"
                + (f": {detail}" if detail else "")
            )
        try:
            with urlopen(health_url, timeout=0.5):
                return process, api_base
        except (OSError, TimeoutError):
            time.sleep(0.1)

    stop_distributed_npu_master_process(process)
    raise OSError(
        f"distributed NPU Master did not become ready at {api_base} "
        f"within {startup_timeout:g}s"
    )


def stop_distributed_npu_master_process(process):
    if process is None:
        return
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2.0)
    if process.stderr:
        process.stderr.close()

def build_distributed_npu_engine_aliases(endpoints):
    """Map Master row identities to the Engine names used by collect metrics."""
    try:
        from .distributed_npu_monitor.common import normalize_node_ip
    except ImportError:
        from distributed_npu_monitor.common import normalize_node_ip

    normalized = [
        (normalize_node_ip(host), int(port))
        for host, port in endpoints
    ]
    by_ip = defaultdict(list)
    for node_ip, port in normalized:
        by_ip[node_ip].append(port)

    aliases = {}
    positions = defaultdict(int)
    multiple_endpoints = len(normalized) > 1
    for node_ip, port in normalized:
        index = positions[node_ip]
        positions[node_ip] += 1
        source = (
            "Engine0"
            if len(by_ip[node_ip]) == 1
            else f"Engine{index}:{port}"
        )
        target = "Engine0"
        if multiple_endpoints:
            target = f"{format_endpoint(node_ip, port)}/Engine0"
        aliases[(node_ip, source)] = target
    return aliases


def build_distributed_metrics_snapshot(distributed, endpoints):
    """Build cumulative metrics solely from the latest Agent samples."""
    aliases = build_distributed_npu_engine_aliases(endpoints)
    prefix = {
        target: {"queries": 0, "hits": 0}
        for target in aliases.values()
    }
    external = {}
    requests = {}
    prompt = {}
    received_targets = set()

    for row in distributed.get("rows", []):
        target = aliases.get((row["node_ip"], row["engine"]))
        metrics = row.get("metrics")
        if target is None or metrics is None:
            continue
        received_targets.add(target)
        prefix[target] = dict(metrics.get("prefix") or {"queries": 0, "hits": 0})
        if metrics.get("external") is not None:
            external[target] = dict(metrics["external"])
        if metrics.get("requests") is not None:
            requests[target] = metrics["requests"]
        if metrics.get("prompt") is not None:
            prompt[target] = dict(metrics["prompt"])

    expected_targets = set(aliases.values())
    missing_targets = sorted(expected_targets - received_targets)
    if missing_targets:
        raise MetricsFetchError(
            "distributed Agent metrics incomplete: missing "
            + ",".join(missing_targets)
        )

    def aggregate_optional(values, field):
        if received_targets != expected_targets:
            return None
        results = [values.get(target) for target in expected_targets]
        if any(
            value is None or value.get(field) is None
            for value in results
        ):
            return None
        return sum(value[field] for value in results)

    total_requests = None
    if received_targets == expected_targets and all(
        target in requests for target in expected_targets
    ):
        total_requests = sum(requests[target] for target in expected_targets)

    return MetricsSnapshot(
        prefix=prefix,
        external=external,
        requests=requests,
        total_requests=total_requests,
        prompt=prompt,
        total_prompt_tokens=aggregate_optional(prompt, "tokens"),
        total_prompt_count=aggregate_optional(prompt, "count"),
    )


def merge_distributed_npu_snapshot(current, distributed, endpoints):
    """Merge a distributed Master snapshot into the collect dashboard snapshot."""
    aliases = build_distributed_npu_engine_aliases(endpoints)
    known_engines = {
        _display_engine_name(engine)
        for engine in set(current.prefix) | set(current.external)
    }
    current.npu_load_enabled = True
    unmatched = []
    qualified_cards = []

    for row in distributed["rows"]:
        source = (row["node_ip"], row["engine"])
        target = aliases.get(source)
        if target not in known_engines:
            candidates = []
            if len(known_engines) == 1 and len(endpoints) == 1:
                candidates = list(known_engines)
            elif target and "/" in target:
                endpoint = target.rsplit("/", 1)[0]
                candidates = [
                    engine
                    for engine in known_engines
                    if engine.startswith(endpoint + "/")
                ]
            if len(candidates) == 1:
                target = candidates[0]
        if target not in known_engines:
            unmatched.append(f"{row['node_ip']}/{row['engine']}")
            continue

        current.npu_loads[target] = row["now"]
        current.npu_load_window_avg[target] = row["avg"]
        current.npu_load_window_min[target] = row["min"]
        current.npu_load_window_max[target] = row["max"]
        current.npu_cards[target] = tuple(row["npu_cards"])
        qualified_cards.extend(
            f"{row['node_ip']}/{card}" for card in row["npu_cards"]
        )

    total = distributed["total"]
    current.npu_loads["TOTAL"] = total["now"]
    current.npu_load_window_avg["TOTAL"] = total["avg"]
    current.npu_load_window_min["TOTAL"] = total["min"]
    current.npu_load_window_max["TOTAL"] = total["max"]
    current.npu_cards["TOTAL"] = (
        f"{len(qualified_cards)} devices",
    )

    warnings = [
        f"{node['node_ip']}={node['state'].upper()}"
        + (f" ({node['error']})" if node.get("error") else "")
        for node in distributed["nodes"]
        if node["state"] != "ok"
    ]
    warnings.extend(
        f"{node['node_ip']} metrics: {node['metrics_error']}"
        for node in distributed["nodes"]
        if node.get("metrics_error")
    )
    missing_metrics = [
        f"{row['node_ip']}/{row['engine']}"
        for row in distributed["rows"]
        if row.get("metrics") is None
    ]
    if missing_metrics:
        warnings.append("metrics missing: " + ",".join(missing_metrics))
    if unmatched:
        warnings.append("unmatched Engine: " + ",".join(unmatched))
    return "distributed Agent: " + " | ".join(warnings) if warnings else None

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
        display_engine = _display_engine_name(engine)
        rows.append({
            "engine": display_engine,
            "total_rate": _rate(total["hit_tokens"], total["valid_tokens"]),
            "window_rate": _rate(window["hit_tokens"], window["valid_tokens"]),
            "npu_load_now": current.npu_loads.get(display_engine),
            "npu_load_avg": current.npu_load_window_avg.get(display_engine),
            "npu_load_min": current.npu_load_window_min.get(display_engine),
            "npu_load_max": current.npu_load_window_max.get(display_engine),
            "npu_cards": current.npu_cards.get(display_engine, ()),
            "npu_load_enabled": current.npu_load_enabled,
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
        "npu_load_now": current.npu_loads.get("TOTAL"),
        "npu_load_avg": current.npu_load_window_avg.get("TOTAL"),
        "npu_load_min": current.npu_load_window_min.get("TOTAL"),
        "npu_load_max": current.npu_load_window_max.get("TOTAL"),
        "npu_cards": current.npu_cards.get("TOTAL", ()),
        "npu_load_enabled": current.npu_load_enabled,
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

def _format_load(value):
    return "--" if value is None else f"{value:.1f}%"


def _format_npu_cards(cards):
    return "--" if not cards else ",".join(str(card) for card in cards)



def _format_pair(total, window, formatter):
    return f"{formatter(total)} / {formatter(window)}"

def _format_load_stats(now, average, minimum, maximum):
    return " / ".join(
        _format_load(value)
        for value in (now, average, minimum, maximum)
    )



def _format_load_summary(stats):
    stats = stats or {}
    return " / ".join(
        _format_load(stats.get(key)) for key in ("avg", "min", "max")
    )



def render_dashboard(
    current,
    baseline,
    window_seconds,
    sample_span,
    refresh_seconds,
    error=None,
    recording_path=None,
    npu_master_status=None,
):
    """Render an npu-smi-like, dependency-free terminal table."""
    dashboard_rows = build_dashboard_rows(current, baseline)
    show_npu = any(row["npu_load_enabled"] for row in dashboard_rows)
    headers = ["Engine"]
    if show_npu:
        headers.append("NPU Devices")
    headers.extend([
        "Prompt Tokens T/W",
        "Prompt Count T/W",
        "Avg Prompt T/W",
        "Valid Tokens T/W",
        "Prefix Hit T/W",
        "External Hit T/W",
        "E2E Hit T/W",
    ])
    if show_npu:
        headers.append("NPU Load Now/Avg/Min/Max")
    table_rows = []
    for row in dashboard_rows:
        total = row["total"]
        window = row["window"]
        values = [row["engine"]]
        if show_npu:
            values.append(_format_npu_cards(row["npu_cards"]))
        values.extend([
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
        if show_npu:
            values.append(_format_load_stats(
                row["npu_load_now"],
                row["npu_load_avg"],
                row["npu_load_min"],
                row["npu_load_max"],
            ))
        table_rows.append(values)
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
    if npu_master_status:
        lines.append(npu_master_status)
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
    ])
    if show_npu:
        lines.append(
            "NPU Load Now/Avg/Min/Max = AICore(%) current and rolling-window stats."
        )
    if recording_path:
        lines.append(f"Recording samples: {recording_path}")
    lines.append("Press Ctrl+C to stop and generate the HTML report.")
    return "\n".join(lines)



REPORT_METRIC_KEYS = (
    "prompt_tokens",
    "prompt_count",
    "avg_prompt",
    "valid_tokens",
    "prefix_hits",
    "external_queries",
    "external_hits",
    "hit_tokens",
)
REPORT_COLORS = (
    "#42c8d7",
    "#f4b860",
    "#d789d7",
    "#7bd9a5",
    "#8ba7ff",
    "#ff7f6e",
    "#b9d45b",
    "#a991e8",
)


def _copy_report_period(values):
    return {key: values.get(key) for key in REPORT_METRIC_KEYS}


def build_report_sample(
    current,
    baseline,
    captured_at,
    elapsed_seconds,
    sample_span,
):
    """Convert a metrics snapshot into a JSON-safe process sample."""
    rows = []
    for row in build_dashboard_rows(current, baseline):
        rows.append({
            "engine": row["engine"],
            "total_rate": row["total_rate"],
            "window_rate": row["window_rate"],
            "npu_load_now": row["npu_load_now"],
            "npu_load_avg": row["npu_load_avg"],
            "npu_load_min": row["npu_load_min"],
            "npu_load_max": row["npu_load_max"],
            "npu_cards": list(row["npu_cards"]),
            "npu_load_enabled": row["npu_load_enabled"],
            "total": _copy_report_period(row["total"]),
            "window": _copy_report_period(row["window"]),
        })
    return {
        "captured_at": captured_at.astimezone().isoformat(timespec="seconds"),
        "elapsed_seconds": round(elapsed_seconds, 3),
        "window_span_seconds": round(sample_span, 3),
        "rows": rows,
    }


def summarize_report_npu_loads(samples):
    values = defaultdict(list)
    for sample in samples:
        for row in sample["rows"]:
            load = row.get("npu_load_now")
            if load is not None:
                values[row["engine"]].append(float(load))
    return {
        engine: {
            "avg": sum(loads) / len(loads),
            "min": min(loads),
            "max": max(loads),
        }
        for engine, loads in values.items()
        if loads
    }


def average_report_npu_loads(samples):
    return {
        engine: values["avg"]
        for engine, values in summarize_report_npu_loads(samples).items()
    }

def _session_dashboard_rows(first_snapshot, last_snapshot):
    """Return cumulative totals plus deltas observed during this watch session."""
    return build_dashboard_rows(last_snapshot, first_snapshot)


def render_session_summary(
    first_snapshot,
    last_snapshot,
    duration_seconds,
    npu_session_stats=None,
):
    """Render counter deltas plus AICore avg/min/max observed in the session."""
    session_rows = _session_dashboard_rows(first_snapshot, last_snapshot)
    npu_session_stats = npu_session_stats or {}
    show_npu = any(row["npu_load_enabled"] for row in session_rows)
    headers = ["Engine"]
    if show_npu:
        headers.extend(["NPU Devices", "NPU Load Avg/Min/Max"])
    headers.extend([
        "Prompt Tokens",
        "Prompt Count",
        "Avg Prompt",
        "Valid Tokens",
        "Prefix Hit",
        "External Hit",
        "E2E Hit",
    ])
    table_rows = []
    for row in session_rows:
        session = row["window"]
        values = [row["engine"]]
        if show_npu:
            values.extend([
                _format_npu_cards(row["npu_cards"]),
                _format_load_summary(npu_session_stats.get(row["engine"])),
            ])
        values.extend([
            _format_count(session["prompt_tokens"]),
            _format_count(session["prompt_count"]),
            _format_average(session["avg_prompt"]),
            _format_count(session["valid_tokens"]),
            _format_count(session["prefix_hits"]),
            _format_count(session["external_hits"]),
            _format_rate(row["window_rate"]),
        ])
        table_rows.append(values)
    widths = [len(header) for header in headers]
    for row in table_rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))

    border = "+" + "+".join("-" * (width + 2) for width in widths) + "+"
    lines = [
        "Happy Infer - Watch Session Summary",
        f"Observed duration: {format_duration(duration_seconds)}",
        border,
        "|" + "|".join(
            f" {cell.ljust(widths[index])} "
            for index, cell in enumerate(headers)
        ) + "|",
        border,
    ]
    for index, row in enumerate(table_rows):
        if index == len(table_rows) - 1:
            lines.append(border)
        lines.append(
            "|" + "|".join(
                f" {cell.ljust(widths[column])} "
                for column, cell in enumerate(row)
            ) + "|"
        )
    lines.extend([border, "Values cover the interval from the first to the last sample."])
    return "\n".join(lines)


def _sample_metric(sample, engine, field, period="window"):
    for row in sample["rows"]:
        if row["engine"] != engine:
            continue
        if field in (
            "total_rate",
            "window_rate",
            "npu_load_now",
            "npu_load_avg",
            "npu_load_min",
            "npu_load_max",
        ):
            return row.get(field)
        return row.get(period, {}).get(field)
    return None


def _compact_axis_value(value):
    absolute = abs(value)
    if absolute >= 1_000_000_000:
        return f"{value / 1_000_000_000:.1f}B"
    if absolute >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if absolute >= 1_000:
        return f"{value / 1_000:.1f}K"
    return f"{value:.0f}"


def _svg_chart(samples, title, subtitle, series, unit=""):
    """Render a responsive dependency-free SVG line chart."""
    width = 1180
    height = 380
    left = 72
    right = 28
    top = 24
    bottom = 48
    plot_width = width - left - right
    plot_height = height - top - bottom

    all_values = []
    for sample in samples:
        for spec in series:
            value = _sample_metric(
                sample,
                spec["engine"],
                spec["field"],
                spec.get("period", "window"),
            )
            if value is not None:
                all_values.append(float(value))

    legend = "".join(
        (
            '<span class="legend-item">'
            f'<i style="background:{html.escape(spec["color"])}"></i>'
            f'{html.escape(spec["label"])}</span>'
        )
        for spec in series
    )
    if not samples or not all_values:
        return (
            '<section class="chart-card">'
            f'<div class="chart-heading"><div><h2>{html.escape(title)}</h2>'
            f'<p>{html.escape(subtitle)}</p></div></div>'
            '<div class="empty-chart">No attributable samples for this metric.</div>'
            "</section>"
        )

    x_values = [float(sample["elapsed_seconds"]) for sample in samples]
    x_min = min(x_values)
    x_max = max(x_values)
    x_span = max(x_max - x_min, 1.0)
    if unit == "%":
        y_min, y_max = 0.0, 100.0
    else:
        y_min = 0.0
        y_max = max(all_values)
        if y_max <= 0:
            y_max = 1.0
        y_max *= 1.08

    def chart_x(value):
        return left + ((value - x_min) / x_span) * plot_width

    def chart_y(value):
        return top + ((y_max - value) / (y_max - y_min)) * plot_height

    svg = [
        (
            f'<svg viewBox="0 0 {width} {height}" role="img" '
            f'aria-label="{html.escape(title)} line chart">'
        ),
        '<g class="grid">',
    ]
    for index in range(5):
        ratio = index / 4
        y = top + ratio * plot_height
        value = y_max - ratio * (y_max - y_min)
        label = f"{value:.0f}%" if unit == "%" else _compact_axis_value(value)
        svg.append(
            f'<line x1="{left}" y1="{y:.2f}" x2="{width - right}" y2="{y:.2f}" />'
        )
        svg.append(
            f'<text x="{left - 12}" y="{y + 4:.2f}" text-anchor="end">{label}</text>'
        )
    svg.append("</g>")

    tick_count = min(6, len(samples))
    tick_indexes = sorted({
        round(index * (len(samples) - 1) / max(tick_count - 1, 1))
        for index in range(tick_count)
    })
    svg.append('<g class="x-axis">')
    for index in tick_indexes:
        x = chart_x(x_values[index])
        label = "+" + format_duration(x_values[index] - x_min)
        svg.append(
            f'<line x1="{x:.2f}" y1="{height - bottom}" x2="{x:.2f}" y2="{height - bottom + 7}" />'
        )
        svg.append(
            f'<text x="{x:.2f}" y="{height - 18}" text-anchor="middle">{html.escape(label)}</text>'
        )
    svg.append("</g>")

    show_points = len(samples) <= 60
    for spec in series:
        segments = []
        current_segment = []
        points = []
        for sample, elapsed in zip(samples, x_values):
            value = _sample_metric(
                sample,
                spec["engine"],
                spec["field"],
                spec.get("period", "window"),
            )
            if value is None:
                if current_segment:
                    segments.append(current_segment)
                    current_segment = []
                continue
            point = (chart_x(elapsed), chart_y(float(value)), float(value), sample)
            current_segment.append(point)
            points.append(point)
        if current_segment:
            segments.append(current_segment)

        color = html.escape(spec["color"])
        for segment in segments:
            coordinates = " ".join(f"{x:.2f},{y:.2f}" for x, y, _, _ in segment)
            svg.append(
                f'<polyline class="series-line" stroke="{color}" points="{coordinates}" />'
            )
        if show_points:
            for x, y, value, sample in points:
                display_value = f"{value:.2f}%" if unit == "%" else f"{value:,.1f}"
                tooltip = (
                    f'{spec["label"]} | {sample["captured_at"]} | {display_value}'
                )
                svg.append(
                    f'<circle class="series-point" cx="{x:.2f}" cy="{y:.2f}" r="3.4" '
                    f'fill="{color}"><title>{html.escape(tooltip)}</title></circle>'
                )
    svg.append("</svg>")
    return (
        '<section class="chart-card">'
        f'<div class="chart-heading"><div><h2>{html.escape(title)}</h2>'
        f'<p>{html.escape(subtitle)}</p></div><div class="legend">{legend}</div></div>'
        + "".join(svg)
        + "</section>"
    )



def _report_engines(samples):
    engines = []
    for sample in samples:
        for row in sample["rows"]:
            if row["engine"] not in engines:
                engines.append(row["engine"])
    return engines


def render_html_report(
    samples,
    first_snapshot,
    last_snapshot,
    endpoints,
    window_seconds,
    refresh_seconds,
    started_at,
    ended_at,
    jsonl_name,
):
    """Build a self-contained offline HTML report from recorded watch samples."""
    session_rows = _session_dashboard_rows(first_snapshot, last_snapshot)
    session_total = session_rows[-1]
    session_values = session_total["window"]
    elapsed = max(0.0, samples[-1]["elapsed_seconds"] - samples[0]["elapsed_seconds"])
    engines = _report_engines(samples)

    session_npu_stats = summarize_report_npu_loads(samples)
    show_npu = any(
        row.get("npu_load_enabled")
        for sample in samples
        for row in sample["rows"]
    )
    hit_series = [
        {
            "label": engine,
            "color": (
                "#e8f1f5"
                if engine == "TOTAL"
                else REPORT_COLORS[index % len(REPORT_COLORS)]
            ),
            "engine": engine,
            "field": "window_rate",
        }
        for index, engine in enumerate(engines)
    ]
    npu_series = [
        {
            "label": engine,
            "color": (
                "#e8f1f5"
                if engine == "TOTAL"
                else REPORT_COLORS[index % len(REPORT_COLORS)]
            ),
            "engine": engine,
            "field": "npu_load_now",
        }
        for index, engine in enumerate(engines)
    ]
    average_series = [
        {
            "label": engine,
            "color": (
                "#e8f1f5"
                if engine == "TOTAL"
                else REPORT_COLORS[index % len(REPORT_COLORS)]
            ),
            "engine": engine,
            "field": "avg_prompt",
        }
        for index, engine in enumerate(engines)
    ]
    token_series = [
        {
            "label": "Prompt Tokens",
            "color": "#8ba7ff",
            "engine": "TOTAL",
            "field": "prompt_tokens",
        },
        {
            "label": "Valid Tokens",
            "color": "#42c8d7",
            "engine": "TOTAL",
            "field": "valid_tokens",
        },
        {
            "label": "Prefix Hit",
            "color": "#7bd9a5",
            "engine": "TOTAL",
            "field": "prefix_hits",
        },
        {
            "label": "External Hit",
            "color": "#f4b860",
            "engine": "TOTAL",
            "field": "external_hits",
        },
    ]
    chart_list = [
        _svg_chart(
            samples,
            "Window E2E hit rate",
            "Each point is one refresh sample; lines split when data is unavailable.",
            hit_series,
            unit="%",
        )
    ]
    if show_npu:
        chart_list.append(
            _svg_chart(
                samples,
                "NPU AI Core compute load",
                "Logical-device AICore(%), averaged across the devices assigned to each Engine.",
                npu_series,
                unit="%",
            )
        )
    chart_list.extend([
        _svg_chart(
            samples,
            "TOTAL token flow per window",
            "Prompt volume, effective cache lookups, and the two cache hit layers.",
            token_series,
        ),
        _svg_chart(
            samples,
            "Average prompt length per window",
            "Prompt Tokens / Prompt Count for each Engine and the aggregate.",
            average_series,
        ),
    ])
    charts = "".join(chart_list)

    summary_rows = []
    for row in session_rows:
        values = row["window"]
        cells = [row["engine"]]
        if show_npu:
            cells.extend([
                _format_npu_cards(row["npu_cards"]),
                _format_load_summary(session_npu_stats.get(row["engine"])),
            ])
        cells.extend([
            _format_count(values["prompt_tokens"]),
            _format_count(values["prompt_count"]),
            _format_average(values["avg_prompt"]),
            _format_count(values["valid_tokens"]),
            _format_count(values["prefix_hits"]),
            _format_count(values["external_hits"]),
            _format_rate(row["window_rate"]),
        ])
        summary_rows.append(
            "<tr>"
            + "".join(f"<td>{html.escape(cell)}</td>" for cell in cells)
            + "</tr>"
        )

    final_total_rate = session_rows[-1]["total_rate"]
    endpoint_text = ", ".join(format_endpoint(*endpoint) for endpoint in endpoints)
    report_payload = {
        "metadata": {
            "started_at": started_at.astimezone().isoformat(timespec="seconds"),
            "ended_at": ended_at.astimezone().isoformat(timespec="seconds"),
            "duration_seconds": elapsed,
            "window_seconds": window_seconds,
            "refresh_seconds": refresh_seconds,
            "endpoints": [format_endpoint(*endpoint) for endpoint in endpoints],
            "raw_samples_file": jsonl_name,
        },
        "samples": samples,
    }
    embedded_json = json.dumps(
        report_payload,
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("</", "<\\/")

    template = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Happy Infer &middot; Cache Flight Recorder</title>
<style>
:root {
  color-scheme: dark;
  --canvas: #09131f;
  --panel: #102033;
  --panel-2: #0d1a29;
  --ink: #e8f1f5;
  --muted: #8fa6b8;
  --line: #263c50;
  --cyan: #42c8d7;
  --amber: #f4b860;
  --mint: #7bd9a5;
  --violet: #8ba7ff;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background:
    linear-gradient(rgba(66, 200, 215, .035) 1px, transparent 1px),
    linear-gradient(90deg, rgba(66, 200, 215, .035) 1px, transparent 1px),
    var(--canvas);
  background-size: 28px 28px;
  color: var(--ink);
  font-family: "Cascadia Code", "IBM Plex Mono", "SFMono-Regular", Consolas, monospace;
}
main { width: min(1440px, calc(100% - 40px)); margin: 0 auto; padding: 38px 0 64px; }
.hero { border-top: 3px solid var(--cyan); padding: 22px 0 24px; }
.eyebrow { color: var(--cyan); font-size: 12px; letter-spacing: .16em; text-transform: uppercase; }
h1 { margin: 10px 0 8px; font-size: clamp(30px, 5vw, 64px); line-height: .96; letter-spacing: -.055em; max-width: 920px; }
.hero p { color: var(--muted); margin: 0; max-width: 880px; line-height: 1.7; }
.telemetry-ruler {
  height: 20px;
  margin-top: 28px;
  border-bottom: 1px solid var(--line);
  background: repeating-linear-gradient(90deg, var(--cyan) 0 1px, transparent 1px 22px);
  opacity: .52;
}
.meta-grid, .kpi-grid { display: grid; gap: 12px; }
.meta-grid { grid-template-columns: repeat(4, minmax(0, 1fr)); margin: 18px 0 12px; }
.kpi-grid { grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); margin-bottom: 24px; }
.meta, .kpi { background: rgba(16, 32, 51, .92); border: 1px solid var(--line); padding: 15px 16px; min-width: 0; }
.label { display: block; color: var(--muted); font-size: 11px; letter-spacing: .1em; text-transform: uppercase; margin-bottom: 8px; }
.value { display: block; font-size: 18px; overflow-wrap: anywhere; }
.kpi .value { font-size: clamp(21px, 2.7vw, 34px); letter-spacing: -.04em; }
.kpi.primary { border-color: var(--cyan); box-shadow: inset 3px 0 0 var(--cyan); }
.section-label { margin: 34px 0 12px; color: var(--amber); font-size: 12px; letter-spacing: .14em; text-transform: uppercase; }
.chart-card { background: rgba(16, 32, 51, .94); border: 1px solid var(--line); margin-bottom: 14px; padding: 20px 20px 12px; }
.chart-heading { display: flex; justify-content: space-between; gap: 24px; align-items: flex-start; margin-bottom: 10px; }
h2 { margin: 0 0 6px; font-size: 18px; letter-spacing: -.02em; }
.chart-heading p { color: var(--muted); margin: 0; font-size: 12px; line-height: 1.5; }
.legend { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 8px 16px; max-width: 60%; }
.legend-item { color: var(--muted); font-size: 11px; white-space: nowrap; }
.legend-item i { display: inline-block; width: 18px; height: 3px; margin: 0 7px 3px 0; }
svg { display: block; width: 100%; height: auto; overflow: visible; }
.grid line { stroke: var(--line); stroke-width: 1; stroke-dasharray: 3 6; }
.grid text, .x-axis text { fill: var(--muted); font-size: 11px; }
.x-axis line { stroke: var(--line); }
.series-line { fill: none; stroke-width: 2.4; vector-effect: non-scaling-stroke; }
.series-point { stroke: var(--panel); stroke-width: 1.5; vector-effect: non-scaling-stroke; }
.empty-chart { min-height: 220px; display: grid; place-items: center; color: var(--muted); border: 1px dashed var(--line); }
.table-shell { border: 1px solid var(--line); overflow-x: auto; background: rgba(13, 26, 41, .96); }
table { width: 100%; border-collapse: collapse; min-width: 980px; }
th, td { padding: 13px 15px; border-bottom: 1px solid var(--line); text-align: left; white-space: nowrap; }
th { color: var(--cyan); font-size: 11px; letter-spacing: .06em; text-transform: uppercase; background: #12263a; }
td { font-size: 13px; }
tbody tr:last-child td { border-top: 2px solid var(--cyan); color: #fff; font-weight: 700; }
details { margin-top: 14px; border: 1px solid var(--line); background: rgba(13, 26, 41, .96); }
summary { cursor: pointer; color: var(--cyan); padding: 14px 16px; }
pre { max-height: 420px; overflow: auto; margin: 0; padding: 16px; border-top: 1px solid var(--line); color: #bcd0dc; font-size: 11px; }
footer { margin-top: 28px; padding-top: 16px; border-top: 1px solid var(--line); color: var(--muted); font-size: 11px; line-height: 1.7; }
@media (max-width: 900px) {
  main { width: min(100% - 24px, 1440px); padding-top: 22px; }
  .meta-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .chart-heading { display: block; }
  .legend { justify-content: flex-start; max-width: none; margin-top: 12px; }
}
@media (max-width: 520px) {
  .meta-grid, .kpi-grid { grid-template-columns: 1fr; }
  h1 { font-size: 34px; }
}
@media (prefers-reduced-motion: reduce) { * { scroll-behavior: auto !important; } }
</style>
</head>
<body>
<main>
  <header class="hero">
    <span class="eyebrow">Happy Infer / cache telemetry</span>
    <h1>Cache flight recorder</h1>
    <p>A complete trace from the first successful sample to Ctrl+C. Window lines show how cache behavior changed; the summary table shows the net work observed during this monitoring session.</p>
    <div class="telemetry-ruler" aria-hidden="true"></div>
  </header>

  <section class="meta-grid" aria-label="Session metadata">
    <div class="meta"><span class="label">Started</span><span class="value">__STARTED_AT__</span></div>
    <div class="meta"><span class="label">Ended</span><span class="value">__ENDED_AT__</span></div>
    <div class="meta"><span class="label">Window / refresh</span><span class="value">__WINDOW__ / __REFRESH__</span></div>
    <div class="meta"><span class="label">Endpoints</span><span class="value">__ENDPOINTS__</span></div>
  </section>

  <section class="kpi-grid" aria-label="Session summary">
    <div class="kpi primary"><span class="label">Session E2E hit</span><span class="value">__SESSION_RATE__</span></div>
    __NPU_KPI__
    <div class="kpi"><span class="label">Valid tokens</span><span class="value">__VALID_TOKENS__</span></div>
    <div class="kpi"><span class="label">Average prompt</span><span class="value">__AVG_PROMPT__</span></div>
    <div class="kpi"><span class="label">Prompt count</span><span class="value">__PROMPT_COUNT__</span></div>
    <div class="kpi"><span class="label">Samples / duration</span><span class="value">__SAMPLES__ / __DURATION__</span></div>
  </section>

  <div class="section-label">01 &middot; Process trace</div>
  __CHARTS__

  <div class="section-label">02 &middot; Session delta summary</div>
  <div class="table-shell">
    <table>
      <thead><tr><th>Engine</th>__NPU_HEADERS__<th>Prompt Tokens</th><th>Prompt Count</th><th>Avg Prompt</th><th>Valid Tokens</th><th>Prefix Hit</th><th>External Hit</th><th>E2E Hit</th></tr></thead>
      <tbody>__SUMMARY_ROWS__</tbody>
    </table>
  </div>

  <details>
    <summary>Inspect embedded process data</summary>
    <pre id="raw-data"></pre>
  </details>
  <script id="report-data" type="application/json">__REPORT_JSON__</script>
  <script>
    const report = JSON.parse(document.getElementById('report-data').textContent);
    document.getElementById('raw-data').textContent = JSON.stringify(report, null, 2);
  </script>
  <footer>
    Final cumulative E2E hit: __FINAL_TOTAL_RATE__ &middot; Raw append-only samples: __JSONL_NAME__<br>
    Session values are counter deltas between the first and final successful sample. Window charts use the configured rolling window and preserve counter-reset handling.
  </footer>
</main>
</body>
</html>
"""
    replacements = {
        "__STARTED_AT__": html.escape(started_at.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")),
        "__ENDED_AT__": html.escape(ended_at.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")),
        "__WINDOW__": html.escape(format_duration(window_seconds)),
        "__REFRESH__": html.escape(format_duration(refresh_seconds)),
        "__ENDPOINTS__": html.escape(endpoint_text),
        "__SESSION_RATE__": html.escape(_format_rate(session_total["window_rate"])),
        "__NPU_KPI__": (
            '<div class="kpi"><span class="label">NPU load avg/min/max</span>'
            f'<span class="value">{html.escape(_format_load_summary(session_npu_stats.get("TOTAL")))}</span></div>'
            if show_npu
            else ""
        ),
        "__NPU_HEADERS__": (
            "<th>NPU Devices</th><th>NPU Load Avg/Min/Max</th>"
            if show_npu else ""
        ),
        "__VALID_TOKENS__": html.escape(_format_count(session_values["valid_tokens"])),
        "__AVG_PROMPT__": html.escape(_format_average(session_values["avg_prompt"])),
        "__PROMPT_COUNT__": html.escape(_format_count(session_values["prompt_count"])),
        "__SAMPLES__": str(len(samples)),
        "__DURATION__": html.escape(format_duration(elapsed)),
        "__CHARTS__": charts,
        "__SUMMARY_ROWS__": "".join(summary_rows),
        "__REPORT_JSON__": embedded_json,
        "__FINAL_TOTAL_RATE__": html.escape(_format_rate(final_total_rate)),
        "__JSONL_NAME__": html.escape(jsonl_name),
    }
    for marker, value in replacements.items():
        template = template.replace(marker, value)
    return template


class WatchReportRecorder:
    """Append successful watch samples and produce the final HTML report."""

    def __init__(self, report_dir, endpoints, window_seconds, refresh_seconds):
        self.report_dir = Path(report_dir)
        self.endpoints = list(endpoints)
        self.window_seconds = window_seconds
        self.refresh_seconds = refresh_seconds
        self.started_at = datetime.now().astimezone()
        self.started_monotonic = time.monotonic()
        stamp = self.started_at.strftime("%Y%m%d-%H%M%S")
        basename = f"happy-infer-hit-rate-{stamp}-{os.getpid()}"
        self.jsonl_path = self.report_dir / f"{basename}.jsonl"
        self.html_path = self.report_dir / f"{basename}.html"
        self.samples = []
        self.first_snapshot = None
        self.last_snapshot = None
        self.report_dir.mkdir(parents=True, exist_ok=True)
        self.jsonl_path.write_text("", encoding="utf-8")

    def record(self, snapshot, baseline, sampled_at, sample_span):
        captured_at = datetime.now().astimezone()
        sample = build_report_sample(
            snapshot,
            baseline,
            captured_at,
            max(0.0, sampled_at - self.started_monotonic),
            sample_span,
        )
        with self.jsonl_path.open("a", encoding="utf-8", newline="\n") as file:
            file.write(
                json.dumps(sample, ensure_ascii=False, separators=(",", ":")) + "\n"
            )
        if self.first_snapshot is None:
            self.first_snapshot = snapshot
        self.last_snapshot = snapshot
        self.samples.append(sample)

    def finish(self):
        if not self.samples:
            return None
        ended_at = datetime.now().astimezone()
        report = render_html_report(
            self.samples,
            self.first_snapshot,
            self.last_snapshot,
            self.endpoints,
            self.window_seconds,
            self.refresh_seconds,
            self.started_at,
            ended_at,
            self.jsonl_path.name,
        )
        self.html_path.write_text(report, encoding="utf-8")
        return self.html_path
def select_window_baseline(history, now, window_seconds):
    """Keep the sampled baseline closest to the requested window boundary."""
    target = now - window_seconds
    while (
        len(history) > 1
        and abs(history[1][0] - target) <= abs(history[0][0] - target)
    ):
        history.popleft()
    return history[0]


def run_watch(
    endpoints,
    window_seconds,
    refresh_seconds,
    report_dir=Path("hit_rate_reports"),
    npu_load=False,
    engine_npu_map=None,
    npu_smi_bin="npu-smi",
    proc_root=Path("/proc"),
    npu_master=False,
    npu_master_config=None,
    npu_master_listen="0.0.0.0",
    npu_master_port=9108,
    npu_master_stale_after=15.0,
    npu_master_token=None,
    npu_master_verify_source_ip=False,
):
    history = deque()
    npu_history = deque()
    last_snapshot = None
    last_baseline = None
    last_span = 0.0
    last_master_snapshot = None
    report_error = None
    master_process = None
    master_api = None

    if npu_master:
        master_process, master_api = start_distributed_npu_master_process(
            npu_master_config,
            refresh_seconds,
            listen=npu_master_listen,
            port=npu_master_port,
            stale_after=npu_master_stale_after,
            token=(
                npu_master_token
                or os.environ.get("HAPPY_INFER_NPU_TOKEN")
            ),
            verify_source_ip=npu_master_verify_source_ip,
        )

    try:
        recorder = WatchReportRecorder(
            report_dir,
            endpoints,
            window_seconds,
            refresh_seconds,
        )
        recording_active = True
    except OSError as exc:
        recorder = None
        recording_active = False
        report_error = f"cannot initialize report recording: {exc}"

    interactive = sys.stdout.isatty()
    if interactive:
        sys.stdout.write("\033[?25l")
        sys.stdout.flush()

    try:
        while True:
            started = time.monotonic()
            error = None
            npu_error = None
            try:
                if npu_master:
                    last_master_snapshot = fetch_distributed_npu_snapshot(
                        master_api,
                        window_seconds,
                    )
                    snapshot = build_distributed_metrics_snapshot(
                        last_master_snapshot,
                        endpoints,
                    )
                    npu_error = merge_distributed_npu_snapshot(
                        snapshot,
                        last_master_snapshot,
                        endpoints,
                    )
                else:
                    snapshot = collect_metrics_snapshot(endpoints, quiet=True)
                sampled_at = time.monotonic()
                snapshot.npu_load_enabled = npu_load or npu_master
                if npu_load:
                    if engine_npu_map:
                        snapshot.npu_cards = dict(engine_npu_map)
                        mapped_cards = sorted(
                            {
                                str(card)
                                for cards in engine_npu_map.values()
                                for card in cards
                            },
                            key=int,
                        )
                        snapshot.npu_cards["TOTAL"] = tuple(mapped_cards)
                    try:
                        loads, cards, npu_warning = collect_engine_npu_loads(
                            snapshot,
                            explicit_mapping=engine_npu_map,
                            npu_smi_bin=npu_smi_bin,
                            proc_root=proc_root,
                        )
                        snapshot.npu_loads = loads
                        snapshot.npu_cards = cards
                        npu_history.append((sampled_at, loads))
                        window_stats = select_npu_load_window(
                            npu_history,
                            sampled_at,
                            window_seconds,
                        )
                        snapshot.npu_load_window_avg = {
                            engine: stats["avg"]
                            for engine, stats in window_stats.items()
                        }
                        snapshot.npu_load_window_min = {
                            engine: stats["min"]
                            for engine, stats in window_stats.items()
                        }
                        snapshot.npu_load_window_max = {
                            engine: stats["max"]
                            for engine, stats in window_stats.items()
                        }
                        npu_error = npu_warning
                    except NpuSmiError as exc:
                        npu_error = str(exc)
                history.append((sampled_at, snapshot))
                baseline_at, baseline = select_window_baseline(
                    history, sampled_at, window_seconds
                )
                last_snapshot = snapshot
                last_baseline = baseline
                last_span = sampled_at - baseline_at
                if recording_active:
                    try:
                        recorder.record(
                            snapshot,
                            baseline,
                            sampled_at,
                            last_span,
                        )
                    except OSError as exc:
                        recording_active = False
                        report_error = f"sample recording stopped: {exc}"
            except MetricsFetchError as exc:
                error = str(exc)

            warnings = [warning for warning in (error, npu_error, report_error) if warning]
            display_error = " | ".join(warnings) or None
            master_status = None
            if last_master_snapshot is not None:
                master_status = (
                    f"Distributed Master: {master_api}  "
                    f"Nodes: {last_master_snapshot['active_nodes']}/"
                    f"{last_master_snapshot['expected_nodes']}  "
                    f"State: {last_master_snapshot['cluster_state'].upper()}"
                )
            if last_snapshot is None:
                frame = (
                    "Happy Infer - End-to-End Prefix Cache Monitor\n"
                    f"Error: {display_error}\n"
                    f"Retrying in {format_duration(refresh_seconds)}; Ctrl+C to exit."
                )
            else:
                frame = render_dashboard(
                    last_snapshot,
                    last_baseline,
                    window_seconds,
                    last_span,
                    refresh_seconds,
                    error=display_error,
                    recording_path=(
                        recorder.jsonl_path if recorder and recording_active else None
                    ),
                    npu_master_status=master_status,
                )

            if interactive:
                sys.stdout.write("\033[2J\033[H")
            print(frame, flush=True)
            sleep_for = max(0.0, refresh_seconds - (time.monotonic() - started))
            time.sleep(sleep_for)
    except KeyboardInterrupt:
        pass
    finally:
        stop_distributed_npu_master_process(master_process)
        if interactive:
            sys.stdout.write("\033[?25h\n")
            sys.stdout.flush()

    if recorder and recorder.samples:
        duration = max(
            0.0,
            recorder.samples[-1]["elapsed_seconds"]
            - recorder.samples[0]["elapsed_seconds"],
        )
        print(
            render_session_summary(
                recorder.first_snapshot,
                recorder.last_snapshot,
                duration,
                summarize_report_npu_loads(recorder.samples),
            )
        )
        try:
            html_path = recorder.finish()
        except OSError as exc:
            print(f"HTML report generation failed: {exc}", file=sys.stderr)
            print(f"Raw process samples: {recorder.jsonl_path}")
            return None
        print(f"HTML report: {html_path}")
        print(f"Raw process samples: {recorder.jsonl_path}")
        return html_path

    if report_error:
        print(f"No HTML report generated: {report_error}", file=sys.stderr)
    else:
        print("No successful samples; no HTML report generated.", file=sys.stderr)
    return None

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
        dest='config_file',
        type=Path,
        metavar='FILE',
        help='读取 JSON 中的 IP/Port，或从 Proxy 启动命令解析 P 实例',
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
        default=10.0,
        metavar="DURATION",
        help="命中率时间窗口，支持 500ms/5s/1m，默认 10s",
    )
    parser.add_argument(
        "--refresh",
        type=parse_duration,
        default=5.0,
        metavar="DURATION",
        help="可视化刷新间隔，默认 5s",
    )
    parser.add_argument(
        "--report-dir",
        type=Path,
        default=Path("hit_rate_reports"),
        metavar="DIR",
        help="watch 过程数据和 HTML 汇总报告目录，默认 hit_rate_reports",
    )
    parser.add_argument(
        "--npu-load",
        action="store_true",
        help="Collect local per-Engine NPU AI Core load with npu-smi info",
    )
    parser.add_argument(
        "--npu-master",
        action="store_true",
        help="Start the distributed NPU Master and merge its data into --watch",
    )
    parser.add_argument(
        "--npu-master-listen",
        default="0.0.0.0",
        metavar="IP",
        help="distributed NPU Master listen address, default 0.0.0.0",
    )
    parser.add_argument(
        "--npu-master-port",
        type=int,
        default=9108,
        metavar="PORT",
        help="distributed NPU Master port, default 9108",
    )
    parser.add_argument(
        "--npu-master-stale-after",
        type=parse_duration,
        default=15.0,
        metavar="DURATION",
        help="mark an Agent stale after this duration, default 15s",
    )
    parser.add_argument(
        "--npu-master-token",
        default=None,
        metavar="TOKEN",
        help="shared Agent token; prefer HAPPY_INFER_NPU_TOKEN",
    )
    parser.add_argument(
        "--npu-master-verify-source-ip",
        action="store_true",
        help="require the Agent TCP source IP to match its reported node_ip",
    )
    parser.add_argument(
        "--engine-npu-map",
        action="append",
        type=parse_engine_npu_map,
        metavar="ENGINE=NPU[,NPU...]",
        help="Explicit Engine-to-NPU mapping; repeat once per Engine",
    )
    parser.add_argument(
        "--npu-smi-bin",
        default="npu-smi",
        metavar="PATH",
        help="npu-smi executable name or path, default: npu-smi",
    )
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    if not args.watch and (args.npu_load or args.engine_npu_map or args.npu_master):
        parser.error("--npu-load/--engine-npu-map/--npu-master require --watch")
    if args.npu_master and not args.config_file:
        parser.error("--npu-master requires --config")
    if args.npu_master and (args.npu_load or args.engine_npu_map):
        parser.error("--npu-master cannot be combined with local --npu-load mapping")
    if not 1 <= args.npu_master_port <= 65535:
        parser.error("--npu-master-port must be between 1 and 65535")

    engine_npu_map = {}
    card_owner = {}
    for engine, cards in args.engine_npu_map or []:
        if engine in engine_npu_map:
            parser.error(f"duplicate NPU mapping for {engine}")
        for card in cards:
            previous_owner = card_owner.get(card)
            if previous_owner is not None:
                parser.error(
                    f"NPU {card} is mapped to both {previous_owner} and {engine}"
                )
            card_owner[card] = engine
        engine_npu_map[engine] = cards
    npu_load_enabled = args.npu_load or bool(engine_npu_map)
    if args.config_file and args.endpoints:
        parser.error("--config 不能与 --endpoint 同时使用")
    if args.watch and (args.incremental or args.reset_cache):
        parser.error("--watch 不能与 --incremental/--reset 同时使用")
    if args.watch and args.refresh > args.window:
        parser.error("--refresh 不能大于 --window，否则无法计算该时间窗口")

    if args.config_file:
        try:
            endpoints = parse_config_file(args.config_file)
        except (OSError, ValueError) as exc:
            parser.error(f"配置文件解析失败: {exc}")
    else:
        endpoints = args.endpoints or [(args.host, args.port)]

    if len(endpoints) != len(set(endpoints)):
        parser.error("发现重复的 metrics 端点")

    if args.watch:
        try:
            run_watch(
                endpoints,
                args.window,
                args.refresh,
                args.report_dir,
                npu_load=npu_load_enabled,
                engine_npu_map=engine_npu_map,
                npu_smi_bin=args.npu_smi_bin,
                npu_master=args.npu_master,
                npu_master_config=args.config_file,
                npu_master_listen=args.npu_master_listen,
                npu_master_port=args.npu_master_port,
                npu_master_stale_after=args.npu_master_stale_after,
                npu_master_token=args.npu_master_token,
                npu_master_verify_source_ip=args.npu_master_verify_source_ip,
            )
        except (OSError, ValueError) as exc:
            parser.exit(1, f"cannot start distributed NPU Master: {exc}\n")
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