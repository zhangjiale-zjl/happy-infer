# Distributed NPU Monitor

这是一个轻量分布式采集组件。推荐由 `collect_e2e_hit_rate.py --npu-master` 以独立子进程拉起 `distributed_npu_server.py`，将各节点的 metrics、NPU 负载、命中率终端表和可选 HTML 报告放在一起；独立 Master 脚本仍保留用于调试。

- 主节点从已有 Proxy `--config` 中解析 `--prefiller-hosts/--prefiller-ports`，得到每个 IP 上的 Engine 及其顺序；
- 每个计算节点的 Agent 每 5 秒采集一次本节点各 Engine 的 `/metrics`，同时执行本机 `npu-smi info`，将累计 metrics、当前 `Waiting` / `Running` 队列深度、`/metrics` 中的 Engine ID（例如 `Engine0`、`Engine1`）和每个 NPU 逻辑设备（Die）的 `AICore(%)` 一次上报；
- Master 下发当前节点在 Proxy 配置中的 Engine 端口、接收 Agent 样本并提供快照；`--metrics-source` 只决定 Engine `/metrics` 的采集位置，不影响始终由 Agent 上报的 NPU 数据；使用 `agent` 时，主节点不再直接请求远端 Engine；
- Collector 自动用“该 IP 的 NPU 逻辑设备数 ÷ 该 IP 的 Engine 数量”计算每个 Engine 的设备数；
- Engine 按 Proxy 配置顺序、NPU 按全局 Device/Die ID 升序连续映射，无需用户指定数量；
- 仅使用 Python 标准库，不接入 Prometheus。

## 最小启动示例

主节点统一启动命中率仪表盘和分布式 NPU Master：

```bash
python collect_e2e_hit_rate/collect_e2e_hit_rate.py \
  --config ./start_proxy.sh \
  --npu-master
```

Master 与 collect 保持为两个独立文件和进程，默认监听 `0.0.0.0:9108`。`metrics_source=master`（默认）时，collect 直接拉取 Proxy 配置中的每个 Engine `/metrics`，Master 快照只提供 Agent 上报的 NPU；`metrics_source=agent` 时，每台 Agent 在本机拉取所属 Engine `/metrics` 并连同 NPU 上报，collect 只读取 Master 快照且不访问远端 Engine。终端中每个命中率 Engine 行显示命中率和远端 NPU Devices、AICore Now/Avg/Min/Max；`Ctrl+C` 后始终输出会话汇总，只有显式开启 `--html-report` 才会写入 JSONL 并生成包含 NPU 折线的 HTML 报告。

8 个计算节点各自无参数启动 Agent：

```bash
python collect_e2e_hit_rate/distributed_npu_agent.py
```

Agent 默认连接 `http://happy-infer-master:9108`，因此需要通过 DNS 或每台从节点的 `/etc/hosts` 将 `happy-infer-master` 解析到主节点 IP。例如：

```text
10.0.0.1 happy-infer-master
```

`node_ip` 会根据通往 Master 的本机路由自动探测，不需要单独指定。Agent 启动后向 Master 查询本 IP 对应的 Engine 端口，只采集这些本地端口。默认端口为 `9108`，统计窗口为 `10s`，终端刷新间隔为 `5s`，Agent 采集和上报间隔为 `5s`。

如果集群不使用默认主机名，可通过环境变量统一配置：

```bash
export HAPPY_INFER_NPU_SERVER=http://10.0.0.1:9108
python collect_e2e_hit_rate/distributed_npu_agent.py
```

命令行 `--server` 和 `--node-ip` 仍保留，用于临时覆盖自动配置。

## 独立 Master 调试

如需只查看分布式 NPU 状态，可单独启动原有界面：

```bash
python collect_e2e_hit_rate/distributed_npu_server.py \
  --config ./start_proxy.sh
```

独立 Master 始终同时启动终端看板和 HTTP Collector；不需要额外的启动开关。
## 自动映射规则

Proxy 配置已经提供 Engine endpoint，例如：

```bash
--prefiller-hosts 10.0.0.11 10.0.0.11 10.0.0.12 \
--prefiller-ports 8000 8001 8000
```

假设 `10.0.0.11` 的 Agent 从 `npu-smi info` 检测到卡 `0-7`：

```text
10.0.0.11 共有 8 张卡 / 2 个 Engine = 每个 Engine 4 张卡

Proxy 顺序 1: 10.0.0.11:8000 -> Engine0:8000 -> NPU 0,1,2,3
Proxy 顺序 2: 10.0.0.11:8001 -> Engine1:8001 -> NPU 4,5,6,7
```

如果一个 IP 只有一个 Engine，该 IP 的全部卡直接归入 `Engine0`。如果卡数不能被 Engine 数量整除，本次上报会被拒绝并给出错误，避免静默生成错误映射。

如果不使用 `--config`，仍可通过重复传入 `--expected-node-ip`，并在 Agent 端用 `--engine-npu-map Engine0=0,1` 显式配置；这是兼容模式，不是推荐的 8 机用法。

## 终端效果

