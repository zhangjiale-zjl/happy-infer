# Happy Infer 端到端命中率实时看板

`collect_e2e_hit_rate.py` 默认以实时终端看板运行：持续聚合各 Engine 的 `/metrics`，展示累计值和滚动时间窗口值。按 `Ctrl+C` 后会输出本次会话汇总，统计区间为“第一个成功采样点到最后一个成功采样点”。

默认窗口为 `10s`，默认刷新间隔为 `5s`。

实时看板的窗口统计和 `Ctrl+C` 会话汇总是默认的统计方式。

## 快速开始

```bash
# 单个 Engine：默认启动终端看板
python collect_e2e_hit_rate.py -H localhost -p 8000

# 从 Proxy 启动命令或端点 JSON 中识别所有 Engine
python collect_e2e_hit_rate.py --config ./start_proxy.sh

# 自定义 10 秒滑动窗口，每 5 秒刷新
python collect_e2e_hit_rate.py --config ./start_proxy.sh --window 10s --refresh 5s

# 多个独立端点
python collect_e2e_hit_rate.py \
  --endpoint 10.0.0.11:8000 \
  --endpoint 10.0.0.12:8000
```

`--window 10s --refresh 5s` 表示每 5 秒刷新一次页面；每次显示的是距当前采样点约 10 秒内的 counter 增量。刚启动、还没有覆盖完整窗口时，看板会显示 `warming up`。

## 看板字段

每行对应一个 Engine，最后一行 `TOTAL` 先汇总 token 再计算比率，不会简单平均各 Engine 的百分比。常规列的 `T/W` 分别是进程启动以来的累计值和当前时间窗口增量值。

| 字段 | 含义 |
| --- | --- |
| `Prompt Tokens` | `vllm:request_prompt_tokens_sum` 的 token 总数 |
| `Prompt Count` | `vllm:request_prompt_tokens_count` 的样本数 |
| `Avg Prompt` | `Prompt Tokens / Prompt Count` |
| `Valid Tokens` | `Prefix Hit + External Query` |
| `Prefix Hit` | 本地 Prefix Cache 命中的 token 数 |
| `External Hit` | External Prefix Cache 命中的 token 数 |
| `E2E Hit` | `(Prefix Hit + External Hit) / Valid Tokens` |
| `Waiting` | 当前等待调度的请求数，来自 `vllm:num_requests_waiting` |
| `Running` | 当前正在执行的请求数，来自 `vllm:num_requests_running` |

同一统计范围内，`Prompt Count × Avg Prompt = Prompt Tokens`（界面的小数显示可能存在舍入误差）。`Valid Tokens` 是缓存命中率的分母，和 Prompt Tokens 是不同含义，因此两者不要求相等。

`Waiting` 和 `Running` 是每次刷新时读取的瞬时 Gauge，不参与 `T/W` 窗口差分，也不会计算平均、最大或最小值；`Ctrl+C` 会话汇总和 HTML 表格展示最后一次成功采样值。若 vLLM 未暴露这两个指标或指标无法安全归属到单个 Engine，显示 `N/A`。

如果某个 Engine 没有 External Prefix Cache 指标，端到端公式不成立，该行会显示 `N/A` / `--`，不会误报为 100%。

## 可选 HTML 过程报告

默认不会创建文件。若需要保存过程数据和离线折线图，显式开启 `--html-report`：

```bash
python collect_e2e_hit_rate.py \
  --config ./start_proxy.sh \
  --html-report \
  --report-dir ./hit_rate_reports
```

运行期间会向指定目录写入 JSONL 过程样本；按 `Ctrl+C` 后生成同名 HTML 报告。HTML 内含窗口 E2E 命中率、token 趋势、平均 Prompt 长度、NPU 负载（启用时）、会话汇总表及嵌入的原始样本。`--no-html-report` 可强制关闭配置文件中开启的报告。

## 看板配置（JSON / YAML）

`--config` 用于发现 Proxy / Engine endpoint；`--dashboard-config` 用于控制看板的显示、采样及可选报告。可复制 [dashboard.example.yaml](dashboard.example.yaml) 修改。

```bash
python collect_e2e_hit_rate.py \
  --config ./start_proxy.sh \
  --dashboard-config ./dashboard.yaml
```

配置中的 `columns` 与 `charts` 均使用 `on` / `off`；`Engine` 固定为表格第一列，不在 `columns` 中配置。其余键的书写顺序就是终端表格、会话汇总和 HTML 表格 / 图表的显示顺序。

```yaml
metrics_source: master
window: 10s
refresh: 5s
html_report: off
report_dir: hit_rate_reports  # 仅 html_report: on 时使用

columns:
  prompt_tokens: on
  prompt_count: on
  avg_prompt: on
  valid_tokens: on
  prefix_hit: on
  external_hit: on
  e2e_hit: on
  waiting: on
  running: on
  npu_load: on

charts:
  e2e_hit: on
  npu_load: on
  token_flow: on
  avg_prompt: on
```

