"""Shared protocol and npu-smi parsing for the distributed NPU monitor."""

import ipaddress
import math
import re
from collections import defaultdict


SCHEMA_VERSION = 1
MAX_PAYLOAD_BYTES = 1024 * 1024
ENGINE_PATTERN = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
NPU_ID_PATTERN = re.compile(r"\d{1,6}")


class ProtocolError(ValueError):
    """Raised when an Agent payload violates the wire protocol."""


def parse_duration(value):
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h)?\s*", str(value))
    if not match:
        raise ValueError(f"invalid duration: {value!r}")
    number = float(match.group(1))
    unit = match.group(2) or "s"
    seconds = number * {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}[unit]
    if seconds <= 0:
        raise ValueError("duration must be greater than zero")
    return seconds


def parse_engine_npu_map(value):
    engine, separator, cards_text = str(value).partition("=")
    engine = engine.strip()
    if not separator or not ENGINE_PATTERN.fullmatch(engine):
        raise ValueError("Engine/NPU mapping must look like Engine0=0,1")
    cards = []
    for raw_card in cards_text.split(","):
        card = raw_card.strip()
        if not NPU_ID_PATTERN.fullmatch(card):
            raise ValueError(f"invalid NPU ID {card!r}")
        if card not in cards:
            cards.append(card)
    if not cards:
        raise ValueError("an Engine must contain at least one NPU ID")
    return engine, tuple(cards)


def parse_npu_smi_info(text):
    """Return logical-device (Die) AICore loads from npu-smi output.

    Some multi-Die cards expose a global Device ID in addition to the
    physical NPU and per-card Chip IDs. Prefer that Device ID when it is
    present; otherwise retain the historical physical NPU ID behaviour.
    """
    device_loads = {}
    table_rows = []
    mode = None
    current_npu = None
    usage_npu = None
    has_device_column = False
    bus_pattern = re.compile(
        r"\b[0-9A-Fa-f]{4}:[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}\.[0-9A-Fa-f]\b"
    )

    for raw_line in str(text).splitlines():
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
        if mode != "device" or not cells or all(not cell for cell in cells):
            continue

        bus_index = next(
            (index for index, cell in enumerate(cells) if bus_pattern.search(cell)),
            None,
        )
        if bus_index is None:
            row_npu = re.match(r"(\d+)\b", cells[0])
            if row_npu:
                current_npu = row_npu.group(1)
            continue
        if current_npu is None or bus_index + 1 >= len(cells):
            continue
        load_match = re.match(r"\s*(\d+(?:\.\d+)?)\b", cells[bus_index + 1])
        if load_match:
            identifiers = re.findall(r"\d+", " ".join(cells[:bus_index]))
            chip_id = identifiers[-1] if identifiers else "0"
            device_id = chip_id if has_device_column else None
            table_rows.append(
                (current_npu, chip_id, device_id, float(load_match.group(1)))
            )

    if not table_rows:
        return device_loads

    if any(device_id is not None for _, _, device_id, _ in table_rows):
        return {
            (device_id if device_id is not None else npu_id): load
            for npu_id, _, device_id, load in table_rows
        }

    rows_per_npu = defaultdict(int)
    for npu_id, _, _, _ in table_rows:
        rows_per_npu[npu_id] += 1
    if any(count > 1 for count in rows_per_npu.values()):
        ordered_rows = sorted(
            enumerate(table_rows),
            key=lambda item: (
                int(item[1][0]),
                int(item[1][1]),
                item[0],
            ),
        )
        return {
            str(logical_id): row[3]
            for logical_id, (_, row) in enumerate(ordered_rows)
        }

    return {npu_id: load for npu_id, _, _, load in table_rows}


def normalize_node_ip(value):
    try:
        return str(ipaddress.ip_address(str(value).strip()))
    except ValueError as exc:
        raise ProtocolError(f"invalid node_ip: {value!r}") from exc


