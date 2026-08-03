# vLLM 多DP场景端到端命中率统计

## 背景与痛点

- **多 DP 组日志分散**：vLLM 在多数据并行（DP > 1）部署时，每个 DP 组（Engine）独立输出日志和 `/metrics` 指标，无法直接聚合得到**端到端的整体命中率**（Prefix Cache + External Prefix Cache 合并后的真实效果）。
- **累积值无法反映单次 benchmark 效果**：连续运行多个 benchmark 时，vLLM 进程不重启，KV cache 会持续累积。直接从 `/metrics` 读取的是从进程启动到当前的总累积值，无法获得**单次 benchmark 期间的真实命中率**。
- **手动计算繁琐**：若手动收集每个 Engine 的指标再计算差值，操作复杂且容易出错，尤其在多次测试需要对比时效率低下。
- **缺乏自动化工具**：现有 vLLM 生态缺少一个轻量脚本，能同时解决多 DP 聚合和增量统计的需求。

## 适用场景

- 多 DP 组 vLLM 服务（需要合并统计端到端命中率）
- 连续运行多个 benchmark，vLLM 进程保持运行（需要每次 benchmark 的独立命中率）
- 自动化测试流水线中集成监控

## 脚本功能

1. 请求 vLLM 的 `/metrics` 端点，自动聚合所有 DP 组（Engine0..N）的指标
2. 支持两种模式：
   - **累积模式**（默认）：直接输出从 vLLM 启动到此刻的累积命中率
   - **增量模式**（`--incremental`）：与上次运行结果做差，输出本次 benchmark 的真实命中率，并自动缓存当前 metrics
3. 输出三个维度：Prefix Cache、External Prefix Cache、端到端合并命中率（计算公式：总命中 = 本地命中 + 外部命中，实际总查询 = 本地命中 + 外部查询）
4. 缓存文件可自定义路径，支持重置缓存

## 使用方法

### 基本命令

```bash
# 累积模式（单次统计，不保存状态）
python collect_e2e_hit_rate.py -H localhost -p 8000

# 增量模式（首次运行会建立基线，第二次开始计算增量）
python collect_e2e_hit_rate.py -H localhost -p 8000 --incremental

# 增量模式并指定缓存文件
python collect_e2e_hit_rate.py -H 192.168.1.100 -p 8080 --inc -c my_cache.json

# 重置缓存（清除已有基线，重新开始）
python collect_e2e_hit_rate.py -H localhost -p 8000 --incremental --reset

# 多个独立 DP Engine（--endpoint/-e 可重复指定）
python collect_e2e_hit_rate.py \
  --endpoint 10.0.0.1:8000 \
  --endpoint 10.0.0.2:8001 \
  --endpoint 10.0.0.3:9000

# 从指定文件中的 Proxy 启动命令解析 P 实例（不统计 D 实例）
python collect_e2e_hit_rate.py --config .\start_proxy.sh

# 从 JSON 配置读取一个或多个 metrics 端点
python collect_e2e_hit_rate.py --config .\endpoints.json

# npu-smi 风格终端仪表盘（10s 窗口、5s 刷新）
python collect_e2e_hit_rate.py -H localhost -p 8000 --watch

# 10s 统计窗口，每 5s 刷新；时间支持 ms/s/m/h
python collect_e2e_hit_rate.py --config .\start_proxy.sh --watch --window 10s --refresh 5s

# 自定义过程数据和 HTML 报告目录；Ctrl+C 后自动输出汇总报告
python collect_e2e_hit_rate.py --watch --report-dir .\reports

# 同时采集 NPU AI Core 计算负载；显式映射可重复指定
python collect_e2e_hit_rate.py --watch --npu-load --engine-npu-map Engine0=0,1 --engine-npu-map Engine1=2,3
```

### 8 机分布式 metrics 与 NPU 负载监控

主节点由 `collect_e2e_hit_rate.py` 以独立子进程拉起 `distributed_npu_server.py`。各计算节点 Agent 同时采集本机 Engine `/metrics`、其中的 Engine ID 与 `AICore(%)`，Master 只接收并提供快照，collect 从该快照生成同一张命中率/NPU 仪表盘：

```bash
python collect_e2e_hit_rate.py \
  --config ./start_proxy.sh \
  --watch \
  --npu-master
```

Master 默认监听 `0.0.0.0:9108`，与 collect 保持为两个独立脚本/进程；collect 只通过 HTTP JSON 接口读取 metrics 和 NPU 数据，不再由主节点直接轮询远端 Engine，并在 `Ctrl+C` 时回收自己拉起的 Master 子进程。命中率与远端 NPU Now/Avg/Min/Max 会同时写入 JSONL 过程数据和最终 HTML 折线报告。

