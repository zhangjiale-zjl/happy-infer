#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import json
import os
import random
import re
import sys
import time
from typing import List, Tuple

ALLOWED_RE = re.compile(r'^[A-Za-z0-9 ]+$')

def log_step(step: int, message: str):
    print(f"[step{step}] {message}", file=sys.stderr, flush=True)


def print_progress(label: str, current: int, total: int, started_at: float, unit: str = "item"):
    total = max(1, int(total))
    current = min(max(0, int(current)), total)
    ratio = current / total
    width = 28
    filled = int(width * ratio)
    elapsed = time.time() - started_at
    rate = current / elapsed if elapsed > 0 else 0
    eta = (total - current) / rate if rate > 0 and current < total else 0
    bar = "#" * filled + "-" * (width - filled)
    print(
        f"\r[{label}] |{bar}| {current}/{total} {ratio * 100:.1f}% "
        f"耗时={elapsed:.1f}s 剩余={eta:.1f}s 速度={rate:.2f} {unit}/s",
        end="",
        file=sys.stderr,
        flush=True,
    )
    if current >= total:
        print(file=sys.stderr, flush=True)
# ------------------------- 工具函数（不抛异常，内部自愈） -------------------------

def ensure_dir(path: str):
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        # 极端情况下（权限/文件名冲突），退化到当前目录
        pass

def decode_ids(tokenizer, ids: List[int]) -> str:
    try:
        return tokenizer.decode(ids, clean_up_tokenization_spaces=False)
    except Exception:
        return ""

def encode_ids(tokenizer, text: str) -> List[int]:
    try:
        return tokenizer.encode(text, add_special_tokens=False)
    except Exception:
        return []

def encode_len(tokenizer, text: str) -> int:
    return len(encode_ids(tokenizer, text))

def model_name_from_path(path: str) -> str:
    return os.path.basename(os.path.normpath(path)) or "model"

def load_tokenizer(tokenizer_dir: str):
    errors = []
    auto_tokenizer_cls = None
    try:
        from transformers import AutoTokenizer
    except Exception as exc:
        errors.append(f"transformers import: {type(exc).__name__}: {exc}")
    else:
        auto_tokenizer_cls = AutoTokenizer
        try:
            return AutoTokenizer.from_pretrained(
                tokenizer_dir,
                use_fast=True,
                trust_remote_code=True,
            )
        except Exception as exc:
            errors.append(f"AutoTokenizer(use_fast=True): {type(exc).__name__}: {exc}")

    # A self-contained tokenizer.json can be loaded without the Transformers
    # release knowing the model family that produced it. The serialized backend
    # preserves the model's normalizer, pre-tokenizer, vocabulary, and decoder.
    try:
        try:
            from transformers import TokenizersBackend
        except ImportError:
            from transformers import PreTrainedTokenizerFast as TokenizersBackend
        return TokenizersBackend.from_pretrained(
            tokenizer_dir,
            trust_remote_code=True,
        )
    except Exception as exc:
        errors.append(f"TokenizersBackend: {type(exc).__name__}: {exc}")

    # Preserve support for legacy models that only provide a slow tokenizer.
    if auto_tokenizer_cls is not None:
        try:
            return auto_tokenizer_cls.from_pretrained(
                tokenizer_dir,
                use_fast=False,
                trust_remote_code=True,
            )
        except Exception as exc:
            errors.append(f"AutoTokenizer(use_fast=False): {type(exc).__name__}: {exc}")

    raise RuntimeError(
        "Failed to load tokenizer with Transformers AutoTokenizer or TokenizersBackend. "
        "Install/fix transformers and tokenizer dependencies, or pass a tokenizer directory "
        "containing a usable tokenizer.json.\n"
        + "\n".join(errors)
    )

def is_allowed_text(s: str) -> bool:
    if not s:
        return False
    if any(c in s for c in ("\n", "\r", "\t")):
        return False
    return ALLOWED_RE.fullmatch(s) is not None

def filter_allowed(s: str) -> str:
    # 尽量保持原状，仅过滤非法字符（注意：过滤会影响 re-encode 长度，后续再调节）
    s2 = "".join(ch for ch in s if (ch.isalnum() or ch == " "))
    # 去除换行等
    s2 = s2.replace("\n", " ").replace("\r", " ").replace("\t", " ")
    return s2

