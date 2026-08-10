# 多机 NPU 监控最小启动示例

本示例使用默认实时看板与默认 Master 配置，仅传入需要变化的参数。

假设：

- 主节点 IP：`10.10.0.10`
- Master 默认端口：`9108`
- Proxy 配置文件：`proxy-3p1d.sh`
- 所有计算节点都能访问 `10.10.0.10:9108/TCP`

## 采样功能与统计范围

将主节点上的 `collect_e2e_hit_rate.py` 视为一个采样会话：启动它后，脚本周期性读取 metrics counter，并计算指定时间段内的命中率。

1. **开始采样**：进程启动后的第一个成功 metrics 快照作为采样起点。
2. **窗口采样**：`--window 30s` 表示看板每次刷新时都展示“最近约 30 秒”的滚动命中率；默认每 `5s` 刷新一次。
3. **结束采样**：按 `Ctrl+C` 结束会话，输出从第一个成功快照到最后一个成功快照之间的总体命中率。

会话总体命中率按该区间内的 counter 增量计算，即“区间总命中 token / 区间 Valid Tokens”，不是把每次刷新显示的百分比做简单平均。

若要采样某一段压测或业务流量，推荐先启动所有 Agent，再在过程开始前启动主节点采样进程，并在过程结束后按 `Ctrl+C`。采样边界由主节点采样进程定义；Agent 负责提前就绪并上报 NPU 数据。

## 1. 每个计算节点：先启动 Agent

在每个承载 Engine 的节点启动一个 Agent，将唯一需要指定的主节点地址传入：

```bash
python collect_e2e_hit_rate/distributed_npu_agent.py --server http://10.10.0.10:9108
```

Master 尚未启动时，Agent 会记录连接失败并按采样周期继续重试；这属于正常等待状态。Master 启动后，Agent 会自动获取本机对应的 Engine 配置并开始成功上报。不要在此场景使用 `--once`，因为它只尝试一次。

若节点有多个网卡，自动识别到的 IP 不在 Proxy 配置内时，才额外指定该节点自身 IP：

```bash
python collect_e2e_hit_rate/distributed_npu_agent.py \
  --server http://10.10.0.10:9108 \
  --node-ip 10.10.0.11
```

## 2. 主节点：启动 Master 并开始采样

在主节点启动默认看板和 NPU Master。窗口调整为 30 秒；刷新周期仍使用默认的 5 秒。

```bash
python collect_e2e_hit_rate/collect_e2e_hit_rate.py --config proxy-3p1d.sh --npu-master --window 30s
```

该命令未重复指定以下默认值：

- 终端实时看板已默认开启；
- Master 监听 `0.0.0.0:9108`；
- 主节点直接读取 `proxy-3p1d.sh` 中各 Engine 的 cache metrics；
- 刷新周期为 `5s`；
- HTML 报告默认关闭。

主节点进程获得第一个成功 metrics 快照时，当前会话正式开始计入命中率；之后 Agent 的 NPU 上报会自动显示在同一看板中。

## 必要条件

- `proxy-3p1d.sh` 的 `--prefiller-hosts/--prefiller-ports` 必须包含每个计算节点的 Engine endpoint。
- 所有 Agent 到主节点的 `9108/TCP` 必须连通。
- 如果主节点自身也承载 Engine，主节点同样需要启动一个 Agent。

如需保留过程数据和 HTML，再在主节点命令追加 `--html-report`。