从节点默认连接 `http://happy-infer-master:9108`，并自动探测本机 IP，因此可无参数启动：

```bash
python distributed_npu_agent.py
```

需要先通过 DNS 或 `/etc/hosts` 将 `happy-infer-master` 解析到主节点 IP；也可以设置 `HAPPY_INFER_NPU_SERVER` 或显式传入 `--server` 覆盖默认地址。Agent 会从 Master 获取该 IP 在 Proxy `--config` 中对应的端口，因此无需手动指定 Engine 或 metrics 端口。完整部署、自动分卡规则和终端效果参见 [`distributed_npu_monitor/README.md`](distributed_npu_monitor/README.md)。
### JSON 端点配置

单端点配置：

```json
{
  "ip": "10.0.0.1",
  "port": 8000
}
```

多端点配置：

```json
{
  "endpoints": [
    {"ip": "10.0.0.1", "port": 8000},
    {"ip": "10.0.0.2", "port": 8001}
  ]
}
```

`ip` 支持主机名、IPv4 和 IPv6，`port` 必须是 `1-65535` 之间的整数。`--config` 与 `--endpoint` 不能同时使用，重复端点会被拒绝。

### 参数说明

| 短选项       | 长选项             | 类型   | 默认值                        | 说明                                                  |
| --------- | --------------- | ---- | -------------------------- | --------------------------------------------------- |
| `-h`      | `--host`        | str  | `localhost`                | vLLM 服务地址（**注意**：`-h` 已覆盖默认的帮助选项，请使用 `--help` 查看帮助） |
| `-p`      | `--port`        | int  | `8000`                     | vLLM 服务端口                                           |
| `--inc`   | `--incremental` | flag | `False`                    | 启用增量模式（需要缓存文件）                                      |
| `-c`      | `--cache-file`  | str  | `.vllm_metrics_cache.json` | 增量模式下缓存文件路径                                         |
| `--reset` | `--reset-cache` | flag | `False`                    | 重置缓存，将当前 metrics 保存为基线                              |
| `-e`      | `--endpoint`    | str  | 无                         | vLLM `HOST:PORT`，可重复指定；设置后忽略 `-H/-p`                  |
| 无        | `--config`       | path | 无                       | JSON IP/Port 配置或 Proxy 启动命令文件；支持相对路径                 |
| 无        | `--watch`        | flag | `False`                 | 启动持续刷新的终端可视化仪表盘                                  |
| 无        | `--window`       | duration | `10s`                | 窗口命中率周期，支持 `500ms`、`10s`、`1m`、`1h`              |
| 无        | `--refresh`      | duration | `5s`                 | 仪表盘刷新间隔；必须小于或等于窗口周期                             |
| 无        | `--report-dir`   | path | `hit_rate_reports`       | `--watch` 过程数据与 Ctrl+C 汇总 HTML 的输出目录                 |
| 无        | `--npu-load`     | flag | `False`                  | 在本机使用 `npu-smi info` 采集 Engine 的 AI Core 计算负载          |
| 无        | `--npu-master`   | flag | `False`                  | 在 `--watch` 内拉起分布式 Master；metrics 与 NPU 均由节点 Agent 上报 |
| 无        | `--npu-master-listen` | str | `0.0.0.0`           | 分布式 Agent 上报监听地址                                           |
| 无        | `--npu-master-port` | int | `9108`                  | 分布式 Agent 上报端口                                               |
| 无        | `--npu-master-stale-after` | duration | `15s`       | 超时未上报时把 Agent 标记为 `STALE`                                 |
| 无        | `--engine-npu-map` | str | 无                     | 显式指定 `Engine0=0,1`，可重复；指定后会自动启用 NPU 负载统计    |
| 无        | `--npu-smi-bin`  | path | `npu-smi`                | `npu-smi` 可执行文件名或路径                                     |

### 可视化字段与计算方式

仪表盘每行对应一个 Engine，最后一行 `TOTAL` 按 token 汇总后再计算命中率，不会对各 Engine 百分比做简单平均。所有统计列均以 `累计值 / 窗口值（T/W）` 展示：

