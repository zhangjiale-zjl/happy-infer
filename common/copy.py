#!/usr/bin/env python3
"""
将整个文本文件内容重复复制 N 次，输出到新文件。
用法: python repeat_whole_file.py <输入文件> <输出文件> <重复次数>
示例: python repeat_whole_file.py input.txt output.txt 3
"""

import sys

def main():
    if len(sys.argv) != 4:
        print("用法: python repeat_whole_file.py <输入文件> <输出文件> <重复次数>")
        sys.exit(1)

    input_file = sys.argv[1]
    output_file = sys.argv[2]
    try:
        n = int(sys.argv[3])
        if n <= 0:
            raise ValueError
    except ValueError:
        print("错误：重复次数必须为正整数")
        sys.exit(1)

    try:
        with open(input_file, 'r', encoding='utf-8') as f:
            content = f.read()
    except FileNotFoundError:
        print(f"错误：找不到输入文件 {input_file}")
        sys.exit(1)
    except Exception as e:
        print(f"读取文件时出错：{e}")
        sys.exit(1)

    # 重复整个内容 N 次
    repeated_content = content * n

    try:
        with open(output_file, 'w', encoding='utf-8') as f:
            f.write(repeated_content)
    except Exception as e:
        print(f"写入文件时出错：{e}")
        sys.exit(1)

    print(f"成功将文件内容整体重复 {n} 次，输出到 {output_file}")

if __name__ == "__main__":
    main()