def build_safe_token_pools(tokenizer) -> Tuple[List[int], List[int], int]:
    """
    返回：nospace_ids, space_ids, filler_id
    - 优先从 vocab 里筛选“安全 token”（解码仅含 A-Za-z0-9 空格，且不含特殊/换行）
    - 若不足，退化用 encode(" a") / encode(" 0") 等得到的最后一个 token 作为“空格型”填充
    - filler_id：至少保证有一个稳定可追加的 token（一般是以空格开头的安全 token）
    """
    nospace_ids, space_ids = [], []
    special_ids = set(getattr(tokenizer, "all_special_ids", []) or [])
    vocab_size = getattr(tokenizer, "vocab_size", 0) or 0

    # 1) 扫描词表
    scan_started = time.time()
    print_progress("扫描词表", 0, vocab_size, scan_started, "token")
    for tid in range(vocab_size):
        if tid + 1 == vocab_size or (tid + 1) % 5000 == 0:
            print_progress("扫描词表", tid + 1, vocab_size, scan_started, "token")
        if tid in special_ids:
            continue
        piece = decode_ids(tokenizer, [tid])
        if not piece:
            continue
        # 严格字符集
        if not is_allowed_text(piece):
            continue
        if piece.startswith(" "):
            space_ids.append(tid)
        else:
            nospace_ids.append(tid)

    # 2) 至少构造一个 filler_id
    filler_id = None
    if space_ids:
        filler_id = space_ids[0]
    else:
        # 尝试从常见文本取最后一个 token
        for cand in [" 0", " 1", " a", " A", " B", " 2"]:
            ids = encode_ids(tokenizer, cand)
            if ids:
                t = ids[-1]
                if t not in special_ids:
                    filler_id = t
                    break
        # 最差情况：从非空格候选里取一个
        if filler_id is None and nospace_ids:
            filler_id = nospace_ids[0]

    # 3) 若 pools 太少，尽量补齐（不抛异常，只尽力而为）
    def try_add_space_like(chs: List[str]):
        for ch in chs:
            ids = encode_ids(tokenizer, ch)
            if not ids:
                continue
            t = ids[-1]
            dec = decode_ids(tokenizer, [t])
            if is_allowed_text(dec):
                space_ids.append(t)
                if len(space_ids) >= 3:
                    return

    def try_add_nospace_like(chs: List[str]):
        for ch in chs:
            ids = encode_ids(tokenizer, ch)
            if not ids:
                continue
            t = ids[-1]
            dec = decode_ids(tokenizer, [t])
            if is_allowed_text(dec) and not dec.startswith(" "):
                nospace_ids.append(t)
                if len(nospace_ids) >= 2:
                    return

    if len(space_ids) < 3:
        try_add_space_like([" 0", " 1", " a", " b", " A", " B", " 2", " 3", " X", " Z"])
    if len(nospace_ids) < 2:
        try_add_nospace_like(["a", "b", "A", "B", "Z", "X", "0", "1", "2"])

    # 兜底：若仍为空，至少保证有1个 id 可用（极少发生）
    if not space_ids and filler_id is not None:
        space_ids.append(filler_id)
    if not nospace_ids and filler_id is not None:
        nospace_ids.append(filler_id)

    # 再兜底：如果 filler_id 仍为空，强制设为 vocab 的第一个非特殊 id
    if filler_id is None:
        for tid in range(vocab_size):
            if tid in special_ids:
                continue
            filler_id = tid
            break

    for pos, tid in enumerate(space_ids):
        piece = decode_ids(tokenizer, [tid])
        if piece.startswith(" ") and len(encode_ids(tokenizer, piece * 16)) == 16:
            if pos:
                space_ids.insert(0, space_ids.pop(pos))
            filler_id = space_ids[0]
            break
    return nospace_ids, space_ids, (filler_id if filler_id is not None else 0)