- `Prompt Tokens T/W`：请求 Prompt token 总量，读取 `vllm:request_prompt_tokens_sum`。
- `Prompt Count T/W`：Prompt 长度直方图的样本数，读取 `vllm:request_prompt_tokens_count`。
- `Avg Prompt T/W`：平均 Prompt 长度，计算为 `Prompt Tokens / Prompt Count`；因此同一统计周期内严格满足 `Prompt Count × Avg Prompt = Prompt Tokens`（显示值会因小数舍入存在微小误差）。
- `Valid Tokens T/W`：有效查询 token 数，计算为 `prefix_hits + external_queries`。
- `Prefix Hit T/W`：本地 Prefix Cache 命中 token 数。
- `External Hit T/W`：External Prefix Cache 命中 token 数。
- `E2E Hit T/W`：端到端命中率，计算为 `(prefix_hits + external_hits) / (prefix_hits + external_queries)`。

Prompt 直方图只在指标带 `engine` 标签或端点仅包含一个 Engine 时归属到 Engine 行；否则 Engine 行显示 `N/A`，`TOTAL` 行保留端点汇总。

若某个 Engine 未暴露 External Prefix Cache 指标，端到端公式无法成立，该行的有效 token 显示 `N/A`、命中率显示 `--`，不会误报为 100%。

窗口统计保存在进程内存中，不写缓存文件。窗口大于刷新间隔（例如 `--window 10s --refresh 5s`）时会保留多份采样快照；刚启动、尚未积累完整窗口时显示 `warming up`。若 vLLM 重启导致 counter 归零，窗口增量会自动按新进程当前值重新计算。

### NPU AI Core 计算负载

启用本机 `--npu-load` 或分布式 `--npu-master` 后，仪表盘在每个 Engine 行增加 `NPU Devices` 和 `NPU Load Now/Avg/Min/Max`。这里读取的是 `npu-smi info` 的 `AICore(%)`，表示计算负载，不使用 Memory/HBM 显存占用字段：

- `Now`：本次刷新时该 Engine 所有 NPU 逻辑设备 `AICore(%)` 的算术平均值；
- `Avg`：当前 `--window` 内所有成功采样值的平均值；
- `Min` / `Max`：当前 `--window` 内成功采样值的最小值和最大值；
- `TOTAL`：所有已映射且不重复的 NPU 逻辑设备按设备平均，避免多卡 Engine 权重失真。

多 Die 机型优先使用 `npu-smi info` 的全局 `Device` ID；若输出没有 `Device` 列，但同一物理 NPU 下存在多个 `Chip` 行，Agent 会按 NPU/Chip 顺序生成连续 Die ID。例如 8 卡 16 Die、单节点 2 个 Engine 会自动映射为 `Engine0=0-7`、`Engine1=8-15`。

脚本会先从 `npu-smi info` 的进程表取得 PID，再从 `/proc/<PID>/environ` 的 `VLLM_DP_RANK` / `VLLM_DP_RANK_LOCAL` 自动关联 DP Engine。环境变量不可见或自动映射不完整时，可用 `--engine-npu-map Engine0=0,1` 显式配置。一张卡不能映射给多个 Engine；发现冲突时会报错，符合每张卡仅属于一个 Engine 的部署约束。

分布式模式下，Master 从同一个 `--config` 识别 IP/Engine 并把该节点的 metrics 端口下发给 Agent；Agent 在本节点采集这些 `/metrics`，同时上报 NPU 数据。Master 对卡号排序并按该 IP 的 Engine 数量平均分配；Agent 缺失、超时或任一采集失败会显示在仪表盘告警中。

`Ctrl+C` 汇总表和 HTML 报告中的 Avg/Min/Max 覆盖整个监控会话；HTML 还会增加各 Engine 的 NPU AI Core 负载折线。部分芯片或运行模式下 `npu-smi` 可能无法提供有效 AICore 数据，此时仪表盘保留命中率统计并显示采集告警。

### 过程数据与 Ctrl+C 汇总报告

窗口计算快照仍保存在进程内存中；此外，`--watch` 每次成功刷新时会向报告目录追加一条 JSONL 过程记录。记录包括采样时间、运行时长、实际窗口跨度，以及每个 Engine 和 `TOTAL` 的累计值、窗口值和命中率。抓取失败不会写入伪造样本，下一次成功刷新后继续记录。

按 `Ctrl+C` 后会执行两项收尾动作：

1. 在终端输出本次监控区间汇总。区间值按“最后一个成功样本 - 第一个成功样本”计算，并沿用 counter 重置保护逻辑。
2. 在 `--report-dir` 生成同名 `.html` 和 `.jsonl` 文件。HTML 是可离线打开的单文件报告，不依赖 CDN 或第三方 Python 包。

HTML 报告包含：

- 各 Engine 与 `TOTAL` 的窗口 E2E 命中率折线；
- `TOTAL` 的 Prompt Tokens、Valid Tokens、Prefix Hit、External Hit 窗口趋势；
- 各 Engine 的窗口平均 Prompt 长度折线；
- 启用 NPU 负载采集时，各 Engine 的 AI Core 计算负载折线和会话级 Avg/Min/Max；
- 本次监控区间的 Engine 汇总表、最终累计命中率和内嵌原始采样数据。

