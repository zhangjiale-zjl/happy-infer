#!/bin/bash
# 用法：./clean_partitions.sh /dev/nvme2n1

# 检查是否提供了磁盘参数
if [ $# -eq 0 ]; then
    echo "错误：请指定磁盘设备，例如："
    echo "  $0 /dev/nvme2n1"
    exit 1
fi

DISK="$1"

# 检查磁盘是否存在
if [ ! -b "$DISK" ]; then
    echo "错误：设备 $DISK 不存在或不是块设备。"
    exit 1
fi

# 列出该磁盘的所有分区（匹配如 /dev/nvme2n1p1, /dev/nvme2n1p2 ...）
PARTITIONS=$(ls ${DISK}p* 2>/dev/null | grep -E "${DISK}p[0-9]+$")

if [ -z "$PARTITIONS" ]; then
    echo "错误：未找到任何分区，请检查磁盘名称是否正确。"
    exit 1
fi

echo "即将对以下分区执行 dd 清零（前 8MB）："
echo "$PARTITIONS"
echo ""
read -p "确认执行？(输入 y 继续): " -n 1 -r
echo
if [[ ! $REPLY =~ ^[Yy]$ ]]; then
    echo "已取消。"
    exit 0
fi

# 依次处理每个分区
for part in $PARTITIONS; do
    echo "正在清理 $part ..."
    umount "$part" 2>/dev/null
    dd bs=8k count=1024 if=/dev/zero of="$part" status=progress
    echo "$part 完成。"
    echo "---"
done

echo "所有分区清理完毕。"
