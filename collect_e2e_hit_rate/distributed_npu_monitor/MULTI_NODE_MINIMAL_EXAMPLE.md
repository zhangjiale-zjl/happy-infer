# 多机 NPU 监控最小启动示例

本示例使用默认实时看板与默认 Master 配置，仅传入需要变化的参数。

假设：

- 主节点 IP：`10.10.0.10`
- Master 默认端口：`9108`
- Proxy 配置文件：`proxy-3p1d.sh`
- 所有计算节点都能访问 `10.10.0.10:9108/TCP`

## 1. 主节点

在主节点启动默认看板和 NPU Master。窗口调整为 30 秒；刷新周期仍使用默认的 5 秒。

```bash
python collect_e2e_hit_rate/collect_e2e_hit_rate.py --config proxy-3p1d.sh --npu-master --window 30s
```

该命令未重复指定以下默认值：

- 终端实时看板已默认开启；
- Master 监听 `0.0.0.0:9108`；
- `metrics_source=master`，即主节点直接读取 `proxy-3p1d.sh` 中各 Engine 的 cache metrics；
- 刷新周期为 `5s`；
- HTML 报告默认关闭。

## 2. 每个计算节点

在每个承载 Engine 的节点启动一个 Agent，将唯一需要指定的主节点地址传入：

```bash
python collect_e2e_hit_rate/distributed_npu_agent.py --server http://10.10.0.10:9108
```

Agent 自动识别本机 IP，并向 Master 获取该 IP 在 `proxy-3p1d.sh` 中对应的 Engine 端口，然后采集本机 `npu-smi info` 的 AICore 计算负载并上报。

若节点有多个网卡，自动识别到的 IP 不在 Proxy 配置内时，才额外指定该节点自身 IP：

```bash
python collect_e2e_hit_rate/distributed_npu_agent.py \
  --server http://10.10.0.10:9108 \
  --node-ip 10.10.0.11
```

## 3. 必要条件

- `proxy-3p1d.sh` 的 `--prefiller-hosts/--prefiller-ports` 必须包含每个计算节点的 Engine endpoint。
- 所有 Agent 到主节点的 `9108/TCP` 必须连通。
- 如果主节点自身也承载 Engine，主节点同样需要启动一个 Agent。

如需让 Agent 同时采集 cache metrics，则在主节点命令追加非默认参数 `--metrics-source agent`；如需保留过程数据和 HTML，则追加 `--html-report`。