命令行的 `--window`、`--refresh`、`--report-dir`、`--metrics-source` 和 HTML 开关优先于配置文件。YAML 为零依赖的 mapping 子集，支持嵌套键值、引号和注释；复杂 YAML 请使用 JSON。

## 本地 NPU 计算负载

加上 `--npu-load` 后，看板读取 `npu-smi info` 中的 `AICore(%)`，统计的是计算负载，不是 HBM / 显存占用：

```bash
python collect_e2e_hit_rate.py \
  --config ./start_proxy.sh \
  --npu-load
```

每个 Engine 末列显示 `NPU Load Now/Avg/Min/Max`：本次采样均值、当前窗口均值、当前窗口最小值、当前窗口最大值。脚本会根据 `npu-smi info` 进程信息和 `VLLM_DP_RANK` 自动关联 Engine；必要时可用 `--engine-npu-map Engine0=0,1` 显式指定。

## 分布式 NPU 监控

主节点由 `collect_e2e_hit_rate.py --npu-master` 启动 Master 子进程；各计算节点运行独立的 `distributed_npu_agent.py`，在本机采集 NPU。`--metrics-source` 仅决定命中率、Prompt、Waiting/Running 等 Engine `/metrics` 由主节点直连采集，还是由 Agent 本机采集并上报；它不影响 NPU 数据来源。两个文件与进程保持独立。

```bash
# 主节点：默认看板 + Master
python collect_e2e_hit_rate.py \
  --config ./start_proxy.sh \
  --npu-master

# 如需让各 Agent 同时采集 metrics，由 Master 只负责收集和展示
python collect_e2e_hit_rate.py \
  --config ./start_proxy.sh \
  --npu-master \
  --metrics-source agent

# 每个计算节点：默认连接 http://happy-infer-master:9108
python distributed_npu_agent.py
```

`metrics_source` 仅决定看板中命中率、Prompt、Waiting/Running 等 Engine metrics 的来源：

- `master`（默认）：`collect` 主进程直接请求 Proxy 配置中每个 Engine 的 `/metrics`；Master 快照只用于获取 Agent 上报的 NPU 数据。
- `agent`：每个 Agent 在本机请求所属 Engine 的 `/metrics`，并和 `npu-smi info` 一起上报；`collect` 只读取 Master 快照，不会访问远端 Engine。需要同时使用 `--npu-master`。

默认 Master 地址是 `http://happy-infer-master:9108`。确保各 Agent 通过 DNS 或 `/etc/hosts` 能解析该主机名；也可通过 `HAPPY_INFER_NPU_SERVER` 或 `--server` 覆盖。完整部署和自动分卡规则见 [distributed_npu_monitor/README.md](distributed_npu_monitor/README.md)。

## Prometheus 兼容出口

启动 `--npu-master` 后，Master 提供零额外依赖的 Prometheus text exposition：

```bash
curl http://<master-ip>:9108/metrics
```

接口暴露节点健康、Agent age、每个 node / Engine 的 `AICore(%)`、缓存 / 请求 / Prompt counter 和端到端命中率。后续接入 Prometheus 时，只需抓取 Master；若设置了 `HAPPY_INFER_NPU_TOKEN` 或 `--npu-master-token`，抓取请求也需要携带同一 Bearer token。

## 参数摘要

| 参数                       | 默认值                  | 说明                                                                                                                                     |
| ------------------------ | -------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `-H`                     | `localhost`          | 单个 vLLM metrics 端点的主机地址；使用 `--endpoint` 或 `--config` 指定端点时忽略                                                               |
| `-p`                     | `8000`               | 单个 vLLM metrics 端点的端口；使用 `--endpoint` 或 `--config` 指定端点时忽略                                                                 |
| `-e` / `--endpoint`      | 无                    | 可重复指定 `HOST:PORT`                                                                                                                      |
| `--config`               | 无                    | Proxy 启动命令或 JSON endpoint 配置                                                                                                           |
| `--window`               | `10s`                | 命中率 `T/W` 的滚动统计范围；启用 NPU 时，也用于 NPU Load Avg/Min/Max 的统计范围                                                              |
| `--refresh`              | `5s`                 | collect 终端刷新、Engine metrics 拉取和 HTML 过程样本记录周期；不会改变 Agent 自己的 `--interval`                                             |
| `--dashboard-config`     | 无                    | JSON / YAML 看板配置                                                                                                                       |
| `--html-report`          | 关闭                   | 在 Ctrl+C 时生成 JSONL 和 HTML                                                                                                              |
| `--report-dir`           | `hit_rate_reports`   | 可选 HTML / JSONL 产物目录                                                                                                                   |
| `--npu-load`             | 关闭                   | 本机 NPU AICore 计算负载                                                                                                                     |
| `--npu-master`           | 关闭                   | 启动本地 Master；各节点 Agent 上报 NPU 数据。Engine metrics 的来源由 `--metrics-source` 决定                                                              |
| `--metrics-source`       | `master`             | 仅决定命中率、Prompt、Waiting/Running 的来源：`master` 为主节点直连每个 Engine `/metrics`；`agent` 为 Agent 本机采集后上报 Master，主节点不访问远端 Engine（需 `--npu-master`） |
