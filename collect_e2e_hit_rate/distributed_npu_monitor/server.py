#!/usr/bin/env python3
"""Master HTTP Collector for distributed happy-infer node Agents."""

import argparse
import hmac
import ipaddress
import json
import math
import os
import sys
import threading
import time
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:
    from collect_e2e_hit_rate.collect_e2e_hit_rate import parse_config_file
except ImportError:
    from collect_e2e_hit_rate import parse_config_file

from .common import (
    MAX_PAYLOAD_BYTES,
    ProtocolError,
    calculate_engine_loads,
    normalize_node_ip,
    normalize_sample,
    parse_duration,
    summarize_values,
)



def duration_argument(value):
    try:
        return parse_duration(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def ip_sort_key(value):
    address = ipaddress.ip_address(value)
    return address.version, int(address)


def build_engine_layout(endpoints):
    by_ip = defaultdict(list)
    for host, port in endpoints:
        by_ip[normalize_node_ip(host)].append(int(port))

    layout = {}
    for node_ip, ports in by_ip.items():
        multiple = len(ports) > 1
        layout[node_ip] = [
            {
                "engine": "Engine0" if not multiple else f"Engine{index}:{port}",
                "port": port,
            }
            for index, port in enumerate(ports)
        ]
    return layout

class ClusterStore:
    def __init__(
        self,
        retention_seconds=3600.0,
        stale_after=15.0,
        expected_ips=None,
        engine_layout=None,
    ):
        self.retention_seconds = float(retention_seconds)
        self.stale_after = float(stale_after)
        self.engine_layout = {
            normalize_node_ip(node_ip): [dict(entry) for entry in entries]
            for node_ip, entries in (engine_layout or {}).items()
        }
        self.expected_ips = {
            normalize_node_ip(value) for value in (expected_ips or [])
        }
        self.expected_ips.update(self.engine_layout)
        self._history = defaultdict(deque)
        self._cluster_history = deque()
        self._lock = threading.RLock()
        self.started_at = time.time()
        self.accepted_samples = 0
        self.rejected_samples = 0

    def collection_targets(self, node_ip):
        node_ip = normalize_node_ip(node_ip)
        return [
            {
                "engine": entry["engine"],
                "host": node_ip,
                "port": int(entry["port"]),
            }
            for entry in self.engine_layout.get(node_ip, [])
        ]

    def _apply_engine_layout(self, sample):
        layout = self.engine_layout.get(sample["node_ip"])
        normalized = dict(sample)
        if not layout:
            normalized["engine_metrics"] = {}
            return normalized

        if sample["status"] == "ok":
            cards = sorted(sample["npu_loads"], key=lambda value: int(value))
            engine_count = len(layout)
            cards_per_engine, remainder = divmod(len(cards), engine_count)
            if remainder:
                raise ProtocolError(
                    f"node_ip {sample['node_ip']} reports {len(cards)} NPU devices, "
                    f"which cannot be evenly divided across {engine_count} Proxy Engines"
                )
            if cards_per_engine == 0:
                raise ProtocolError(
                    f"node_ip {sample['node_ip']} has fewer NPU devices than Proxy Engines"
                )

            mapping = {}
            for index, entry in enumerate(layout):
                offset = index * cards_per_engine
                mapping[entry["engine"]] = cards[offset:offset + cards_per_engine]
            normalized["engine_npu_map"] = mapping

        normalized["engine_metrics"] = {
            entry["engine"]: sample["metrics"][str(entry["port"])]
            for entry in layout
            if str(entry["port"]) in sample.get("metrics", {})
        }
        return normalized

    def _prune_locked(self, now):
        boundary = now - self.retention_seconds
        for node_ip in list(self._history):
            history = self._history[node_ip]
            while history and history[0]["received_at"] < boundary:
                history.popleft()
            if not history and node_ip not in self.expected_ips:
                del self._history[node_ip]
        while self._cluster_history and self._cluster_history[0]["received_at"] < boundary:
            self._cluster_history.popleft()

    def _cluster_value_locked(self, now):
        node_ips = self.expected_ips or set(self._history)
        values = []
        active_nodes = 0
        for node_ip in node_ips:
            history = self._history.get(node_ip)
            latest = history[-1] if history else None
            if self._node_state(latest, now) != "ok":
                continue
            active_nodes += 1
            mapped_cards = {
                str(card)
                for cards in latest.get("engine_npu_map", {}).values()
                for card in cards
            }
            values.extend(
                latest["npu_loads"][card]
                for card in mapped_cards
                if card in latest["npu_loads"]
            )
        expected_count = len(self.expected_ips) if self.expected_ips else len(node_ips)
        if not values or active_nodes != expected_count:
            return None
        return sum(values) / len(values)

    def _record_cluster_value_locked(self, now):
        value = self._cluster_value_locked(now)
        if value is not None:
            self._cluster_history.append({"received_at": now, "value": value})

    def submit(self, payload, peer_ip=None, verify_source_ip=False):
        try:
            sample = normalize_sample(payload)
            sample = self._apply_engine_layout(sample)
            if self.expected_ips and sample["node_ip"] not in self.expected_ips:
                raise ProtocolError(f"node_ip {sample['node_ip']} is not allowed")
            if verify_source_ip and peer_ip:
                normalized_peer = normalize_node_ip(peer_ip)
                if normalized_peer != sample["node_ip"]:
                    raise ProtocolError(
                        f"source IP {normalized_peer} does not match node_ip {sample['node_ip']}"
                    )
        except ProtocolError:
            with self._lock:
                self.rejected_samples += 1
            raise

        received_at = time.time()
        stored = dict(sample)
        stored["received_at"] = received_at
        with self._lock:
            history = self._history[sample["node_ip"]]
            history.append(stored)
            self.accepted_samples += 1
            self._prune_locked(received_at)
            self._record_cluster_value_locked(received_at)
        return stored

    def _node_state(self, latest, now):
        if latest is None:
            return "missing"
        if now - latest["received_at"] > self.stale_after:
            return "stale"
        if latest["status"] == "error":
            return "error"
        return "ok"

    def snapshot(self, window_seconds=10.0, now=None):
        now = time.time() if now is None else float(now)
        boundary = now - float(window_seconds)
        with self._lock:
            self._prune_locked(now)
            histories = {
                node_ip: [dict(sample) for sample in history]
                for node_ip, history in self._history.items()
            }
            expected_ips = set(self.expected_ips)
            cluster_history = [dict(sample) for sample in self._cluster_history]
            accepted_samples = self.accepted_samples
            rejected_samples = self.rejected_samples

        node_ips = sorted(expected_ips | set(histories), key=ip_sort_key)
        nodes = []
        rows = []
        current_card_values = []
        active_nodes = 0

        for node_ip in node_ips:
            history = histories.get(node_ip, [])
            latest = history[-1] if history else None
            state = self._node_state(latest, now)
            age = None if latest is None else max(0.0, now - latest["received_at"])
            if state == "ok":
                active_nodes += 1
            nodes.append(
                {
                    "node_ip": node_ip,
                    "state": state,
                    "age_seconds": age,
                    "last_captured_at": None if latest is None else latest["captured_at"],
                    "last_received_at": None if latest is None else latest["received_at"],
                    "sequence": None if latest is None else latest["sequence"],
                    "error": "" if latest is None else latest.get("error", ""),
                    "metrics_error": (
                        "" if latest is None else latest.get("metrics_error", "")
                    ),
                }
            )

            successful_window = [
                sample
                for sample in history
                if sample["status"] == "ok" and sample["received_at"] >= boundary
            ]
            engine_names = set()
            for sample in successful_window:
                engine_names.update(sample.get("engine_npu_map", {}))
                engine_names.update(sample.get("engine_metrics", {}))
            if latest:
                engine_names.update(latest.get("engine_npu_map", {}))
                engine_names.update(latest.get("engine_metrics", {}))

            latest_engine_loads = (
                calculate_engine_loads(latest) if latest and state == "ok" else {}
            )
            configured_engines = [
                entry["engine"]
                for entry in self.engine_layout.get(node_ip, [])
                if entry["engine"] in engine_names
            ]
            remaining_engines = sorted(engine_names - set(configured_engines))
            ordered_engines = configured_engines + remaining_engines
            for engine in ordered_engines:
                values = [
                    calculate_engine_loads(sample).get(engine)
                    for sample in successful_window
                ]
                stats = summarize_values(values)
                cards = [] if latest is None else latest.get("engine_npu_map", {}).get(engine, [])
                rows.append(
                    {
                        "node_ip": node_ip,
                        "engine": engine,
                        "engine_key": f"{node_ip}/{engine}",
                        "npu_cards": list(cards),
                        "now": latest_engine_loads.get(engine),
                        "avg": stats["avg"],
                        "min": stats["min"],
                        "max": stats["max"],
                        "samples": stats["samples"],
                        "state": state,
                        "age_seconds": age,
                        "error": "" if latest is None else latest.get("error", ""),
                        "metrics": (
                            None
                            if latest is None
                            else latest.get("engine_metrics", {}).get(engine)
                        ),
                        "metrics_error": (
                            "" if latest is None else latest.get("metrics_error", "")
                        ),
                        "metric_engine_ids": (
                            []
                            if latest is None
                            else list(
                                (
                                    latest.get("engine_metrics", {})
                                    .get(engine, {})
                                    .get("metric_engines", {})
                                ).keys()
                            )
                        ),
                    }
                )

            if latest and state == "ok":
                mapped_cards = {
                    str(card)
                    for cards in latest.get("engine_npu_map", {}).values()
                    for card in cards
                }
                current_card_values.extend(
                    latest["npu_loads"][card]
                    for card in mapped_cards
                    if card in latest["npu_loads"]
                )

        current_total = summarize_values(current_card_values)
        window_total = summarize_values(
            sample["value"]
            for sample in cluster_history
            if sample["received_at"] >= boundary
        )
        expected_count = len(expected_ips) if expected_ips else len(node_ips)
        cluster_state = "ok" if expected_count and active_nodes == expected_count else "partial"
        if expected_count == 0:
            cluster_state = "empty"

        return {
            "generated_at": now,
            "window_seconds": float(window_seconds),
            "retention_seconds": self.retention_seconds,
            "stale_after_seconds": self.stale_after,
            "cluster_state": cluster_state,
            "active_nodes": active_nodes,
            "expected_nodes": expected_count,
            "nodes": nodes,
            "rows": rows,
            "total": {
                "now": current_total["avg"],
                "avg": window_total["avg"],
                "min": window_total["min"],
                "max": window_total["max"],
                "samples": window_total["samples"],
                "state": cluster_state,
            },
            "accepted_samples": accepted_samples,
            "rejected_samples": rejected_samples,
        }

def _format_load(value):
    return "--" if value is None else f"{float(value):.1f}%"


def _queue_depth(metrics, field):
    if not isinstance(metrics, dict):
        return None
    queue = metrics.get("queue")
    if not isinstance(queue, dict):
        return None
    return queue.get(field)


def _format_queue_depth(metrics, field):
    value = _queue_depth(metrics, field)
    return "--" if value is None else str(value)


def _format_age(value):
    if value is None:
        return "--"
    if value < 60:
        return f"{value:.1f}s"
    return f"{value / 60:.1f}m"


def _prometheus_escape(value):
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _prometheus_labels(**labels):
    return "{" + ",".join(
        f'{key}="{_prometheus_escape(value)}"'
        for key, value in sorted(labels.items())
    ) + "}"


def _prometheus_number(value):
    if value is None:
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numeric):
        return None
    return f"{numeric:g}"


