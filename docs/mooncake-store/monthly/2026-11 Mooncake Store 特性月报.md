---
title: "2026-11 Mooncake Store 特性月报"
slug: "mooncake-store-monthly-2026-11"
collection: mooncake
category: 月报
doc_stage: Research
tags:
  - Mooncake Store
  - 月报
---
# 2026-11 Mooncake Store 特性月报

> **统计周期**：2026-11-01 ~ 2026-11-30（Asia/Shanghai） ｜ **期末基线**：[`8711b303`](https://github.com/kvcache-ai/Mooncake/commit/8711b303a21c83a9305f476a019d5593b17cc2e0)（月初前置基线 [`d0144780`](https://github.com/kvcache-ai/Mooncake/commit/d01447808d10af78011e9203d53796a15a032a03)） ｜ **官方发布**：[v0.3.14-pre-4](https://github.com/kvcache-ai/Mooncake/releases/tag/v0.3.14-pre-4)（11-03 预发布）、[v0.3.14](https://github.com/kvcache-ai/Mooncake/releases/tag/v0.3.14)（11-03 稳定版）、[npu-v0.3.14.post1](https://github.com/kvcache-ai/Mooncake/releases/tag/npu-v0.3.14.post1)（11-24 昇腾热修版），均早于月末 main ｜ **覆盖提交**：主分支 338 条（Store 及直接相关 151+ 条）

## 一、核心速览

11 月是 Mooncake Store 从“功能可用”向“高并发满载稳态与大规模集群运维”全面迈进的一个月。全月跨 30 天持续围绕 **Master 内存淘汰提速、SSD 多级冷存储补齐短板、节点优雅下线迁移、Python 无 GIL 前缀探测、HA 后台限速治理与多硬件互连** 六大主线推进，并落地了分布式 EngramStore 新后端。

| 主题 | 一句话总结 | 默认生效 | 关注度 |
| :--- | :--- | :--- | :--- |
| **Master 事件驱动与多线程淘汰** | 告别 10 ms 强制休眠与单锁淘汰，补齐落盘无租约查询并给元数据瘦身 | 部分默认（多线程可显式调参） | 🔥 必看 |
| **SSD 多级冷存储全面重构** | 多盘直写、原生流式写、并发合并读、4096 分片索引防卡顿，默认淘汰切为 LRU | 部分默认（多盘/直写/预取需配置） | 🔥 必看 |
| **DrainJob 迁移与会话锁解耦** | 支持热 key 与硬固定对象迁移、失败自动换盘，心跳与注册/卸载锁彻底隔离 | 是（新 API 显式调用） | 🔥 必看 |
| **KeyProber 与读写数据路径提速** | Python 前缀探测释放 GIL 降 95% 发射损失；补齐流水 Gather、NoF 切片与本地 memcpy | 部分默认（KeyProber 需调用） | 🔥 必看 |
| **HA OpLog 治理与 Redis Cluster** | 写前校验预留防丢日志、后台限速裁剪、备机连续分页追赶，Redis HA 支持 Cluster 路由 | 是（Redis Cluster 需显式配置） | ⭐ 重点 |
| **EngramStore 分布式 RDMA 后端** | 在本地 CPU/CUDA 表基础上新增节点分片 `deepep_rdma` 后端，Master 自动分配组和分片 | 否（需配置启用） | ⭐ 重点 |
| **RDMA THP、DMA-BUF 与异构硬件** | RDMA 客户端缓冲可选 THP、TENT 支持无 peermem 的 CUDA DMA-BUF、MNNVL 强域隔离与昇腾/MLU 增强 | 部分默认（按硬件与开关） | ⭐ 重点 |
| **Store-RS 无主存储稳态硬化** | 引入代际内存回收保护、版本摘要存在查询、Redis 流水路由与控制面 `TCP_NODELAY` | 否（独立实验架构） | 📌 关注 |

- **满载写入抗压能力质变**：Master 在 11 月连落三步棋——512 分片并行淘汰、事件驱动 0 ms 连续回收，以及修掉 SSD 落盘误续读租约的漏洞。上游在 400 Gbps RoCEv2 下实测，4 倍池容量的写入风暴失败率从 **64.22% 直接降到 0%**，有效吞吐提升 **58.8%**。
- **SSD 冷存储补齐大规模生产拼图**：单机可用多块 SSD 各自记账淘汰；Bucket 索引拆成 4096 分片后，1 亿对象写入时的持锁卡顿峰值从 **19.3 秒降到 13 毫秒**；月底正式将默认淘汰策略从“傻删最老”的 FIFO 切为 **LRU**，并上线并发冷读合并与原生流式写。
- **推理节点维护与前端探测更贴合真实生产**：DrainJob 不再被热门 KV 或硬固定对象卡死，目标盘满会自动换盘；针对 vLLM 长上下文查前缀缓存卡死 GPU 发射的痛点，新推出的 `KeyProber` 把 94K key 探测对 Rank 0 核函数发射的拖累从 **-95% 压到 -7%**。
- **务必区分官方 Release 与 11 月末 main**：正式稳定版 `v0.3.14` 切出于 11 月 3 日（[`e1ea5d31`](https://github.com/kvcache-ai/Mooncake/commit/e1ea5d31bb5e46ff2df9f90e7c2fbaf52fcdee8c)），落后月末 main **303 个提交**；昇腾热修版 `npu-v0.3.14.post1` 切出于 11 月 23 日（[`f19e6fdc`](https://github.com/kvcache-ai/Mooncake/commit/f19e6fdc6e81aba4762c670270bec1044aad18d6)），也落后月末 **84 个提交**。**本月绝大多数中后期重磅特性（事件驱动淘汰、SSD 多盘/流式写/默认 LRU、DrainJob 升级、KeyProber、EngramStore 远端后端等）均不在 `v0.3.14` 发行包中**，验证时请锁定具体 commit SHA。

---

## 二、重点特性详解

### 1. Master 内存淘汰全面提速与大规模元数据瘦身

> **类型**：性能优化 / 架构演进 / 可靠性修复 ｜ **默认生效**：事件驱动、分片索引、只读落盘查询与字段瘦身默认生效；多线程数可显式覆盖 ｜ **关注度**：🔥 必看
>
> **关联**：[#5830](https://github.com/kvcache-ai/Mooncake/pull/5830)（[`8711b303`](https://github.com/kvcache-ai/Mooncake/commit/8711b303a21c83a9305f476a019d5593b17cc2e0)）、[#5448](https://github.com/kvcache-ai/Mooncake/pull/5448)（[`6ca71127`](https://github.com/kvcache-ai/Mooncake/commit/6ca711276690d42b6aa195dccbb6cd6c14144772)）、[#5620](https://github.com/kvcache-ai/Mooncake/pull/5620)（[`ad65e256`](https://github.com/kvcache-ai/Mooncake/commit/ad65e256)）、[#5610](https://github.com/kvcache-ai/Mooncake/pull/5610)（[`5e3b0ecc`](https://github.com/kvcache-ai/Mooncake/commit/5e3b0ecc)）、[#5939](https://github.com/kvcache-ai/Mooncake/pull/5939)（[`ba0ffef9`](https://github.com/kvcache-ai/Mooncake/commit/ba0ffef9)）、[#5740](https://github.com/kvcache-ai/Mooncake/pull/5740)（[`89129453`](https://github.com/kvcache-ai/Mooncake/commit/89129453)）、[#5066](https://github.com/kvcache-ai/Mooncake/pull/5066)（[`af528d9b`](https://github.com/kvcache-ai/Mooncake/commit/af528d9b)）、[#5963](https://github.com/kvcache-ai/Mooncake/pull/5963)（[`630530bd`](https://github.com/kvcache-ai/Mooncake/commit/630530bd)）、[#5829](https://github.com/kvcache-ai/Mooncake/pull/5829)（[`d1e99c55`](https://github.com/kvcache-ai/Mooncake/commit/d1e99c550e598d5611e22db8c59ba1a8896c7767)）、[#5033](https://github.com/kvcache-ai/Mooncake/pull/5033)（[`98e373f9`](https://github.com/kvcache-ai/Mooncake/commit/98e373f9e173390cc194a5d2d7c52940bc455206)）、[#5023](https://github.com/kvcache-ai/Mooncake/pull/5023)（[`39628016`](https://github.com/kvcache-ai/Mooncake/commit/3962801692a402984456fbba3ebc10a5c38064d2)）、[#5055](https://github.com/kvcache-ai/Mooncake/pull/5055)（[`e7c10e30`](https://github.com/kvcache-ai/Mooncake/commit/e7c10e305cc8f793aca1c53140c0d94cf244fc8c)）、[#5016](https://github.com/kvcache-ai/Mooncake/pull/5016)（[`6103297a`](https://github.com/kvcache-ai/Mooncake/commit/6103297ae3f8e88121254db3336d00ff5d8a27b3)）、[#5208](https://github.com/kvcache-ai/Mooncake/pull/5208)（[`d8230d1b`](https://github.com/kvcache-ai/Mooncake/commit/d8230d1bb7604763ce05079d1a21ad55762c755e)）、[#5528](https://github.com/kvcache-ai/Mooncake/pull/5528)（[`2b18fec3`](https://github.com/kvcache-ai/Mooncake/commit/2b18fec3)）、[#5529](https://github.com/kvcache-ai/Mooncake/pull/5529)（[`4ffb050a`](https://github.com/kvcache-ai/Mooncake/commit/4ffb050a)）、[#5455](https://github.com/kvcache-ai/Mooncake/pull/5455)（[`f640dac2`](https://github.com/kvcache-ai/Mooncake/commit/f640dac2)）、[#5391](https://github.com/kvcache-ai/Mooncake/pull/5391)（[`aaa49180`](https://github.com/kvcache-ai/Mooncake/commit/aaa49180771fb9435973973fb9dba9bae3a43156)）、[#5413](https://github.com/kvcache-ai/Mooncake/pull/5413)（[`0aa8da4e`](https://github.com/kvcache-ai/Mooncake/commit/0aa8da4e66aaab08b0aca89485c2c55bd4522b27)）、[#5467](https://github.com/kvcache-ai/Mooncake/pull/5467)（[`e001c480`](https://github.com/kvcache-ai/Mooncake/commit/e001c480f01791d228a74b772e8ac7d69a6c3e47)）、[#5393](https://github.com/kvcache-ai/Mooncake/pull/5393)（[`5ffbf763`](https://github.com/kvcache-ai/Mooncake/commit/5ffbf763368d4084b3a95c0e7f87d259e3d2872e)）

- **解决什么痛点**：在 400 Gbps RoCEv2 高速灌入和千万级 KV 对象规模下，旧版 Master 在满载时频频爆出 `NO_AVAILABLE_HANDLE` 写入失败。背后叠着四个病根：后台淘汰每扫完一轮必须硬睡 10 ms 且分配失败也不唤醒，回收速度根本追不上写入速度；淘汰索引只有单锁且默认单线程扫描，千万级 key 一轮淘汰耗时超过 10 秒；开启 SSD 落盘时，后台查询居然顺手给刚落盘的对象续了 10 秒读租约，导致内存明明塞满了却找不到可淘汰对象；再加上每个对象元数据偏肥、分配路径反复构造全表名单，Master CPU 和内存压力都很高。
- **核心改动**：
  1. **512 分片并发淘汰 + 显式线程调优**：将租约淘汰索引拆为 512 个缓存行对齐分片，共享同组租约的对象路由至同一分片，多工作线程按区间分工扫描并在 key 锁外释放内存缓冲（[#5448](https://github.com/kvcache-ai/Mooncake/pull/5448)）。随后补齐 `--eviction_worker_threads` 命令行与配置项（[#5620](https://github.com/kvcache-ai/Mooncake/pull/5620)，默认 0 按每 1600 万 key 自动配 1 线程，支持手动设 1–64）及专项压测工具 `exists_evict_bench`（[#5610](https://github.com/kvcache-ai/Mooncake/pull/5610)）。
  2. **事件驱动 0 ms 连续回收**：月底合入独立协调器（`EvictionCoordinator`，[#5830](https://github.com/kvcache-ai/Mooncake/pull/5830)），通过单缓存行原子状态机去重唤醒。只要内存跨过高水位或首次出现分配失败，立刻唤醒淘汰线程；只要本轮同步释放了空间且水位仍高于阈值，下一轮 **0 ms 间隔连续回收**；若因全被租约/固定锁死或走异步回收（HA OpLog、`offload_on_evict`）导致本轮无进展，则退避 10 ms 防止空转，同时将 NoF 淘汰节奏独立保持 10 ms。
  3. **堵住后台“误续租约”与优化活跃前缀保留**：SSD 落盘查询源对象（[#5939](https://github.com/kvcache-ai/Mooncake/pull/5939)）和写入冲突时的磁盘自愈探针（[#5740](https://github.com/kvcache-ai/Mooncake/pull/5740)）全部切换为无租约只读查询（`BatchQueryReadOnly`），彻底解除刚落盘对象被锁死 10 秒无法淘汰和命中统计失真的问题；同时对已存在可读对象的重复 `PutStart` 自动续读租约（[#5066](https://github.com/kvcache-ai/Mooncake/pull/5066)），保护多轮对话里反复提交的活跃前缀。
  4. **元数据瘦身、热路径减扫描与 KV 事件收敛**：单分片单副本改为内联存储（[#5033](https://github.com/kvcache-ai/Mooncake/pull/5033)）、动态副本状态改为按需堆分配（[#5829](https://github.com/kvcache-ai/Mooncake/pull/5829)）、缓冲协议枚举化并把 CXL/非 TCP 状态移出公共对象（[#5023](https://github.com/kvcache-ai/Mooncake/pull/5023)），月底又通过字段重排将 `ObjectMetadata` 对齐填充从 26 B 压到 2 B，**每 key 净省 24 字节**（[#5963](https://github.com/kvcache-ai/Mooncake/pull/5963)）。分配路径全面去掉全量 serving 名单构造、二次去重和多余拷贝（[#5055](https://github.com/kvcache-ai/Mooncake/pull/5055)、[#5016](https://github.com/kvcache-ai/Mooncake/pull/5016)、[#5208](https://github.com/kvcache-ai/Mooncake/pull/5208)、[#5528](https://github.com/kvcache-ai/Mooncake/pull/5528)、[#5529](https://github.com/kvcache-ai/Mooncake/pull/5529)）。KV 事件方面，补齐末副本淘汰/段失效撤回并做 100 µs（最多 64 条）合批后，进一步收敛到路由写守卫生命周期钩子，用 1 字节位掩码取代约 20 处手工状态快照（[#5455](https://github.com/kvcache-ai/Mooncake/pull/5455)），并支持 `--metrics_key_groups` 按前缀/后缀/包含规则分拆监控容量（[#5393](https://github.com/kvcache-ai/Mooncake/pull/5393)）。

```mermaid
flowchart LR
    W["高并发 PUT / Upsert 分配"] --> Check{"超全局高水位 或 首次分配失败?"}
    Check -- "是 (无锁原子去重)" --> Coord["EvictionCoordinator 立即唤醒"]
    Check -- "否" --> Normal["正常返回分配结果"]
    Coord --> Evict["512 分片多线程并行淘汰 (Evictor)"]
    Evict --> Progress{"本轮同步释放内存且仍超水位?"}
    Progress -- "是 (0 ms 休眠)" --> Evict
    Progress -- "否 (全被租约/异步回收)" --> Backoff["退避 10 ms 防空转"]
    Offload["SSD 落盘 / 磁盘自愈查询"] -. "只读无租约 (BatchQueryReadOnly)" .-> Evict
```

**上游实测数据参考**（来自对应 PR 的实机与微基准记录）：

| 实测项与条件 | 旧版表现 | 新版表现 | 变化 |
| :--- | :--- | :--- | :--- |
| **事件驱动淘汰**（[#5830](https://github.com/kvcache-ai/Mooncake/pull/5830)，2×H200 400Gbps RoCEv2，8 GiB = 4× 池容量，1 MiB × 8,192） | 失败率 **64.22%**，有效吞吐 **22.97 GB/s** | 失败率 **0.00%**，有效吞吐 **36.48 GB/s** | 零失败，有效吞吐 **+58.8%** |
| **事件驱动淘汰**（[#5830](https://github.com/kvcache-ai/Mooncake/pull/5830)，同环境 256 KiB × 32,768） | 失败率 **57.11%**，有效吞吐 **23.25 GB/s** | 失败率 **0.00%**，有效吞吐 **34.71 GB/s** | 零失败，有效吞吐 **+49.3%** |
| **多线程淘汰**（[#5620](https://github.com/kvcache-ai/Mooncake/pull/5620)，10M key、8 读线程读 90%、50k 新 key/s） | 1 线程：淘汰耗时 >10 s，**41–54% 写入失败** | 8 线程：淘汰耗时 **2–4 s，零失败** | 满载写入恢复稳定 |
| **元数据字段重排**（[#5963](https://github.com/kvcache-ai/Mooncake/pull/5963)，x86-64 / libstdc++） | `ObjectMetadata` 376 B / `KeySlot` 624 B | `ObjectMetadata` 352 B / `KeySlot` 600 B | 每 key 稳定节省 **24 B** |

- **使用影响与注意事项**：
  - 多线程并发淘汰目前仅在策略、回收器和观察者均声明并发安全时启用；**HA OpLog 回收（`OpLogReclaimer`）与淘汰触发落盘（`OffloadingReclaimer`）仍串行执行**，不能直接套用纯内存并发结果。
  - 元数据内存存在双向抵消：字段重排、内联和懒分配在减内存，但分片淘汰让每个占用槽增加 32 B 状态，且非 TCP（含 RDMA）缓冲仍需分配协议状态，千万级规模净 RSS 需按真实配置实测。
  - 重复 `PutStart` 续租会拉长活跃前缀的保护时间，在极限内存压力下可能略微压低可淘汰比例。
- **建议验证**：在千万级对象与 SSD 落盘开启状态下模拟持续满载 PUT，对比 `--eviction_worker_threads=0` 与 `8` 的 `NO_AVAILABLE_HANDLE` 比例、Master CPU/RSS 和淘汰耗时；分别回归纯内存、HA OpLog 与 `offload_on_evict` 三种模式。

---

### 2. SSD 与多级冷存储全面重构：多盘直写、流式落盘、并发合并读与默认 LRU

> **类型**：新特性 / 性能优化 / 可靠性修复 ｜ **默认生效**：并发合并读、4096 分片索引、默认 LRU、全死桶回收（空目录）与磁盘隔离默认生效；多盘、直写、预取、KVCS 需显式配置 ｜ **关注度**：🔥 必看
>
> **关联**：[#4231](https://github.com/kvcache-ai/Mooncake/pull/4231)（[`52f989e0`](https://github.com/kvcache-ai/Mooncake/commit/52f989e0)）、[#4538](https://github.com/kvcache-ai/Mooncake/pull/4538)（[`cd6ba837`](https://github.com/kvcache-ai/Mooncake/commit/cd6ba837)）、[#4820](https://github.com/kvcache-ai/Mooncake/pull/4820)（[`768a7eb3`](https://github.com/kvcache-ai/Mooncake/commit/768a7eb38c484aae3b1c42777c8dbf3fb27dc735)）、[#4788](https://github.com/kvcache-ai/Mooncake/pull/4788)（[`ed098604`](https://github.com/kvcache-ai/Mooncake/commit/ed098604)）、[#5619](https://github.com/kvcache-ai/Mooncake/pull/5619)（[`901c1137`](https://github.com/kvcache-ai/Mooncake/commit/901c1137)）、[#2357](https://github.com/kvcache-ai/Mooncake/pull/2357)（[`c52401a2`](https://github.com/kvcache-ai/Mooncake/commit/c52401a26fa1252563873fe200e4c4652fe13a47)）、[#5473](https://github.com/kvcache-ai/Mooncake/pull/5473)（[`e27ced73`](https://github.com/kvcache-ai/Mooncake/commit/e27ced73)）、[#4988](https://github.com/kvcache-ai/Mooncake/pull/4988)（[`908404f1`](https://github.com/kvcache-ai/Mooncake/commit/908404f1)）、[#5228](https://github.com/kvcache-ai/Mooncake/pull/5228)（[`daffd540`](https://github.com/kvcache-ai/Mooncake/commit/daffd540)）、[#5536](https://github.com/kvcache-ai/Mooncake/pull/5536)（[`cfcd8843`](https://github.com/kvcache-ai/Mooncake/commit/cfcd8843)）、[#5912](https://github.com/kvcache-ai/Mooncake/pull/5912)（[`74be8e97`](https://github.com/kvcache-ai/Mooncake/commit/74be8e97)）、[#5711](https://github.com/kvcache-ai/Mooncake/pull/5711)（[`da2d74d8`](https://github.com/kvcache-ai/Mooncake/commit/da2d74d84b67acff423d0633115fa7b3d051e8d8)）、[#5767](https://github.com/kvcache-ai/Mooncake/pull/5767)（[`b524db2c`](https://github.com/kvcache-ai/Mooncake/commit/b524db2c89c795a0bd1b4df78c307f03f2b853b1)）、[#4490](https://github.com/kvcache-ai/Mooncake/pull/4490)（[`48aa86c1`](https://github.com/kvcache-ai/Mooncake/commit/48aa86c1c27987b221abc4313fb1dad98f2ae519)）、[#5287](https://github.com/kvcache-ai/Mooncake/pull/5287)（[`67bf3ce3`](https://github.com/kvcache-ai/Mooncake/commit/67bf3ce33794fefa1a57d9d18c890c5425c3c31f)）、[#5337](https://github.com/kvcache-ai/Mooncake/pull/5337)（[`3d3e1b08`](https://github.com/kvcache-ai/Mooncake/commit/3d3e1b08)）、[#5598](https://github.com/kvcache-ai/Mooncake/pull/5598)（[`d3fd0327`](https://github.com/kvcache-ai/Mooncake/commit/d3fd0327243b657f125bbf10554b5d2e745e1a58)）、[#5075](https://github.com/kvcache-ai/Mooncake/pull/5075)（[`ea707b9e`](https://github.com/kvcache-ai/Mooncake/commit/ea707b9e)）、[#4525](https://github.com/kvcache-ai/Mooncake/pull/4525)（[`1d6ec2f2`](https://github.com/kvcache-ai/Mooncake/commit/1d6ec2f2)）、[#4727](https://github.com/kvcache-ai/Mooncake/pull/4727)（[`446237a5`](https://github.com/kvcache-ai/Mooncake/commit/446237a5)）、[#5294](https://github.com/kvcache-ai/Mooncake/pull/5294)（[`5afbe8aa`](https://github.com/kvcache-ai/Mooncake/commit/5afbe8aa)）、[#5303](https://github.com/kvcache-ai/Mooncake/pull/5303)（[`95b93f16`](https://github.com/kvcache-ai/Mooncake/commit/95b93f16)）、[#5823](https://github.com/kvcache-ai/Mooncake/pull/5823)（[`0ca8516b`](https://github.com/kvcache-ai/Mooncake/commit/0ca8516b)）、[#4992](https://github.com/kvcache-ai/Mooncake/pull/4992)（[`59b86046`](https://github.com/kvcache-ai/Mooncake/commit/59b86046)）

- **解决什么痛点**：11 月之前，SSD 冷存储有几块明显短板：单机只能挂一块盘；Bucket 默认用 FIFO 淘汰，高频复用的系统提示词会因为“进盘早”被一刀切删掉；海量对象下单一哈希表 rehash 持锁可达十余秒；多并发读同一冷对象会反复打穿磁盘，OffsetAllocator 读一个值竟要串行发 3 次 I/O；已删对象的死桶长期占空间、坏盘无法自动摘除，且缺少不拼接整块内存的流式写入接口。
- **核心改动**：
  1. **写路径四连升级（多盘、直写、流式写、尾桶与竞态保护）**：
     - **多盘分发**：`MOONCAKE_OFFLOAD_FILE_STORAGE_PATH` 支持逗号分隔多盘路径（仅 bucket 后端），可用 `MOONCAKE_OFFLOAD_BUCKET_MAX_TOTAL_SIZE_LIST` 逐盘配额、独立淘汰与轮询写入，并严格拒绝嵌套或重叠目录（[#4231](https://github.com/kvcache-ai/Mooncake/pull/4231)、[#4992](https://github.com/kvcache-ai/Mooncake/pull/4992)）。
     - **双模式 `O_DIRECT` 直写与固定页共享**：`MOONCAKE_OFFLOAD_BUCKET_DIRECT_WRITE` 新增 `packed`（需 `io_uring`，打包进对齐 scratch 后直写，[#4538](https://github.com/kvcache-ai/Mooncake/pull/4538)）和 `aligned`（按对象 4 KiB 对齐组装 `pwritev` iovec，不强依赖 `io_uring` 且可平滑回退 page cache，[#4820](https://github.com/kvcache-ai/Mooncake/pull/4820)）；`io_uring` 大缓冲固定页支持跨线程环克隆共享，降低冷启动重复 pin 开销（[#4788](https://github.com/kvcache-ai/Mooncake/pull/4788)，需 liburing≥2.9、内核≥6.13）。
     - **原生流式写入与健壮性补全**：月底为 file-per-key、bucket、offset allocator 三大本地 SSD 后端新增回调式流式写接口，支持分块直写而不必在后端拼出完整副本，为冷权重导入打好存储原语（[#5619](https://github.com/kvcache-ai/Mooncake/pull/5619)）；同时修复静默期未满尾桶停滞（[#5287](https://github.com/kvcache-ai/Mooncake/pull/5287)），并在并发落盘通知与重启恢复扫描期间钉住桶防止提前误淘汰（[#5337](https://github.com/kvcache-ai/Mooncake/pull/5337)、[#5767](https://github.com/kvcache-ai/Mooncake/pull/5767)），同步将 5 项落盘配置收拢为带合法性校验的 `OffloadConfig`（[#5823](https://github.com/kvcache-ai/Mooncake/pull/5823)）。
  2. **读路径大幅减放大（并发合并读、单次 I/O 读、按窗回读与预取接线）**：
     - **SSD / DFS 并发合并读（Singleflight）**：多个并发请求同时读同一个冷对象时，只由首个 leader 下发一次磁盘或 DFS I/O，其余并发读者挂起等待结果共享，且保留原生批大小、各自独立的租约与缓冲所有权，写入变更时自动摘除在途请求防脏读（[#2357](https://github.com/kvcache-ai/Mooncake/pull/2357)）。
     - **OffsetAllocator 三合一一发入魂**：此前每读一条记录要依次串行读 header、key、value 共 3 次 I/O；新版利用索引里已知的偏移和长度，一次 `preadv` 或单批 `UringFile::batch_read` 整块读出后再校验（[#5473](https://github.com/kvcache-ai/Mooncake/pull/5473)）。
     - **分层按窗回读与 standalone 预取**：逐层 session 冷读只加载当前层连续 byte window 而非整块读取（[#4988](https://github.com/kvcache-ai/Mooncake/pull/4988)，不含 KVCS 分支），并补齐 4 条常规本地盘读路径的读后租约复核（[#5228](https://github.com/kvcache-ai/Mooncake/pull/5228)）；standalone 客户端与 DummyClient 接通 `--enable_ssd_prefetch` 异步预取入口（[#5598](https://github.com/kvcache-ai/Mooncake/pull/5598)，默认关闭）。
  3. **索引拆片防卡顿、默认策略切 LRU 与空间/坏盘治理**：
     - **4096 分片对象索引**：将 Bucket 单体 `std::unordered_map` 替换为 4096 分片容器（Boost ≥1.82 自动选用 `boost::unordered_node_map`），彻底消除亿级对象全表 rehash 带来的秒级锁停顿（[#5536](https://github.com/kvcache-ai/Mooncake/pull/5536)）。
     - **默认淘汰改 LRU**：月底将 Bucket 默认淘汰策略从 `fifo` 切换为 `lru`，读取命中时以轻量原子时间戳刷新热度，更好保留系统提示词等高频前缀（[#5912](https://github.com/kvcache-ai/Mooncake/pull/5912)）。
     - **全死桶回收与坏盘整层隔离**：心跳线程每 10 秒轮询一批桶（目标 120 秒扫完一圈），发现整桶对象均已被 Master 删除后自动删桶释放空间，并修复删后重传同名 key 被旧映射卡住的问题（[#5711](https://github.com/kvcache-ai/Mooncake/pull/5711)）；遇到 `ENODEV`/`EROFS` 或校验确认的 `EIO` 等不可恢复磁盘错时，自动隔离该节点的整个 `LOCAL_DISK` 层并通知 Master 摘除（[#4490](https://github.com/kvcache-ai/Mooncake/pull/4490)）。
  4. **外部冷存储与公共后端基础**：抽离本地与共享存储通用的 `NvmeKvObjectStore` I/O 层（[#5075](https://github.com/kvcache-ai/Mooncake/pull/5075)）；接入单 target `KVCS Low Level` 冷层适配器（[#4525](https://github.com/kvcache-ai/Mooncake/pull/4525)，`MOONCAKE_DFS_FS_ADAPTER=kvcs-lowlevel`）；新增有界 `ObjectStorageBackend` 基础读写组件（[#4727](https://github.com/kvcache-ai/Mooncake/pull/4727)，尚未接通 Master 副本 RPC），并补齐 REST S3 私有 `AWS_CA_BUNDLE`（[#5294](https://github.com/kvcache-ai/Mooncake/pull/5294)）与快照 S3 的 AWS SDK 默认凭证链（[#5303](https://github.com/kvcache-ai/Mooncake/pull/5303)）；另附 DFS LRU 去重降内存（[#4787](https://github.com/kvcache-ai/Mooncake/pull/4787)）与 3FS TLS 缓存免锁（[#4752](https://github.com/kvcache-ai/Mooncake/pull/4752)）。

**上游实测数据参考**：

| 优化项与测试条件 | 旧版表现 | 新版表现 | 关键收益 |
| :--- | :--- | :--- | :--- |
| **Bucket 4096 分片索引**（[#5536](https://github.com/kvcache-ai/Mooncake/pull/5536)，1 亿 64B 对象，Boost 1.83） | 持锁峰值 **19.287 s**，总落盘 **467.64 s**，峰值 RSS 33.02 GiB | 持锁峰值 **13.051 ms**，总落盘 **200.87 s**，峰值 RSS 31.85 GiB | 持锁卡顿降约 **1478×**，总落盘提速 **2.33×** |
| **OffsetAllocator 单次 I/O 批读**（[#5473](https://github.com/kvcache-ai/Mooncake/pull/5473)，`O_DIRECT` + `io_uring`，128 KiB 值，单线程） | 吞吐 **677 MB/s**；800 key 需 **2,400 次** `io_uring_enter` | 吞吐 **4.0 GB/s**；800 key 仅 **25 次** `io_uring_enter` | 单线程冷读吞吐 **~5.9×** |

- **使用影响与注意事项**：
  - **默认行为变更（LRU）**：未显式配置 `MOONCAKE_OFFLOAD_BUCKET_EVICTION_POLICY` 的部署升级后会自动切到 `lru`（设 `fifo` 可回退）。访问时间不落盘，重启恢复的旧桶先按 bucket ID 排序直至再次被读；且 LRU 仅改善热点保留，上游未宣称减少物理 NAND 写入放大。
  - **全死桶回收边界**：仅回收整桶全死的数据，不做部分存活桶的压缩整理；且**启动时若目录已有存量桶，该进程会禁用周期回收直至退出**（`MOONCAKE_OFFLOAD_RECLAIM_INTERVAL_SECONDS=0` 可手动关闭）。
  - **坏盘隔离与外部存储边界**：磁盘隔离粒度是**整个节点的全部本地盘**，持续到 client 重启；KVCS 暂限单 target、单租户、默认单值 ≤4 MiB 且开启 OpLog 时关闭自动水位回收；`ObjectStorageBackend` 尚不是可直接部署的 S3/OSS KV 副本服务。
- **建议验证**：实测多盘轮询配额与 `aligned`/`packed` 直写的物理写放大和 CPU 开销；模拟高并发读同一冷 key 验证磁盘 IOPS 降幅；测试删除后重传同名 key 与拔盘/注入 `EIO` 后的快速失败与摘除行为。

---

### 3. 优雅下线与 DrainJob 节点迁移走向生产可用，客户端会话锁彻底解耦

> **类型**：新特性 / 架构演进 / 可靠性修复 ｜ **默认生效**：会话解耦、卸载保活、硬固定迁移、热 key 迁移（非 HA）与失败换盘默认生效；Python/C 迁移 API 显式调用 ｜ **关注度**：🔥 必看
>
> **关联**：[#5485](https://github.com/kvcache-ai/Mooncake/pull/5485)（[`7b83e908`](https://github.com/kvcache-ai/Mooncake/commit/7b83e908)）、[#5462](https://github.com/kvcache-ai/Mooncake/pull/5462)（[`01ae57bb`](https://github.com/kvcache-ai/Mooncake/commit/01ae57bb)）、[#5673](https://github.com/kvcache-ai/Mooncake/pull/5673)（[`6f8ee2ba`](https://github.com/kvcache-ai/Mooncake/commit/6f8ee2ba)）、[#5661](https://github.com/kvcache-ai/Mooncake/pull/5661)（[`95fb8792`](https://github.com/kvcache-ai/Mooncake/commit/95fb8792ecf91c6dfce7486d3a7dbdd97425cdb0)）、[#5764](https://github.com/kvcache-ai/Mooncake/pull/5764)（[`d8f9a237`](https://github.com/kvcache-ai/Mooncake/commit/d8f9a237)）、[#5395](https://github.com/kvcache-ai/Mooncake/pull/5395)（[`f959efbe`](https://github.com/kvcache-ai/Mooncake/commit/f959efbe64a3f1c986c4dd90b63b015bc00556f9)）、[#4180](https://github.com/kvcache-ai/Mooncake/pull/4180)（[`aad6b9da`](https://github.com/kvcache-ai/Mooncake/commit/aad6b9da)）、[#5544](https://github.com/kvcache-ai/Mooncake/pull/5544)（[`d9940c94`](https://github.com/kvcache-ai/Mooncake/commit/d9940c94)）、[#5397](https://github.com/kvcache-ai/Mooncake/pull/5397)（[`8d352841`](https://github.com/kvcache-ai/Mooncake/commit/8d352841)）、[#5597](https://github.com/kvcache-ai/Mooncake/pull/5597)（[`35f41d98`](https://github.com/kvcache-ai/Mooncake/commit/35f41d98)）、[#5578](https://github.com/kvcache-ai/Mooncake/pull/5578)（[`fb7fd53c`](https://github.com/kvcache-ai/Mooncake/commit/fb7fd53c)）、[#5580](https://github.com/kvcache-ai/Mooncake/pull/5580)（[`6b05eb3b`](https://github.com/kvcache-ai/Mooncake/commit/6b05eb3b1607ca717191562738b539d607f705e0)）、[#5628](https://github.com/kvcache-ai/Mooncake/pull/5628)（[`6575892b`](https://github.com/kvcache-ai/Mooncake/commit/6575892b)）、[#5526](https://github.com/kvcache-ai/Mooncake/pull/5526)（[`70cf1336`](https://github.com/kvcache-ai/Mooncake/commit/70cf1336)）

- **解决什么痛点**：生产环境对缓存节点做缩容或重启维护时，旧版几乎步步是坑——热点前缀一直被读导致读租约永远不过期、迁移任务卡死；硬固定（hard-pinned）对象会被迁移跳过，节点死活进不了 `DRAINED`；目标盘满了迁移任务会反复死磕同一个目标并占着并发槽位；每轮补发任务还要重扫全表；更要命的是，节点做慢速优雅卸载或大池注册时，会长时间霸占锁把客户端心跳堵死，Master 误判离线直接向线上读请求抛 `-703`（`REPLICA_IS_NOT_READY`）。
- **核心改动**：
  1. **DrainJob 全链路迁移闭环**：
     - **开放 Python / C 迁移控制面**：Python 新增 `create_drain_job`、`query_drain_job`、`cancel_drain_job`、`list_drain_jobs`、`list_tasks`、`cancel_task`，C ABI 同步新增对应函数；排队任务立刻取消，传输中任务在切片间隙检查取消状态（[#5485](https://github.com/kvcache-ai/Mooncake/pull/5485)）。
     - **热 key 不等租约 + 硬固定对象照常迁移**：非 HA 模式下，纯内存热 key 不再傻等读租约过期即可开始拷贝，拷完在同一 key 锁下切流并保留源内存槽直至原租约截止再回收（[#5462](https://github.com/kvcache-ai/Mooncake/pull/5462)）；硬固定对象同样允许由显式发起的 DrainJob 迁走，迁到新节点后继续保留硬固定保护，软固定对象也保留原到期时间（[#5673](https://github.com/kvcache-ai/Mooncake/pull/5673)）。
     - **缓存候选免全表扫 + 失败自动换盘**：首轮发现后按源段缓存候选计划，后续派发只需按 key 复核 generation，彻底告别反复扫全表（[#5661](https://github.com/kvcache-ai/Mooncake/pull/5661)）；选目标前先按剩余可用字节初筛，分配失败立即上报 Master 释放并发槽并切换其他允许目标，全部耗尽则退避 500 ms 再试（[#5764](https://github.com/kvcache-ai/Mooncake/pull/5764)）。
  2. **客户端会话锁彻底解耦（RFC #5394 四步落地）与卸载保活**：
     - 11 月连续合入四笔大架构拆解——资源绑定不可变客户端代际防止同名重启串用（[#5395](https://github.com/kvcache-ai/Mooncake/pull/5395)）、建立集中式 `ClientSessionRegistry`（[#4180](https://github.com/kvcache-ai/Mooncake/pull/4180)）、为每个客户端槽引入独立门禁读写锁（`TurnstileSharedMutex`）将心跳 `Ping`、主机提示查询和过期扫描与慢注册/重载彻底隔离（[#5544](https://github.com/kvcache-ai/Mooncake/pull/5544)）、最后改为监听器异步驱动会话过期与离线回收（[#5397](https://github.com/kvcache-ai/Mooncake/pull/5397)）。
     - **客户端优雅卸载不再拖垮心跳和内存安全**：将 gather 端点发布与元数据重试移出心跳线程（[#5597](https://github.com/kvcache-ai/Mooncake/pull/5597)，上游注入 14 秒卸载卡顿、超时 10 秒的测试中 1,411 次读取零 `-703` 报错）；显式关闭 `RealClient` 时先排空内部落盘 RPC、预取与 `FileStorage` 线程并注销暂存区，再释放底层已注册内存（[#5578](https://github.com/kvcache-ai/Mooncake/pull/5578)）；SHM 心跳时间戳也拆出独立短锁并在注册期间保护对应 client（[#5580](https://github.com/kvcache-ai/Mooncake/pull/5580)）。此外，Master RPC 补齐 `BatchUpdateSoftPin` 接口，便于外部控制器直接通过既有 RPC 连接批量调整对象软固定 TTL（[#5628](https://github.com/kvcache-ai/Mooncake/pull/5628)）。

```mermaid
flowchart LR
    Start["发起 create_drain_job"] --> Plan["发现并缓存候选列表 (含热 key 与硬固定对象)"]
    Plan --> Pick["按剩余字节筛选目标段并下发 MoveTask"]
    Pick --> Alloc{"目标段分配成功?"}
    Alloc -- "失败" --> Report["即时上报 Master 释放槽位并切换其他目标 (全满退避 500 ms)"]
    Report --> Pick
    Alloc -- "成功" --> Cut["拷贝完成并在同 key 锁下切流至目标副本"]
    Cut --> Retain["源内存槽保留至原读租约截止后回收 (保留硬/软固定属性)"]
    Retain --> Done["源段进入 DRAINED 并安全卸载 (心跳与卸载锁隔离零 -703)"]
```

- **使用影响与注意事项**：
  - **热 key 迁移的 HA 边界与滚动升级顺序**：[#5462](https://github.com/kvcache-ai/Mooncake/pull/5462) 的免等租约热 key 迁移**目前仅限非 HA 模式**（HA 备机回放尚未持久化退休源槽及其截止时间，HA 下仍需等租约过期）；且滚动升级时**必须先升级客户端**（确保范围读按最新副本 ID/地址续租），再启用热 key 迁移。
  - **客户端关闭顺序**：`RealClient::close` 虽已排空内部落盘和预取，调用方仍需在关闭前先停止外部前台读写。
- **建议验证**：对承载高频读取热 key 和硬固定对象的节点发起 `create_drain_job`，同时故意填满其中一个候选目标段，验证自动换盘、读取零 `-703` 报错、迁移完成后硬固定属性不丢失，以及在 15 秒慢卸载模拟下心跳保持健康。

---

### 4. 推理读写路径与前端接口提速：KeyProber 无 GIL 探测、流水 Gather 与 NoF/memcpy 补齐

> **类型**：新特性 / 性能优化 / 可靠性修复 ｜ **默认生效**：流水 Gather、POSIX DFS 直读、多副本重叠写、NoF 切片与各项正确性修复默认生效；KeyProber 与 `MC_STORE_MEMCPY=1` 需调用/开启 ｜ **关注度**：🔥 必看
>
> **关联**：[#5771](https://github.com/kvcache-ai/Mooncake/pull/5771)（[`b69b9822`](https://github.com/kvcache-ai/Mooncake/commit/b69b9822)）、[#4502](https://github.com/kvcache-ai/Mooncake/pull/4502)（[`c6f18195`](https://github.com/kvcache-ai/Mooncake/commit/c6f18195ae4ac38ba753849b344e7dd5f105ce88)）、[#5201](https://github.com/kvcache-ai/Mooncake/pull/5201)（[`37011488`](https://github.com/kvcache-ai/Mooncake/commit/370114887cd47845b8735c608340bd5c564d00c1)）、[#5100](https://github.com/kvcache-ai/Mooncake/pull/5100)（[`653c0a26`](https://github.com/kvcache-ai/Mooncake/commit/653c0a26fb1eea548c9636c96c2f985e0ed8fca5)）、[#4951](https://github.com/kvcache-ai/Mooncake/pull/4951)（[`cb4529eb`](https://github.com/kvcache-ai/Mooncake/commit/cb4529eb00a19c7360972519506d73f69ce02448)）、[#5781](https://github.com/kvcache-ai/Mooncake/pull/5781)（[`fd23388b`](https://github.com/kvcache-ai/Mooncake/commit/fd23388b)）、[#5465](https://github.com/kvcache-ai/Mooncake/pull/5465)（[`0daae6d4`](https://github.com/kvcache-ai/Mooncake/commit/0daae6d4)）、[#5664](https://github.com/kvcache-ai/Mooncake/pull/5664)（[`8cd2bd5b`](https://github.com/kvcache-ai/Mooncake/commit/8cd2bd5b45c36dc7520cc28267018aa8ae0645c1)）、[#5796](https://github.com/kvcache-ai/Mooncake/pull/5796)（[`272dd4d5`](https://github.com/kvcache-ai/Mooncake/commit/272dd4d55666f6c6c2a521e755d9d6bd8470758c)）、[#5860](https://github.com/kvcache-ai/Mooncake/pull/5860)（[`b2a4cdeb`](https://github.com/kvcache-ai/Mooncake/commit/b2a4cdeba25a219a2683862d64f6ddef32b43550)）、[#5837](https://github.com/kvcache-ai/Mooncake/pull/5837)（[`d936855e`](https://github.com/kvcache-ai/Mooncake/commit/d936855e3ae087cd013bf75855fb85c38b87875f)）、[#4300](https://github.com/kvcache-ai/Mooncake/pull/4300)（[`bad45a99`](https://github.com/kvcache-ai/Mooncake/commit/bad45a9966eb9f7010920994b33f7d9e10cc2a43)）、[#5189](https://github.com/kvcache-ai/Mooncake/pull/5189)（[`20da7ec3`](https://github.com/kvcache-ai/Mooncake/commit/20da7ec3)）、[#5269](https://github.com/kvcache-ai/Mooncake/pull/5269)（[`b23dc386`](https://github.com/kvcache-ai/Mooncake/commit/b23dc386)）、[#5200](https://github.com/kvcache-ai/Mooncake/pull/5200)（[`1a800ce0`](https://github.com/kvcache-ai/Mooncake/commit/1a800ce0)）、[#5097](https://github.com/kvcache-ai/Mooncake/pull/5097)（[`853368ad`](https://github.com/kvcache-ai/Mooncake/commit/853368ad)）、[#5134](https://github.com/kvcache-ai/Mooncake/pull/5134)（[`04ba853d`](https://github.com/kvcache-ai/Mooncake/commit/04ba853d)）、[#5301](https://github.com/kvcache-ai/Mooncake/pull/5301)（[`77689203`](https://github.com/kvcache-ai/Mooncake/commit/77689203)）

- **解决什么痛点**：长上下文推理里，vLLM 查一次前缀缓存命中要在 Python 拼出 1.6 万～9.4 万条字符串 key 再转给 C++，即便 RPC 本身放开了 GIL，光是拼串和转换就把 Rank 0 的 GIL 焊死，直接拖垮 GPU 核函数发射；底层数据路径也有多处低效与暗雷——小碎片范围读网络包太碎、多副本串行写、同进程读落盘对象绕道 loopback TCP、非连续内存用不了 NoF、以及几个藏在 Release 构建和 Python 字节长度里的静默截断/丢字段 Bug。
- **核心改动**：
  1. **`KeyProber` 无 GIL 前缀缓存探测**：新增 `store.create_key_prober(groups, hash_len)` 预编译带 `{hash}` 占位符的模板（支持前缀、后缀或组合），暴露 `is_exist` 与支持 `LastHitOnly` 等租约策略的 `probe`（[#5771](https://github.com/kvcache-ai/Mooncake/pull/5771)）。调用方直接传连续二进制 hash 缓冲和索引数组，Python 仅在拷贝输入和返回 `bytes` 时短暂拿锁，hex 编码、拼 key 与批量探测全程在 C++ 释放 GIL 执行。
  2. **读写路径减中转、减往返与补全非连续 NoF**：
     - **自动流水 Gather**：Classic RDMA 远端范围读（`get_into_ranges`）在碎片多且目标连续时（≥256 片段、单片段 ≤1 KiB、总长 ≥64 KiB），自动由数据所在节点每凑齐 512 KiB 就发一次 RDMA WRITE 与打包流水重叠，可用 `MC_STORE_GATHER_READ=0` 关闭（[#4502](https://github.com/kvcache-ai/Mooncake/pull/4502)）。
     - **直读与并行写**：POSIX DFS 读支持直接 `preadv` 落进用户 host buffer 省掉一次拷贝（[#5201](https://github.com/kvcache-ai/Mooncake/pull/5201)）；单 key `Put/Upsert` 并行提交多个内存/NoF 副本写（[#5100](https://github.com/kvcache-ai/Mooncake/pull/5100)）；修复挂载协议透传，避免 RDMA/NVLink 副本被误报成 TCP 掉回 GPU 中转拷贝（[#4951](https://github.com/kvcache-ai/Mooncake/pull/4951)）。
     - **同进程 `memcpy` 与非连续 NoF 切片 DMA**：开启 `MC_STORE_MEMCPY=1` 时，同进程读取落盘对象不再误走 loopback TCP，直接本地 `memcpy`（[#5781](https://github.com/kvcache-ai/Mooncake/pull/5781)）；NoF 读写不再强求调用方本地多块 buffer 物理连续，改为逐切片提交 DMA 并按 2 MiB SPDK 页边界截断，打通 HiCache MLA kv-split（K/V/Index 三段分离）使用 NoF 的路径并消除跨 MR 触发的 `IBV_WC_REM_ACCESS_ERR`（[#5465](https://github.com/kvcache-ai/Mooncake/pull/5465)）。
  3. **nanobind 迁移、DataProto 增强与一组必看高危修复**：
     - Python Store 绑定迁至 nanobind 并支持可选 `cp312-abi3` 稳定 ABI wheel（[#5664](https://github.com/kvcache-ai/Mooncake/pull/5664)，EP/Conductor/TENT 组合暂不支持 abi3）；DataProto 支持跨 rank 分片登记与按 key 合并读取，同时修复 indexed fallback 误将原始字节当字符串转换导致的数据损坏（[#5796](https://github.com/kvcache-ai/Mooncake/pull/5796)、[#5860](https://github.com/kvcache-ai/Mooncake/pull/5860)、[#5837](https://github.com/kvcache-ai/Mooncake/pull/5837)）。
     - **高危 Bug 集中清零**：Python `put/upsert` 按真实字节数（`size*itemsize`）写入并在非 C 连续布局时抛异常，不再静默截短 typed buffer（[#4300](https://github.com/kvcache-ai/Mooncake/pull/4300)）；配置文件省略 `rpc_thread_num` 时正确回退到 CPU 核数，不再导致普通 RPC 永久排队（[#5189](https://github.com/kvcache-ai/Mooncake/pull/5189)）；升级 YLT 修复 Release（`NDEBUG`）下 `session_ids`/`preferred_hca_names`/`residency_affinity_ids` 等兼容 RPC 字段静默丢失（[#5269](https://github.com/kvcache-ai/Mooncake/pull/5269)）；补齐 standalone `mooncake_client` 查询 RPC 注册（[#5200](https://github.com/kvcache-ai/Mooncake/pull/5200)）、拦截 PUT session 误配 DFS（[#5097](https://github.com/kvcache-ai/Mooncake/pull/5097)）、以及修复 SHM 冲突残留注册（[#5134](https://github.com/kvcache-ai/Mooncake/pull/5134)）与 NoF 重复注销（[#5301](https://github.com/kvcache-ai/Mooncake/pull/5301)）。

**`KeyProber` 上游 vLLM 实测对照**（[#5771](https://github.com/kvcache-ai/Mooncake/pull/5771)，单 H200 节点，20 lookups/s，不含网络耗时，2 次均值）：

| 推理场景 | 单次探测 Key 数 | 探测总耗时（旧 → 新） | 持有 GIL 耗时（旧 → 新） | Rank 0 核函数发射损失（旧 → 新） |
| :--- | ---: | :--- | :--- | :--- |
| DeepSeek-V3 (MLA), 128K prompt | 2K | 2.9 → 1.1 ms | 2.9 → 1.0 ms | -7% → **-2%** |
| Llama-3.1-70B, TP8, 32K | 16K | 5.1 → 2.1 ms | 5.1 → 1.0 ms | -8% → **-2%** |
| 5 KV cache groups, 100K | 31K | 33 → 3.3 ms | 33 → 2.2 ms | -69% → **-6%** |
| Llama-3.1-70B, TP8, 128K | 66K | 26 → 8.5 ms | 26 → 3.8 ms | -53% → **-8%** |
| 15 KV cache groups, TP4, 100K | 94K | 46 → 8.5 ms | 46 → 2.5 ms | -95% → **-7%** |

- **使用影响与注意事项**：
  - **Gather 故障边界**：owner 端发起 RDMA WRITE 后不会重放；若控制连接中断且无法联系原 owner，调用可能持续挂起以防目标 buffer 被过早复用，不适合当作普通超时立即释放 buffer。
  - **Release 升级联动**：[#5269](https://github.com/kvcache-ai/Mooncake/pull/5269) 的兼容字段修复需要发送端（Client/Daemon）与 Master 同步升级；[#4300](https://github.com/kvcache-ai/Mooncake/pull/4300) 修复截短后，旧代码误传 float32 等非 uint8 buffer 的调用实际写入字节数会按真实大小变大。
- **建议验证**：在 vLLM connector 中接入 `KeyProber` 验证长上下文探测延迟与 Rank 0 GPU 利用率；在 Release 构建下做兼容 RPC 字段端到端回环测试；在 MLA kv-split 布局下验证多切片 NoF 读写与 2 MiB 页边界。

---

### 5. 高可用（HA）深化：OpLog 限速裁剪、写前预留、连续追赶与 Redis Cluster 路由

> **类型**：新特性 / 性能优化 / 可靠性修复 ｜ **默认生效**：OpLog 限速裁剪（开快照时）、写前预留、连续分页追赶与编解码减负默认生效；Redis Cluster 与分阶段耗时指标按配置启用 ｜ **关注度**：⭐ 重点
>
> **关联**：[#5432](https://github.com/kvcache-ai/Mooncake/pull/5432)（[`5160525f`](https://github.com/kvcache-ai/Mooncake/commit/5160525f)）、[#5555](https://github.com/kvcache-ai/Mooncake/pull/5555)（[`602d8a78`](https://github.com/kvcache-ai/Mooncake/commit/602d8a78)）、[#5558](https://github.com/kvcache-ai/Mooncake/pull/5558)（[`30126135`](https://github.com/kvcache-ai/Mooncake/commit/30126135)）、[#5433](https://github.com/kvcache-ai/Mooncake/pull/5433)（[`df19e4ee`](https://github.com/kvcache-ai/Mooncake/commit/df19e4eeb8bf49836f3612d8eb7b5b76fa757ee2)）、[#5434](https://github.com/kvcache-ai/Mooncake/pull/5434)（[`f177ca47`](https://github.com/kvcache-ai/Mooncake/commit/f177ca47)）、[#5489](https://github.com/kvcache-ai/Mooncake/pull/5489)（[`9889138e`](https://github.com/kvcache-ai/Mooncake/commit/9889138e)）、[#5270](https://github.com/kvcache-ai/Mooncake/pull/5270)（[`2538d192`](https://github.com/kvcache-ai/Mooncake/commit/2538d192f5fdc10ae35c29255163a790e7e208ad)）、[#5608](https://github.com/kvcache-ai/Mooncake/pull/5608)（[`ef87027b`](https://github.com/kvcache-ai/Mooncake/commit/ef87027b)）、[#5292](https://github.com/kvcache-ai/Mooncake/pull/5292)（[`ded0d47d`](https://github.com/kvcache-ai/Mooncake/commit/ded0d47da61a77cbbab4fa7fb5d3db8d1c6ba751)）、[#5054](https://github.com/kvcache-ai/Mooncake/pull/5054)（[`0135c5a5`](https://github.com/kvcache-ai/Mooncake/commit/0135c5a5279fbf2c9b194a382be55111239a9371)）、[#5695](https://github.com/kvcache-ai/Mooncake/pull/5695)（[`08ef32b5`](https://github.com/kvcache-ai/Mooncake/commit/08ef32b5)）、[#5309](https://github.com/kvcache-ai/Mooncake/pull/5309)（[`daad7871`](https://github.com/kvcache-ai/Mooncake/commit/daad78711243dd5cf05cd541a0d0e487a4a23412)）、[#5310](https://github.com/kvcache-ai/Mooncake/pull/5310)（[`c0e80e2b`](https://github.com/kvcache-ai/Mooncake/commit/c0e80e2b997e4cd0907355f54bd4c4180e3e190f)）、[#4974](https://github.com/kvcache-ai/Mooncake/pull/4974)（[`bfef845c`](https://github.com/kvcache-ai/Mooncake/commit/bfef845c)）

- **解决什么痛点**：生产开启 HA 后，快照一发布就同步删光海量旧 OpLog 会把 etcd 打出毛刺；节点挂载/卸载先改内存再写日志，遇写队列背压会丢日志导致主备漂移；备机追赶每读一页就休眠一次拖慢故障切换；S3 快照 404 空响应体还会直接打断回退到上一个完整快照的恢复链。另外，实验性 Redis HA 此前仅支持单主单从且缺少集群路由能力。
- **核心改动**：
  1. **OpLog 写前校验预留、异步限速裁剪与编解码减负**：
     - **先验后改防漂移**：`MountSegment`/`ReMountSegment`/`UnmountSegment` 改为先构造并校验日志记录、预留写队列名额后再改内存状态；校验不通过返回 `INVALID_PARAMS`，队列满直接背压返回 `TASK_PENDING_LIMIT_EXCEEDED`，卸载清理延后到退休日志落盘后再调度（[#5555](https://github.com/kvcache-ai/Mooncake/pull/5555)）。
     - **后台限速裁剪**：快照发布后只推进受租约保护的压缩水位线，真正的物理删除交给 Leader 后台工作线程分批限速执行，默认每批 10 个 batch、上限 50 batches/s（`oplog_prune_chunk_batch_count=10`、`oplog_prune_max_batches_per_second=50`），失主时干净退出（[#5432](https://github.com/kvcache-ai/Mooncake/pull/5432)）。
     - **编解码省一半拷贝 & 分阶段监控**：批量 OpLog 编码改为只构建一次 JSON 树和做一次 Base64 编码，省去整批复制与二次 Base64（[#5558](https://github.com/kvcache-ai/Mooncake/pull/5558)）；支持开启 `MOONCAKE_ENABLE_OPLOG_PERF_METRICS` 区分编码、解码与后端事务三段耗时（[#5434](https://github.com/kvcache-ai/Mooncake/pull/5434)）。
  2. **备机连续追赶、安全更新与快照容错**：
     - **消除分页休眠**：备机追赶与恢复新增 `--oplog_standby_max_batches_per_poll`（默认 256），分页未追平前连续拉取不每页休眠，并准确区分串行读短暂滞后（`WAITING_FOR_SUFFIX`）与真正缺失历史，避免误判损坏（[#5433](https://github.com/kvcache-ai/Mooncake/pull/5433)）。
     - **etcd 限额、S3 404 容错与安全更新**：新增 `--etcd_max_send_message_bytes`（默认 2 MiB，[#5292](https://github.com/kvcache-ai/Mooncake/pull/5292)）；11 月 1 日将 etcd wrapper 的 Go 工具链升级到 `go1.26.10` 修复证书链验证漏洞 **CVE-2026-111943**（[#5054](https://github.com/kvcache-ai/Mooncake/pull/5054)）；S3 快照缺失对象返回无响应体 404 时准确归类为缺失而非基础设施故障，使恢复能正常回退到上一份完整快照（[#5608](https://github.com/kvcache-ai/Mooncake/pull/5608)）；同步发布独立 HA 设计与恢复边界文档（[#5695](https://github.com/kvcache-ai/Mooncake/pull/5695)）。
  3. **Redis HA 接入 Cluster 拓扑（含破坏性配置变更）**：收紧 `HaKvBackend` 写确认契约（同物理连接执行 Lua + `WAIT`，未知结果严禁重放，[#5270](https://github.com/kvcache-ai/Mooncake/pull/5270)），随后引入支持 `CLUSTER SHARDS`/`MOVED`/`ASK` 重定向的 `RedisClusterClient`，兼容 `redis+cluster://` 地址并强制 fail-closed 副本确认（[#5489](https://github.com/kvcache-ai/Mooncake/pull/5489)）。
  4. **权重亲和与对象副本恢复元数据铺路**：持久化逐 key 驻留亲和（`residency_affinity_ids`，[#4974](https://github.com/kvcache-ai/Mooncake/pull/4974)）、权重驻留策略与 HA 状态（[#5309](https://github.com/kvcache-ai/Mooncake/pull/5309)）及对象上传/清理恢复账本与 v3 快照（[#5310](https://github.com/kvcache-ai/Mooncake/pull/5310)）。
- **使用影响与注意事项**：
  - **Redis HA 破坏性变更**：升级后 Redis HA **必须显式指定 `--ha_redis_expected_replicas_per_shard=N`**（如 3 主各 2 从则填 2），Cluster 模式要求使用 DB 0；且截至月底旧版 `OpLogBatchStorage` 回读路径尚未提供端到端副本 ACK 穿透保证，Redis HA 仍应按实验能力评估。
  - **权重与对象恢复兼容边界**：[#5309](https://github.com/kvcache-ai/Mooncake/pull/5309) 升级了权重持久化 schema，**不兼容旧开发快照**；[#5310](https://github.com/kvcache-ai/Mooncake/pull/5310) 仅完成恢复账本持久化，尚未接通线上对象副本 PUT/GET RPC，promotion 若遇到对象恢复记录会返回 `NOT_SUPPORTED`。
- **建议验证**：核对实际构建出的 `libetcd_wrapper.so` Go 版本已含 CVE 修复；在大积压下验证限速裁剪对 etcd 延迟的影响与备机连续追赶耗时；演练 OpLog 队列满时的 `Mount/Unmount` 背压行为及 S3 最新快照丢失时的回退恢复。

---

### 6. EngramStore 落地分布式后端：从本地表升级到节点分片 RDMA（`deepep_rdma`）

> **类型**：新特性 ｜ **默认生效**：否（需通过 `mooncake.engram` 显式配置启用） ｜ **关注度**：⭐ 重点
>
> **关联**：[#4701](https://github.com/kvcache-ai/Mooncake/pull/4701)（[`e33fe7b8`](https://github.com/kvcache-ai/Mooncake/commit/e33fe7b8)）、[#5308](https://github.com/kvcache-ai/Mooncake/pull/5308)（[`c5de45e7`](https://github.com/kvcache-ai/Mooncake/commit/c5de45e7)）、[#5129](https://github.com/kvcache-ai/Mooncake/pull/5129)（[`486b6c6e`](https://github.com/kvcache-ai/Mooncake/commit/486b6c6e)）

- **解决什么痛点**：大模型超大 Embedding / Engram 查表动辄超出单机内存上限，需要一种模型无关、不绑死框架的统一字节行存储接口，并能把表按节点自动分片后通过高速 RDMA 直接查表回填到 GPU，且兼容 CUDA Graph 回放。
- **核心改动**：
  1. **统一表接口与本地后端（月初奠基）**：推出 `EngramStore` 统一 API，按命名空间与表名声明 `{num_rows, row_bytes}`，以统一 `lookup(table_ids, row_ids, output, stream=..., offsets=...)` 接口把 `[T, K]` 行号查表写入调用方 `[T, K, R]` `uint8` 输出（[#4701](https://github.com/kvcache-ai/Mooncake/pull/4701)）。本地模式下 CPU 同步查表，CUDA 通过整表 mmap + host 固定页和 gather 核函数支持 CUDA Graph 回放；中旬补齐错误重试与资源释放修复（[#5308](https://github.com/kvcache-ai/Mooncake/pull/5308)）。
  2. **节点分片 `deepep_rdma` 分布式后端（月底闭环）**：新增不可变扁平配置 `EngramStoreConfig`，在保留 `backend="local"` 的同时推出 `backend="deepep_rdma"` 远端后端（[#5129](https://github.com/kvcache-ai/Mooncake/pull/5129)）。支持 `assignment="auto"` 由 Mooncake Master 按注册顺序自动凑满 `group_size` 节点分配 `group_id`/`shard_id`（亦支持 `manual` 手动指定）；初始化阶段调用 `populate_and_sync` 建立同机内存共享与跨机 RDMA/NCCL GIN 通信，**运行时 `lookup` 完全不访问 Master**。上游已联合伴随 SGLang 集成（`sgl-project/sglang#47673`）在双 TP4/EP4 Qwen3.8-Flash-Next-FP8 上完成 208 条请求、144 次 CUDA Graph 回放与逐 token 对齐验证。
- **使用影响与注意事项**：
  - 远端后端依赖外部兼容的 PyTorch / DeepEP / NCCL GIN 运行时，网卡沿用现有 NCCL 配置；保留参数 `store_client` 仍不支持。
  - Master 存活期间，节点重启后可在前代租约过期后沿用原 `group_id`/`shard_id` 重新加入，但**不支持在线动态重分片、透明单点故障无感接管及跨 Master 重启持久化**；自动模式仅按顺序编组，暂不做拓扑亲和或负载均衡优化。
  - 普通 KV Cache Pool 与 vLLM 默认 KV connector 不受该特性影响。
- **建议验证**：有 Engram 架构模型需求的团队可分别验证 `local` 与 `deepep_rdma`（`auto`/`manual`）下的多卡共享分配、CUDA Graph 回放、`-1` 掩码行保底及节点重启重入流程。

---

### 7. 多硬件生态与高性能网络底座：RDMA THP、CUDA DMA-BUF、MNNVL 安全域与异构卡支持

> **类型**：新特性 / 性能优化 / 可靠性修复 ｜ **默认生效**：基础页 RDMA 全局段 THP、TENT CUDA DMA-BUF 自动路由、CUDA IPC UUID、MNNVL 域校验与 MLU/CXI 修复默认生效；客户端缓冲 THP、注册复用与昇腾单段路由需显式开启 ｜ **关注度**：⭐ 重点
>
> **关联**：[#5151](https://github.com/kvcache-ai/Mooncake/pull/5151)（[`206d6340`](https://github.com/kvcache-ai/Mooncake/commit/206d6340a8b578f44519ccef90bdbfe8483d0231)）、[#5505](https://github.com/kvcache-ai/Mooncake/pull/5505)（[`2a92d793`](https://github.com/kvcache-ai/Mooncake/commit/2a92d793)）、[#5457](https://github.com/kvcache-ai/Mooncake/pull/5457)（[`1907e322`](https://github.com/kvcache-ai/Mooncake/commit/1907e322157b204250271dae1c037fb6a32e32d0)）、[#5523](https://github.com/kvcache-ai/Mooncake/pull/5523)（[`54f59029`](https://github.com/kvcache-ai/Mooncake/commit/54f59029)）、[#5113](https://github.com/kvcache-ai/Mooncake/pull/5113)（[`03ff9567`](https://github.com/kvcache-ai/Mooncake/commit/03ff9567)）、[#5470](https://github.com/kvcache-ai/Mooncake/pull/5470)（[`f4a22077`](https://github.com/kvcache-ai/Mooncake/commit/f4a220777e142b0c715058cdc6ee18e73b582715)）、[#5646](https://github.com/kvcache-ai/Mooncake/pull/5646)（[`2e3eb3ea`](https://github.com/kvcache-ai/Mooncake/commit/2e3eb3ea98ad7f04c11d8dea32912e607f5c32a4)）、[#5387](https://github.com/kvcache-ai/Mooncake/pull/5387)（[`d0d67f7f`](https://github.com/kvcache-ai/Mooncake/commit/d0d67f7f0edcd50c4d2158e4b8e4f3e3d367993b)）、[#5417](https://github.com/kvcache-ai/Mooncake/pull/5417)（[`ed1b346b`](https://github.com/kvcache-ai/Mooncake/commit/ed1b346b)）、[#5703](https://github.com/kvcache-ai/Mooncake/pull/5703)（[`19542b6a`](https://github.com/kvcache-ai/Mooncake/commit/19542b6a3ec5edb65fda78dbc036557ce2272dec)）、[#4896](https://github.com/kvcache-ai/Mooncake/pull/4896)（[`8d5159ee`](https://github.com/kvcache-ai/Mooncake/commit/8d5159eee13b03a827fcf578d71b69bd231e1674)）、[#5065](https://github.com/kvcache-ai/Mooncake/pull/5065)（[`b4ee748f`](https://github.com/kvcache-ai/Mooncake/commit/b4ee748f)）、[#5812](https://github.com/kvcache-ai/Mooncake/pull/5812)（[`97f5daf4`](https://github.com/kvcache-ai/Mooncake/commit/97f5daf4)）、[#5454](https://github.com/kvcache-ai/Mooncake/pull/5454)（[`3f732b15`](https://github.com/kvcache-ai/Mooncake/commit/3f732b158e991fa6b7625258710f7e3195f5a340)）、[#5170](https://github.com/kvcache-ai/Mooncake/pull/5170)（[`5a5761a0`](https://github.com/kvcache-ai/Mooncake/commit/5a5761a011d698bed92d25045e8d7e3c2aad1496)）、[#5838](https://github.com/kvcache-ai/Mooncake/pull/5838)（[`85be7b4f`](https://github.com/kvcache-ai/Mooncake/commit/85be7b4fbd40b1a7b0baa46c733bb0de81d85092)）

- **解决什么痛点**：生产异构集群的底层摩擦点在 11 月被逐一清障——4 KiB 基础页注册大块 RDMA 缓冲容易撑爆网卡页表预算（如 Pensando 网卡每口仅约 3 GiB 预算）；使用 NVIDIA Open Kernel Modules 而未装 `nvidia_peermem` 的节点在 TENT 下注册显存直接 `EFAULT`；Store 和 PD 共用 Classic TE 时重叠内存注销互相踩踏；MNNVL 多域集群缺少物理边界校验容易把副本分配到不可达域；多卡跨进程 `CUDA_VISIBLE_DEVICES` 映射不一致以及昇腾大集群连接数爆炸。
- **核心改动**：
  1. **RDMA 透明大页（THP）与 TENT CUDA DMA-BUF 补齐**：基础页 RDMA 全局段改为默认请求 THP 并按 2 MiB / 16 MiB 对齐（[#5151](https://github.com/kvcache-ai/Mooncake/pull/5151)）；新增可选环境变量 `MC_STORE_MADV_HUGEPAGE`（默认关）为 RDMA 客户端本地缓冲区也开启 2 MiB THP，解决大本地缓冲 `ibv_reg_mr()` 报 `EINVAL` 的最后一公里（[#5505](https://github.com/kvcache-ai/Mooncake/pull/5505)）；EFA 启用 HugeTLB 时改为并行预填充缩短大池冷启动耗时（[#5457](https://github.com/kvcache-ai/Mooncake/pull/5457)）；TENT 补齐 CUDA `exportDmabuf()`，无 `nvidia_peermem` 时自动走 `ibv_reg_dmabuf_mr()` 完成 GPUDirect RDMA（[#5523](https://github.com/kvcache-ai/Mooncake/pull/5523)），并增加 DMA-BUF MR 偏移回绕告警（[#5113](https://github.com/kvcache-ai/Mooncake/pull/5113)）。
  2. **Store/PD 共用 TE 注册复用与 MNNVL 安全域隔离**：Classic TE 新增可选 `enable_memory_registration_reuse()` 契约，同引擎覆盖区域按租约引用计数共享，最后一份租约释放才物理注销（[#5470](https://github.com/kvcache-ai/Mooncake/pull/5470)）；引入显式物理位置与 `fabric_domain` 安全域校验（`MOONCAKE_FABRIC_DOMAIN`/`MC_RACK`/`MC_TRAY`/`MC_PHYSICAL_GPU`），未带域的请求不分配 MNNVL，复制、迁移、升温和等长 Upsert 均严守同域边界并按同机架/同托盘/同 GPU 亲和分层放置（[#5646](https://github.com/kvcache-ai/Mooncake/pull/5646)）；CUDA IPC 句柄附带物理 GPU UUID，修复跨进程可见卡序号不同引发的映射错卡（[#5387](https://github.com/kvcache-ai/Mooncake/pull/5387)）。
  3. **昇腾、寒武纪 MLU、Slingshot CXI 与运行时细节修复**：昇腾 standalone 新增可选 `ASCEND_STANDALONE_SINGLE_SEGMENT=1` 单段路由（[#5417](https://github.com/kvcache-ai/Mooncake/pull/5417)，需 `ASCEND_BUFFER_POOL=0:0`，8 客户端 × 4 服务端单进程连接对从 32 对压到 8 对），同步修复 TENT UB HugeTLB 段释放（[#5703](https://github.com/kvcache-ai/Mooncake/pull/5703)）；寒武纪 MLU 正式接入 C++ Store（[#4896](https://github.com/kvcache-ai/Mooncake/pull/4896)）并在 TENT 补齐 DMA-BUF RDMA 与退出 IPC 清理（[#5065](https://github.com/kvcache-ai/Mooncake/pull/5065)、[#5812](https://github.com/kvcache-ai/Mooncake/pull/5812)）；修复 HPE Slingshot CXI 初始化与释放顺序（[#5454](https://github.com/kvcache-ai/Mooncake/pull/5454)）、Store 并发调用 libnuma 缓存锁竞争（[#5170](https://github.com/kvcache-ai/Mooncake/pull/5170)）以及嵌入式 HTTP 元数据百分号编码 key 解码问题（[#5838](https://github.com/kvcache-ai/Mooncake/pull/5838)）。
- **使用影响与注意事项**：
  - **MNNVL 配置变化**：MNNVL 挂载若缺失有效物理身份将直接返回 `INVALID_PARAMS`（多卡或 UUID 形式的 `CUDA_VISIBLE_DEVICES` 无法自动推断，必须显式配置环境变量），老 MNNVL 部署升级前需核对配置。
  - **注册复用边界**：`enable_memory_registration_reuse()` 仅适用于 Classic TE 同进程同引擎，不支持 TENT、多进程共享及 `nvmeof`/`barex`，且不允许部分重叠或原地提权。
  - **MLU 写入说明**：C++ Store 当前写入 MLU Tensor 仍走 host staging，非连续 copy 由 Store 内部同步当前 stream，连续输入仍由调用方同步。
- **建议验证**：在无 `nvidia_peermem` 机器上验证 `MC_USE_TENT=1` 的 CUDA RDMA 注册与传输；在 Store/PD 共引擎下验证任意注销顺序与部分重叠拦截；在 MNNVL 或昇腾多卡环境分别回归同域约束与 `ASCEND_STANDALONE_SINGLE_SEGMENT=1` 连接数变化。

---

### 8. Store-RS（独立 Rust 无主存储）走向稳态：代际回收、版本摘要查询与低延迟修复

> **类型**：性能优化 / 可靠性修复 / 架构演进 ｜ **默认生效**：否（需 `WITH_STORE_RS=ON` 构建并设 `MOONCAKE_STORE_BACKEND=rs`） ｜ **关注度**：📌 关注
>
> **关联**：[#5243](https://github.com/kvcache-ai/Mooncake/pull/5243)（[`1903dc7a`](https://github.com/kvcache-ai/Mooncake/commit/1903dc7a60b6136d15b21be17fdc1ee51b884d49)）、[#5649](https://github.com/kvcache-ai/Mooncake/pull/5649)（[`c8bcdbd3`](https://github.com/kvcache-ai/Mooncake/commit/c8bcdbd3)）、[#5729](https://github.com/kvcache-ai/Mooncake/pull/5729)（[`706e4cb1`](https://github.com/kvcache-ai/Mooncake/commit/706e4cb1600f60d7b3d3b22b864b53ead2995fd9)）、[#5622](https://github.com/kvcache-ai/Mooncake/pull/5622)（[`525c9a5c`](https://github.com/kvcache-ai/Mooncake/commit/525c9a5cc29a0bef77df61357a171cd5db3efd49)）、[#5516](https://github.com/kvcache-ai/Mooncake/pull/5516)（[`6076241e`](https://github.com/kvcache-ai/Mooncake/commit/6076241e)）、[#5616](https://github.com/kvcache-ai/Mooncake/pull/5616)（[`f19e6fdc`](https://github.com/kvcache-ai/Mooncake/commit/f19e6fdc6e81aba4762c670270bec1044aad18d6)）、[#5801](https://github.com/kvcache-ai/Mooncake/pull/5801)（[`c2b36083`](https://github.com/kvcache-ai/Mooncake/commit/c2b36083)）、[#5852](https://github.com/kvcache-ai/Mooncake/pull/5852)（[`00a2b8a7`](https://github.com/kvcache-ai/Mooncake/commit/00a2b8a794a026c4ea54675a4f27983175f5ef0c)）、[#5093](https://github.com/kvcache-ai/Mooncake/pull/5093)（[`305c982f`](https://github.com/kvcache-ai/Mooncake/commit/305c982f)）、[#5891](https://github.com/kvcache-ai/Mooncake/pull/5891)（[`ce3eed13`](https://github.com/kvcache-ai/Mooncake/commit/ce3eed13)）、[#5876](https://github.com/kvcache-ai/Mooncake/pull/5876)（[`9b9a9e71`](https://github.com/kvcache-ai/Mooncake/commit/9b9a9e71)）、[#5352](https://github.com/kvcache-ai/Mooncake/pull/5352)（[`46c5eca8`](https://github.com/kvcache-ai/Mooncake/commit/46c5eca82b840745538e072bd20181e0b63036ca)）、[#5643](https://github.com/kvcache-ai/Mooncake/pull/5643)（[`5c012789`](https://github.com/kvcache-ai/Mooncake/commit/5c012789a473336ebe644bee876fd704f5d36d8a)）、[#5641](https://github.com/kvcache-ai/Mooncake/pull/5641)（[`c4688e7e`](https://github.com/kvcache-ai/Mooncake/commit/c4688e7e)）、[#5593](https://github.com/kvcache-ai/Mooncake/pull/5593)（[`6a02ae01`](https://github.com/kvcache-ai/Mooncake/commit/6a02ae01)）、[#5596](https://github.com/kvcache-ai/Mooncake/pull/5596)（[`efc5f14d`](https://github.com/kvcache-ai/Mooncake/commit/efc5f14d)）、[#5763](https://github.com/kvcache-ai/Mooncake/pull/5763)（[`0c6e4b16`](https://github.com/kvcache-ai/Mooncake/commit/0c6e4b16)）

- **解决什么痛点**：10 月引入的无主 Rust Store（`mooncake-store-rs`）本月密集补齐生产级正确性与性能短板，重点解决复用地址被迟到删除误释放、异步删除后存在查询误报存在、冷层落盘记账竞态、非法写误触发淘汰、Redis 路由串行 RTT 和控制面 Nagle 尾延迟。
- **核心改动**：
  1. **代际回收与容量账本保护**：为预留、路由与删除引入含代际信息的 `allocation_id`，物理释放须经 authority 确认与借用 pin 检查（[#5243](https://github.com/kvcache-ai/Mooncake/pull/5243)，同时 `remove_all` 语义改为本节点淘汰）；冷层落盘在设备记账从 reserved 结算到 used 之前拦截并发回收，修复已删对象永久占账与 GC 游标饥饿（[#5649](https://github.com/kvcache-ai/Mooncake/pull/5649)）；非法零长或超段上限的 PUT 提前拦截不再误触发淘汰（[#5729](https://github.com/kvcache-ai/Mooncake/pull/5729)）；bundle 清理先删 payload 再删 manifest（[#5622](https://github.com/kvcache-ai/Mooncake/pull/5622)），并保护重启继任者的内存与 Etcd 索引（[#5643](https://github.com/kvcache-ai/Mooncake/pull/5643)、[#5641](https://github.com/kvcache-ai/Mooncake/pull/5641)）。
  2. **存在性摘要查询、Redis 流水化与尾延迟修复**：存在性检查尊重远程删除标记并改为轻量版本摘要比对（`live_version > delete_version`，免全量 route 序列化），遇到旧节点仅对单个 `(key, authority)` 单元格降级全读（[#5516](https://github.com/kvcache-ai/Mooncake/pull/5516)、[#5616](https://github.com/kvcache-ai/Mooncake/pull/5616)、[#5801](https://github.com/kvcache-ai/Mooncake/pull/5801)）；纯元数据 Redis 路由查询流水化每批最多 256 个 `HGET`（[#5852](https://github.com/kvcache-ai/Mooncake/pull/5852)）；CLOCK 空位分配优化为摊销 O(1)（[#5093](https://github.com/kvcache-ai/Mooncake/pull/5093)）。月底修复 Tonic 控制面接收 socket 未真正开启 `TCP_NODELAY` 引发的 Nagle 尾延迟（[#5891](https://github.com/kvcache-ai/Mooncake/pull/5891)）以及 Classic TE 延迟批清理返回 `rc=5` 被误判失败的问题（[#5876](https://github.com/kvcache-ai/Mooncake/pull/5876)），并对齐了昇腾 TENT 直通读写与默认 `prefer_local=false`（[#5352](https://github.com/kvcache-ai/Mooncake/pull/5352)）。
- **使用影响与注意事项**：Store-RS 与默认 C++ Master Store 是完全独立的双轨实现，C++ 集群不会自动受益于上述改动；[#5243](https://github.com/kvcache-ai/Mooncake/pull/5243) 仍留有两个已知未闭环的延迟发布边界（见 PR 忽略回归测试），混合版本恢复需独立验收。
- **建议验证**：仅针对评估 Store-RS 的团队，重点回归偏移复用下的迟到删除、删后立刻查存在、256 边界批量 Redis 路由、控制面小包 RPC p99 延迟以及 RDMA 下的 Classic `freeBatchID` 延迟释放路径。

---

## 三、模块演进与场景影响速查

### 1. 按 Store 子系统汇总

| 子系统 | 11 月关键变化 |
| :--- | :--- |
| **数据路径（PUT/GET/Cache）** | 新增无 GIL `KeyProber` 前缀探测；Classic RDMA 小碎片自动流水 Gather；POSIX DFS 读直落用户 host buffer；单 key 多副本重叠写；同进程 offload 改走 `memcpy`；NoF 支持非连续切片 DMA；修复 Python typed buffer 截短与 Release 兼容字段丢失。 |
| **存储后端（SSD / DFS / 对象存储）** | Bucket 支持多盘逐盘配额、`packed`/`aligned` 直写、4096 分片索引防卡顿、默认策略切 LRU 与全死桶回收；三大本地 SSD 后端新增流式写；SSD/DFS 支持并发合并读；OffsetAllocator 读合并为单次 I/O；坏盘整层隔离；抽离 `NvmeKvObjectStore`；接入单 target KVCS 与有界 `ObjectStorageBackend` 基础层。 |
| **内存管理与淘汰** | Master 淘汰升级为 512 分片并发 + 事件驱动 0 ms 连续回收；补齐 `--eviction_worker_threads`；修复落盘与自愈查询误续 10 s 读租约；重复 PUT 自动续租；`ObjectMetadata` 瘦身省 24 B/key + 动态副本懒分配；KV 事件收敛至路由写守卫并新增 `--metrics_key_groups`。 |
| **网络传输与异构设备** | RDMA 全局段默认 THP、客户端缓冲新增可选 `MC_STORE_MADV_HUGEPAGE`；EFA HugeTLB 并行预填充；TENT 补齐无 `nvidia_peermem` 的 CUDA DMA-BUF RDMA；Classic TE 可选注册租约复用；MNNVL 强制 `fabric_domain` 物理安全域；CUDA IPC 改按物理 UUID 识别；昇腾单段路由、寒武纪 MLU 接入与 CXI 修复。 |
| **高可用（HA）与稳定性** | 段变更写前校验预留防丢 OpLog；OpLog 改为后台限速裁剪并省去二次 Base64；备机连续分页追赶不休眠；S3 快照 404 空响应体容错回退；etcd wrapper 升级 Go 1.26.10 修复 CVE-2026-111943；Redis HA 支持 Cluster 拓扑（强制配副本数）；客户端会话与心跳/卸载锁彻底解耦；DrainJob 支持热 key/硬固定迁移与失败换盘。 |
| **API、配置与兼容性** | Python 迁移 nanobind 并支持可选 `cp312-abi3`；开放 DrainJob Python/C 控制 API 与 Master RPC 批量 soft-pin；新增 `EngramStoreConfig` 与 `deepep_rdma` 分布式后端；`DataProto` 支持跨 rank 分片登记；**需注意默认/破坏性变更**：SSD Bucket 默认由 FIFO 变 LRU、Redis HA 强制 `--ha_redis_expected_replicas_per_shard`、MNNVL 强制物理身份配置、权重开发快照 schema 升级不兼容。 |

### 2. 对推理业务场景的影响

| 推理场景 | 影响判断与建议 |
| :--- | :--- |
| **KV Cache Pool & 大规模对象** | **收益最显著**：事件驱动 + 并发淘汰、4096 分片 SSD 索引、元数据瘦身与会话锁解耦直接缓解千万～亿级对象下的满载失败与卡顿；优先回归纯内存、HA、SSD 落盘三种模式的满载稳定性与净 RSS。 |
| **vLLM / SGLang 与 PD 分离** | **高度相关**：vLLM 长上下文前缀探测强烈建议对接 `KeyProber` 解放 Rank 0 GIL；Store 与 PD 共用 Classic TE 可启用注册复用消除注销踩踏；SGLang Engram 模型可评估 `EngramStore` `deepep_rdma` 后端；MNNVL PD 集群升级前务必核对 `fabric_domain` 环境变量。 |
| **高并发 GET/PUT** | 并发冷读合并、OffsetAllocator 单次批读、同进程 `memcpy`、多副本重叠写与 POSIX DFS 直读共同降低 I/O 放大和 CPU 拷贝；高并发混合读写下建议优先回归 `NDEBUG` Release 兼容字段与 `typed buffer` 字节完整性。 |
| **DRAM + SSD 多级缓存与回读** | 11 月演进最密集的领域：落盘查询不再误续 10 s 租约解决了满内存写不进去的顽疾，默认切 LRU 利好前缀命中，多盘/直写/流式写/全死桶回收和坏盘隔离齐备；注意全死桶回收对旧目录重启暂禁用，且 `offload_on_evict` 仍走串行淘汰。 |
| **RDMA / GPU / NPU 传输** | 无 `nvidia_peermem` 的新内核 GPU 节点可验证 TENT CUDA DMA-BUF；RDMA 网卡页表吃紧的机型（如 Pensando RoCE）可开启 `MC_STORE_MADV_HUGEPAGE`；昇腾大集群可开启 `ASCEND_STANDALONE_SINGLE_SEGMENT=1` 压降连接数；MLA kv-split 主机池现已可用 NoF 副本。 |

---

## 四、值得跟踪的在途工作（截至 11 月末尚未合入）

以下高关注度 PR 截至 **2026-11-30** 均处于未合入状态，不计入 11 月已交付能力，建议持续跟踪：

- **[#5339](https://github.com/kvcache-ai/Mooncake/pull/5339)（[RFC #5444](https://github.com/kvcache-ai/Mooncake/issues/5444)）有界并行整桶 SSD 落盘**：拟引入 `OFFLOAD_WRITE_WORKERS` 实现独立桶并行落盘（11 月已先合入前置保护 [#5337](https://github.com/kvcache-ai/Mooncake/pull/5337)），将直接决定多盘 SSD 写入吞吐上限。
- **[#4291](https://github.com/kvcache-ai/Mooncake/pull/4291)（[RFC #5394](https://github.com/kvcache-ai/Mooncake/issues/5394)）HA 备机重载免全表扫描**：客户端会话重构的最后一块拼图，拟按索引分批重新认领段资源，降低大集群 HA 切主后的重连尾延迟。
- **[#5716](https://github.com/kvcache-ai/Mooncake/pull/5716)（[RFC #5668](https://github.com/kvcache-ai/Mooncake/issues/5668)）原生有界异步内存 Batch Get**：拟提供异步内存批量读取句柄，让推理层计算与 KV 传输真正并行重叠。
- **[#5507](https://github.com/kvcache-ai/Mooncake/pull/5507)（[RFC #2479](https://github.com/kvcache-ai/Mooncake/issues/2479)）已注册 CUDA/MLU Tensor 免主机中转直写 RDMA**：拟在 TENT RDMA 写路径省去 D2H 暂存拷贝，缓解高并发 GPU/MLU PUT 的主机内存带宽瓶颈。
- **[#5941](https://github.com/kvcache-ai/Mooncake/pull/5941) & [#5944](https://github.com/kvcache-ai/Mooncake/pull/5944)（Draft）SSD 预取与自愈收尾**：前者补齐共享 standalone 监听器的磁盘副本校验入口，后者探索复用前台 SSD 读出的数据直接升温至 DRAM，避免二次读盘。
- **[#4927](https://github.com/kvcache-ai/Mooncake/pull/4927)（租约过期读按副本身份复核）& [#5053](https://github.com/kvcache-ai/Mooncake/pull/5053)（HA 超大修复记录放宽条目上限）**：分别面向长尾慢读减少 `-707` 误报，以及消除大规模 HA 恢复修复集超 1024 条上限的风险。

---

## 五、统计口径与代码基线

- **时间范围与提交基线**：按 Asia/Shanghai 完整自然月 `[2026-11-01 00:00, 2026-12-01 00:00)` 核对官方 `kvcache-ai/Mooncake` 主分支全部 **338 条提交**，区间覆盖月初前置基线 [`d0144780`](https://github.com/kvcache-ai/Mooncake/commit/d01447808d10af78011e9203d53796a15a032a03) 至月末基线 [`8711b303`](https://github.com/kvcache-ai/Mooncake/commit/8711b303a21c83a9305f476a019d5593b17cc2e0)（[完整对比](https://github.com/kvcache-ai/Mooncake/compare/d01447808d10af78011e9203d53796a15a032a03...8711b303a21c83a9305f476a019d5593b17cc2e0)）。已完整补齐 11-01、11-16 ~ 11-22 与 11-30 全部 Store 提交，并严格剔除 10 月末跨周提交。
- **官方 Release 对照**：

| Release 标签 | 发布时间（北京时间） | 对应提交基线 | 与 11 月末 main（`8711b303`）差距 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| [v0.3.14-pre-4](https://github.com/kvcache-ai/Mooncake/releases/tag/v0.3.14-pre-4) | 2026-11-03 00:34 | [`7d4670b6`](https://github.com/kvcache-ai/Mooncake/commit/7d4670b67152cab643caa9a81e70bca39c782e8e) | 早于正式版与月末 main | Python `0.3.14rc4` 预发布候选包 |
| [v0.3.14](https://github.com/kvcache-ai/Mooncake/releases/tag/v0.3.14) | 2026-11-03 19:15 | [`e1ea5d31`](https://github.com/kvcache-ai/Mooncake/commit/e1ea5d31bb5e46ff2df9f90e7c2fbaf52fcdee8c) | 落后 **303 个提交** | 正式稳定版（`release/v0.3.14`），仅含 11 月初 KVCS、分层读窗、重复 PUT 续租等，**不含中后期绝大部分新特性与修复** |
| [npu-v0.3.14.post1](https://github.com/kvcache-ai/Mooncake/releases/tag/npu-v0.3.14.post1) | 2026-11-24 06:21 | [`f19e6fdc`](https://github.com/kvcache-ai/Mooncake/commit/f19e6fdc6e81aba4762c670270bec1044aad18d6) | 落后 **84 个提交** | 昇腾 NPU 独立热修包，**不含 11-24 ~ 11-30 的事件驱动淘汰、SSD 流式写/默认 LRU/全死桶回收、KeyProber、EngramStore 远端后端等** |

- **过滤与验证边界**：本报告仅收录 Store、Store-RS 以及直接改变 Store 数据路径、内存注册与安全边界的集成/传输改动，纯 Transfer Engine、Conductor、EP、PG、Reshard 与常规 CI/文档整理不凑入特性正文。文中引用的性能数字均严格取自上游 PR 实测记录，本报告未在本地硬件环境复跑 RDMA、NVMe/SPDK、GPU/NPU 或端到端推理基准，生产升级前请按目标硬件与业务流量完成独立对照验证。
