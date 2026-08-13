#!/usr/bin/env python3
"""Lightweight node Agent that pushes local metrics and AICore load to Master."""

import argparse
import json
import os
import random
import socket
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

try:
    from collect_e2e_hit_rate.collect_e2e_hit_rate import (
        MetricsFetchError,
        engine_sort_key,
        fetch_metrics,
        parse_metrics,
        parse_prompt_token_stats,
        parse_request_queue_depths,
        parse_request_counts,
    )
except ImportError:
    from collect_e2e_hit_rate import (
        MetricsFetchError,
        fetch_metrics,
        parse_metrics,
        parse_prompt_token_stats,
        parse_request_queue_depths,
        parse_request_counts,
    )

from .common import (
    SCHEMA_VERSION,
    normalize_node_ip,
    parse_duration,
    parse_engine_npu_map,
    parse_npu_smi_info,
)


def duration_argument(value):
    try:
        return parse_duration(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def mapping_argument(value):
    try:
        return parse_engine_npu_map(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def collect_npu_loads(npu_smi_bin="npu-smi", timeout=5.0):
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
        raise RuntimeError(f"npu-smi info failed: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        if detail:
            detail = detail.splitlines()[-1]
        raise RuntimeError(
            f"npu-smi info exited with {result.returncode}"
            + (f": {detail}" if detail else "")
        )
    loads = parse_npu_smi_info(result.stdout)
    if not loads:
        raise RuntimeError("npu-smi info returned no AICore(%) data")
    return loads


def parse_endpoint_metrics(text):
    """Aggregate one local Engine endpoint into transport-safe counters."""
    prefix, external = parse_metrics(text)
    if not prefix:
        raise MetricsFetchError("prefix cache metrics not found in local endpoint")
    engines = set(prefix) | set(external)
    queues_by_engine, total_queue = parse_request_queue_depths(text, engines)
    engines.update(queues_by_engine)
    requests_by_engine, total_requests = parse_request_counts(text, engines)
    prompt_by_engine, prompt_tokens, prompt_count = parse_prompt_token_stats(
        text, engines
    )

    def aggregate(values):
        if not values:
            return None
        return {
            "queries": sum(item.get("queries", 0) for item in values.values()),
            "hits": sum(item.get("hits", 0) for item in values.values()),
        }

    metric_engines = {}
    for engine in sorted(engines, key=engine_sort_key):
        engine_id = (
            str(engine)
            if str(engine).lower().startswith("engine")
            else f"Engine{engine}"
        )
        if engine_id in metric_engines:
            raise MetricsFetchError(
                f"duplicate normalized metrics Engine ID {engine_id!r}"
            )
        engine_prompt = prompt_by_engine.get(engine)
        engine_queue = queues_by_engine.get(engine)
        metric_engines[engine_id] = {
            "prefix": dict(prefix.get(engine) or {"queries": 0, "hits": 0}),
            "external": (
                None if engine not in external else dict(external[engine])
            ),
            "requests": requests_by_engine.get(engine),
            "prompt": None if engine_prompt is None else dict(engine_prompt),
            "queue": None if engine_queue is None else dict(engine_queue),
        }

    return {
        "metric_engines": metric_engines,
        "prefix": aggregate(prefix) or {"queries": 0, "hits": 0},
        "external": aggregate(external),
        "requests": total_requests,
        "prompt": (
            None
            if prompt_tokens is None and prompt_count is None
            else {"tokens": prompt_tokens, "count": prompt_count}
        ),
        "queue": total_queue,
    }


def collect_local_metrics(targets, host_override=None):
    metrics = {}
    errors = []
    for target in targets or []:
        port = int(target["port"])
        host = host_override or target.get("host") or "127.0.0.1"
        try:
            metrics[str(port)] = parse_endpoint_metrics(fetch_metrics(host, port))
        except (MetricsFetchError, OSError, ValueError) as exc:
            errors.append(f"{host}:{port}={exc}")
    return metrics, errors


def build_mapping(items):
    mapping = {}
    card_owner = {}
    for engine, cards in items or []:
        if engine in mapping:
            raise ValueError(f"duplicate mapping for {engine}")
        for card in cards:
            previous = card_owner.get(card)
            if previous is not None:
                raise ValueError(
                    f"NPU {card} is mapped to both {previous} and {engine}"
                )
            card_owner[card] = engine
        mapping[engine] = list(cards)
    return mapping


def detect_node_ip(server):
    """Return the local IP selected by the route to the Collector."""
    parsed = urlparse(server)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("--server must be an http(s) URL")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        addresses = socket.getaddrinfo(
            parsed.hostname,
            port,
            type=socket.SOCK_DGRAM,
        )
        addresses.sort(key=lambda item: item[0] != socket.AF_INET)
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"cannot resolve Collector host {parsed.hostname!r}: {exc}"
        ) from exc

    last_error = None
    for family, socktype, protocol, _, address in addresses:
        try:
            with socket.socket(family, socktype, protocol) as connection:
                connection.connect(address)
                return normalize_node_ip(connection.getsockname()[0])
        except (OSError, ValueError) as exc:
            last_error = exc
    raise ValueError(f"cannot detect node IP for Collector route: {last_error}")

def make_sample(
    node_ip,
    sequence,
    mapping,
    loads=None,
    error=None,
    metrics=None,
    metrics_error=None,
):
    status = "error" if error else "ok"
    effective_mapping = mapping
    if status == "ok" and not effective_mapping:
        effective_mapping = {"Engine0": sorted(loads, key=int)}
    return {
        "schema_version": SCHEMA_VERSION,
        "node_ip": node_ip,
        "captured_at": time.time(),
        "sequence": sequence,
        "status": status,
        "npu_loads": loads or {},
        "engine_npu_map": effective_mapping,
        "metrics": metrics or {},
        "metrics_error": str(metrics_error or ""),
        "error": str(error or ""),
    }


def fetch_agent_config(server, node_ip, token=None, timeout=5.0):
    url = server.rstrip("/") + "/api/v1/agent-config?" + urlencode({"node_ip": node_ip})
    headers = {
        "Accept": "application/json",
        "User-Agent": "happy-infer-node-agent/1",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, headers=headers, method="GET")
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8", "replace"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace").strip()
        raise RuntimeError(f"Collector returned HTTP {exc.code}: {detail}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise RuntimeError(f"cannot reach Collector: {reason}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Collector returned invalid agent config: {exc}") from exc


def post_sample(server, sample, token=None, timeout=5.0):
    url = server.rstrip("/") + "/api/v1/samples"
    body = json.dumps(sample, separators=(",", ":")).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "happy-infer-npu-agent/1",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, data=body, headers=headers, method="POST")
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = response.read().decode("utf-8", "replace")
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace").strip()
        raise RuntimeError(f"Collector returned HTTP {exc.code}: {detail}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise RuntimeError(f"cannot reach Collector: {reason}") from exc
    if payload:
        try:
            return json.loads(payload)
        except json.JSONDecodeError:
            pass
    return {"accepted": True}


def log(message):
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{stamp}] {message}", file=sys.stderr, flush=True)


def build_parser():
    parser = argparse.ArgumentParser(
        description="Push local metrics and Ascend AI Core load to a master Collector"
    )
    parser.add_argument(
        "--server",
        default=os.environ.get(
            "HAPPY_INFER_NPU_SERVER", "http://happy-infer-master:9108"
        ),
        help="Collector base URL, default http://happy-infer-master:9108",
    )
    parser.add_argument(
        "--node-ip",
        default=os.environ.get("HAPPY_INFER_NPU_NODE_IP"),
        help="node identity IP; default auto-detects the route to Collector",
    )
    parser.add_argument(
        "--engine-npu-map",
        action="append",
        type=mapping_argument,
        metavar="ENGINE=NPU[,NPU...]",
        help="Engine-to-NPU mapping; repeat once per Engine",
    )
    parser.add_argument(
        "--interval", type=duration_argument, default=5.0, help="push interval, default 5s"
    )
    parser.add_argument(
        "--jitter",
        type=duration_argument,
        default=None,
        help="maximum initial random delay, default one interval",
    )
    parser.add_argument(
        "--request-timeout",
        type=duration_argument,
        default=5.0,
        help="HTTP request timeout, default 5s",
    )
    parser.add_argument(
        "--npu-smi-timeout",
        type=duration_argument,
        default=5.0,
        help="npu-smi timeout, default 5s",
    )
    parser.add_argument("--npu-smi-bin", default="npu-smi")
    parser.add_argument(
        "--metrics-host",
        default=os.environ.get("HAPPY_INFER_METRICS_HOST"),
        help="override the local metrics host; default uses the node IP from Master config",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="shared token; prefer HAPPY_INFER_NPU_TOKEN environment variable",
    )
    parser.add_argument("--once", action="store_true", help="collect and push one sample")
    return parser


def run(args):
    mapping = build_mapping(args.engine_npu_map)
    token = args.token or os.environ.get("HAPPY_INFER_NPU_TOKEN")
    node_ip = (
        normalize_node_ip(args.node_ip)
        if args.node_ip
        else detect_node_ip(args.server)
    )
    if not args.node_ip:
        log(f"auto-detected node IP {node_ip} via Collector route")

    targets = []
    try:
        config = fetch_agent_config(
            args.server,
            node_ip,
            token=token,
            timeout=args.request_timeout,
        )
        targets = config.get("metrics_targets", [])
        log(f"assigned {len(targets)} local metrics endpoint(s)")
    except RuntimeError as exc:
        log(f"cannot load metrics targets yet: {exc}")

    sequence = 0
    if not args.once:
        jitter = args.interval if args.jitter is None else args.jitter
        if jitter > 0:
            time.sleep(random.uniform(0.0, jitter))

    while True:
        started = time.monotonic()
        try:
            loads = collect_npu_loads(args.npu_smi_bin, args.npu_smi_timeout)
            npu_error = None
        except RuntimeError as exc:
            loads = {}
            npu_error = str(exc)

        metrics, metrics_errors = collect_local_metrics(
            targets,
            host_override=args.metrics_host,
        )
        if not targets:
            metrics_errors.append("no metrics endpoints assigned by Collector")
        metrics_error = " | ".join(metrics_errors)
        sample = make_sample(
            node_ip,
            sequence,
            mapping,
            loads=loads,
            error=npu_error,
            metrics=metrics,
            metrics_error=metrics_error,
        )

        try:
            response = post_sample(
                args.server,
                sample,
                token=token,
                timeout=args.request_timeout,
            )
            targets = response.get("metrics_targets", targets)
            details = []
            if npu_error:
                details.append(f"NPU error: {npu_error}")
            else:
                details.append(
                    ", ".join(
                        f"NPU{card}={load:.1f}%"
                        for card, load in sorted(
                            loads.items(), key=lambda item: int(item[0])
                        )
                    )
                )
            details.append(f"metrics={len(metrics)}/{len(targets)}")
            if metrics_error:
                details.append(f"metrics error: {metrics_error}")
            log(f"sample {sequence} accepted: " + " | ".join(details))
        except RuntimeError as exc:
            log(str(exc))
            if args.once:
                return 1

        sequence += 1
        if args.once:
            return 0 if npu_error is None and not metrics_errors else 2
        remaining = args.interval - (time.monotonic() - started)
        if remaining > 0:
            time.sleep(remaining)


def main():
    parser = build_parser()
    args = parser.parse_args()
    try:
        return run(args)
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