def _append_prometheus_sample(lines, name, value, **labels):
    numeric = _prometheus_number(value)
    if numeric is not None:
        lines.append(f"{name}{_prometheus_labels(**labels)} {numeric}")


def _metric_engine_values(metrics):
    if not isinstance(metrics, dict):
        return []
    metric_engines = metrics.get("metric_engines")
    if isinstance(metric_engines, dict) and metric_engines:
        return [
            (str(engine), values)
            for engine, values in sorted(metric_engines.items())
            if isinstance(values, dict)
        ]
    return [("all", metrics)]


def render_prometheus_metrics(snapshot):
    """Render the latest Agent payload as Prometheus text exposition format."""
    lines = [
        "# HELP happy_infer_collector_samples_total Agent samples accepted or rejected by this Collector.",
        "# TYPE happy_infer_collector_samples_total counter",
        (
            "happy_infer_collector_samples_total"
            f'{{result="accepted"}} {int(snapshot["accepted_samples"])}'
        ),
        (
            "happy_infer_collector_samples_total"
            f'{{result="rejected"}} {int(snapshot["rejected_samples"])}'
        ),
        "# HELP happy_infer_cluster_expected_nodes Configured node count.",
        "# TYPE happy_infer_cluster_expected_nodes gauge",
        f'happy_infer_cluster_expected_nodes {int(snapshot["expected_nodes"])}',
        "# HELP happy_infer_cluster_active_nodes Active Agent node count.",
        "# TYPE happy_infer_cluster_active_nodes gauge",
        f'happy_infer_cluster_active_nodes {int(snapshot["active_nodes"])}',
        "# HELP happy_infer_cluster_up One when every expected Agent is active.",
        "# TYPE happy_infer_cluster_up gauge",
        (
            "happy_infer_cluster_up "
            f'{1 if snapshot["cluster_state"] == "ok" else 0}'
        ),
        "# HELP happy_infer_agent_up One when the latest Agent sample is healthy and fresh.",
        "# TYPE happy_infer_agent_up gauge",
        "# HELP happy_infer_agent_age_seconds Seconds since the latest Agent payload reached the Collector.",
        "# TYPE happy_infer_agent_age_seconds gauge",
        "# HELP happy_infer_engine_info Configured Engine identity.",
        "# TYPE happy_infer_engine_info gauge",
        "# HELP happy_infer_engine_npu_device_info NPU logical device assigned to an Engine.",
        "# TYPE happy_infer_engine_npu_device_info gauge",
        "# HELP happy_infer_npu_aicore_percent NPU AICore compute load by Engine and statistic.",
        "# TYPE happy_infer_npu_aicore_percent gauge",
        "# HELP happy_infer_npu_samples Samples used for the Engine NPU window statistics.",
        "# TYPE happy_infer_npu_samples gauge",
        "# HELP happy_infer_prefix_cache_queries_total Prefix-cache query counter reported by vLLM.",
        "# TYPE happy_infer_prefix_cache_queries_total counter",
        "# HELP happy_infer_prefix_cache_hits_total Prefix-cache hit counter reported by vLLM.",
        "# TYPE happy_infer_prefix_cache_hits_total counter",
        "# HELP happy_infer_external_prefix_cache_queries_total External prefix-cache query counter reported by vLLM.",
        "# TYPE happy_infer_external_prefix_cache_queries_total counter",
        "# HELP happy_infer_external_prefix_cache_hits_total External prefix-cache hit counter reported by vLLM.",
        "# TYPE happy_infer_external_prefix_cache_hits_total counter",
        "# HELP happy_infer_request_success_total Successful request counter reported by vLLM.",
        "# TYPE happy_infer_request_success_total counter",
        "# HELP happy_infer_request_prompt_tokens_total Prompt token counter reported by vLLM.",
        "# TYPE happy_infer_request_prompt_tokens_total counter",
        "# HELP happy_infer_request_prompt_count_total Prompt count counter reported by vLLM.",
        "# TYPE happy_infer_request_prompt_count_total counter",
        "# HELP happy_infer_num_requests_waiting Current waiting request count reported by vLLM.",
        "# TYPE happy_infer_num_requests_waiting gauge",
        "# HELP happy_infer_num_requests_running Current running request count reported by vLLM.",
        "# TYPE happy_infer_num_requests_running gauge",
        "# HELP happy_infer_e2e_prefix_cache_hit_ratio Cumulative end-to-end prefix-cache hit ratio.",
        "# TYPE happy_infer_e2e_prefix_cache_hit_ratio gauge",
    ]

    for node in snapshot["nodes"]:
        node_labels = {"node_ip": node["node_ip"]}
        _append_prometheus_sample(
            lines,
            "happy_infer_agent_up",
            1 if node["state"] == "ok" else 0,
            **node_labels,
        )
        _append_prometheus_sample(
            lines,
            "happy_infer_agent_age_seconds",
            node["age_seconds"],
            **node_labels,
        )

    for row in snapshot["rows"]:
        labels = {"node_ip": row["node_ip"], "engine": row["engine"]}
        _append_prometheus_sample(lines, "happy_infer_engine_info", 1, **labels)
        for device in row["npu_cards"]:
            _append_prometheus_sample(
                lines,
                "happy_infer_engine_npu_device_info",
                1,
                **labels,
                npu_device=device,
            )
        for statistic in ("now", "avg", "min", "max"):
            _append_prometheus_sample(
                lines,
                "happy_infer_npu_aicore_percent",
                row[statistic],
                **labels,
                statistic=statistic,
            )
        _append_prometheus_sample(
            lines,
            "happy_infer_npu_samples",
            row["samples"],
            **labels,
        )

        for metric_engine, values in _metric_engine_values(row.get("metrics")):
            metric_labels = dict(labels, metric_engine=metric_engine)
            prefix = values.get("prefix") if isinstance(values.get("prefix"), dict) else {}
            external = (
                values.get("external")
                if isinstance(values.get("external"), dict)
                else {}
            )
            prompt = values.get("prompt") if isinstance(values.get("prompt"), dict) else {}
            queue = values.get("queue") if isinstance(values.get("queue"), dict) else {}
            prefix_queries = prefix.get("queries")
            prefix_hits = prefix.get("hits")
            external_queries = external.get("queries")
            external_hits = external.get("hits")
            _append_prometheus_sample(
                lines,
                "happy_infer_prefix_cache_queries_total",
                prefix_queries,
                **metric_labels,
            )
            _append_prometheus_sample(
                lines,
                "happy_infer_prefix_cache_hits_total",
                prefix_hits,
                **metric_labels,
            )
            _append_prometheus_sample(
                lines,
                "happy_infer_external_prefix_cache_queries_total",
                external_queries,
                **metric_labels,
            )
            _append_prometheus_sample(
                lines,
                "happy_infer_external_prefix_cache_hits_total",
                external_hits,
                **metric_labels,
            )
            _append_prometheus_sample(
                lines,
                "happy_infer_request_success_total",
                values.get("requests"),
                **metric_labels,
            )
            _append_prometheus_sample(
                lines,
                "happy_infer_request_prompt_tokens_total",
                prompt.get("tokens"),
                **metric_labels,
            )
            _append_prometheus_sample(
                lines,
                "happy_infer_request_prompt_count_total",
                prompt.get("count"),
                **metric_labels,
            )
            _append_prometheus_sample(
                lines,
                "happy_infer_num_requests_waiting",
                queue.get("waiting"),
                **metric_labels,
            )
            _append_prometheus_sample(
                lines,
                "happy_infer_num_requests_running",
                queue.get("running"),
                **metric_labels,
            )
            if (
                prefix_hits is not None
                and external_queries is not None
                and external_hits is not None
            ):
                valid_tokens = float(prefix_hits) + float(external_queries)
                if valid_tokens:
                    _append_prometheus_sample(
                        lines,
                        "happy_infer_e2e_prefix_cache_hit_ratio",
                        (float(prefix_hits) + float(external_hits)) / valid_tokens,
                        **metric_labels,
                    )

    return "\n".join(lines) + "\n"