## 输出示例

### 首次运行（增量模式，无缓存）

```text
正在从 http://localhost:8000/metrics 获取数据...
未找到缓存文件，将当前 metrics 保存为基线。下次运行将计算增量。

========== Prefix Cache ==========
  Engine0: queries=256096, hits=50048, hit_rate=19.54%
  Engine1: queries=256096, hits=50048, hit_rate=19.54%
  Total: queries=512192, hits=100096, hit_rate=19.54%

========== External Prefix Cache ==========
  Engine0: queries=206048, hits=164838, hit_rate=80.00%
  Engine1: queries=206048, hits=164838, hit_rate=80.00%
  Total: queries=412096, hits=329676, hit_rate=80.00%

========== End-to-End Combined Cache ==========
# 计算公式: (prefix_hits + external_hits) / (prefix_hits + external_queries)
  Engine0: prefix_queries=256096, prefix_hits=50048, external_queries=206048, actual_queries=256096, total_hits=214886, hit_rate=83.92%
  Engine1: prefix_queries=256096, prefix_hits=50048, external_queries=206048, actual_queries=256096, total_hits=214886, hit_rate=83.92%
  Total: actual_queries=512192, total_hits=429772, hit_rate=83.92%
```

### 第二次运行（增量模式，有缓存）

```text
正在从 http://localhost:8000/metrics 获取数据...

========== 本次 benchmark 增量统计 ==========

Prefix Cache (增量):
  Engine0: queries=10000, hits=2000, hit_rate=20.00%
  Engine1: queries=10000, hits=2000, hit_rate=20.00%
  Total: queries=20000, hits=4000, hit_rate=20.00%

External Prefix Cache (增量):
  Engine0: queries=8000, hits=6400, hit_rate=80.00%
  Engine1: queries=8000, hits=6400, hit_rate=80.00%
  Total: queries=16000, hits=12800, hit_rate=80.00%

(增量) End-to-End Combined Cache:
# 计算公式: (prefix_hits + external_hits) / (prefix_hits + external_queries)
  Engine0: prefix_queries=10000, prefix_hits=2000, external_queries=8000, actual_queries=10000, total_hits=8400, hit_rate=84.00%
  Engine1: prefix_queries=10000, prefix_hits=2000, external_queries=8000, actual_queries=10000, total_hits=8400, hit_rate=84.00%
  Total: actual_queries=20000, total_hits=16800, hit_rate=84.00%

========== 累积值（自 vLLM 启动以来） ==========
  ...（与首次运行类似，但数值已增加）

已更新缓存到 .vllm_metrics_cache.json，下次运行将继续增量
```

### 输出字段解释

- **EngineX**：DP 组 ID
- **queries**：该 Engine 的累计查询次数（增量模式下为本次新增的查询数）
- **hits**：命中次数（增量模式下为本次新增的命中数）
- **hit_rate** = hits / queries × 100%
- **End-to-End 中 total_hits** = prefix_hits + external_hits
- **End-to-End 中 actual_queries** = prefix_hits + external_queries；多 DP 下不直接使用可能重复计数的 prefix_queries

## 注意事项

- ✅ 仅适用于 **vLLM**（指标名固定为 `vllm:prefix_cache_*`、`vllm:external_prefix_cache_*`）
- ✅ 增量模式必须保证 vLLM 进程不重启，否则 metrics 归零，缓存文件将失效（建议 benchmark 前用 `--reset` 重置）
- ✅ 多 DP 场景下，脚本会自动聚合所有 Engine 的指标，给出端到端总命中率
- ✅ 多个 DP Engine 位于不同 IP/Port 时，可重复传入 `--endpoint`；任一端点抓取失败时整次统计失败，避免输出不完整命中率
- ✅ 多端点输出使用 `IP:Port/EngineX` 区分同名 Engine；增量模式更换端点列表后应执行一次 `--reset`
- ✅ `--config` 支持 JSON IP/Port 配置；指向 Proxy 启动命令时，只解析 `--prefiller-hosts/ports`，完全忽略 `--decoder-hosts/ports`
- ✅ 支持文件内的静态 `name=value` / `export name=value` 以及当前环境变量；不会执行 `source`、`$()` 或反引号命令- ❌ 端到端实际查询数依赖 `external_prefix_cache_queries_total`；未启用 External Prefix Cache 时不能用该公式统计端到端命中率
- ✅ 无需安装额外依赖，Python 标准库即可运行

