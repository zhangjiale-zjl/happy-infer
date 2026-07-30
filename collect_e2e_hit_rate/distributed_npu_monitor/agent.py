#!/usr/bin/env python3
"""Lightweight node Agent that pushes AICore load to the master Collector."""

import argparse
import json
import os
import random
import socket
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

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

def make_sample(node_ip, sequence, mapping, loads=None, error=None):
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
        "error": str(error or ""),
    }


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
    except URLError as exc:
        raise RuntimeError(f"cannot reach Collector: {exc.reason}") from exc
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
        description="Push local Ascend AI Core load to a master Collector"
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
    sequence = 0
    if not args.once:
        jitter = args.interval if args.jitter is None else args.jitter
        if jitter > 0:
            time.sleep(random.uniform(0.0, jitter))

    while True:
        started = time.monotonic()
        try:
            loads = collect_npu_loads(args.npu_smi_bin, args.npu_smi_timeout)
            sample = make_sample(node_ip, sequence, mapping, loads=loads)
            collection_error = None
        except RuntimeError as exc:
            collection_error = str(exc)
            sample = make_sample(node_ip, sequence, mapping, error=collection_error)

        try:
            post_sample(args.server, sample, token=token, timeout=args.request_timeout)
            if collection_error:
                log(f"pushed collection error: {collection_error}")
            else:
                card_text = ", ".join(
                    f"NPU{card}={load:.1f}%"
                    for card, load in sorted(
                        loads.items(), key=lambda item: int(item[0])
                    )
                )
                log(f"sample {sequence} accepted: {card_text}")
        except RuntimeError as exc:
            log(str(exc))
            if args.once:
                return 1

        sequence += 1
        if args.once:
            return 0 if collection_error is None else 2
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