#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
计算缓存池命中率相关的请求总数和复用间隔，生成 prefix_cache_generation.py 调用命令。

示例用法:
    # 使用默认参数
    python script.py

    # 自定义参数
    python script.py -t 81000 -l 32000 -p 0.9 -r 0.2 -c 4

    # 生成的示例命令（打印输出）:
    python prefix_cache_generation.py --tokenizer-dir /data/atb_testdata/weights/DeepSeek-R1_w8a8/ --group_size 1 --num_groups 45 --tokens 32000 --num_diff_prefix 9 --fraction 90
"""

import argparse
import math
import sys

def format_float(value: float) -> str:
    """保留两位小数，去除末尾的0和可能的小数点"""
    return f"{value:.2f}".rstrip('0').rstrip('.')

def main():
    example_text = """示例:
    %(prog)s                              # 使用默认参数
    %(prog)s -t 100000 -l 32768 -p 0.85 -r 0.25 -c 5
    %(prog)s --tokens-in-pool 81000 --req-len 32000 --req-prefix-rate 0.9 --target-hit-rate 0.2 --repeat-count 4

生成的命令示例（根据参数动态计算）会直接打印在终端。
    """

    parser = argparse.ArgumentParser(
        description="计算缓存池命中率相关的请求总数和复用间隔，要求 req_count 能被 req_interval 整除（即 req_count 是 (repeat_count+1) 的倍数）。",
        epilog=example_text,
        formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--tokens-in-pool", "-t", type=int, default=81000,
                        help="缓存池中能放下的 token 总数 (默认: 81000)")
    parser.add_argument("--req-len", "-l", type=int, default=32000,
                        help="单个请求的序列长度 (token 数, 默认: 32000)")
    parser.add_argument("--req-prefix-rate", "-p", type=float, default=0.9,
                        help="请求复用前缀的比例 (默认: 0.9)")
    parser.add_argument("--target-hit-rate", "-r", type=float, default=0.2,
                        help="目标命中率 (默认: 0.2)")
    parser.add_argument("--repeat-count", "-c", type=int, default=1,
                        help="重复次数 (默认: 1)")

    args = parser.parse_args()

    if args.tokens_in_pool <= 0 or args.req_len <= 0:
        sys.exit("错误：tokens-in-pool 和 req-len 必须为正整数")
    if not (0 < args.req_prefix_rate <= 1):
        sys.exit("错误：req-prefix-rate 应在 (0,1] 范围内")
    if not (0 < args.target_hit_rate < 1):
        sys.exit("错误：target-hit-rate 应在 (0,1) 范围内")
    if args.repeat_count < 0:
        sys.exit("错误：repeat-count 必须 >= 0")

    numerator = args.tokens_in_pool * args.req_prefix_rate * args.repeat_count
    denominator = args.target_hit_rate * args.req_len
    req_count_raw = numerator / denominator
    req_count_floor = math.floor(req_count_raw)

    step = args.repeat_count + 1
    req_count = (req_count_floor // step) * step

    if req_count < step:
        sys.exit(f"错误：请求总数调整后为 {req_count}，小于 (repeat_count+1)={step}，无法满足整除条件。请增大 tokens-in-pool 或降低 target-hit-rate。")

    req_interval = req_count // step

    req_prefix_rate_str = format_float(args.req_prefix_rate)

    print(f"序列长度: {args.req_len}")
    print(f"请求总数: {req_count}")
    print(f"复用间隔: {req_interval}")
    print(f"复用前缀比例: {req_prefix_rate_str}")

    fraction_percent = int(args.req_prefix_rate * 100)

    print(f"\n数据集生成示例:\n"
          f"python prefix_cache_generation.py "
          f"--tokenizer-dir $MODEL_PATH "
          f"--group_size 1 "
          f"--num_groups {req_count} "
          f"--tokens {args.req_len} "
          f"--num_diff_prefix {req_interval} "
          f"--fraction {fraction_percent}")

if __name__ == "__main__":
    main()