def fix_to_target_token_len_by_ids(tokenizer, ids: List[int], target_len: int,
                                   add_token_id: int) -> List[int]:
    """
    通过“增删 token id”控制 re-encode 长度 == target_len。
    - 解码 -> 重新 encode 得到实际长度，与目标不符则：
        * 若不足：在尾部 append add_token_id
        * 若超出：在尾部 pop 一个 id
    - 循环至稳定。全程不抛异常。
    """
    ids = list(ids)
    for _ in range(4096):  # 上限迭代，足够保守
        text = decode_ids(tokenizer, ids)
        if not is_allowed_text(text):
            text = filter_allowed(text)
        encoded = encode_ids(tokenizer, text)
        cur_len = len(encoded)
        if cur_len == target_len:
            return encoded  # 返回 re-encode 后的 ids（确保一致）
        if cur_len < target_len:
            ids.extend([add_token_id] * (target_len - cur_len))
        else:
            if ids:
                del ids[max(0, len(ids) - (cur_len - target_len)):]
            else:
                # 空则先加再调
                ids.append(add_token_id)
    # 到此仍未达成，使用“直接构造”兜底：重复追加 add_token_id，再截断
    if not ids:
        ids = [add_token_id]
    while len(ids) < target_len:
        ids.append(add_token_id)
    ids = ids[:target_len]
    # 最终再走一遍 decode/encode，尽力贴近目标
    text = decode_ids(tokenizer, ids)
    text = filter_allowed(text)
    final_ids = encode_ids(tokenizer, text)
    # 若仍不等，简单按差额增删（再来一次有限步）
    for _ in range(256):
        if len(final_ids) == target_len:
            break
        if len(final_ids) < target_len:
            final_ids.append(add_token_id)
        else:
            final_ids.pop()
    return final_ids

def make_prefix_ids(tokenizer, nospace_ids: List[int], space_ids: List[int],
                    base_len: int, rng: random.Random, filler_id: int) -> List[int]:
    """
    生成长度为 base_len 的“公共前缀” ids：
    - 尝试：首个取 nospace，后续取 space，保证可读且 re-encode 稳定
    - 若不稳定，使用 fix_to_target_token_len_by_ids 调整
    """
    ids = []
    first = (nospace_ids[0] if nospace_ids else filler_id)
    ids.append(first)
    for _ in range(max(0, base_len - 1)):
        ids.append(space_ids[rng.randrange(len(space_ids))] if space_ids else filler_id)
    ids = fix_to_target_token_len_by_ids(tokenizer, ids, base_len,
                                         add_token_id=(space_ids[0] if space_ids else filler_id))
    return ids

def idx_to_bit_ids(idx: int, bits: int, bit0_id: int, bit1_id: int) -> List[int]:
    s = format(idx, f"0{bits}b")
    return [bit0_id if ch == "0" else bit1_id for ch in s]