def _normalize_loads(value):
    if not isinstance(value, dict):
        raise ProtocolError("npu_loads must be an object")
    if len(value) > 128:
        raise ProtocolError("npu_loads contains too many devices")
    loads = {}
    for raw_card, raw_load in value.items():
        card = str(raw_card).strip()
        if not NPU_ID_PATTERN.fullmatch(card):
            raise ProtocolError(f"invalid NPU ID: {raw_card!r}")
        if isinstance(raw_load, bool):
            raise ProtocolError(f"invalid load for NPU {card}")
        try:
            load = float(raw_load)
        except (TypeError, ValueError) as exc:
            raise ProtocolError(f"invalid load for NPU {card}") from exc
        if not math.isfinite(load) or not 0.0 <= load <= 100.0:
            raise ProtocolError(f"NPU {card} load must be between 0 and 100")
        loads[card] = load
    return loads


def _normalize_mapping(value, loads, status):
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise ProtocolError("engine_npu_map must be an object")
    if status == "ok" and not value and loads:
        value = {"Engine0": sorted(loads, key=int)}

    mapping = {}
    card_owner = {}
    for raw_engine, raw_cards in value.items():
        engine = str(raw_engine).strip()
        if not ENGINE_PATTERN.fullmatch(engine):
            raise ProtocolError(f"invalid Engine ID: {raw_engine!r}")
        if not isinstance(raw_cards, (list, tuple)) or not raw_cards:
            raise ProtocolError(f"{engine} must map to at least one NPU")
        cards = []
        for raw_card in raw_cards:
            card = str(raw_card).strip()
            if not NPU_ID_PATTERN.fullmatch(card):
                raise ProtocolError(f"invalid NPU ID in {engine}: {raw_card!r}")
            if card in cards:
                continue
            previous = card_owner.get(card)
            if previous is not None:
                raise ProtocolError(
                    f"NPU {card} is mapped to both {previous} and {engine}"
                )
            card_owner[card] = engine
            cards.append(card)
        mapping[engine] = tuple(cards)
    return mapping


def _normalize_counter(value, name):
    if value is None:
        return None
    if isinstance(value, bool):
        raise ProtocolError(f"{name} must be a non-negative integer or null")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ProtocolError(f"{name} must be a non-negative integer or null") from exc
    if number < 0 or number != value:
        raise ProtocolError(f"{name} must be a non-negative integer or null")
    return number


def _normalize_counter_pair(value, name, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, dict):
        raise ProtocolError(f"{name} must be an object")
    pair = {
        "queries": _normalize_counter(value.get("queries"), f"{name}.queries"),
        "hits": _normalize_counter(value.get("hits"), f"{name}.hits"),
    }
    if pair["queries"] is None or pair["hits"] is None:
        raise ProtocolError(f"{name} must include queries and hits")
    return pair


def _normalize_request_queue(value, name):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ProtocolError(f"{name} must be an object or null")
    return {
        "waiting": _normalize_counter(value.get("waiting"), f"{name}.waiting"),
        "running": _normalize_counter(value.get("running"), f"{name}.running"),
    }


def _normalize_metric_counters(value, name):
    if not isinstance(value, dict):
        raise ProtocolError(f"{name} must be an object")
    prompt = value.get("prompt")
    if prompt is not None:
        if not isinstance(prompt, dict):
            raise ProtocolError(f"{name}.prompt must be an object or null")
        prompt = {
            "tokens": _normalize_counter(
                prompt.get("tokens"), f"{name}.prompt.tokens"
            ),
            "count": _normalize_counter(
                prompt.get("count"), f"{name}.prompt.count"
            ),
        }
    return {
        "prefix": _normalize_counter_pair(
            value.get("prefix", {}),
            f"{name}.prefix",
        ),
        "external": _normalize_counter_pair(
            value.get("external"),
            f"{name}.external",
            optional=True,
        ),
        "requests": _normalize_counter(value.get("requests"), f"{name}.requests"),
        "prompt": prompt,
        "queue": _normalize_request_queue(value.get("queue"), f"{name}.queue"),
    }


