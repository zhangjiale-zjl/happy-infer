---
title: "2026-09 Mooncake Store 特性月报"
slug: "mooncake-store-monthly-2026-09"
collection: mooncake
category: 月报
doc_stage: Research
tags:
  - Mooncake Store
  - 月报
---
# 2026-09 Mooncake Store 特性月报

统计月份：2026-09（Asia/Shanghai，完整自然月）

## 核心摘要

- Store 本月有明显功能演进：可复用 ranged-read snapshot、CUDA tensor 读取、免租约存在性探测，以及文件副本 session 读取，直接影响 KV Cache GET 路径。
- 多级存储能力增强：DFS 在线扩容和可选 immutable bucket allocator、OSS adapter 与批量并发 IO；LOCAL_DISK 补齐重复 offload、任务回收和路径互斥等生产问题。
- 内存压力治理从全局水位扩展到租户水位；存在性扫描不再必须延长对象租约，大规模元数据清理也降低长时间持锁和残留容量。
- HA 形成 batch OpLog、受 fencing 保护的写入、快照恢复、验证后裁剪和快照对象 GC 的完整维护链。相关能力按配置启用，不应把 main 合入等同于默认上线。
- tenant-first/object-level 元数据、SegmentPool/PlacementIndex 是架构基础；截至月末尚不能视为已替换 MasterService 的运行路径。权重管理已经集成 Master/HA，但客户端管理与迁移回收能力仍有边界。
- 优先验证读 session、DFS bucket、LOCAL_DISK 多进程隔离和 HA 故障恢复。不要仅凭本月代码推断吞吐、延迟或 vLLM 端到端收益。

## 统计口径与完整性

基于已有四篇周报，重新核对官方仓库主分支整个自然月的 first-parent 提交与重要 diff，并补齐 9 月 1–7 日。Store 目录之外的 Python integration、权重快照和传输代码，仅在实际调用 Store 或改变其数据路径时纳入。普通格式、CI、测试整理、配置结构体搬迁及纯 TransferEngine/Conductor/Reshard 变化不单独罗列。

