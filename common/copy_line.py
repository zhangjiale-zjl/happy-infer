#!/usr/bin/env python3
"""
将文件中每一行复制一次，行数翻倍。

输入文件内容：
A
B
C

输出文件内容：
A
A
B
B
C
C
"""

import sys
from pathlib import Path


def main():
    if len(sys.argv) < 2:
        print("用法: python duplicate_lines.py <输入文件> [输出文件]")
        print("若不指定输出文件，则直接覆盖原文件。")
        sys.exit(1)

    input_path = Path(sys.argv[1])
    if not input_path.is_file():
        print(f"错误：文件 {input_path} 不存在。")
        sys.exit(1)

    output_path = Path(sys.argv[2]) if len(sys.argv) > 2 else input_path

    # 读取所有行
    with open(input_path, 'r', encoding='utf-8') as f:
        lines = f.readlines()

    # 复制每一行
    new_lines = []
    for line in lines:
        new_lines.append(line)
        new_lines.append(line)   # 复制一次

    # 写入输出文件
    with open(output_path, 'w', encoding='utf-8') as f:
        f.writelines(new_lines)

    print(f"处理完成！原文件行数: {len(lines)}，新文件行数: {len(new_lines)}")
    if output_path == input_path:
        print("已覆盖原文件。")


if __name__ == "__main__":
    main()