def _render_table(headers, rows):
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(str(cell)))
    border = "+" + "+".join("-" * (width + 2) for width in widths) + "+"
    lines = [border]
    lines.append(
        "|" + "|".join(f" {header.ljust(widths[index])} " for index, header in enumerate(headers)) + "|"
    )
    lines.append(border)
    for row in rows:
        lines.append(
            "|" + "|".join(f" {str(cell).ljust(widths[index])} " for index, cell in enumerate(row)) + "|"
        )
        if row[0] == "TOTAL":
            lines.append(border)
    if lines[-1] != border:
        lines.append(border)
    return "\n".join(lines)


def render_terminal(snapshot, listen, port, refresh_seconds):
    headers = [
        "IP",
        "Engine",
        "NPU Devices",
        "Waiting",
        "Running",
        "Samples",
        "Agent",
        "Age",
        "NPU Load Now/Avg/Min/Max",
    ]
    table_rows = []
    represented_ips = set()
    for row in snapshot["rows"]:
        represented_ips.add(row["node_ip"])
        queue_metrics = row.get("metrics") if row["state"] == "ok" else None
        load_stats = " / ".join(
            _format_load(row[key]) for key in ("now", "avg", "min", "max")
        )
        table_rows.append(
            [
                row["node_ip"],
                row["engine"],
                ",".join(row["npu_cards"]) or "--",
                _format_queue_depth(queue_metrics, "waiting"),
                _format_queue_depth(queue_metrics, "running"),
                row["samples"],
                row["state"].upper(),
                _format_age(row["age_seconds"]),
                load_stats,
            ]
        )
    for node in snapshot["nodes"]:
        if node["node_ip"] in represented_ips:
            continue
        table_rows.append(
            [
                node["node_ip"],
                "--",
                "--",
                "--",
                "--",
                0,
                node["state"].upper(),
                _format_age(node["age_seconds"]),
                "-- / -- / -- / --",
            ]
        )
    table_rows.sort(key=lambda row: (ip_sort_key(row[0]), row[1]))

    card_count = sum(len(row["npu_cards"]) for row in snapshot["rows"] if row["state"] == "ok")
    queue_totals = {}
    active_rows = [row for row in snapshot["rows"] if row["state"] == "ok"]
    for field in ("waiting", "running"):
        values = [
            _queue_depth(row.get("metrics"), field)
            for row in active_rows
        ]
        queue_totals[field] = (
            None if not values or any(value is None for value in values) else sum(values)
        )
    total = snapshot["total"]
    table_rows.append(
        [
            "TOTAL",
            "--",
            f"{card_count} devices",
            "--" if queue_totals["waiting"] is None else str(queue_totals["waiting"]),
            "--" if queue_totals["running"] is None else str(queue_totals["running"]),
            total["samples"],
            total["state"].upper(),
            "--",
            " / ".join(_format_load(total[key]) for key in ("now", "avg", "min", "max")),
        ]
    )

    updated = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(snapshot["generated_at"]))
    lines = [
        "Happy Infer - Distributed NPU Monitor",
        (
            f"Updated: {updated}  Window: {snapshot['window_seconds']:g}s  "
            f"Refresh: {refresh_seconds:g}s  Nodes: {snapshot['active_nodes']}/{snapshot['expected_nodes']}"
        ),
        f"Agent POST: http://{listen}:{port}/api/v1/samples",
        "",
        _render_table(headers, table_rows),
        "NPU Load = AICore(%) compute utilization; values are Now / window Avg / Min / Max.",
        "Waiting / Running = current vLLM request queue gauges from the latest Agent sample.",
    ]
    problems = [
        node
        for node in snapshot["nodes"]
        if node["state"] in {"missing", "stale", "error"}
    ]
    if problems:
        detail = " | ".join(
            f"{node['node_ip']}={node['state'].upper()}"
            + (f" ({node['error']})" if node.get("error") else "")
            for node in problems
        )
        lines.append("Warning: " + detail)
    lines.append("Press Ctrl+C to stop the dashboard and HTTP Collector.")
    return "\n".join(lines)


