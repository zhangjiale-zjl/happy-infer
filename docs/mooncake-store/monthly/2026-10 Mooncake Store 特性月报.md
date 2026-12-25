---
title: "2026-10 Mooncake Store 特性月报"
slug: "mooncake-store-monthly-2026-10"
collection: mooncake
category: 月报
doc_stage: Research
tags:
  - Mooncake Store
  - 月报
---
# 2026-10 Mooncake Store 特性月报

统计月份：2026-10

## 核心摘要

- **C++ Store 完成一次实际架构切换**：月底 MasterService 已使用 tenant namespace、独立 key slot、Evictor 与 TenantQuotaPolicy；对象访问、在途任务和淘汰索引进入运行路径。集中式 Master 与部分全局锁仍然存在，不能理解为已经去中心化或无锁。[#4887](https://github.com/kvcache-ai/Mooncake/pull/4887)
- **SSD 冷层有完整功能演进**：新增 S3-compatible offload，修复跨 heartbeat 延迟任务丢失，并增加默认关闭的 exist-triggered SSD→DRAM 预取。GET 可触发后台提升，但当前 GET 不等待提升完成；是否降低推理延迟需要实测。[#4494](https://github.com/kvcache-ai/Mooncake/pull/4494)、[#3009](https://github.com/kvcache-ai/Mooncake/pull/3009)、[#4272](https://github.com/kvcache-ai/Mooncake/pull/4272)
- **共享存储与架构实验都有新增入口**：C++ Store 支持 DFS-only 放置、3FS adapter batching；另有默认不构建、不启用的独立 Store-RS。DFS allocator 尚不能跨 Master restart/HA 重建，Store-RS 也不等于 C++ Store 的兼容替换。[#4637](https://github.com/kvcache-ai/Mooncake/pull/4637)、[#4498](https://github.com/kvcache-ai/Mooncake/pull/4498)、[#4254](https://github.com/kvcache-ai/Mooncake/pull/4254)
- **GPU/异构客户端的数据路径更明确**：EGM Provider 可同时配置本地 staging buffer，NVLink/RDMA GPU ranged read 可有条件绕过 staging，HCA/NUMA affinity 默认关闭；另有 Store multi-buffer 按 endpoint 合批及设备目标 hot-cache 安全修复。[#4859](https://github.com/kvcache-ai/Mooncake/pull/4859)、[#3431](https://github.com/kvcache-ai/Mooncake/pull/3431)、[#4631](https://github.com/kvcache-ai/Mooncake/pull/4631)、[#4799](https://github.com/kvcache-ai/Mooncake/pull/4799)
- **缓存控制和资源管理能力扩展**：LastHitOnly probe、独立 soft-pin/unpin、KV 事件 session 标签、结构化 byte-range 读取及 C/Rust multi-buffer API 均有合入；托管权重 revision 生命周期已接入 Master RPC/C++ client，但 Python 托管门面、自动迁移策略以及部分 DFS bucket 保护仍有未完成工作。[#4314](https://github.com/kvcache-ai/Mooncake/pull/4314)、[#4858](https://github.com/kvcache-ai/Mooncake/pull/4858)、[#4313](https://github.com/kvcache-ai/Mooncake/pull/4313)
- **生产升级重点是 HA 与兼容性回归**：慢 RPC 移出 IO 线程，长 catch-up 持续续租，SIGTERM drain 后释放 leader lease，checksum 贯穿 HA，etcd 支持 TLS/mTLS。旧 Master snapshot 入口已删除，RPC/FFI 与权重快照格式有配套升级要求；十月发布的是 0.3.14 测试预发布，不能用 release 名称代替月底 main 基线。[#4601](https://github.com/kvcache-ai/Mooncake/pull/4601)、[#4814](https://github.com/kvcache-ai/Mooncake/pull/4814)、[#4889](https://github.com/kvcache-ai/Mooncake/pull/4889)、[#4945](https://github.com/kvcache-ai/Mooncake/pull/4945)

## 覆盖检查与代码基线

按 Asia/Shanghai 自然月核对官方 `main`，committer 时间范围为 `[2026-10-01 00:00, 2026-11-01 00:00)`。完整检查该范围的 **269 条 first-parent 主分支提交**，由提交关联 PR，再对 Store、Store-RS 及直接改变 Store 的 integration/transfer 改动筛选和阅读重点 diff。PR 编号以主分支实际可达提交为合入证据，未合入工作另列。

汇总输入包括十月 5–11、12–18、19–25 日三篇已有周报；另核对 1–4 日和 26–31 日。**1–4 日主分支没有符合该时间范围的提交**，这一结论来自 Git 历史检查；26–31 日的 namespace 切换、SSD 预取、权重管理、HA lease release、结构化范围读取和 etcd TLS 均纳入本月报告。结论统一使用月底有效代码，不按周分段。

月初前置基线：[0d1a804](https://github.com/kvcache-ai/Mooncake/commit/0d1a8040faebb7c127c8901840a38c2ff57e80c5)；**月末基线：[d014478](https://github.com/kvcache-ai/Mooncake/commit/d01447808d10af78011e9203d53796a15a032a03)**。11 月提交不计入十月已合入能力。规模较大的 Store-RS 采用路由、backend selection、cold-tier 与运行入口抽查，不声称逐行审阅整个新实现。

官方十月发布 [v0.3.14-pre](https://github.com/kvcache-ai/Mooncake/releases/tag/v0.3.14-pre)、[v0.3.14-pre-2](https://github.com/kvcache-ai/Mooncake/releases/tag/v0.3.14-pre-2)、[v0.3.14-pre-3](https://github.com/kvcache-ai/Mooncake/releases/tag/v0.3.14-pre-3)，分别为测试预发布；pre-3 页面关联 `f3d8166`，不等同于本报告月底 main。发布页的稳定 Latest 仍为 [v0.3.13.post1](https://github.com/kvcache-ai/Mooncake/releases/tag/v0.3.13.post1)。选择 wheel 时需核对其 source commit、构建开关与实际导出 API。

本次为代码调研，未执行 RDMA、SPDK、GPU/NPU/XPU、S3 或推理硬件基准。下文的优化机制可以从代码解释；未给出证据的吞吐、CPU、内存和端到端收益均为“暂无法从代码确认”。纯 TE/Conductor/Reshard、CI、格式、普通文档和测试整理不作为 Store 特性列项。

## 关键变化

### 1. C++ Master：tenant namespace、per-key route 与统一 Evictor 正式接入

相关：

- PR：[运行切换 #4887](https://github.com/kvcache-ai/Mooncake/pull/4887)；同一架构链包括 [object route #4585](https://github.com/kvcache-ai/Mooncake/pull/4585)、[accessor #4717](https://github.com/kvcache-ai/Mooncake/pull/4717)、[namespace #4721](https://github.com/kvcache-ai/Mooncake/pull/4721)、[Evictor #4811](https://github.com/kvcache-ai/Mooncake/pull/4811)、[quota policy #4809](https://github.com/kvcache-ai/Mooncake/pull/4809)，合并分析。
- Commit：[45bbc5d](https://github.com/kvcache-ai/Mooncake/commit/45bbc5d)、[f8c9007](https://github.com/kvcache-ai/Mooncake/commit/f8c9007)、[cc6b43e](https://github.com/kvcache-ai/Mooncake/commit/cc6b43e)。
- Design：[月底 metadata management](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/design/store/metadata-management.md)。
- 模块：MasterService、metadata::Namespace、route::ObjectRoute/KeySlot、eviction::Evictor、TenantQuotaPolicy。

**改了什么：**对象元数据以 tenant namespace 组织，Master 的 accessor、cursor、在途任务、内存淘汰和 quota 均已接到这一层。每个对象的内容与运行中状态分别表达，不再由原来的全局 metadata shard 作为对象生命周期的持有边界。

**关键实现：**route 的 1024 个 stripe 用于定位/创建/移除 slot，slot 自身持有对象锁和 generation。访问 metadata 时取得 key guard；异步操作持有 ObjectRef，回调校验 generation，避免同名 key 删除重建后误改新对象。namespace 持有在途对象链表与 lease eviction index，淘汰按 100ms lease bucket 由早到晚寻找候选，group 通过索引共同处理。策略判断、实际回收和统计观察分开；回收选择 inline、HA OpLog 或 SSD offload 路径。**tenant quota 淘汰在 HA 下同样通过 OpLog**，不再绕开持久化路径。

TenantQuotaPolicy 管理 admission、增长/结算、Upsert 替换记账与水位维护，覆盖 PUT、copy/move 和 promotion 的分配；未启用多租户时不挂 quota policy。NoF 淘汰仍有独立遍历，不能称为所有介质完全统一。`master_state_mutex_` 仍保留，namespace 创建后保留至 service 生命周期结束。

**为什么重要：**大规模 object 管理、租户隔离和淘汰不必持续依赖宽范围 shard 扫描与锁。新的 generation 边界也直接影响 durable callback、offboarding 和并发重建的正确性。

**实际影响：**高并发 GET/PUT、quota 触发、百万级对象和压力淘汰都需要回归；锁竞争和扫描成本有结构性变化，但不能据此给出吞吐增幅。soft pin/offload 中的对象仍可能反复占据淘汰索引前部，相关优化尚未合入，见待跟踪项。

**关注度：高。**验证多租户同 key、并发 remove/recreate、HA quota eviction、group lease/soft pin、offload backlog、namespace 数量增长，以及 PUT/GET p99、Master CPU、每对象 metadata 内存和淘汰一轮耗时。

### 2. 冷层闭环：S3 offload、延迟任务保存与可选 SSD→DRAM 预取

相关：

- PR：[S3 #4494](https://github.com/kvcache-ai/Mooncake/pull/4494)、[延迟任务 #3009](https://github.com/kvcache-ai/Mooncake/pull/3009)、[尾桶 flush #4673](https://github.com/kvcache-ai/Mooncake/pull/4673)、[SSD 预取 #4272](https://github.com/kvcache-ai/Mooncake/pull/4272)、[LOCAL_DISK 自愈 #3889](https://github.com/kvcache-ai/Mooncake/pull/3889)。
- Commit：[3aa0f71](https://github.com/kvcache-ai/Mooncake/commit/3aa0f71)、[20196fc](https://github.com/kvcache-ai/Mooncake/commit/20196fc)、[3cf058d](https://github.com/kvcache-ai/Mooncake/commit/3cf058d)、[f751cff](https://github.com/kvcache-ai/Mooncake/commit/f751cff)、[09a570d](https://github.com/kvcache-ai/Mooncake/commit/09a570d)。
- Issue / Design：[#3006](https://github.com/kvcache-ai/Mooncake/issues/3006)、[#3709](https://github.com/kvcache-ai/Mooncake/issues/3709)、[SSD prefetch](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/design/store/ssd-prefetch.md)、[对象存储 offload](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/deployment/object-storage-offload.md)。
- 模块：RealClient、FileStorage、BucketStorageBackend、S3ObjectStorageAdapter、promotion RPC。

**改了什么：**远端冷层可选择 S3-compatible adapter；不足一桶的 offload 对象可跨 heartbeat 保留任务身份；可选当周期写出尾桶；SSD-only 对象可以提前提升到 holder 的 DRAM。上述功能分别改变 backend、任务闭环和热冷层调度，不是一个自动启用的统一多级策略。

**关键实现：**

- S3 使用 SigV4、iovec upload、range read、有界 curl multi 和 LIST/XML 校验。`MOONCAKE_DISTRIBUTED_FS_TYPE=s3` 在 FileStorage 初始化时选择 backend；OSS adapter 独立保留。可重试 transient 错误最多尝试三次，已发出后超时的 PUT 不直接重发；凭证初始化后不自动热刷新。
- `deferred_task_by_storage_key_` 使未满桶的 key、size 与 task 一起延续，fresh task 与新尺寸同步替换旧条目，终止/失败走清理或 NACK。`MOONCAKE_OFFLOAD_FLUSH_PARTIAL_BUCKETS=1` 允许本轮提交非空尾桶，默认 0，代价是更多小文件和 metadata。
- `enable_ssd_prefetch` **默认 false**。开启后，exist API 的 `ExistOptions.prefetch_to_memory=true` 可提交 best-effort 后台工作；后台只读查询筛选有完整 LOCAL_DISK、没有 MEMORY、尺寸大于零的对象，再让实际 owner 从自己的冷层读入 DRAM，复用 PromotionAllocStart→BatchLoad→PromotionWrite→NotifyPromotionSuccess。固定 worker pool、tenant-key 去重/冷却和 Master 在途上限约束任务规模。该只读发现查询本身不发 read lease，也不增加命中热度。
- 开启预取时，GET 选中 LOCAL_DISK 也可 demand-kick 提升，**本次 GET 立即继续冷层读取，不等待提升**。提升主要服务后续请求，仍可能因容量/限流失败。
- buffer GET 失败可询问 owner：证实文件缺失后按 replica ID 条件驱逐旧记录，再查询/重读一次；存在则可重试，未知不贸然删除。tenant scope 和 replica 身份防止并发 Upsert 的新副本被误删。这不是所有 raw/ranged API 的通用修复承诺。

**为什么重要：**既解决冷数据“应落盘却失去后续任务”的问题，也提供了从存在性探测提前触发回读的入口，适合 KV 前缀预查询与低流量尾桶场景。

**实际影响：**S3 仍通过 owner-mediated LOCAL_DISK 路径访问，只有 owner 需要凭证；每个 FileStorage 实例选择一种 backend，不能理解为自动形成“DRAM→本地 SSD→S3”。预取文档针对 SSD LOCAL_DISK→DRAM；S3 adapter 上的等价表现与收益暂无法从代码确认。owner 丢失、对象确实丢失或 DRAM 紧张时仍可 miss。

**关注度：高。**验证 exist→GET 时间间隔、重复/过期任务、队列和 DRAM 满、远端 owner、跨 tenant 同 key、文件丢失并发 Upsert、partial flush 文件数、S3 限流/PUT 超时/凭证轮换；记录命中层级、SSD IO、回读放大和 TTFT，不能只测预取提交耗时。

### 3. DFS/3FS：纯盘副本、batch 接口与 IO/空间开销优化

相关：

- PR：[DFS-only #4637](https://github.com/kvcache-ai/Mooncake/pull/4637)、[3FS batching #4498](https://github.com/kvcache-ai/Mooncake/pull/4498)、[shard 空间 #4753](https://github.com/kvcache-ai/Mooncake/pull/4753)、[cached path #4755](https://github.com/kvcache-ai/Mooncake/pull/4755)、[topology #4770](https://github.com/kvcache-ai/Mooncake/pull/4770)、[POSIX reopen #4512](https://github.com/kvcache-ai/Mooncake/pull/4512)。
- Commit：[c6f1d08](https://github.com/kvcache-ai/Mooncake/commit/c6f1d08)、[2ac4086](https://github.com/kvcache-ai/Mooncake/commit/2ac4086)、[7d07515](https://github.com/kvcache-ai/Mooncake/commit/7d07515)、[d782a59](https://github.com/kvcache-ai/Mooncake/commit/d782a59)、[ad546de](https://github.com/kvcache-ai/Mooncake/commit/ad546de)。
- Design：[月底 DFS 部署与限制](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/deployment/mooncake-store-deployment-guide.md)。
- 模块：Master DFS allocator、ShardAllocator、FileSystemAdapter/Hf3fsAdapter、DistributedStorageBackend。

**改了什么：**`replica_num=0, nof_replica_num=0, dfs_replica_num=1` 可以将对象只放在共享盘。DFS batch positional IO 有统一接口，bucket 文件句柄复用，shard 分配和缓存 IO 减少重复开销。

**关键实现：**FileSystemAdapter 增加 BatchReadAt/BatchWriteAt 与 capability；Hf3fsAdapter opt-in 后 backend 汇集请求，bucket 每轮最多打开 64 个文件、同桶复用 fd；默认 adapter batch 仍逐条调用，Hf3fs 没有因此获得原生并发 batch override。POSIX 不启用该 batch 分流。ShardAllocator 去掉冗余 leading alignment headroom，但 size-class rounding 和碎片仍会占容量；exact cached file_path 可跳过重复解析，变化/别名 descriptor 继续验证。shard topology 使用快照读取减少全局锁；POSIX cached fd IO 报错可受控 reopen 一次，短 IO 不因此自动成功。

**为什么重要：**纯共享盘容量不必为每个对象额外保留 DRAM 副本；同桶大 batch 可减少 open/close，allocation 和 topology 热路径也有更低开销的实现。

**实际影响：**DFS 仍仅支持 default tenant、每对象最多一份 DFS 副本且必须完整放进单 shard。same-size Upsert 必须与现有副本拓扑一致；DFS-only 被 eviction/removal 后可能没有任何数据副本。传统 C ABI/Rust wrapper 没有 descriptor-based DFS setup/config。**月底仍禁止把 descriptor DFS 当作可跨 Master restart、HA、OpLog/snapshot 恢复的存储层**；allocator 重建、DFS-specific timeout/cancel 和 fsync durability 均未完成。PUT session 也不能因普通 PUT 支持 DFS 就照搬配置，相关修复尚在 Open PR。

**关注度：高（共享存储）。**验证 DFS-only PUT/GET、淘汰后 miss、same-size Upsert、64/65 桶、fd 错误/短 IO、容量与碎片、并发扩容下 topology 读取；3FS 吞吐提升暂无法从代码确认。

### 4. Store-RS：独立的可选 Masterless Store 实现

相关：

- PR：[新增 Store-RS #4254](https://github.com/kvcache-ai/Mooncake/pull/4254)、[TENT FFI layout #4732](https://github.com/kvcache-ai/Mooncake/pull/4732)、[tenant binding #4833](https://github.com/kvcache-ai/Mooncake/pull/4833)。
- Commit：[d46e56e](https://github.com/kvcache-ai/Mooncake/commit/d46e56e)、[7e4fc11](https://github.com/kvcache-ai/Mooncake/commit/7e4fc11)、[edd3239](https://github.com/kvcache-ai/Mooncake/commit/edd3239)。
- Design：[Store-RS architecture](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/design/store/store-rs/architecture.md)。
- 模块：mooncake-store-rs、Python backend selection、route/client/metadata/admin、cold-tier。

**改了什么：**新增 Rust-native Store，带对象/batch/注册缓冲区 API、分布式 route authority、冷层状态、client/admin/bench 入口。它是独立 Store，不是现有 C++ Store 的 Rust wrapper。

**关键实现：**EmbeddedWrh 对活跃兼容 runtime 做 weighted rendezvous 排序，由 route authority 配合控制面 CAS/mirroring 管理路由，数据传输复用 TE；没有专用 C++ Master 不等于没有 membership/lease/metadata 协调。cold_backing 单独表达 PendingOffload/Materialized/PendingDelete、owner/device 以及 directory/extent/NoF 相关流程。

构建需 `WITH_STORE_RS=ON`；Python 首次 import 前设置 `MOONCAKE_STORE_BACKEND=rs`，默认仍 `cpp`，两者导出 API 不完全相同。每个 runtime/client 绑定一个 tenant，跨 tenant 请求在 route/storage 之前拒绝，应为其他 tenant 独立 setup。TENT Request FFI 补齐 priority/transport_hint，并检查 64-bit 的 48-byte 布局，避免批量请求 stride 错误。

**为什么重要：**集中式 Master 的扩展与故障模型有了另一条实现方向；同时需要独立运维和数据兼容性评估。

**实际影响：**大规模 KV Pool 和多级缓存适合独立实验，不能仅切环境变量就认为已有 C++ 数据、HA 或全部 API 可迁移。现有默认部署不自动使用这一架构。

**关注度：高（架构跟踪）。**验证 route authority 丢失、CAS 冲突、tenant isolation、cold-only restore、overwrite/delete 清理、注册 buffer 生命周期及 API 差异；相对 C++ 的吞吐和尾延迟收益暂无法从代码确认。

### 5. GPU/设备路径：EGM 容量、条件直读、请求 locality 与合批

相关：

- PR：[EGM #3335](https://github.com/kvcache-ai/Mooncake/pull/3335)、[EGM 本地 buffer #4859](https://github.com/kvcache-ai/Mooncake/pull/4859)、[GPU read #3431](https://github.com/kvcache-ai/Mooncake/pull/3431)、[HCA affinity #4631](https://github.com/kvcache-ai/Mooncake/pull/4631)、[allowed NUMA #4915](https://github.com/kvcache-ai/Mooncake/pull/4915)、[endpoint 合批 #4799](https://github.com/kvcache-ai/Mooncake/pull/4799)。
- Commit：[a2c6c5b](https://github.com/kvcache-ai/Mooncake/commit/a2c6c5b)、[829d95f](https://github.com/kvcache-ai/Mooncake/commit/829d95f)、[9c0528d](https://github.com/kvcache-ai/Mooncake/commit/9c0528d)、[868a6d0](https://github.com/kvcache-ai/Mooncake/commit/868a6d0)、[a69bdd4](https://github.com/kvcache-ai/Mooncake/commit/a69bdd4)、[b46254d](https://github.com/kvcache-ai/Mooncake/commit/b46254d)。
- Design：[EGM 配置](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/api-reference/python/mooncake-store.md)、[HCA-local Store](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/design/store/mooncake-store.md)。
- 模块：Store buffer/global-segment allocation、ranged/multi-buffer read、replica selection、TransferSubmitter。

**改了什么与关键实现：**

- EGM-backed DRAM pool 默认关闭，要求 USE_MNNVL、classic 非 TENT、`protocol=nvlink` 和非零 global segment；`egm_numa_nodes=auto` 可从可见 GPU HOST_NUMA_ID 推导。容量按 Store slab/CUDA allocation granularity 对齐并受 MR 分块约束。**Provider 可配置非零 local_buffer_size**，用于 put/get_buffer 等 staging；本地 buffer 不增加 EGM 容量。
- GPU ranged read 对 memory replica 做条件判断：NVLink 可直接读到普通 CUDA allocation，RDMA 要求目标范围已注册可写；hot-cache 等条件仍可能 staging，不能称全部 GET zero-copy。
- `MC_STORE_HCA_AFFINITY=1` 配合 classic TE `MC_ENABLE_DEST_DEVICE_AFFINITY=1`，按本次注册 source/destination 推导逐 key hint，影响放置与现有副本排名。默认关闭、实验性，不迁移/增添副本。额外 `MC_STORE_HCA_NUMA_SEGMENTS=1` 才启用相应 pool 分区，每对象必须容纳于一个 range。RDMA 分区过滤 cpuset.mems 和 MPOL_BIND 不允许的 NUMA node；内核查询失败时保留原 NIC nodes 并警告。
- multi-buffer PUT/Upsert/GET 对 exact-size memory replica 按 endpoint 合批：Ascend/ascend_direct 默认使用，其他协议在 prefer_alloc_in_same_node 条件下使用，减少逐 key TE batch 开销。Ascend local copy 使用有界线程/async stream，`ASCEND_USE_MEMCPY_BATCH` 是独立可选路径，host-to-host 保持同步。
- [MemFabric #4682](https://github.com/kvcache-ai/Mooncake/pull/4682)（[129c961](https://github.com/kvcache-ai/Mooncake/commit/129c961)）实际接入 Store ascend buffer 的 allocator/free；[Intel XPU #4270](https://github.com/kvcache-ai/Mooncake/pull/4270)（[3739fbd](https://github.com/kvcache-ai/Mooncake/commit/3739fbd)）接入 SYCL 指针识别与 host staging，并带 vLLM-XPU/PD smoke。两者需对应构建/运行库；MemFabric quiesce timeout 不能作为已取消和可安全释放的证明，XPU staging 不能称 zero-copy。

**为什么重要：**Pool 的实际内存来源、consumer 的 GPU 目标和 HCA locality 会决定复制次数、跨 NUMA 流量及 MR/临时 buffer 压力；这里有真正 Store 接线，超出单独 transport 新增。

**实际影响：**CUDA NVLink/RDMA、Ascend 和 Intel XPU 分别适用各自路径。HCA affinity 上游尚未证明 RL 端到端加速，小对象也有额外开销。设备相关 close/unmount 失败时的保留分配与后台任务退出必须单独验收。

**关注度：高（对应硬件）。**验证 GPU offsets/ranges、未注册 RDMA 目标回退、hot-cache 混合设备、EGM staging、cpuset、多个 HCA、分区最大对象、endpoint batch partial failure 和 teardown。吞吐、CPU、p99 与推理收益暂无法从代码确认。

### 6. NoF：中性 IO/分配接口与 DMA 生命周期修复

相关：

- PR：[#3424](https://github.com/kvcache-ai/Mooncake/pull/3424)，配套 [NoF client metrics #4506](https://github.com/kvcache-ai/Mooncake/pull/4506)。
- Commit：[0afc417](https://github.com/kvcache-ai/Mooncake/commit/0afc417)、[28aac0d](https://github.com/kvcache-ai/Mooncake/commit/28aac0d)。
- Issue / Design：[#3131](https://github.com/kvcache-ai/Mooncake/issues/3131)、[RFC #3397](https://github.com/kvcache-ai/Mooncake/issues/3397)。
- 模块：NVMeoFInitiator、DmaBufferAllocator、NofRuntime、NofWorkerPool、SPDK pimpl。

**改了什么：**Store 以匹配的一组 initiator/allocator 接口使用 NoF，SPDK/DPDK 依赖收进实现；同时修复真实的注册、提交、完成回调与进程环境生命周期，具有行为变化。

**关键实现：**opaque handle 表达 segment、byte-oriented IO 和 completion；修复栈上 io_count、提交失败 task slot、late callback、probe 回收/超时等问题。共享注册覆盖按 2MB page/refcount 记账，清理无法确认时隔离页/保留 mapping，避免 DMA 仍在使用时 munmap。`MC_NOF_BACKEND=spdk` 为默认，`none` 显式禁用；`MC_NOF_IOVA_MODE=va` 提供容器配置入口。SPDK env 按需初始化，但 NoF DMA buffer 分配仍可在 setup 时触发；初始化成功后可常驻进程。

**为什么重要：**TE MR 成功不意味着 SPDK 的 DMA translation 已注册。普通 NoF 注册失败时会 warning 并保留已成功的 TE 注册；NOF_REGISTRATION_STUCK 必须保持受影响内存有效，不能用 register_buffer 成功作为 NoF-ready 证明。

**实际影响：**远端 NVMe/SSD Pool、高并发 NoF GET/PUT 和用户 hugepage buffer 直接相关。`none` 不是第二种可用 IO backend；接口解耦也不等于新增了非 SPDK NoF 实现或确定的吞吐提升。

**关注度：高（NoF）。**验证重叠注册、注册 warning/stuck、close/reopen、IO submit failure、超时回调、container IOVA、allocator/free 配对与 client read/write 指标。

### 7. 调用方能力：候选 lease、soft pin、session 事件与范围/多缓冲区 API

相关：

- PR：[LastHitOnly #4314](https://github.com/kvcache-ai/Mooncake/pull/4314)、[soft pin #4858](https://github.com/kvcache-ai/Mooncake/pull/4858)、[KV session tag #4683](https://github.com/kvcache-ai/Mooncake/pull/4683)、[结构化 byte ranges #3954](https://github.com/kvcache-ai/Mooncake/pull/3954)、[C/Rust multi-buffer #4984](https://github.com/kvcache-ai/Mooncake/pull/4984)。
- Commit：[5d77d34](https://github.com/kvcache-ai/Mooncake/commit/5d77d34)、[e764353](https://github.com/kvcache-ai/Mooncake/commit/e764353)、[0e626c5](https://github.com/kvcache-ai/Mooncake/commit/0e626c5)、[81b3694](https://github.com/kvcache-ai/Mooncake/commit/81b3694)、[679ae25](https://github.com/kvcache-ai/Mooncake/commit/679ae25)。
- Design：[probe RFC #4255](https://github.com/kvcache-ai/Mooncake/issues/4255)、[HTTP soft-pin](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/api-reference/http/http-service.md)、[Python API](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/api-reference/python/mooncake-store.md)。
- 模块：Master probe/admin、ObjectMetadata、KV event publisher、Python structured object layer、store_c/Rust wrapper。

**改了什么与关键实现：**

- `batch_probe_key(keys, policy="none", candidate_size=1)` 增加 LastHitOnly：先免 lease 探测，再逆序重检完整候选并授 lease。返回是逐 key 存在结果，**不是 selected-only mask**；未选中候选也可全为 1，失败候选可能留下部分 lease。调用方定义 candidate 内所有物理 key，Store 不推断 rank/prefix。默认 probe 仍免 lease。
- admin `POST /api/v1/soft_pin`、`soft_unpin` 对现有准确 key 工作，每批 1–4096，返回逐 key 结果。pin 的 ttl_ms 设置 deadline，0 清除；默认 max TTL 为 7 天。soft pin 是压力淘汰偏好，`allow_evict_soft_pinned_objects` 默认 true；不提供引用计数、不保证跨 HA 保留，不等于 hard pin/read lease。
- ReplicateConfig 的逐 key `session_ids` 是 UTF-8、每项不超过 256 bytes；第一份可读副本 commit 后发布 stored session_id，并随 HA metadata 保存。重复 Put 跳过不改 tag，Upsert 非空 ID 替换、空/省略保留。单个标签不是共享这个 block 的全部 session，也不改变 lease/淘汰或事件可靠重放语义。
- Python structured member byte ranges 可以直接进入调用方借用的预注册 raw destination；prepare 编译相对 chunk geometry，执行时绑定当前 key/目标并校验布局。不能与 member_slices 混用；这是 Store 范围读取接口，独立 Reshard planner 不计为 Store 新功能。
- C ABI 和传统 Rust wrapper 增加每 key 多个注册 buffer 的 batch PUT/GET，以 flat pointers/sizes/counts 表达；GET 返回逐 key bytes/error。新 Rust 动态加载器会解析新增符号，需匹配新版共享库；这不补齐 descriptor DFS 能力，也不等同于 Store-RS。

**为什么重要：**调用方可控制“探测哪些候选、保护哪些对象、只搬哪些范围、怎样表示跨层 KV buffer”，减少不必要的 payload 重写和中间整块组装。

**实际影响：**KV prefix/session 索引、大 block 分片及外部缓存 controller 直接相关。LastHitOnly 改动跨 client/daemon/Master RPC 签名，需配套升级；HTTP 200 不代表每个 key 成功；借用 buffer 必须保持注册与生命周期直到传输终止。vLLM connector 是否自动使用这些接口，暂无法从代码确认。

**关注度：高。**验证候选缺 rank/重复 key/并发淘汰、soft pin 重排/HA、session tag commit/upsert、prepared layout 变化、range 越界及多 buffer 内容一致性，并核对动态库符号。

### 8. 托管权重：revision 发现、lease、冷热驻留与删除成为 Store 控制面能力

相关：

- PR：[#4313](https://github.com/kvcache-ai/Mooncake/pull/4313)。
- Commit：[2e533c9](https://github.com/kvcache-ai/Mooncake/commit/2e533c9)。
- Design：[月底 weight management](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/design/mooncake-reshard/weight-management.md)。
- 模块：Store WeightMetadataStore、WeightStoreManager、Master RPC、C++ client、FileStorage/group lifecycle。

**改了什么：**不可变权重 revision 可按 tenant/namespace/resource/revision/generation 发现，显式导入、发布、取得 revision lease、发起冷热驻留操作和删除。它管理 Store 中的权重资源生命周期，不负责 runtime 的 GPU 地址绑定或全局 serving 版本切换。

**关键实现：**revision metadata、不可变 manifest、每 key replica metadata 分别掌握不同事实。导入先 Begin，再写 payload group 与 METADATA manifest，Commit 校验精确成员、类型、计数、bytes 与 digest 后发布 READY。可读性、HOT/COLD/MIXED residency 与操作进度分别记录；专门 worker 复用 per-object evict/promotion 并逐项确认。generation fence 和 revision lease 限制并发删除/回收，超时导入进入显式清理流程。

权重状态通过 durable-before-visible OpLog 及带 checksummed weight-state artifact 的 v2 batch snapshot 恢复。HA+etcd batch OpLog 的新 mutation 要显式设置 `weight_management_oplog_capability_confirmed=true`，这是全部 standby 已升级的人工断言；关掉开关不会让已写入的新格式消失。必须先升级 reader，再启用新 writer/cancellation。

**为什么重要：**把大规模模型权重从“若干匿名 KV”提升为可发现、可租约保护、可观测收敛的整体，支持与 KV Pool 共用 Store 的资源治理。

**实际影响：**通用 remove/eviction 的部分路径会保护 managed group；RemoveAll 不再下发无法区分 tenant/权重的 whole-client SSD wipe，metadata 删除也不保证磁盘立即释放。**月底仍有 DFS bucket eviction 漏检 managed group 的 Open 修复 #4977**，因此不能认为冷权重已经在所有淘汰路径下得到完整保护。Python 托管 WeightStore facade、可配置 residency policy、自动迁移和 REPAIRING workflow 仍为后续工作。

**关注度：中；共池管理权重时高。**KV-only workload 不必为此启用新能力。实验验证导入中断、错误 manifest、lease 过期/续约、COLD 的末副本安全、删除/rehydrate 竞争、bucket 混放和 v2 snapshot 连续 promotion；通用 KV 资源压力也要纳入评估。

### 9. 生产稳定性：RPC 隔离、HA drain/release、恢复状态与校验连续性

相关：

- PR：[RPC worker #4601](https://github.com/kvcache-ai/Mooncake/pull/4601)、[catch-up 续租 #4559](https://github.com/kvcache-ai/Mooncake/pull/4559)、[drain #4745](https://github.com/kvcache-ai/Mooncake/pull/4745)、[release #4814](https://github.com/kvcache-ai/Mooncake/pull/4814)、[restore lifecycle #4736](https://github.com/kvcache-ai/Mooncake/pull/4736)、[checksum #4889](https://github.com/kvcache-ai/Mooncake/pull/4889)、[快照入口 #4406](https://github.com/kvcache-ai/Mooncake/pull/4406)、[etcd TLS #4945](https://github.com/kvcache-ai/Mooncake/pull/4945)。
- Commit：[049d887](https://github.com/kvcache-ai/Mooncake/commit/049d887)、[17b414a](https://github.com/kvcache-ai/Mooncake/commit/17b414a)、[ac6b494](https://github.com/kvcache-ai/Mooncake/commit/ac6b494)、[dd4371a](https://github.com/kvcache-ai/Mooncake/commit/dd4371a)、[83f8f87](https://github.com/kvcache-ai/Mooncake/commit/83f8f87)、[342c8ae](https://github.com/kvcache-ai/Mooncake/commit/342c8ae)、[99d2614](https://github.com/kvcache-ai/Mooncake/commit/99d2614)。
- Design：[HA shutdown RFC #4710](https://github.com/kvcache-ai/Mooncake/issues/4710)、[月底 HA 部署](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/deployment/mooncake-store-deployment-guide.md)。
- 模块：RpcWorkerPool、MasterServiceSupervisor、RestoreLifecycle、OpLog/snapshot、etcd wrapper。

**改了什么与关键实现：**

- 普通 RPC handler 转到 asio worker pool，Ping/ServiceReady 留在 IO thread；`handler_worker_thread_num=0` 使用 rpc_thread_num。减少慢 handler 直接卡住 heartbeat 的情况，但共享锁等待仍可能存在，线程预算也增加。
- 获取 leadership 后即续租，覆盖长 OpLog catch-up/restore。SIGTERM/SIGINT 后依次关闭接收、drain 已接收 handler、停止 monitor/OpLog writer/admin/远端 metadata cleanup，再停止 renewal 并释放 leader lease 一次。etcd release 未确认返回退出码 2；完成选定 drain 且确认 release/无需 release 为 0；15 秒 watchdog 到期为 1，第二个信号立即退出。继任仍需 warmup/catch-up，不能承诺零停顿；crash/未确认 release 仍依赖 TTL。`ha_leader_lease_ttl_sec` 默认 5，范围 2–60 秒。
- restore lifecycle 明确 Constructed/Recovering/Ready/Serving/Failed，恢复期间约束后台 worker，Serving 后同实例拒绝 restore。这是生命周期与后续 admission 的基础，**全局 master_state_mutex 尚未因此移除**。
- 可选 ObjectPart checksum 贯穿 OpLog、standby、snapshot 与 promotion；旧记录缺失的 checksum 不会被补造。未加载 memory segment 的残留 replica 在恢复时过滤，不能泛化为容忍所有结构损坏。
- 当前 snapshot 使用 standby-generated batch OpLog 路径。旧 Master-generated snapshot/restore 及旧 flags（如 enable_snapshot、enable_snapshot_restore、catalog/backup/child-timeout 相关入口）已删除；部署需核对现行 enable_oplog_snapshot 等配置，不能假设自动转换旧快照。
- etcd 连接统一读取 `MOONCAKE_ETCD_CA_CERT/CLIENT_CERT/CLIENT_KEY/SERVER_NAME`，覆盖 Store、snapshot、reset 与独立 keepalive；无配置保留默认传输行为，配置不完整或 TLS 配合 http endpoint 会拒绝。读取 libc 环境避免 Python import 后配置被 Go 环境快照漏掉；没有证据表明现有连接会热加载新证书。
- 使用 Python HTTP metadata backend 的 Store 部署还受 [#4472](https://github.com/kvcache-ai/Mooncake/pull/4472)（[f7baeb1](https://github.com/kvcache-ai/Mooncake/commit/f7baeb1)）影响：非 loopback 且未配置 token 时拒绝启动；`MC_METADATA_HTTP_TOKEN` 要在 server 与每个 engine 一致，客户端自动加 Bearer。明确选择可信网络兼容模式可设 MC_METADATA_HTTP_ALLOW_INSECURE，但不应把它当认证。默认 metadata 限制为 65536 key、1GiB key/value bytes、1MiB PUT body、8 个并发 body read；这些不是 Store KV 容量配额，也不是完整进程 RSS 上限。这项影响 Store 的 segment/连接 metadata 注册，不改变 object payload 格式。
- [Redis OpLog #4295](https://github.com/kvcache-ai/Mooncake/pull/4295)（[981f287](https://github.com/kvcache-ai/Mooncake/commit/981f287)）是实验性 metadata/log backend，不能替代 etcd Primary-Standby/batch snapshot 的持久性保证，也不是 KV payload 后端。

**为什么重要：**维护停机、长恢复和控制面拥塞都可能把健康 KV Pool 变为 miss 或引起 segment offboard；租约、可见状态和 durable metadata 必须保持一致。

**实际影响：**生产 KV/PD 集群升级应优先验收这一组。另有实际数据安全修复：[device 目标跳过 host hot-cache writeback #4764](https://github.com/kvcache-ai/Mooncake/pull/4764)、[scan 不访问 detached fill key #4334](https://github.com/kvcache-ai/Mooncake/pull/4334)、[scatter read 保留共享 TENT segment #4947](https://github.com/kvcache-ai/Mooncake/pull/4947)。后者确认 openSegment 不是引用计数 lease，单次 scatter 完成不能 close 并发读写正在使用的共享 handle。它们应作为正确性修复评估，不计为新增 cache backend。

**关注度：高。**验证慢 RPC+Ping、超过 TTL 的恢复、重复 promotion、SIGTERM 在途 PUT、backlog/drain/watchdog、release 失败、证书错误/keepalive、checksum 连续性、GPU hot-cache 与 scatter 并发。成功 drain 不代表客户端收到全部响应，也不代表所有进程任务和 payload 都已持久化。

## mooncake-store 特性演进

### 数据路径

PUT 新增 DFS-only、逐 key HCA hint 与 endpoint multi-buffer 合批；offload 保存 deferred tasks。GET 增加条件 GPU direct read、SSD read self-heal、exist/demand 触发后台提升及结构化 byte ranges。预取不阻塞当前 GET，DFS 不自动转成 DRAM；这些路径由副本类型与显式配置决定。C++ Master metadata 改走 namespace/per-key slot，Store-RS 是独立路由路径。

### 存储后端

新增 S3-compatible FileStorage offload；既有 OSS 保留。DFS-only 与 3FS batch adapter 接口扩展共享盘用途，POSIX 加受控 reopen。NoF 解耦 SPDK 并修复 DMA 生命周期，没有确认新增第二种可用 NoF IO 实现。EGM 是 DRAM 分配类型；Redis 是实验性 OpLog backend，均不应称为 SSD backend。

### 内存与淘汰

namespace 独立持有在途状态/eviction index；quota admission/增长/结算/回收接入 policy，HA quota eviction 走 OpLog。soft-pin/unpin 可独立控制但为 volatile 软保护；LastHitOnly 减少不必要候选 lease；SSD 预取受队列与内存限制。managed weights 有独立 lease/lifecycle，DFS bucket 保护仍有缺口。EGM/NoF 在 cleanup 不确定时保留分配，不能以 client close 推断底层资源全释放。

### 网络与传输

只统计 Store 实际使用的数据路径变化：NVLink/RDMA GPU read、HCA locality、Ascend endpoint batch/MemFabric allocator、XPU staging、NoF 注册及 scatter segment 生命周期。TCP idle reconnect 和 TENT RDMA slice 标识所有权修复仅在相应 Store 路径生效；纯 TE 性能 PR 不额外堆入月报。没有确认新增通用 Store 异步确认或全介质 zero-copy 保证。

### API / 配置与兼容性

| 能力 | 当前入口与约束 |
| --- | --- |
| Backend | C++ 默认；Store-RS 需 WITH_STORE_RS 和 import 前 MOONCAKE_STORE_BACKEND=rs，导出集合不同 |
| 冷层 | MOONCAKE_DISTRIBUTED_FS_TYPE=s3；partial bucket flush 默认关闭；enable_ssd_prefetch 默认关闭 |
| DFS | dfs_replica_num=0/1；DFS-only 显式配置；仅 default tenant，不能依赖 HA/restart 恢复 |
| GPU/NUMA | EGM 显式启用；local_buffer_size 可非零；HCA affinity 与 NUMA 分区分别 opt-in |
| 读与缓存控制 | LastHitOnly/candidate_size、soft_pin/unpin、session_ids、structured byte ranges、C/Rust multi-buffer；各自不等于 block 引用计数 |
| Master/HA | handler_worker_thread_num、2–60s leader TTL、etcd TLS 环境变量；旧 snapshot flags 删除；Python HTTP metadata 非 loopback 需 token 或显式兼容配置 |
| 权重管理 | C++/Master RPC 已接线；HA capability assertion、operation envelope 与 v2 snapshot 要先升级 readers |
| FFI/协议 | LastHitOnly RPC 要配套升级；Store-RS TENT request 布局修正；传统 Rust wrapper 的新增动态符号需新版库 |

### 性能

有代码依据的优化机制包括：缩小对象锁范围并维护 lease/in-flight 索引、同桶 fd 复用、去冗余 DFS 分配 headroom、exact-path/topology 快速读取、同 endpoint 合批、条件省去 GPU staging、可选 locality。另有 [CRC-32C #4821](https://github.com/kvcache-ai/Mooncake/pull/4821)（[93bc4ff](https://github.com/kvcache-ai/Mooncake/commit/93bc4ff)）：x86-64 GCC/Clang 按运行时 CPU capability 选择 SSE4.2，其他情况使用 slice-by-8 software fallback；这不是 payload CRC64 的普遍 GPU/RDMA 加速。

这些优化作用于不同瓶颈，不能叠加计算吞吐。SSD 预取可能带来额外读放大，partial flush 增加小 IO，HCA 分区影响最大连续对象和元数据，worker pool 增加线程。整体吞吐、延迟、CPU/内存收益暂无法从代码确认，应按真实 block 大小、batch、命中层和并发做对照。

### 稳定性

优先验证 HA drain/release/恢复/checksum、deferred offload 闭环、LOCAL_DISK 身份条件自愈、NoF DMA cleanup、GPU hot-cache、共享 TENT segment 和 allowed NUMA。descriptor DFS 与 Redis 的既有限制仍有效。托管权重和 session API 的未合入修复不能当作月底能力，见下节。

## 值得继续跟踪的工作

以下均由官方 PR metadata 核对为 **Open、非 Draft、未合入**；当前状态核对发生在 11 月 1 日，内容只作为后续工作，不计入十月已可用能力。

- [DFS bucket managed-weight 保护 #4977](https://github.com/kvcache-ai/Mooncake/pull/4977)：补齐 bucket 淘汰对 managed group 的检查。冷权重可能只剩 DFS 副本，因此涉及数据安全；一个受保护成员也会保护同桶 KV，后续需观察隔离/容量代价。影响 Master DFS eviction、权重 lifecycle 和共池策略。
- [淘汰索引跳过长期不可回收 key #4962](https://github.com/kvcache-ai/Mooncake/pull/4962)：计划将 soft-pinned/offload-held 的单 key 候选延后，避免压力循环反复写锁判定。影响 namespace Evictor、Master CPU 和压力淘汰尾延迟；当前 main 不能宣称已有该 backoff。
- [PUT session 拒绝 DFS 配置 #5097](https://github.com/kvcache-ai/Mooncake/pull/5097)：session ranged PUT 只写 MEMORY，但接受 DFS 配置可能留 PROCESSING DFS replica、妨碍 remove 并制造错误的冷副本预期。拟在 session start 前拒绝；需要 DFS 的调用方应使用文档支持的普通 PUT/batch 路径。影响 RealClient session API 和多级存储正确性。

## 对我的场景的影响

| 场景 | 关注度 | 十月判断与首要验证 |
| --- | --- | --- |
| 大模型 KV Cache Pool | 高 | namespace/quota/eviction、session 标签与 HA 直接相关；先测并发正确性、租户隔离和恢复，再评估 RS 替代实验 |
| vLLM | 高（对应路径） | GPU read、multi-buffer 和 XPU staging 可影响 Store 数据搬运；是否自动启用新接口暂无法从代码确认，需核对 connector 与 wheel |
| Prefill / Decode 分离 | 高 | Decode GPU 回读、HCA locality 与 HA 维护相关；没有确认新增通用 PD 调度/编排能力 |
| 高并发 KV Cache GET | 高 | per-key metadata、RPC worker、endpoint batch、条件 direct read、SSD 预取与共享 segment 修复；按命中介质看 p99 |
| 高并发 KV Cache PUT | 高 | quota、endpoint batch、offload task 保存与尾桶策略；验证 batch 部分失败、backlog 和源 buffer 生命周期 |
| 内存 + SSD 多级缓存 | 高 | 预取和 offload 闭环最值得实验；默认开关关闭，S3 不自动增加本地 SSD 中间层 |
| 内存压力下淘汰 | 高 | lease-index Evictor、quota OpLog、soft pin 边界直接变化；长时间不可回收候选 backoff 尚未合入 |
| SSD 数据回读到内存 | 高 | exist 预取复用 promotion；当前 GET 不等待，验证探测提前量、回读放大、DRAM 满和 owner 故障 |
| 大规模 block/object 管理 | 高 | generation guard、namespace/in-flight index、范围 API 与 HA metadata 连续性；测内存、扫描与连续 promotion |
| RDMA / 高性能网络 | 高 | 注册目的地直读、HCA/NUMA 与 NoF 注册边界；只有对应 Store 路径可用，暂无法从代码确认端到端带宽提升 |

建议先回归 HA 与 cache/NoF 生命周期，再分别建立 SSD 预取、endpoint batching、GPU direct read/locality 的可控对照。Store-RS、S3 冷层和托管权重按各自故障模型实验；descriptor DFS 的 Master 恢复限制不满足生产连续性要求时，不以纯盘容量收益替代该验收条件。
