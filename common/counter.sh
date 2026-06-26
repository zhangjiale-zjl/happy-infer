#!/bin/bash
# check_log.sh - 统计指定日志文件中的 "Failed to put/get key" 和 "200 OK" 次数
# 用法: ./check_log.sh <日志文件1> [日志文件2] ...

if [ $# -eq 0 ]; then
    echo "用法: $0 <日志文件路径> [日志文件路径2 ...]"
    echo "示例: $0 logs/mix_2026-06-22-02-58.log"
    echo "      $0 logs/mix_*.log        # 通配符会被shell展开为多个参数"
    exit 1
fi

# 定义要统计的字符串
PATTERNS=(
    "Failed to put key"
    "Failed to get key"
    "200 OK"
)

# 处理每个传入的文件
for LOG_FILE in "$@"; do
    if [ ! -f "$LOG_FILE" ]; then
        echo "警告: 文件 '$LOG_FILE' 不存在，跳过"
        echo
        continue
    fi

    echo "===== 统计文件: $LOG_FILE ====="
    for pat in "${PATTERNS[@]}"; do
        count=$(grep -c "$pat" "$LOG_FILE")
        printf "  %-20s : %d\n" "$pat" "$count"
    done
    echo
done