def run_watch_server(server, store, listen, port, window_seconds, refresh_seconds):
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.2},
        daemon=True,
    )
    thread.start()
    interactive = sys.stdout.isatty()
    if interactive:
        sys.stdout.write("\033[?25l")
        sys.stdout.flush()
    try:
        while True:
            started = time.monotonic()
            snapshot = store.snapshot(window_seconds=window_seconds)
            output = render_terminal(
                snapshot,
                listen=listen,
                port=port,
                refresh_seconds=refresh_seconds,
            )
            if interactive:
                sys.stdout.write("\033[2J\033[H" + output + "\n")
                sys.stdout.flush()
            else:
                print(output, flush=True)
            remaining = refresh_seconds - (time.monotonic() - started)
            if remaining > 0:
                time.sleep(remaining)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)
        if interactive:
            sys.stdout.write("\033[?25h\n")
            sys.stdout.flush()
    return 0

DASHBOARD_HTML = r'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Happy Infer · Distributed NPU Monitor</title>
<style>
:root{--paper:#e4ecef;--panel:#f8fbfc;--ink:#102a32;--muted:#5a7078;--line:#b7c7cc;--cyan:#087f8c;--cyan-soft:#d4eef0;--amber:#9a6112;--amber-soft:#f7e7c8;--red:#ad3732;--red-soft:#f5d9d7;--shadow:0 14px 35px rgba(25,52,60,.12)}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font-family:"Segoe UI","Microsoft YaHei",sans-serif}.shell{max-width:1500px;margin:0 auto;padding:28px}.mast{display:grid;grid-template-columns:1fr auto;gap:24px;align-items:end;border-bottom:3px solid var(--ink);padding-bottom:18px}.eyebrow{font:700 12px/1.2 "Cascadia Mono","SFMono-Regular",monospace;letter-spacing:.16em;text-transform:uppercase;color:var(--cyan)}h1{margin:8px 0 0;font-size:clamp(28px,4vw,52px);line-height:.95;letter-spacing:-.045em}.coverage{text-align:right}.coverage strong{display:block;font:700 34px/1 "Cascadia Mono",monospace}.coverage span{color:var(--muted);font-size:13px}.toolbar{display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin:20px 0}.toolbar label{font-size:13px;color:var(--muted)}select{appearance:none;border:1px solid var(--line);border-radius:4px;background:var(--panel);color:var(--ink);padding:9px 34px 9px 11px;font:600 13px "Cascadia Mono",monospace}.stamp{margin-left:auto;font:12px "Cascadia Mono",monospace;color:var(--muted)}.notice{display:none;margin:12px 0;padding:11px 14px;border-left:4px solid var(--red);background:var(--red-soft);color:var(--red)}.table-wrap{background:var(--panel);border:1px solid var(--line);box-shadow:var(--shadow);overflow:auto}table{width:100%;border-collapse:collapse;min-width:1120px}th{position:sticky;top:0;background:#cbd8dc;padding:11px 12px;border-bottom:2px solid var(--ink);text-align:left;font:700 11px "Cascadia Mono",monospace;letter-spacing:.06em;text-transform:uppercase}td{padding:12px;border-bottom:1px solid #d6e0e3;font:13px "Cascadia Mono",monospace;white-space:nowrap}tbody tr:hover{background:#edf5f6}.ip{border-left:5px solid var(--cyan);font-weight:700}.load{font-weight:700;color:var(--cyan)}.state{display:inline-block;min-width:64px;padding:4px 7px;border-radius:999px;text-align:center;font:700 10px "Cascadia Mono",monospace;letter-spacing:.06em;text-transform:uppercase}.ok{background:var(--cyan-soft);color:var(--cyan)}.partial,.stale,.missing{background:var(--amber-soft);color:var(--amber)}.error{background:var(--red-soft);color:var(--red)}.total td{background:#dae6e9;border-top:2px solid var(--ink);font-weight:700}.foot{display:flex;justify-content:space-between;gap:20px;margin-top:13px;color:var(--muted);font-size:12px}.empty{padding:44px;text-align:center;color:var(--muted)}@media(max-width:700px){.shell{padding:16px}.mast{grid-template-columns:1fr}.coverage{text-align:left}.stamp{width:100%;margin:0}}@media(prefers-reduced-motion:no-preference){tbody tr{transition:background-color .12s ease}}
</style>
</head>
<body>
<main class="shell">
<header class="mast"><div><div class="eyebrow">Cluster flight recorder / AI Core</div><h1>Distributed NPU Monitor</h1></div><div class="coverage"><strong id="coverage">0 / 0</strong><span>active nodes</span></div></header>
<div class="toolbar"><label for="window">Statistics window</label><select id="window"><option value="10s">10 seconds</option><option value="30s">30 seconds</option><option value="1m">1 minute</option><option value="5m">5 minutes</option></select><span class="stamp" id="stamp">Waiting for samples</span></div>
<div class="notice" id="notice" role="alert"></div>
<div class="table-wrap"><table><thead><tr><th>IP</th><th>Engine</th><th>NPU devices</th><th>Now / Avg / Min / Max</th><th>Samples</th><th>Agent</th><th>Age</th></tr></thead><tbody id="rows"><tr><td colspan="7" class="empty">No Agent sample received yet.</td></tr></tbody></table></div>
<div class="foot"><span>Values are AICore(%), not memory usage.</span><span id="counts">accepted 0 · rejected 0</span></div>
</main>
<script>
const rows=document.getElementById('rows'),windowSelect=document.getElementById('window'),notice=document.getElementById('notice');
const fmt=v=>v==null?'--':`${Number(v).toFixed(1)}%`;const age=v=>v==null?'--':v<60?`${v.toFixed(1)}s`:`${(v/60).toFixed(1)}m`;
function cell(text,cls=''){const td=document.createElement('td');td.textContent=text;if(cls)td.className=cls;return td}
function stateChip(value){const span=document.createElement('span');span.className=`state ${value}`;span.textContent=value;return span}
function addRow(row){const tr=document.createElement('tr');tr.append(cell(row.node_ip,'ip'));tr.append(cell(row.engine));tr.append(cell(row.npu_cards.join(',')));tr.append(cell([row.now,row.avg,row.min,row.max].map(fmt).join(' / '),'load'));tr.append(cell(String(row.samples)));const state=cell('');state.append(stateChip(row.state));tr.append(state);tr.append(cell(age(row.age_seconds)));rows.append(tr)}
function addTotal(data){const tr=document.createElement('tr');tr.className='total';tr.append(cell('TOTAL','ip'));tr.append(cell('--'));tr.append(cell('cluster'));tr.append(cell([data.now,data.avg,data.min,data.max].map(fmt).join(' / '),'load'));tr.append(cell(String(data.samples)));const state=cell('');state.append(stateChip(data.state));tr.append(state);tr.append(cell('--'));rows.append(tr)}
async function refresh(){try{const response=await fetch(`/api/v1/snapshot?window=${encodeURIComponent(windowSelect.value)}`,{cache:'no-store'});if(!response.ok)throw new Error(`HTTP ${response.status}`);const data=await response.json();rows.replaceChildren();if(data.rows.length){data.rows.forEach(addRow);addTotal(data.total)}else{const tr=document.createElement('tr');tr.append(cell('No Agent sample received yet.'));tr.firstChild.colSpan=7;tr.firstChild.className='empty';rows.append(tr)}document.getElementById('coverage').textContent=`${data.active_nodes} / ${data.expected_nodes}`;document.getElementById('stamp').textContent=`updated ${new Date(data.generated_at*1000).toLocaleString()} · window ${data.window_seconds}s`;document.getElementById('counts').textContent=`accepted ${data.accepted_samples} · rejected ${data.rejected_samples}`;notice.style.display='none'}catch(error){notice.textContent=`Dashboard refresh failed: ${error.message}`;notice.style.display='block'}}
windowSelect.addEventListener('change',refresh);refresh();setInterval(refresh,__REFRESH_MS__);
</script>
</body></html>'''


def dashboard_html(refresh_seconds):
    refresh_ms = max(1000, int(float(refresh_seconds) * 1000))
    return DASHBOARD_HTML.replace("__REFRESH_MS__", str(refresh_ms))


def make_handler(store, token=None, verify_source_ip=False, refresh_seconds=5.0):
    expected_token = token or ""
    page = dashboard_html(refresh_seconds).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        server_version = "HappyInferNpuCollector/1"

        def log_message(self, message_format, *args):
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            print(
                f"[{stamp}] {self.client_address[0]} {message_format % args}",
                flush=True,
            )

        def _send(self, status, body, content_type="application/json; charset=utf-8"):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status, payload):
            self._send(
                status,
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            )

        def _authorized(self):
            if not expected_token:
                return True
            supplied = self.headers.get("Authorization", "")
            prefix = "Bearer "
            if not supplied.startswith(prefix):
                return False
            return hmac.compare_digest(supplied[len(prefix):], expected_token)

        def do_POST(self):
            if urlparse(self.path).path != "/api/v1/samples":
                self._json(404, {"error": "not found"})
                return
            if not self._authorized():
                self._json(401, {"error": "invalid bearer token"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._json(400, {"error": "invalid Content-Length"})
                return
            if length <= 0 or length > MAX_PAYLOAD_BYTES:
                self._json(413, {"error": "payload size is invalid"})
                return
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                sample = store.submit(
                    payload,
                    peer_ip=self.client_address[0],
                    verify_source_ip=verify_source_ip,
                )
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._json(400, {"error": f"invalid JSON: {exc}"})
                return
            except ProtocolError as exc:
                self._json(422, {"error": str(exc)})
                return
            self._json(
                202,
                {
                    "accepted": True,
                    "node_ip": sample["node_ip"],
                    "sequence": sample["sequence"],
                    "received_at": sample["received_at"],
                    "metrics_targets": store.collection_targets(sample["node_ip"]),
                },
            )

        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == "/metrics":
                if not self._authorized():
                    self._json(401, {"error": "invalid bearer token"})
                    return
                snapshot = store.snapshot(window_seconds=10.0)
                self._send(
                    200,
                    render_prometheus_metrics(snapshot),
                    "text/plain; version=0.0.4; charset=utf-8",
                )
                return
            if parsed.path == "/":
                self._send(200, page, "text/html; charset=utf-8")
                return
            if parsed.path == "/healthz":
                snapshot = store.snapshot(window_seconds=10.0)
                self._json(
                    200,
                    {
                        "status": "ok",
                        "cluster_state": snapshot["cluster_state"],
                        "active_nodes": snapshot["active_nodes"],
                        "expected_nodes": snapshot["expected_nodes"],
                    },
                )
                return
            if parsed.path == "/api/v1/agent-config":
                if not self._authorized():
                    self._json(401, {"error": "invalid bearer token"})
                    return
                raw_node_ip = parse_qs(parsed.query).get("node_ip", [""])[0]
                try:
                    node_ip = normalize_node_ip(raw_node_ip)
                except ProtocolError as exc:
                    self._json(400, {"error": str(exc)})
                    return
                if store.expected_ips and node_ip not in store.expected_ips:
                    self._json(403, {"error": f"node_ip {node_ip} is not allowed"})
                    return
                self._json(
                    200,
                    {
                        "node_ip": node_ip,
                        "metrics_targets": store.collection_targets(node_ip),
                    },
                )
                return
            if parsed.path == "/api/v1/snapshot":
                raw_window = parse_qs(parsed.query).get("window", ["10s"])[0]
                try:
                    window_seconds = parse_duration(raw_window)
                except ValueError as exc:
                    self._json(400, {"error": str(exc)})
                    return
                if window_seconds > store.retention_seconds:
                    self._json(
                        400,
                        {"error": "window cannot exceed Collector retention"},
                    )
                    return
                self._json(200, store.snapshot(window_seconds=window_seconds))
                return
            self._json(404, {"error": "not found"})

    return Handler


def create_server(
    host,
    port,
    store,
    token=None,
    verify_source_ip=False,
    refresh_seconds=5.0,
):
    handler = make_handler(
        store,
        token=token,
        verify_source_ip=verify_source_ip,
        refresh_seconds=refresh_seconds,
    )
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def build_parser():
    parser = argparse.ArgumentParser(
        description="Receive and aggregate distributed NPU Agent samples"
    )
    parser.add_argument("--listen", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9108)
    parser.add_argument(
        "--config",
        type=Path,
        metavar="FILE",
        help="existing Proxy command or JSON config; derives Engine IP:Port endpoints",
    )
    parser.add_argument(
        "--expected-node-ip",
        action="append",
        default=[],
        help="allowed/expected Agent IP; repeat for all 8 nodes",
    )
    parser.add_argument(
        "--retention", type=duration_argument, default=3600.0, help="memory retention, default 1h"
    )
    parser.add_argument(
        "--stale-after", type=duration_argument, default=15.0, help="Agent stale threshold, default 15s"
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        help="refresh an npu-smi-style terminal dashboard while serving HTTP",
    )
    parser.add_argument(
        "--window", type=duration_argument, default=10.0, help="statistics window, default 10s"
    )
    parser.add_argument(
        "--refresh", type=duration_argument, default=5.0, help="dashboard refresh, default 5s"
    )
    parser.add_argument(
        "--token",
        default=None,
        help="shared token; prefer HAPPY_INFER_NPU_TOKEN environment variable",
    )
    parser.add_argument(
        "--verify-source-ip",
        action="store_true",
        help="require TCP source IP to equal payload node_ip",
    )
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if args.window > args.retention:
        parser.error("--window cannot exceed --retention")
    if args.refresh > args.window:
        parser.error("--refresh cannot exceed --window")
    try:
        expected_ips = [normalize_node_ip(value) for value in args.expected_node_ip]
    except ProtocolError as exc:
        parser.error(str(exc))
    engine_layout = {}
    if args.config:
        try:
            endpoints = parse_config_file(args.config)
            engine_layout = build_engine_layout(endpoints)
        except (OSError, ProtocolError, ValueError) as exc:
            parser.error(f"cannot load --config: {exc}")
        expected_ips = sorted(
            set(expected_ips) | set(engine_layout),
            key=ip_sort_key,
        )
    token = args.token or os.environ.get("HAPPY_INFER_NPU_TOKEN")
    store = ClusterStore(
        retention_seconds=args.retention,
        stale_after=args.stale_after,
        expected_ips=expected_ips,
        engine_layout=engine_layout,
    )
    server = create_server(
        args.listen,
        args.port,
        store,
        token=token,
        verify_source_ip=args.verify_source_ip,
        refresh_seconds=args.refresh,
    )
    print(
        f"Happy Infer distributed NPU Collector listening on http://{args.listen}:{args.port}",
        flush=True,
    )
    print("Dashboard: /  JSON: /api/v1/snapshot", flush=True)
    if args.watch:
        return run_watch_server(
            server,
            store,
            listen=args.listen,
            port=args.port,
            window_seconds=args.window,
            refresh_seconds=args.refresh,
        )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Collector...", flush=True)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