def _normalize_metrics(value):
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise ProtocolError("metrics must be an object keyed by port")
    if len(value) > 128:
        raise ProtocolError("metrics contains too many endpoints")
    metrics = {}
    for raw_port, raw_values in value.items():
        port = str(raw_port).strip()
        if not port.isdigit() or not 1 <= int(port) <= 65535:
            raise ProtocolError(f"invalid metrics port: {raw_port!r}")
        counters = _normalize_metric_counters(raw_values, f"metrics[{port}]")
        raw_metric_engines = raw_values.get("metric_engines", {})
        if raw_metric_engines is None:
            raw_metric_engines = {}
        if not isinstance(raw_metric_engines, dict):
            raise ProtocolError(f"metrics[{port}].metric_engines must be an object")
        if len(raw_metric_engines) > 128:
            raise ProtocolError(f"metrics[{port}].metric_engines contains too many Engines")

        metric_engines = {}
        for raw_engine_id, raw_engine_counters in raw_metric_engines.items():
            engine_id = str(raw_engine_id).strip()
            if not engine_id or len(engine_id) > 128:
                raise ProtocolError(
                    f"metrics[{port}].metric_engines has an invalid Engine ID"
                )
            if engine_id in metric_engines:
                raise ProtocolError(
                    f"metrics[{port}].metric_engines has duplicate Engine ID {engine_id!r}"
                )
            metric_engines[engine_id] = _normalize_metric_counters(
                raw_engine_counters,
                f"metrics[{port}].metric_engines[{engine_id}]",
            )
        counters["metric_engines"] = metric_engines
        metrics[port] = counters
    return metrics


def normalize_sample(payload):
    """Validate an Agent sample and return a normalized JSON-safe dictionary."""
    if not isinstance(payload, dict):
        raise ProtocolError("request body must be a JSON object")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise ProtocolError(f"schema_version must be {SCHEMA_VERSION}")

    node_ip = normalize_node_ip(payload.get("node_ip"))
    try:
        captured_at = float(payload.get("captured_at"))
    except (TypeError, ValueError) as exc:
        raise ProtocolError("captured_at must be a Unix timestamp") from exc
    if not math.isfinite(captured_at) or captured_at <= 0:
        raise ProtocolError("captured_at must be a positive Unix timestamp")

    sequence = payload.get("sequence", 0)
    if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
        raise ProtocolError("sequence must be a non-negative integer")

    status = payload.get("status", "ok")
    if status not in {"ok", "error"}:
        raise ProtocolError("status must be 'ok' or 'error'")
    loads = _normalize_loads(payload.get("npu_loads", {}))
    if status == "ok" and not loads:
        raise ProtocolError("an ok sample must include at least one NPU load")
    mapping = _normalize_mapping(payload.get("engine_npu_map"), loads, status)
    metrics = _normalize_metrics(payload.get("metrics"))

    error = str(payload.get("error") or "").strip()
    if len(error) > 500:
        error = error[:500]
    if status == "error" and not error:
        error = "NPU collection failed"
    metrics_error = str(payload.get("metrics_error") or "").strip()
    if len(metrics_error) > 1000:
        metrics_error = metrics_error[:1000]

    return {
        "schema_version": SCHEMA_VERSION,
        "node_ip": node_ip,
        "captured_at": captured_at,
        "sequence": sequence,
        "status": status,
        "npu_loads": loads,
        "engine_npu_map": {engine: list(cards) for engine, cards in mapping.items()},
        "metrics": metrics,
        "metrics_error": metrics_error,
        "error": error,
    }


def calculate_engine_loads(sample):
    values = {}
    for engine, cards in sample.get("engine_npu_map", {}).items():
        available = [
            sample.get("npu_loads", {}).get(str(card))
            for card in cards
            if sample.get("npu_loads", {}).get(str(card)) is not None
        ]
        if available:
            values[engine] = sum(available) / len(available)
    return values


def summarize_values(values):
    values = [float(value) for value in values if value is not None]
    if not values:
        return {"avg": None, "min": None, "max": None, "samples": 0}
    return {
        "avg": sum(values) / len(values),
        "min": min(values),
        "max": max(values),
        "samples": len(values),
    }