def prefix_index_for_group(group_index: int, num_diff_prefix: int, sequential: bool) -> int:
    offset = group_index % num_diff_prefix
    if sequential:
        return offset
    return offset if (group_index // num_diff_prefix) % 2 == 0 else num_diff_prefix - 1 - offset

def format_jsonl_line(prompt: str, gen_type: str) -> str:
    if gen_type == "vllm_bench":
        return json.dumps({"prompt": prompt}, ensure_ascii=True)
    if gen_type == "ais_bench":
        return json.dumps({"question": prompt, "answer": ""}, ensure_ascii=True)
    raise ValueError(f"unsupported gen_type: {gen_type}")


def build_data_line(tokenizer, cur_ids: List[int], tokens: int,
                    space_ids: List[int], filler_id: int,
                    gen_type: str = "ais_bench") -> str:
    final_ids = fix_to_target_token_len_by_ids(
        tokenizer, cur_ids, tokens,
        add_token_id=(space_ids[0] if space_ids else filler_id)
    )
    q = decode_ids(tokenizer, final_ids)
    if not is_allowed_text(q):
        q = filter_allowed(q)
    return format_jsonl_line(q, gen_type)

def build_data_lines(tokenizer, prefix_pool: List[List[int]], num_diff_prefix: int,
                     group_size: int, num_prompts: int, bits: int, bit0_id: int,
                     bit1_id: int, tokens: int, space_ids: List[int],
                     filler_id: int, seed: int = 0, workers: int = 1,
                     rng=None, sequential: bool = False, gen_type: str = "ais_bench"):
    total_rows = int(num_prompts)
    workers = max(1, int(workers))
    rng = rng if rng is not None else random.Random(int(seed))
    base_len_cache = {}

    def row_ids(row_index: int) -> List[int]:
        j = row_index // group_size
        i = row_index % group_size
        bit_ids = idx_to_bit_ids(i, bits=bits, bit0_id=bit0_id, bit1_id=bit1_id)
        prefix_idx = prefix_index_for_group(j, num_diff_prefix, sequential)
        cur_ids = list(prefix_pool[prefix_idx]) + bit_ids

        cache_key = (prefix_idx, i)
        base_len = base_len_cache.get(cache_key)
        if base_len is None:
            base_len = len(encode_ids(tokenizer, decode_ids(tokenizer, cur_ids)))
            base_len_cache[cache_key] = base_len
        remain = max(0, tokens - base_len)
        for _ in range(remain):
            cur_ids.append(space_ids[rng.randrange(len(space_ids))] if space_ids else filler_id)
        return cur_ids

    def make(cur_ids: List[int]) -> str:
        return build_data_line(tokenizer, cur_ids, tokens, space_ids, filler_id, gen_type=gen_type)

    if workers == 1:
        for row_index in range(total_rows):
            yield make(row_ids(row_index))
        return

    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = deque()
        row_iter = iter(range(total_rows))

        def submit_next() -> bool:
            try:
                row_index = next(row_iter)
            except StopIteration:
                return False
            pending.append(pool.submit(make, row_ids(row_index)))
            return True

        for _ in range(workers * 2):
            if not submit_next():
                break

        while pending:
            yield pending.popleft().result()
            submit_next()
# ------------------------- 主流程 -------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Generate prefix-cache JSONL data with reusable prefixes.",
        formatter_class=argparse.RawTextHelpFormatter,
        epilog=(
            "example:\n"
            "  python prefix_cache_generation.py --tokenizer-dir /models/GLM-5.1-w4a8/ "
            "--num_prompts 400 --tokens 100000 "
            "--num_diff_prefix 80 --fraction 95\n"
            "  python prefix_cache_generation.py --tokenizer-dir /models/GLM-5.1-w4a8/ "
            "--num_prompts 400 --tokens 100000 "
            "--num_diff_prefix 80 --fraction 95 --seq\n"
            "  python prefix_cache_generation.py --tokenizer-dir /models/GLM-5.1-w4a8/ "
            "--num_prompts 400 --tokens 100000 "
            "--num_diff_prefix 80 --fraction 95 --gen_type vllm_bench\n\n"
            "output:\n"
            "  default: <model-name>/<tokens>_<seed>_dataset_np<num_diff_prefix>_prompts<num_prompts>/\n"
            "  --seq:   <model-name>/<tokens>_<seed>_dataset_np<num_diff_prefix>_prompts<num_prompts>_sequential/\n"
            "  vllm_bench files add suffix: *_prefix_vllm_bench.jsonl"
        ),
    )
    parser.add_argument(
        "--tokenizer-dir",
        type=str,
        required=True,
        help="model or tokenizer directory understood by Transformers",
    )
    parser.add_argument("--seed", type=int, default=202508167)
    parser.add_argument("--tokens", type=int, default=3500)
    parser.add_argument("--num_diff_prefix", type=int, default=10)
    parser.add_argument("--group_size", type=int, default=1)
    parser.add_argument("--num_prompts", type=int, default=None)
    parser.add_argument("--num_groups", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--fraction", type=int, default=50)
    parser.add_argument("--workers", type=int, default=min(32, os.cpu_count() or 1))
    parser.add_argument("--gen_type", choices=("ais_bench", "vllm_bench"), default="ais_bench", help="output JSONL format")
    parser.add_argument("--sequential", "--seq", action="store_true", help="sequential generate style ABCABC; default style is ABCCBA")
    args = parser.parse_args()

    tokens = int(args.tokens)
    rng = random.Random(int(args.seed))
    num_diff_prefix = int(args.num_diff_prefix)
    group_size = int(args.group_size)
    if args.num_prompts is not None:
        num_prompts = int(args.num_prompts)
    elif args.num_groups is not None:
        num_prompts = int(args.num_groups) * group_size
    else:
        num_prompts = 200
    workers = max(1, int(args.workers))

    log_step(
        1,
        f"参数: tokens={tokens}, seed={args.seed}, fraction={args.fraction}, "
        f"num_diff_prefix={num_diff_prefix}, group_size={group_size}, "
        f"num_prompts={num_prompts}, workers={workers}, gen_type={args.gen_type}, sequential={args.sequential}"
    )

    log_step(2, f"加载 tokenizer: {args.tokenizer_dir}")
    tokenizer = load_tokenizer(args.tokenizer_dir)
    log_step(3, "tokenizer 加载完成")

    log_step(4, "构建安全 token 池")
    nospace_ids, space_ids, filler_id = build_safe_token_pools(tokenizer)
    log_step(
        5,
        f"安全 token 池完成: nospace={len(nospace_ids)}, "
        f"space={len(space_ids)}, filler_id={filler_id}"
    )

    # bit0 / bit1: choose two safe token ids when possible.
    bit0_id = (space_ids[0] if len(space_ids) >= 1 else filler_id)
    bit1_id = (space_ids[1] if len(space_ids) >= 2 else (nospace_ids[0] if nospace_ids else filler_id))
    if bit1_id == bit0_id:
        pool = (space_ids + nospace_ids) or [filler_id]
        for t in pool:
            if t != bit0_id:
                bit1_id = t
                break

    fraction = int(args.fraction)
    base_len = max(1, tokens * fraction // 100)
    max_extra = 16
    bits = max(1, min(max_extra, max(1, tokens - base_len)))

    dataset_dir = f"{tokens}_{args.seed}_dataset_np{num_diff_prefix}_prompts{num_prompts}"
    if args.sequential:
        dataset_dir += "_sequential"
    out_dir = os.path.join(model_name_from_path(args.tokenizer_dir), dataset_dir)
    ensure_dir(out_dir)
    file_suffix = "_vllm_bench" if args.gen_type == "vllm_bench" else ""
    prefix_path = os.path.join(out_dir, f"{tokens}_{args.seed}_bs1_{fraction}_prefix{file_suffix}.jsonl")
    data_path = os.path.join(out_dir, f"{tokens}_{args.seed}_bs{num_prompts}_{fraction}_prefix{file_suffix}.jsonl")
    log_step(6, f"输出目录: {out_dir}")
    log_step(7, f"前缀文件: {prefix_path}")
    log_step(8, f"数据文件: {data_path}")

    prefix_pool = []
    log_step(9, f"生成 {num_diff_prefix} 个可复用前缀，prefix_len={base_len}, suffix_marker_len={bits}")
    prefix_started = time.time()
    print_progress("生成前缀", 0, num_diff_prefix, prefix_started, "prefix")

    for prefix_index in range(num_diff_prefix):
        prefix_ids = make_prefix_ids(tokenizer, nospace_ids, space_ids, base_len, rng, filler_id)

        try:
            prefix_ids_fixed = prefix_ids
            prefix_text = decode_ids(tokenizer, prefix_ids_fixed)
            if not is_allowed_text(prefix_text):
                prefix_text = filter_allowed(prefix_text)
                prefix_ids_fixed = fix_to_target_token_len_by_ids(
                    tokenizer, encode_ids(tokenizer, prefix_text), base_len,
                    add_token_id=(space_ids[0] if space_ids else filler_id)
                )
                prefix_text = decode_ids(tokenizer, prefix_ids_fixed)
            with open(prefix_path, "a", encoding="utf-8") as f:
                f.write(format_jsonl_line(prefix_text, args.gen_type))
                f.write("\n")
        except Exception:
            seed_text = " ".join(f"A{i % 10}" for i in range(max(1, base_len)))
            prefix_ids_fixed = fix_to_target_token_len_by_ids(
                tokenizer, encode_ids(tokenizer, seed_text), base_len,
                add_token_id=(space_ids[0] if space_ids else filler_id)
            )
            prefix_text = decode_ids(tokenizer, prefix_ids_fixed)
            with open(prefix_path, "a", encoding="utf-8") as f:
                f.write(format_jsonl_line(prefix_text, args.gen_type))
                f.write("\n")

        prefix_pool.append(prefix_ids_fixed)
        print_progress("生成前缀", prefix_index + 1, num_diff_prefix, prefix_started, "prefix")

    total_rows = int(num_prompts)
    log_step(10, f"生成 {total_rows} 条数据")
    rows_started = time.time()
    print_progress("生成数据", 0, total_rows, rows_started, "row")

    # Generate rows in order; workers only parallelize per-row token work.
    with open(data_path, "a", encoding="utf-8") as f:
        for row_index, line in enumerate(build_data_lines(
            tokenizer=tokenizer,
            prefix_pool=prefix_pool,
            num_diff_prefix=num_diff_prefix,
            group_size=group_size,
            num_prompts=num_prompts,
            bits=bits,
            bit0_id=bit0_id,
            bit1_id=bit1_id,
            tokens=tokens,
            space_ids=space_ids,
            filler_id=filler_id,
            workers=workers,
            rng=rng,
            sequential=args.sequential,
            gen_type=args.gen_type,
        ), 1):
            f.write(line)
            f.write("\n")
            print_progress("生成数据", row_index, total_rows, rows_started, "row")

    log_step(11, "生成完成")
    print(f"[完成] 数据集已生成:\n  - {prefix_path}  ({num_diff_prefix} 行)\n  - {data_path}    ({total_rows} 行)")
    print(f"[信息] tokens={tokens}, seed={args.seed}, prefix_len={base_len}, suffix_marker_len={bits}, fraction={fraction}")
if __name__ == "__main__":
    main()