月末代码基线：[0d1a804](https://github.com/kvcache-ai/Mooncake/commit/0d1a804)。本报告描述截至 9 月 30 日的合入状态，不用当前 main 的后续默认值替代月末行为。同一特性的连续 PR 合并分析。跨月周报覆盖的 10 月 1–4 日在核对的 main first-parent 历史中没有新增提交，其实际变更均已纳入本月。

官方 [Releases](https://github.com/kvcache-ai/Mooncake/releases) 中本月有 v0.3.14-rc1 预发布；它不是月底 main 全部 Store 特性的发布集合。部署应核对目标 tag 的提交范围。

## 关键变化

### 1. GET 路径：可复用 ranged-read、CUDA 目标缓冲区与文件副本 session

相关：

- PR：[CUDA tensor #3723](https://github.com/kvcache-ai/Mooncake/pull/3723)、[ranged snapshot #4095](https://github.com/kvcache-ai/Mooncake/pull/4095)、[DFS session #3903](https://github.com/kvcache-ai/Mooncake/pull/3903)、[文件 session #3916](https://github.com/kvcache-ai/Mooncake/pull/3916)。
- Commit：[a8106d4](https://github.com/kvcache-ai/Mooncake/commit/a8106d4)、[2f13d40](https://github.com/kvcache-ai/Mooncake/commit/2f13d40)、[d9152a4](https://github.com/kvcache-ai/Mooncake/commit/d9152a4)。
- 模块：Store Client、Python bindings、file reader、TransferSubmitter。

改了什么：RealClient 支持向已注册 CUDA 缓冲区读取 tensor；可复用 snapshot 在受租约约束的时间窗口内复用查询结果，避免每轮范围读取都向 Master 重查。session 读取从内存副本扩展到 DFS、LOCAL_DISK 和 DISK，而不是遇到文件副本就失败。

实现方式：metadata 与 payload 使用同一查询快照，相关 tensor 路径绕开可能造成版本混合的 hot cache。文件 session 按 owner endpoint 组织工作，同一对象先恢复到 owner 侧注册缓冲区，再传输/散射所需范围；LOCAL_DISK 可以支持 reader 的 local_buffer_size 为 0。DISK 路径仍需临时 host buffer/allocator，不能统称为磁盘到 GPU 全程零拷贝。session 不等同于永久 pin：需要检查租约并在刷新边界重新查询。[#3996](https://github.com/kvcache-ai/Mooncake/pull/3996) 补上 grouped batch GET 后的 lease 校验；[#3929](https://github.com/kvcache-ai/Mooncake/pull/3929) 将已验证字节 fan-out 给 batch 中的重复 key，减少重复读取。

为什么重要：KV block 多次范围读取可降低 metadata RPC 和重复 IO；GPU consumer 不必总经 Python 中间 tensor；SSD 命中不再因 session API 的副本类型限制而失效。

对实际使用的影响：高并发 GET、SSD 回读与 PD Decode 值得测试。文件副本 Upsert 受到在途 lease 约束，可能返回 OBJECT_HAS_LEASE；不能假定并发更新无感完成。实际 RDMA/CUDA/SSD 组合性能暂无法从代码确认。

是否需要关注：高。验证 p99、Master 查询量、租约过期、并发 Upsert、重复 key、混合 memory/disk 副本及 GPU 目标校验。

### 2. DFS：在线容量扩展与 immutable bucket 淘汰

相关：

- PR：[在线扩容 #3984](https://github.com/kvcache-ai/Mooncake/pull/3984)、[bucket allocator #4124](https://github.com/kvcache-ai/Mooncake/pull/4124)、[batch LRU #4385](https://github.com/kvcache-ai/Mooncake/pull/4385)。
- Commit：[430c6e7](https://github.com/kvcache-ai/Mooncake/commit/430c6e7)、[dbd46e6](https://github.com/kvcache-ai/Mooncake/commit/dbd46e6)、[61ec503](https://github.com/kvcache-ai/Mooncake/commit/61ec503)。
- 模块：DFS allocator、Master HTTP API、Client 文件打开与 replica metadata。

改了什么：新增 GET/PUT `/api/v1/dfs/shard_count`，支持增加 shard 数量，不支持缩容。新增可选 `MOONCAKE_DFS_ALLOCATOR=bucket`，默认仍为 shard allocator。

实现方式：扩容先准备文件与 allocator 状态，再发布拓扑，Client 按需打开新增文件。bucket 模式以固定容量、对齐追加的不可变 bucket 管理对象，记录 PENDING/COMMITTED/TOMBSTONE，按整桶 LRU 回收；active、pending 和受 pin/lease 保护的桶不能随意删除。先处理副本元数据再删除文件，删除失败继续计入占用。批量 GET 返回可读 DFS descriptor 时调用 UpdateAccess，避免热桶因没有更新 LRU 被淘汰。wire 中 shard_idx 在 bucket 模式承担 bucket ID，不能只替换 Master 而不验证 Client 兼容。

为什么重要：共享存储扩展与回收从静态文件布局走向在线管理；整体删除降低逐对象空间整理复杂度，但冷热混桶会改变回收粒度和空间效率。

对实际使用的影响：内存+DFS 多级缓存、批量 KV GET、共享 SSD 容量管理直接相关；这不是新增原生 NVMe KV backend。建议统一升级 Master/DFS Client。

是否需要关注：高。验证扩容中 PUT/GET、批量热读、冷热混桶、pin/lease、删除失败、磁盘满及重启恢复。

### 3. LOCAL_DISK：一致性修复、offload 任务闭环与多进程目录隔离

相关：

- PR：[悬空副本自愈 #3711](https://github.com/kvcache-ai/Mooncake/pull/3711)、[重复 offload #3135](https://github.com/kvcache-ai/Mooncake/pull/3135)、[任务释放 #4232](https://github.com/kvcache-ai/Mooncake/pull/4232)、[路径互斥 #4172](https://github.com/kvcache-ai/Mooncake/pull/4172)、[O_DIRECT #3615](https://github.com/kvcache-ai/Mooncake/pull/3615)。
- Commit：[8d063be](https://github.com/kvcache-ai/Mooncake/commit/8d063be)、[53d4132](https://github.com/kvcache-ai/Mooncake/commit/53d4132)、[4d6f25e](https://github.com/kvcache-ai/Mooncake/commit/4d6f25e)、[c30f983](https://github.com/kvcache-ai/Mooncake/commit/c30f983)。
- 模块：Client::Put/BatchPut、BatchOffload、local disk bucket backend、OffsetAllocator。

改了什么：重复 offload 已持久化 key 按幂等跳过；未在 batch 结果中报告的 key 通过失败回执释放任务，不生成虚假的磁盘副本。Put 遇到 OBJECT_ALREADY_EXISTS，若所有完成副本均为自己拥有的 LOCAL_DISK 且能确认文件缺失，则删除悬空 disk replica 并重试一次。健康副本、远端 owner、内存副本和无法确认文件状态不进入该修复路径。

实现方式：批量自愈只重试已成功驱逐的子集。路径锁使用 `.mooncake_local_disk.lock` 的 flock，bucket 文件以 PID 盐和 O_EXCL 防止覆盖；同一 storage_path 不允许两个活跃 Client 并用。OffsetAllocator vector IO 修正 O_DIRECT 使用，减少误走 buffered IO 的风险。

为什么重要：避免长期 offload task 堆积、元数据声称命中但文件不存在，以及 TP 多进程共用目录造成文件损坏。Put 自愈只是写入触发的局部修复，不是全局磁盘一致性扫描。

对实际使用的影响：SSD offload 高优先级；多 worker/多 rank 应使用隔离目录，原来共享路径的部署现在可能启动失败。flock 不应未经验证推广为 NFS 分布式锁保证。

是否需要关注：高。验证共享目录 fail-fast、异常退出重新加锁、文件丢失后 PUT、只读悬空对象、重复 offload 与部分 batch 失败。

### 4. 内存压力：租户水位、免租约 probe 与有界清理

相关：

- PR：[租户水位 #3805](https://github.com/kvcache-ai/Mooncake/pull/3805)、[ProbeKey #3801](https://github.com/kvcache-ai/Mooncake/pull/3801)、[有界 stale sweep #3593](https://github.com/kvcache-ai/Mooncake/pull/3593)、[map shrink #4103](https://github.com/kvcache-ai/Mooncake/pull/4103)。
- Commit：[662cd44](https://github.com/kvcache-ai/Mooncake/commit/662cd44)、[a816e5c](https://github.com/kvcache-ai/Mooncake/commit/a816e5c)、[f88d4c9](https://github.com/kvcache-ai/Mooncake/commit/f88d4c9)。
- 模块：Master eviction、metadata map、RPC/Python bindings。

改了什么：增加 tenant_eviction_high_watermark_ratio，月内引入时默认 0、需显式启用，使租户超过自身水位时可回收，而不必等全池水位触发。新增 ProbeKey/BatchProbeKey 与 Python probe_key/batch_probe_key，不授予读取 lease。

实现方式：后台以租户占用判断回收并留出 eviction_ratio 对应余量；probe 是当时存在性观察，真正 GET 仍需单独取得有效副本/租约。stale handles 采用有界写锁批次清理，并在清理后收缩 metadata map 容量。

为什么重要：存在性扫描不应把整个工作集无意保活；一个租户触顶也不应在全池未满时只得到 PUT 拒绝。降低大规模对象清理期间锁尾延迟和内存容量残留。

对实际使用的影响：KV Cache Pool 命中探测、内存压力淘汰、高并发 PUT 直接相关。probe 返回存在不保证后续 GET 命中；map shrink 不保证 RSS 立即归还操作系统。

是否需要关注：高。验证热点保留率、租户公平性、PUT 拒绝率、scan/probe 并发 eviction、百万对象 churn 的 p99 与 RSS。

### 5. HA：fenced batch OpLog、快照恢复与安全回收

相关：

- PR：[fenced writer #3810](https://github.com/kvcache-ai/Mooncake/pull/3810)、[promotion #3841](https://github.com/kvcache-ai/Mooncake/pull/3841)、[快照 runtime #3950](https://github.com/kvcache-ai/Mooncake/pull/3950)、[rebootstrap #4048](https://github.com/kvcache-ai/Mooncake/pull/4048)、[snapshot GC #4049](https://github.com/kvcache-ai/Mooncake/pull/4049)、[durable awaiter #4141](https://github.com/kvcache-ai/Mooncake/pull/4141)、[验证后裁剪 #4142](https://github.com/kvcache-ai/Mooncake/pull/4142)。
- Commit：[3c84139](https://github.com/kvcache-ai/Mooncake/commit/3c84139)、[3ab1a10](https://github.com/kvcache-ai/Mooncake/commit/3ab1a10)、[e0cdff8](https://github.com/kvcache-ai/Mooncake/commit/e0cdff8)、[2191fcc](https://github.com/kvcache-ai/Mooncake/commit/2191fcc)。
- 模块：OrderedOpLogWriter、HotStandbyService、snapshot coordinator/object store、etcd backend。

改了什么：快照 coordinator 接入可选 batch OpLog standby runtime；受 supervisor 管理的 writer 带有效 view fencing，终止性 writer 错误触发 fail-stop。恢复保留 replica ID；promotion 有界交接；落后于 compaction floor 的 standby 从快照 rebootstrap，而非继续读取已裁剪日志。

实现方式：durable awaiter 区分提交与持久完成；快照发布后验证内容和恢复边界再推进裁剪。snapshot object GC 已在本月合入：验证 latest/fallback 指针、manifest、尺寸与 CRC，保护两份引用前缀，删除其他 batch-oplog attempt 前缀；维护 lease 丢失、promotion/stop 取消时停止删除。GC 失败不应误删仍用于恢复的快照。日志删除使用有界 primitive，避免把无限范围删除当作安全裁剪。

为什么重要：限制 etcd/快照存储增长，并让 standby 追赶与切换不依赖无限保留历史日志。HA 关注的是元数据恢复；不能由此推断丢失的 KV payload 自动跨节点恢复。

对实际使用的影响：长期运行的大规模 Cache Pool 和 Master 故障恢复值得重点升级评估。enable_oplog_snapshot 等配置为 opt-in；需要核对 HA 节点协议与 backend 能力。

是否需要关注：高。验证 writer 故障、etcd NOSPACE、snapshot 上传中断/损坏、fallback 恢复、裁剪落后 standby、promotion 期间 GC，测 RTO 与恢复后副本可读率。

### 6. OSS：对象存储 adapter 与有界 batch 并行

相关：

- PR：[#3714](https://github.com/kvcache-ai/Mooncake/pull/3714)、[#4105](https://github.com/kvcache-ai/Mooncake/pull/4105)。
- Commit：[1a0c0a4](https://github.com/kvcache-ai/Mooncake/commit/1a0c0a4)、[fc07007](https://github.com/kvcache-ai/Mooncake/commit/fc07007)。
- 模块：ObjectStorageAdapter、OSS backend。

改了什么：增加 OSS 对象存储适配能力，覆盖整对象/范围 IO；批量 Get/Put 使用请求独立的 CURLM 执行有界并行，而不是共享 batch 状态串行处理。

实现方式：GET 回调直接写 caller buffer，避免先积累 string 再复制；PUT 处理 iovec 和重试所需游标。同步 batch API 内部并行，不等于新增异步公开 API，更不等于端到端 zero-copy。

为什么重要：远端对象存储的多请求 RTT 可重叠，减少额外内存复制；没有证明它自动成为所有 KV GET 的透明最低层。

对实际使用的影响：对象存储相关部署有直接价值；纯内存/RDMA Pool 无需为此升级。带宽、限流、认证失败及尾延迟暂无法从代码确认。

是否需要关注：中；使用 OSS 则高。验证 batch concurrency、部分失败、重试、范围边界和缓冲区峰值。

### 7. KV lifecycle events 与客户端/segment 生命周期

相关：

- PR：[事件发布 #3818](https://github.com/kvcache-ai/Mooncake/pull/3818)、[客户端 liveness #2991](https://github.com/kvcache-ai/Mooncake/pull/2991)、[安全 teardown #3943](https://github.com/kvcache-ai/Mooncake/pull/3943)、[segment 状态 API #4343](https://github.com/kvcache-ai/Mooncake/pull/4343)。
- Commit：[7e8ca11](https://github.com/kvcache-ai/Mooncake/commit/7e8ca11)、[b905925](https://github.com/kvcache-ai/Mooncake/commit/b905925)、[1dd8fec](https://github.com/kvcache-ai/Mooncake/commit/1dd8fec)。
- 模块：Master event publisher、client liveness/offboarding、HTTP admin、Client RPC pools。

改了什么：Master 可发布 stored/removed/cleared 事件；客户端管理增加 Active/Suspected/Offline 状态与宽限期、可重试的异步 offboarding。客户端销毁等待在途 RPC，避免后台操作使用已释放 pools。segment 可以通过管理 API 在 OK/DRAINING 间切换。

实现方式：ZMQ PUB multipart 包含 sequence 与 msgpack batch；对象在 cpu/disk 某介质首次完成副本时 stored，最后副本移除时 removed，同介质副本增减不重复发逻辑事件。队列满可丢最旧事件并保留序号缺口；publisher 不负责从 object key 推导 block hash，没有 replay/启动全量快照。DRAINING 禁止新分配而保留已有读取，不自动迁移已有对象；此管理状态不能据此视为已纳入 HA OpLog。

为什么重要：为缓存感知索引提供实际生命周期信号；暂时 heartbeat 抖动不必立刻清掉整个 Client，维护操作也能先阻止新写。

对实际使用的影响：KV Pool 与滚动维护相关。事件 consumer 必须处理丢失/重连与全量对账，不能把 PUB 当可靠持久队列。

是否需要关注：高。验证 heartbeat 与 IO 压力、短故障恢复、长故障回收、drain 中 GET/PUT 和事件乱序/缺口。

### 8. Store 架构基础与 Store-backed 新对象类型

相关：

- PR：[PlacementIndex #3704](https://github.com/kvcache-ai/Mooncake/pull/3704)、[SegmentPool #3705](https://github.com/kvcache-ai/Mooncake/pull/3705)、[ObjectEntry #4161](https://github.com/kvcache-ai/Mooncake/pull/4161)、[TenantRegistry #4215](https://github.com/kvcache-ai/Mooncake/pull/4215)、[Store 权重快照 #3772](https://github.com/kvcache-ai/Mooncake/pull/3772)、[权重 lifecycle #4116](https://github.com/kvcache-ai/Mooncake/pull/4116)、[Master/HA 集成 #4238](https://github.com/kvcache-ai/Mooncake/pull/4238)、[Engram #4065](https://github.com/kvcache-ai/Mooncake/pull/4065)。
- Commit：[90e9ec0](https://github.com/kvcache-ai/Mooncake/commit/90e9ec0)、[cb9b380](https://github.com/kvcache-ai/Mooncake/commit/cb9b380)、[056f67a](https://github.com/kvcache-ai/Mooncake/commit/056f67a)。
- Issue / Design：[tenant-first RFC #3670](https://github.com/kvcache-ai/Mooncake/issues/3670)。
- 模块：Store metadata/placement、weight manager/backend、Store Python integration。

改了什么：加入 placement、segment catalog、per-object route/group 与 tenant registry；截至月末它们属于逐步接线的基础，不能宣称主 Master 全面切到 tenant-first 锁模型。TenantRegistry 实际使用 shared_mutex 保护 map，不是无锁/COW registry；strong handle 保证实例存活，不保证仍是当前 tenant。

实现方式：Store-backed weight snapshot 在所有 fragment 上传/验证后发布 immutable address-free manifest，运行时地址与 allocation guard 独立保存，restore 使用范围读取。权重 lifecycle core 支持 prepare/publish、generation 和 tombstone；后续 WeightStoreManager/Backend 集成 Master/HA，采用 durable-before-visible 与独立 namespace，snapshot v2 增加校验 artifact，并兼容读取 v1 的空 weight 状态。standby 能力确认配置限制混合版本使用。客户端完整管理 RPC、residency 迁移和回收不能据此视为完成。

Store-backed Engram 扩展 opaque byte table、多层查找和 FP8 scale 数据，使用 lookup_into/范围 IO 写 caller buffer；它改变应用侧旧 float32 假设。这里仅收录实际 Store 数据持久化/读取能力，不收录独立在线权重传输规划。

为什么重要：Store 从只存 KV bytes 向有版本与生命周期的大对象扩展，同时为 metadata 并发模型调整铺路。

对实际使用的影响：大规模 block/object 管理需跟踪；普通 vLLM KV Pool 尚不能假定获得 object-level lock 性能收益。权重/Engram 用户需专门验证 API 与升级。

是否需要关注：架构方向高、当前 KV 部署中。验证 tenant 删除/重建身份、weight commit 中断、v1/v2 恢复、混合 standby 和 fragment 完整性。

### 9. 直接影响 Store 的传输、注册与兼容性

相关：

- PR：[TENT 原生调用 #4070](https://github.com/kvcache-ai/Mooncake/pull/4070)、[SHM/SPDK #3717](https://github.com/kvcache-ai/Mooncake/pull/3717)、[HugeTLB RDMA #3845](https://github.com/kvcache-ai/Mooncake/pull/3845)、[EFA host segment #4393](https://github.com/kvcache-ai/Mooncake/pull/4393)、[DMA-BUF 范围注册 #4364](https://github.com/kvcache-ai/Mooncake/pull/4364)、[RDMA idle spin #4325](https://github.com/kvcache-ai/Mooncake/pull/4325)、[soft pin ABI #3881](https://github.com/kvcache-ai/Mooncake/pull/3881)。
- Commit：[8aa5f49](https://github.com/kvcache-ai/Mooncake/commit/8aa5f49)、[b97af08](https://github.com/kvcache-ai/Mooncake/commit/b97af08)、[c3fa13e](https://github.com/kvcache-ai/Mooncake/commit/c3fa13e)、[0fc9c00](https://github.com/kvcache-ai/Mooncake/commit/0fc9c00)。
- 模块：Store TransferSubmitter/host segment、设备内存注册、C/Go/Rust bindings。

改了什么：Store 可直接调用 TENT batch 分配、提交、完成与释放接口，并保留 classic 路径；SHM 两端可按 `MC_STORE_REGISTER_SPDK=1` 注册 SPDK 所需内存。HugeTLB 注册覆盖实际物理 segment，修复部分范围注册引发的失败；EFA host segment 使用对齐 mmap、THP 和适用条件下的 NUMA interleave。DMA-BUF 导出已注册范围而不是整个 GPU allocation，对 Store 大 GPU 缓冲区/BAR1 压力直接相关。

实现方式：SPDK 依赖适合的 HugeTLB 内存，注销失败保留映射，避免仍有 DMA 时释放。`RDMA_WORKER_IDLE_SPIN_US` 默认 100000，0 可关闭空闲忙等，仍需轮询在途工作；它是降低空闲 Store RDMA CPU 占用的可调项，不是所有工作负载无代价的优化。

兼容性：C replicate_config 的 with_soft_pin 被 soft_pin_action 与可选 TTL 替代，Go/Rust 同步更新，旧 ABI 用户需重新编译。PRESERVE/ENABLE/DISABLE 明确语义；读操作不延长写时 soft-pin deadline。Dummy external buffer registration 及 tensor `_from` 多缓冲区写入补齐外部内存使用，但不可笼统宣称任意设备注册均为 zero-copy。另有 opt-in embedded master（[#3665](https://github.com/kvcache-ai/Mooncake/pull/3665)）用于测试评估，不替代生产 HA Master。

为什么重要：大 GPU buffer、SHM+NVMe-oF、EFA 与高性能 Store 网络路径的注册正确性直接决定能否运行。

对实际使用的影响：PD/vLLM 与 RDMA 用户关注；只用 TCP/普通 host buffer 时不必逐项跟进。性能收益暂无法从代码确认。

是否需要关注：高（对应硬件部署）。验证 MR/DMA-BUF 范围、BAR1 峰值、NUMA 带宽、空闲 CPU 与首包 p99，以及 TENT cancel/free 的错误路径。

## mooncake-store 特性演进

### 数据路径

GET：snapshot metadata 复用、CUDA target、重复 key fan-out、lease 后验检查、DFS/本地盘 session。PUT：tensor 多缓冲区、悬空 LOCAL_DISK 自愈、租户水位回收。Transfer：原生 TENT 可选路径。Cache：lease-free probe、介质级事件，不是新的自动 cache coherence 协议。

### 存储后端

OSS adapter 与 batch 并发；DFS grow-only 在线 shard 扩容、opt-in bucket allocator；LOCAL_DISK 路径隔离与幂等 offload；OffsetAllocator O_DIRECT 修复。NVMe 目录重组不作为新 backend 特性。

### 内存与缓存管理

租户水位、probe 与 soft pin 明确策略共同影响可淘汰性；有界 stale sweep/map shrink 改善对象 churn。DFS 整桶 LRU 有别于对象级 eviction。512MB hugepage client allocation 与 EFA THP 是分配支持变化，不等于缓存策略变化。

### 网络与传输

与 Store 直接关联的 TENT、SHM/SPDK、HugeTLB MR、DMA-BUF 与 RDMA idle spin 如第 9 项。没有根据纯 TE PR 将无关网络新功能包装为 Store 特性。

### API / 配置

重点迁移：C/Go/Rust soft pin ABI、probe RPC/Python API、ranged-read session、CUDA tensor API、DFS shard_count HTTP API、segment status admin API、KV event build/runtime 配置、bucket allocator 开关、HA snapshot/weight capability 配置。共享 LOCAL_DISK 路径行为改变须调整 worker 目录。大量环境配置结构化未证明行为变化，故不重复列 PR。

### 性能

代码上可解释的收益来自减少 metadata 查询、重复读、buffer 复制、锁内清理工作，重叠 OSS RTT，以及减少空闲 RDMA 忙等。新增 DFS 容量、offload task lifecycle、heartbeat freshness、allocator/process memory 与 HA retention 指标，可用于验证真实收益。上述机制不替代端到端基准；本报告不把推测写成吞吐提升百分比。

### 稳定性

主要修复包括文件副本 session、LOCAL_DISK 悬空与目录覆盖、offload 部分失败、租约过期、RPC teardown、client offboarding、snapshot GC/fencing。还包括本地 MEMORY preference 不依赖 replica 顺序（[#3662](https://github.com/kvcache-ai/Mooncake/pull/3662)）、BatchReplicaClear 保留 tenant（[#4278](https://github.com/kvcache-ai/Mooncake/pull/4278)）和 UDS acceptor 跨线程状态写入（[#4384](https://github.com/kvcache-ai/Mooncake/pull/4384)）；这些是 bug fix，不是新架构能力。

## 值得继续跟踪的工作

以下是官方公开 Issue 中值得关注的 Store 方向；网页索引存在时效延迟，状态只代表可读取页面，不作为已合入证据。

- [Tenant-first object-level metadata locking #3670](https://github.com/kvcache-ai/Mooncake/issues/3670)：RFC 页面为 Open；解决 shard 锁与 tenant 所有权问题。关键是 foundation 何时真正接入 Master、租户隔离与对象锁顺序，而不是组件数量。
- [多盘 SSD bucket offload #4230](https://github.com/kvcache-ai/Mooncake/issues/4230)：RFC 页面为 Open；影响 local disk 容量、并行 IO、磁盘失败域，需要确认分配/恢复语义，不能称为本月已支持多盘。
- [heartbeat 与 data-plane 隔离 #4181](https://github.com/kvcache-ai/Mooncake/issues/4181)：RFC 页面为 Open；与本月 liveness 宽限/观测形成互补，关注高并发 GET/PUT 是否仍会延误 heartbeat。

## 对我的场景的影响

| 场景 | 关注度 | 具体判断 |
| --- | --- | --- |
| 大模型 KV Cache Pool | 高 | probe、租户淘汰、事件、HA 维护均直接相关 |
| vLLM | 高 | CUDA 读取、GPU 范围注册与多 rank SSD 目录；不等于 connector 已自动使用全部新 API |
| Prefill / Decode 分离 | 高 | Decode GET/session 与 RDMA 注册可靠性；没有据此确认新增完整 PD 编排能力 |
| 高并发 KV GET | 高 | metadata 复用、重复 key fan-out、batch DFS LRU 与 lease 校验 |
| 高并发 KV PUT | 高 | 租户回收、offload 闭环、LOCAL_DISK 自愈；检查 lease 对 Upsert 的限制 |
| 内存 + SSD 多级缓存 | 高 | 文件 session、bucket 策略、幂等 offload 与容量观测 |
| 内存压力淘汰 | 高 | lease-free 探测、tenant 水位、soft pin deadline、stale sweep |
| SSD 回读到内存/GPU | 高 | owner restore 后 ranged transfer；DISK 仍有 host staging，不是普遍 zero-copy |
| 大规模 block/object 管理 | 高 | HA retention/GC、map shrink；tenant-first 仍需后续接线验证 |
| RDMA / 高性能网络 | 高（条件性） | HugeTLB/SPDK/EFA/DMA-BUF 与 idle spin，根据硬件启用，不建议无差别切换 |

建议实验顺序：先验证 LOCAL_DISK 与 lease 正确性，再比较 GET snapshot/tenant eviction，最后评估 DFS bucket、OSS 和 HA 故障恢复。所有升级同时核对目标 commit/tag 与 Master、Client、bindings 版本。