```text
Happy Infer - Distributed NPU Monitor
Updated: 2026-07-30 20:45:00  Window: 10s  Refresh: 5s  Nodes: 8/8

+-------------+--------------+-------------------------+---------+---------+---------+-------+------+--------------------------------+
| IP          | Engine       | NPU Devices             | Waiting | Running | Samples | Agent | Age  | NPU Load Now/Avg/Min/Max       |
+-------------+--------------+-------------------------+---------+---------+---------+-------+------+--------------------------------+
| 10.0.0.11   | Engine0:8000 | 0,1,2,3,4,5,6,7         | 3       | 8       | 3       | OK    | 1.2s | 63.0% / 58.4% / 42.0% / 81.0% |
| 10.0.0.11   | Engine1:8001 | 8,9,10,11,12,13,14,15  | 1       | 7       | 3       | OK    | 1.2s | 71.0% / 69.2% / 55.0% / 88.0% |
| 10.0.0.12   | Engine0      | 0,1,2,3                 | 2       | 6       | 3       | OK    | 0.9s | 66.0% / 62.5% / 48.0% / 79.0% |
| TOTAL       | --           | 32 devices              | 6       | 21      | 24      | OK    | --   | 67.0% / 63.8% / 49.0% / 84.5% |
+-------------+--------------+-------------------------+---------+---------+---------+-------+------+--------------------------------+
```

`NPU Load` 始终表示 `AICore(%)` 计算负载，不是显存占用。多 Die 设备优先采用 `Device` ID；没有 `Device` 列时，Agent 会根据同一 NPU 下的多个 `Chip` 行生成连续 Die ID。`Ctrl+C` 会同时停止终端刷新和 HTTP Collector。

## 常用参数

| 进程 | 参数 | 默认值 | 说明 |
|---|---|---:|---|
| collect | `--npu-master` | 关闭 | 在默认命中率看板内拉起 Master；NPU 始终来自各节点 Agent，Engine metrics 的采集位置由 `--metrics-source` 决定 |
| collect | `--metrics-source` | `master` | 仅决定命中率、Prompt、Waiting/Running 的来源：`master` 为 collect 直连各 Engine `/metrics`；`agent` 为 Agent 本机采集后报 Master，collect 不访问远端 Engine（需 `--npu-master`） |
| collect | `--npu-master-listen` | `0.0.0.0` | Agent 上报监听地址 |
| collect | `--npu-master-port` | `9108` | Agent 上报端口 |
| Collector | `--config` | 无 | 现有 Proxy 启动命令或 JSON 配置 |
| Collector | `--window` | `10s` | 独立 Master 中 NPU Load Avg/Min/Max 的滚动统计范围；不作用于 Waiting/Running 瞬时值 |
| Collector | `--refresh` | `5s` | 独立 Master 的终端和内置状态页刷新周期；不会改变 Agent 的 `--interval` |
| Collector | `--stale-after` | `15s` | 超时未上报则标记 `STALE` |
| Collector | `--retention` | `1h` | 主节点内存中的过程样本保留时间 |
| Agent | `--server` | `http://happy-infer-master:9108` | Collector 地址，也可用 `HAPPY_INFER_NPU_SERVER` 设置 |
| Agent | `--node-ip` | 自动探测 | 使用通往 Collector 的本机路由地址，也可用 `HAPPY_INFER_NPU_NODE_IP` 设置 |
| Agent | `--metrics-host` | 当前节点 IP | 覆盖本地 Engine metrics 的访问地址，也可用 `HAPPY_INFER_METRICS_HOST` 设置 |
| Agent | `--interval` | `5s` | 采集和上报间隔 |
| Agent | `--once` | 关闭 | 仅采集并上报一次，适合连通性验证 |

可选共享 Token：

```bash
export HAPPY_INFER_NPU_TOKEN='replace-with-a-random-token'
```

Master 还提供 `GET /api/v1/agent-config?node_ip=...`、`GET /api/v1/snapshot?window=10s`、`GET /healthz` 和浏览器状态页 `GET /`。`snapshot.rows[*].metric_engine_ids` 为 Agent 上报的 metrics Engine ID，完整的逐 Engine 累计值保留在 `snapshot.rows[*].metrics.metric_engines`。


## Metrics 收集模式、展示配置与 Prometheus

collect_e2e_hit_rate.py --npu-master 支持两种缓存 metrics 来源：

- --metrics-source master（默认）：collect 主进程直接抓取 --config 中每个 Engine 的 /metrics；NPU 仍由 Agent 上报到 Master。这保留了原来的主节点收集方式。
- --metrics-source agent：每台 Agent 在本机收集所属 Engine 的 /metrics 与 npu-smi info 并上报；Master 只接收和展示，collect 不访问远端 Engine。适合主节点无法或不希望访问远端 Engine 的网络拓扑。

两种方式都保留独立的 distributed_npu_agent.py 和 distributed_npu_server.py 文件，也不改变 NPU 采集协议。可把窗口、刷新周期、列显隐/顺序、HTML 图表显隐和 metrics 来源放进零依赖 JSON/YAML 配置：

~~~bash
python collect_e2e_hit_rate/collect_e2e_hit_rate.py \
  --config ./start_proxy.sh \
  --npu-master \
  --dashboard-config ./dashboard.yaml
~~~

模板见 [../dashboard.example.yaml](../dashboard.example.yaml)。columns 和 charts 的映射顺序就是最终展示顺序，值使用 on/off。

Collector 还提供无额外依赖的 Prometheus 兼容接口：

~~~text
GET http://<master-ip>:9108/metrics
~~~

该接口输出标准 Prometheus 文本指标，包括 happy_infer_agent_up、happy_infer_npu_aicore_percent、缓存/请求/Prompt 累计 counter、当前 happy_infer_num_requests_waiting / happy_infer_num_requests_running Gauge 和 happy_infer_e2e_prefix_cache_hit_ratio。标签稳定使用 node_ip、engine、metric_engine 和 npu_device，因此将来接入 Prometheus 只需抓取 Master；当前默认看板用法无需改变。配置了 shared token 时，Prometheus 抓取需要携带同一个 Bearer token。
