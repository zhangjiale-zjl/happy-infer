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

> **统计周期**：2026-09（Asia/Shanghai，完整自然月） ｜ **期末基线**：[`0d1a804`](https://github.com/kvcache-ai/Mooncake/commit/0d1a804) ｜ **官方发布**：[Releases](https://github.com/kvcache-ai/Mooncake/releases) 含 `v0.3.14-rc1`（预发布，未覆盖月底全量变更） ｜ **覆盖范围**：主分支 9 月 1–30 日 Store 有效变更

## 一、核心速览

| 主题 | 一句话总结 | 默认生效 | 关注度 |
| :--- | :--- | :--- | :--- |
| **GET 读路径提速与扩展** | 支持租约窗口内复用范围读快照、直读已注册 CUDA 显存、文件副本 Session 及重复 Key 复用 | 部分默认（新接口按需调用） | 🔥 必看 |
| **DFS 在线扩容与整桶淘汰** | 支持在线增加 DFS 分片数；新增按整桶 LRU 回收的不可变 Bucket 分配器；同步补齐 OSS 并发读写 | 否（扩容/Bucket/OSS 需配置或调用） | 🔥 必看 |
| **本地盘（LOCAL_DISK）加固** | 同一目录强制进程互斥防踩踏，补齐悬空副本写入自愈、重复 Offload 幂等与失败任务回收 | 是（目录互斥改变旧部署行为） | 🔥 必看 |
| **内存压力与缓存治理** | 淘汰水位下沉到租户维度，新增不续租的存在性探测接口，大数据量过期清理改为有界分批 | 部分（租户水位默认关闭） | 🔥 必看 |
| **高可用（HA）运维闭环** | 打通防脑裂批量日志、快照校验后再裁剪、落后备机从快照重建与快照对象安全 GC | 否（`enable_oplog_snapshot` 等需开启） | 🔥 必看 |
| **事件推送与节点平滑运维** | Master 可通过 ZMQ 推送介质级 KV 生命周期事件；客户端支持宽限期下线与 Segment 排空 | 部分（事件发布需配置） | ⭐ 重点 |
| **架构底座与新对象扩展** | 落地 Tenant-first 元数据基础组件；模型权重快照/生命周期接入 Master 与 HA；扩展 Engram 读写 | 否（底座尚未替换主运行路径） | 📌 关注 |
| **传输注册与 ABI 兼容** | 支持直调 TENT 批量传输、SPDK/HugeTLB/EFA/DMA-BUF 精准注册与 RDMA 空闲自旋可调；Soft-Pin ABI 变更 | 部分（硬件特性按需启用） | ⭐ 重点 |

- **读路径与多级存储变化最直接**：KV Cache 场景高频用到的范围读、GPU 显存直读和文件副本读取全部补强，配合 DFS 在线扩容、整桶 LRU 和 OSS 批量并发，DRAM + 本地盘 + 共享存储的链路更完整。
- **生产稳定性短板集中补齐**：LOCAL_DISK 多进程共享目录防覆盖、悬空元数据自愈、Offload 任务防泄漏，以及 HA 下的日志裁剪与快照 GC，均直指大规模集群长期运行的实际故障点。
- **多项能力为按需开启，升级须核对兼容红线**：`MOONCAKE_DFS_ALLOCATOR=bucket`、`tenant_eviction_high_watermark_ratio` 和 `enable_oplog_snapshot` 等并非合入即默认上线；同时，LOCAL_DISK 共享目录现会直接拒绝双进程并发，C/Go/Rust 的 Soft-Pin 配置发生不兼容 ABI 变更，升级前务必评估。
- **架构边界保持清晰**：Tenant-first 细粒度锁底座截至 9 月底仍处于逐步接线阶段，尚未替换主 Master 路径；权重管理在客户端操作、驻留迁移与回收上也未完全闭环。

## 二、重点特性详解

### 1. GET 读路径提速与扩展：范围快照复用、CUDA 直读与文件副本 Session

> **类型**：性能优化 / 新特性 ｜ **默认生效**：部分默认（新 API 需调用方适配） ｜ **关注度**：🔥 必看
>
> **关联**：PR [#3723](https://github.com/kvcache-ai/Mooncake/pull/3723)、[#4095](https://github.com/kvcache-ai/Mooncake/pull/4095)、[#3903](https://github.com/kvcache-ai/Mooncake/pull/3903)、[#3916](https://github.com/kvcache-ai/Mooncake/pull/3916)、[#3996](https://github.com/kvcache-ai/Mooncake/pull/3996)、[#3929](https://github.com/kvcache-ai/Mooncake/pull/3929) ；Commit [`a8106d4`](https://github.com/kvcache-ai/Mooncake/commit/a8106d4)、[`2f13d40`](https://github.com/kvcache-ai/Mooncake/commit/2f13d40)、[`d9152a4`](https://github.com/kvcache-ai/Mooncake/commit/d9152a4)

- **解决什么痛点**：以往对同一批 KV Block 做多轮范围读取（ranged-read）时，每轮都要向 Master 重复查元数据；GPU 消费端往往要先绕道 Python 中间 Tensor；而一旦数据落到 DFS 或本地盘，原先的 Session 读取接口会直接报错，导致多级缓存命中失效。
- **核心改动**：
  - **租约窗口内复用快照**：查询结果封装为可复用快照，在租约（lease）有效期内直接复用，元数据与数据读取绑定同一视图；涉及 Tensor 读取时绕开可能引发新旧版本混用的热缓存（hot cache）。
  - **直读已注册 CUDA 显存**：客户端（`RealClient`）支持将数据直接读入已注册的 CUDA 缓冲区，省去额外的 Python Tensor 中转拷贝。
  - **Session 覆盖全介质副本**：文件类副本（DFS、`LOCAL_DISK`、`DISK`）不再被 Session 拒之门外。读取按数据所属节点（owner endpoint）归组，先将对象恢复到 owner 侧已注册缓冲区，再按需切分范围传输给读端；其中 `LOCAL_DISK` 场景允许读端将 `local_buffer_size` 设为 `0`。
  - **批量读去重与安全校验**：批量读取若包含重复 Key，只读一次并将已校验字节扇出（fan-out）复用（[#3929](https://github.com/kvcache-ai/Mooncake/pull/3929)）；分组批量读补齐读后租约校验（[#3996](https://github.com/kvcache-ai/Mooncake/pull/3996)），防止读到已过期失效的数据。

```mermaid
flowchart LR
    C["客户端批量/范围 GET"] --> S{"快照仍在租约窗口内?"}
    S -->|"是 (复用元数据)"| R{"目标副本类型"}
    S -->|"否 (首次或到期)"| M["向 Master 查询并生成快照"]
    M --> R
    R -->|"内存副本"| T["传输至目标缓冲 / 已注册 CUDA 缓冲"]
    R -->|"DFS / LOCAL_DISK / DISK"| O["Owner 侧恢复至已注册缓冲 (DISK 需临时主机缓冲)"]
    O --> T
    T --> V["重复 Key Fan-out 与读后 Lease 校验"]
```

- **使用影响与注意事项**：
  - `DISK` 路径仍需借助临时主机缓冲区与分配器，不能泛化为“磁盘到 GPU 全程零拷贝”。
  - Session 并非永久锁定（pin），应用层需尊重租约有效期并在刷新边界重新查询。
  - 文件副本执行并发更新（Upsert）时受在途读租约保护，可能返回 `OBJECT_HAS_LEASE`，业务侧不能假定覆盖写一定无感成功。
- **建议验证**：在高并发 GET、PD 分离 Decode 读与 SSD 回读场景下，实测 p99 延迟与 Master 元数据查询量变化，重点覆盖租约到期边界、并发 Upsert、批量重复 Key、内存/磁盘混合副本及 CUDA 目标缓冲校验。

### 2. 共享与对象存储演进：DFS 在线扩容、整桶淘汰与 OSS 并发适配

> **类型**：新特性 / 性能优化 ｜ **默认生效**：否（需调用扩容 API、切换 Bucket 分配器或启用 OSS 后端） ｜ **关注度**：🔥 必看（DFS）/ 📌 关注（OSS 用户必看）
>
> **关联**：PR [#3984](https://github.com/kvcache-ai/Mooncake/pull/3984)、[#4124](https://github.com/kvcache-ai/Mooncake/pull/4124)、[#4385](https://github.com/kvcache-ai/Mooncake/pull/4385)、[#3714](https://github.com/kvcache-ai/Mooncake/pull/3714)、[#4105](https://github.com/kvcache-ai/Mooncake/pull/4105) ；Commit [`430c6e7`](https://github.com/kvcache-ai/Mooncake/commit/430c6e7)、[`dbd46e6`](https://github.com/kvcache-ai/Mooncake/commit/dbd46e6)、[`61ec503`](https://github.com/kvcache-ai/Mooncake/commit/61ec503)、[`1a0c0a4`](https://github.com/kvcache-ai/Mooncake/commit/1a0c0a4)、[`fc07007`](https://github.com/kvcache-ai/Mooncake/commit/fc07007)

- **解决什么痛点**：DFS 存储过去受限于静态分片布局，容量不够时难以在线扩展，逐对象回收也容易带来空间整理负担；同时远端对象存储（OSS）此前缺少原生适配，批量读写如果串行执行会被网络往返时延（RTT）严重拖慢。
- **核心改动**：

| 存储后端 | 本月关键机制 | 默认状态与边界 |
| :--- | :--- | :--- |
| **DFS 在线扩容** ([#3984](https://github.com/kvcache-ai/Mooncake/pull/3984)) | 新增 `GET/PUT /api/v1/dfs/shard_count` 接口；先在后台准备好新分片文件与分配器状态，再发布新拓扑，客户端按需打开新增文件 | **仅支持扩容，不支持缩容** |
| **DFS 不可变 Bucket** ([#4124](https://github.com/kvcache-ai/Mooncake/pull/4124)、[#4385](https://github.com/kvcache-ai/Mooncake/pull/4385)) | 新增 `MOONCAKE_DFS_ALLOCATOR=bucket` 模式：按固定容量、对齐追加写入不可变桶（状态分 `PENDING`/`COMMITTED`/`TOMBSTONE`），淘汰按整桶 LRU 执行，正在写或受 pin/lease 保护的桶禁止删除；删除时先清副本元数据再删物理文件（删失败仍计占用）；批量 GET 同步触发 `UpdateAccess` 防止热桶被误删 | 默认仍为原有 shard 分配器；冷热对象混装同桶会改变回收粒度与空间利用率 |
| **OSS 适配与并发 IO** ([#3714](https://github.com/kvcache-ai/Mooncake/pull/3714)、[#4105](https://github.com/kvcache-ai/Mooncake/pull/4105)) | 新增 OSS 对象存储适配器，覆盖整对象与范围读写；批量 Get/Put 改用请求独立的 `CURLM` 执行**有界并行**重叠多请求 RTT；读回调直写调用方缓冲避免先拼字符串再拷贝，写路径正确维护分段缓冲（`iovec`）与重试游标 | 仅同步批量接口内部并行，不等于新增异步 API 或端到端零拷贝；未自动接管所有 KV GET 底层 |

- **使用影响与注意事项**：
  - **升级兼容提醒**：在 DFS Bucket 模式下，网络协议里的 `shard_idx` 字段被复用来承载 bucket ID，因此**不能只升级 Master 而不验证客户端兼容性**，建议 Master 与 DFS 客户端统一版本升级。
  - 本月 DFS 演进属于共享文件系统之上的容量与空间管理增强，并非新增原生 NVMe KV 后端；纯内存/RDMA 缓存池用户若不使用 OSS，无需为此升级。
- **建议验证**：
  - **DFS**：验证在线扩容期间的并发 PUT/GET、批量热读防误淘汰、冷热混桶空间回收效率、pin/lease 保护、文件删除失败回退、磁盘写满及节点重启恢复。
  - **OSS**：结合真实对象存储集群压测批量并发度、部分失败与重试、范围读边界、限流鉴权异常及缓冲区内存峰值。

### 3. 本地盘（LOCAL_DISK）生产加固：目录互斥、悬空自愈与 Offload 闭环

> **类型**：可靠性修复 ｜ **默认生效**：是 ｜ **关注度**：🔥 必看
>
> **关联**：PR [#3711](https://github.com/kvcache-ai/Mooncake/pull/3711)、[#3135](https://github.com/kvcache-ai/Mooncake/pull/3135)、[#4232](https://github.com/kvcache-ai/Mooncake/pull/4232)、[#4172](https://github.com/kvcache-ai/Mooncake/pull/4172)、[#3615](https://github.com/kvcache-ai/Mooncake/pull/3615) ；Commit [`8d063be`](https://github.com/kvcache-ai/Mooncake/commit/8d063be)、[`53d4132`](https://github.com/kvcache-ai/Mooncake/commit/53d4132)、[`4d6f25e`](https://github.com/kvcache-ai/Mooncake/commit/4d6f25e)、[`c30f983`](https://github.com/kvcache-ai/Mooncake/commit/c30f983)

- **解决什么痛点**：生产环境启用 SSD Offload 时，常见三类隐患：同一台机器上多个 TP Worker 误配了同一个本地盘目录导致文件互相踩踏；后台批量 Offload 部分未回报结果时任务长期挂起或产生“假副本”；磁盘文件异常丢失后，元数据仍残留“已存在”记录，导致后续重写入一直失败。
- **核心改动**：
  - **多进程目录强隔离**（[#4172](https://github.com/kvcache-ai/Mooncake/pull/4172)）：在 `storage_path` 下引入基于 `.mooncake_local_disk.lock` 的文件锁（`flock`），同时桶文件名混入进程 PID 盐值并以 `O_EXCL` 创建，从机制上杜绝两个活跃客户端共用同一目录写坏文件。
  - **Offload 幂等与任务闭环**（[#3135](https://github.com/kvcache-ai/Mooncake/pull/3135)、[#4232](https://github.com/kvcache-ai/Mooncake/pull/4232)）：对已经落盘的 Key 重复下发 Offload 时幂等跳过；批量结果中遗漏未汇报的 Key 会收到失败回执并释放任务句柄，既不堆积任务也不登记虚假磁盘副本。
  - **悬空本地盘副本写入自愈**（[#3711](https://github.com/kvcache-ai/Mooncake/pull/3711)）：PUT 命中 `OBJECT_ALREADY_EXISTS` 时，若该对象所有已完成副本都属于当前节点本地盘、且能确切确认底层文件已缺失，则自动清理悬空元数据并重试写入一次（批量写仅重试成功清理的子集）。健康副本、远端节点副本、内存副本或无法核实文件状态的对象均不触发。
  - **修正 `O_DIRECT` 向量 IO**（[#3615](https://github.com/kvcache-ai/Mooncake/pull/3615)）：修正偏移分配器的向量读写标志，降低意外退化为带操作系统页缓存（buffered IO）的风险。
- **使用影响与注意事项**：
  - **部署变更警告**：原先多个 Worker 或 TP Rank 共用同一 `storage_path` 的部署，升级后会直接启动失败（fail-fast），必须为每个进程分配独立子目录。
  - `flock` 仅面向本地文件系统，未经实测不应直接当作 NFS 分布式互斥锁依赖；此外，PUT 自愈仅属于写入触发的局部修复，不能替代全局磁盘一致性巡检。
- **建议验证**：重点测试共享目录启动即拦截、进程异常崩溃后重启重新加锁、手动删除本地盘文件后的 PUT 自愈与只读请求表现，以及重复 Offload 和部分批次失败时的任务清理情况。

### 4. 内存与缓存压力治理：租户级水位、免租约探测与元数据平滑清理

> **类型**：新特性 / 性能优化 ｜ **默认生效**：部分默认（租户水位默认 `0` 关闭，需显式配置） ｜ **关注度**：🔥 必看
>
> **关联**：PR [#3805](https://github.com/kvcache-ai/Mooncake/pull/3805)、[#3801](https://github.com/kvcache-ai/Mooncake/pull/3801)、[#3593](https://github.com/kvcache-ai/Mooncake/pull/3593)、[#4103](https://github.com/kvcache-ai/Mooncake/pull/4103) ；Commit [`662cd44`](https://github.com/kvcache-ai/Mooncake/commit/662cd44)、[`a816e5c`](https://github.com/kvcache-ai/Mooncake/commit/a816e5c)、[`f88d4c9`](https://github.com/kvcache-ai/Mooncake/commit/f88d4c9)

- **解决什么痛点**：多租户共用缓存池时，如果只看全局水位，单个租户把自身配额用满后容易直接被拒写，而后台却不触发针对该租户的淘汰；同时，推理引擎频繁做前缀命中探测如果顺带延长了对象租约，会把冷数据无意间全盘“续命”；海量对象高频创建销毁时，一次性持写锁清理过期元数据还会造成长尾抖动和哈希表内存滞留。
- **核心改动**：
  - **租户级水位主动回收**（[#3805](https://github.com/kvcache-ai/Mooncake/pull/3805)）：新增 `tenant_eviction_high_watermark_ratio`（本月引入时默认 `0`，需显式开启）。单个租户用量越过自身水位线时，后台按租户占用独立触发淘汰，并按照 `eviction_ratio` 预留出写缓冲空间，不再苦等全局池满。
  - **免租约存在性探测**（[#3801](https://github.com/kvcache-ai/Mooncake/pull/3801)）：新增 RPC 接口 `ProbeKey`/`BatchProbeKey` 以及 Python 侧 `probe_key`/`batch_probe_key`，只查“此刻是否存在”，**不授予也不延长读取租约**，彻底解耦前缀扫描与缓存保活。
  - **有界过期清理与元数据表收缩**（[#3593](https://github.com/kvcache-ai/Mooncake/pull/3593)、[#4103](https://github.com/kvcache-ai/Mooncake/pull/4103)）：清理过期元数据句柄改为分批有界持有写锁，缩短单次停顿；清理完成后主动收缩底层 metadata map 容量，减少元数据内存碎片残留。
- **使用影响与注意事项**：
  - `ProbeKey` 只反映探测瞬间的状态，返回“存在”并不承诺随后发起的 GET 一定命中（期间对象仍可能被淘汰），真正读取仍须走正常获取副本与租约的流程。
  - 元数据哈希表收缩（map shrink）能降低内部容器容量占用，但不保证进程 RSS 立刻归还给操作系统（取决于底层内存分配器策略）。
- **建议验证**：压测多租户场景下的热点保留率、租户间公平性与 PUT 拒绝率；验证并发扫描探测与淘汰交互是否误保活，以及百万级对象高频换入换出下的尾延迟与 RSS 曲线。

### 5. 高可用（HA）运维闭环：防脑裂批量日志、快照恢复与安全回收

> **类型**：新特性 / 可靠性修复 ｜ **默认生效**：否（`enable_oplog_snapshot` 等为按需启用） ｜ **关注度**：🔥 必看
>
> **关联**：PR [#3810](https://github.com/kvcache-ai/Mooncake/pull/3810)、[#3841](https://github.com/kvcache-ai/Mooncake/pull/3841)、[#3950](https://github.com/kvcache-ai/Mooncake/pull/3950)、[#4048](https://github.com/kvcache-ai/Mooncake/pull/4048)、[#4049](https://github.com/kvcache-ai/Mooncake/pull/4049)、[#4141](https://github.com/kvcache-ai/Mooncake/pull/4141)、[#4142](https://github.com/kvcache-ai/Mooncake/pull/4142) ；Commit [`3c84139`](https://github.com/kvcache-ai/Mooncake/commit/3c84139)、[`3ab1a10`](https://github.com/kvcache-ai/Mooncake/commit/3ab1a10)、[`e0cdff8`](https://github.com/kvcache-ai/Mooncake/commit/e0cdff8)、[`2191fcc`](https://github.com/kvcache-ai/Mooncake/commit/2191fcc)

- **解决什么痛点**：长期运行的大规模 Master HA 集群如果无限累积操作日志（OpLog），迟早撑爆 etcd 或拖垮备机重放速度；而简单粗暴地清理旧日志和旧快照，又极易在主备切换或上传中断时误删救命快照、导致备机追不上日志甚至双主写脏。
- **核心改动**：本月连续 7 个 PR 串起了 HA 批量日志与快照管理的完整闭环：
  - **防脑裂写入与持久化确认**：受监管的日志写入器启用视图隔离（view fencing），遇到终止性写入错误立刻触发 fail-stop 停止服务（[#3810](https://github.com/kvcache-ai/Mooncake/pull/3810)）；引入 durable awaiter 明确区分“已提交”与“持久化落盘”（[#4141](https://github.com/kvcache-ai/Mooncake/pull/4141)）；恢复过程完整保留原有 replica ID，主备晋升采用有界交接（[#3841](https://github.com/kvcache-ai/Mooncake/pull/3841)）。
  - **快照校验后再裁剪日志**：快照协调器接入可选的批量 OpLog 备机运行时（[#3950](https://github.com/kvcache-ai/Mooncake/pull/3950)）；快照发布后先校验内容完整性与恢复边界，确认无误再以有界删除原语安全裁剪历史日志（[#4142](https://github.com/kvcache-ai/Mooncake/pull/4142)）。若备节点落后于裁剪下界（compaction floor），不再死追已被删掉的日志，而是自动从快照重新引导（rebootstrap，[#4048](https://github.com/kvcache-ai/Mooncake/pull/4048)）。
  - **双保险快照对象 GC**（[#4049](https://github.com/kvcache-ai/Mooncake/pull/4049)）：清理历史快照前，先核验 `latest` 与 `fallback` 双指针、manifest、文件大小与 CRC，严格保护这两份可用快照前缀，只清理其他历史尝试前缀；一旦维护租约丢失或进入晋升/停止流程立即中止删除，避免误删仍在恢复链路上的快照。

```mermaid
flowchart TD
    W["主 Master 写入批量 OpLog (带 View Fencing)"] --> D["Durable Awaiter 确认持久化落盘"]
    D --> SN["生成元数据快照并上传对象存储"]
    SN --> V["校验快照内容与恢复边界"]
    V --> CP["有界裁剪旧 OpLog (推进 Compaction Floor)"]
    V --> GC["Snapshot GC 清理冗余历史前缀 (保护 Latest 与 Fallback)"]
    CP --> SB{"备机进度是否落后于裁剪下界?"}
    SB -->|"否"| RE["继续按 OpLog 增量追平"]
    SB -->|"是"| RB["从校验快照 Rebootstrap 重建状态"]
```

- **使用影响与注意事项**：
  - 相关特性（如 `enable_oplog_snapshot`）为按需开启，并非合入主干即自动启用；开启前需核对 HA 各节点协议与底层存储 backend 能力一致。
  - **核心边界**：HA 保障的是**元数据高可用与恢复**，并不能自动跨节点找回已经丢失的 KV 数据本体（payload）。
- **建议验证**：重点演练日志写入失败触发 fail-stop、etcd 报 `NOSPACE`、快照上传中断或文件损坏、回退 `fallback` 快照恢复、落后备机 rebootstrap 以及主备切换并发 GC，实测故障恢复时间（RTO）与切换后的副本可读率。

### 6. 集群运维与缓存可观测：KV 生命周期事件、客户端平滑下线与 Segment 排空

> **类型**：新特性 / 稳定性提升 ｜ **默认生效**：部分默认（事件发布需配置开启） ｜ **关注度**：⭐ 重点
>
> **关联**：PR [#3818](https://github.com/kvcache-ai/Mooncake/pull/3818)、[#2991](https://github.com/kvcache-ai/Mooncake/pull/2991)、[#3943](https://github.com/kvcache-ai/Mooncake/pull/3943)、[#4343](https://github.com/kvcache-ai/Mooncake/pull/4343) ；Commit [`7e8ca11`](https://github.com/kvcache-ai/Mooncake/commit/7e8ca11)、[`b905925`](https://github.com/kvcache-ai/Mooncake/commit/b905925)、[`1dd8fec`](https://github.com/kvcache-ai/Mooncake/commit/1dd8fec)

- **解决什么痛点**：上层调度器想要实现缓存感知路由，过去缺少 Master 主动发出的精准生命周期通知；客户端一旦出现短暂网络或心跳抖动，容易被立刻整机踢除导致大量误删；滚动维护节点时，也缺少只禁新写、保旧读的优雅排空手段。
- **核心改动**：
  - **介质级 KV 生命周期事件发布**（[#3818](https://github.com/kvcache-ai/Mooncake/pull/3818)）：Master 新增基于 ZMQ PUB（multipart 格式，携带递增序号与 msgpack 批次）的事件推送，涵盖 `stored`、`removed`、`cleared`。事件按 `cpu`/`disk` 介质维度做逻辑去重：某介质首次完成副本时发 `stored`，最后一个副本移除时发 `removed`，同介质多副本增减不刷屏重复发送。
  - **客户端存活状态机与安全退出**（[#2991](https://github.com/kvcache-ai/Mooncake/pull/2991)、[#3943](https://github.com/kvcache-ai/Mooncake/pull/3943)）：客户端生命周期拆分为 `Active`、`Suspected`、`Offline` 三态，引入宽限期与可重试的异步下线（offboarding），抗住短时心跳抖动；客户端销毁时显式等待在途 RPC 结束，避免后台操作踩到已释放的连接池。
  - **Segment 排空管理接口**（[#4343](https://github.com/kvcache-ai/Mooncake/pull/4343)）：新增 HTTP 管理 API 支持将 Segment 在 `OK` 与 `DRAINING` 间切换。进入 `DRAINING` 后停止承接新分配写入，但保留存量数据的正常读取。
- **使用影响与注意事项**：
  - **事件消费端须自带兜底**：ZMQ PUB 队列满时会丢弃最旧事件并留下序号缺口，且发布端既不负责从 Object Key 反推 Block Hash，也不提供历史重放或启动全量快照；**切勿把事件流当成可靠持久消息队列**，下游必须具备断连重同步与全量对账能力。
  - `DRAINING` 状态只禁新写，**不会自动迁移存量数据**，且当前该运维状态不能视为已写入 HA OpLog 持久化。
- **建议验证**：测试高 IO 压力下的心跳稳定性、短时断网自动恢复与长时失联彻底回收、Segment 处于 `DRAINING` 时的并发读写隔离，以及人为制造事件序号缺口后下游消费者的对账逻辑。

### 7. 架构底座与新对象拓展：Tenant-first 基础组件、模型权重管理与 Engram

> **类型**：架构演进 / 新特性 ｜ **默认生效**：否（底座未切换主路径；权重与 Engram 为专项能力） ｜ **关注度**：📌 关注（架构跟踪高，纯 KV 部署中）
>
> **关联**：PR [#3704](https://github.com/kvcache-ai/Mooncake/pull/3704)、[#3705](https://github.com/kvcache-ai/Mooncake/pull/3705)、[#4161](https://github.com/kvcache-ai/Mooncake/pull/4161)、[#4215](https://github.com/kvcache-ai/Mooncake/pull/4215)、[#3772](https://github.com/kvcache-ai/Mooncake/pull/3772)、[#4116](https://github.com/kvcache-ai/Mooncake/pull/4116)、[#4238](https://github.com/kvcache-ai/Mooncake/pull/4238)、[#4065](https://github.com/kvcache-ai/Mooncake/pull/4065) ；Commit [`90e9ec0`](https://github.com/kvcache-ai/Mooncake/commit/90e9ec0)、[`cb9b380`](https://github.com/kvcache-ai/Mooncake/commit/cb9b380)、[`056f67a`](https://github.com/kvcache-ai/Mooncake/commit/056f67a) ；RFC [#3670](https://github.com/kvcache-ai/Mooncake/issues/3670)

- **解决什么痛点**：一方面，Store 原有的粗粒度分片锁架构在大规模多租户下存在竞争瓶颈，需要向租户优先（Tenant-first）、对象级锁模型平滑演进；另一方面，业务希望 Store 不只存放普通 KV 字节块，还能托管带版本与完整生命周期的大规模模型权重和 Engram 表数据。
- **核心改动**：
  - **Tenant-first 元数据底座落位**（[#3704](https://github.com/kvcache-ai/Mooncake/pull/3704)、[#3705](https://github.com/kvcache-ai/Mooncake/pull/3705)、[#4161](https://github.com/kvcache-ai/Mooncake/pull/4161)、[#4215](https://github.com/kvcache-ai/Mooncake/pull/4215)）：合入位置索引（`PlacementIndex`）、段资源目录（`SegmentPool`）、单对象路由项（`ObjectEntry`）及租户注册表（`TenantRegistry`）等基础模块。
  - **Store-backed 模型权重管理集成 Master/HA**（[#3772](https://github.com/kvcache-ai/Mooncake/pull/3772)、[#4116](https://github.com/kvcache-ai/Mooncake/pull/4116)、[#4238](https://github.com/kvcache-ai/Mooncake/pull/4238)）：权重快照在所有分片上传并校验通过后，发布与物理地址解耦的不可变 manifest，运行时地址与分配守卫单独维护，恢复走范围读取；生命周期核心支持 `prepare`/`publish`、版本号（generation）与 tombstone；现已集成进 Master 与 HA，采用独立命名空间与“先持久化后可见”（durable-before-visible）语义，元数据快照升级至 v2（增加校验 artifact，兼容读取 v1 的空权重状态），并通过备机能力检查配置拦截不兼容版本混跑。
  - **Engram 持久化与查找扩展**（[#4065](https://github.com/kvcache-ai/Mooncake/pull/4065)）：新增不透明字节表（opaque byte table）、多层查找与 FP8 scale 数据支持，通过 `lookup_into` 与范围 IO 直接写入调用方缓冲（仅统计 Store 读写持久化变更，不含独立在线权重传输规划）。
- **使用影响与注意事项**：
  - **底座尚未接管主路径**：截至 9 月底，Tenant-first 新组件尚未替换主 Master 运行逻辑，普通 vLLM KV Cache Pool **还不能假定已获得对象级细粒度锁收益**；且 `TenantRegistry` 内部当前采用读写锁（`shared_mutex`）保护而非无锁/COW，强引用句柄只保证内存对象存活，不保证其仍对应当前同名租户。
  - **权重能力边界**：客户端完整管理 RPC、权重驻留迁移和空间回收尚未全部收口；Engram 的新字节表与 FP8 支持也打破了应用侧旧有的纯 float32 假设，相关用户需专项适配。
- **建议验证**：跟踪架构演进的团队可验证租户删除重建后的身份隔离、权重提交中断恢复、快照 v1/v2 升级兼容、主备能力不匹配拦截及权重分片完整性校验。

### 8. 高性能传输对接与兼容性变更：TENT 原生路径、设备内存注册与 Soft-Pin ABI 调整

> **类型**：性能优化 / 兼容性变更 ｜ **默认生效**：部分默认（硬件与传输开关按需启用；ABI 变更强制生效） ｜ **关注度**：⭐ 重点（RDMA/GPU/SPDK 集群🔥 必看）
>
> **关联**：PR [#4070](https://github.com/kvcache-ai/Mooncake/pull/4070)、[#3717](https://github.com/kvcache-ai/Mooncake/pull/3717)、[#3845](https://github.com/kvcache-ai/Mooncake/pull/3845)、[#4393](https://github.com/kvcache-ai/Mooncake/pull/4393)、[#4364](https://github.com/kvcache-ai/Mooncake/pull/4364)、[#4325](https://github.com/kvcache-ai/Mooncake/pull/4325)、[#3881](https://github.com/kvcache-ai/Mooncake/pull/3881)、[#3665](https://github.com/kvcache-ai/Mooncake/pull/3665) ；Commit [`8aa5f49`](https://github.com/kvcache-ai/Mooncake/commit/8aa5f49)、[`b97af08`](https://github.com/kvcache-ai/Mooncake/commit/b97af08)、[`c3fa13e`](https://github.com/kvcache-ai/Mooncake/commit/c3fa13e)、[`0fc9c00`](https://github.com/kvcache-ai/Mooncake/commit/0fc9c00)

- **解决什么痛点**：在大显存 GPU、HugeTLB 大页、SPDK/SHM 和 AWS EFA 等高性能硬件上，如果内存区域（MR）或 DMA-BUF 注册范围过宽或未对齐，极易直接触发注册失败或耗尽 GPU BAR1 空间；空闲时 RDMA 工作线程一直忙等也会白白吃掉 CPU；另外旧版 Soft-Pin 布尔开关语义含糊，难以表达“保持原策略”或设置过期时间。
- **核心改动**：
  - **直调 TENT 批量传输**（[#4070](https://github.com/kvcache-ai/Mooncake/pull/4070)）：Store 新增直接调用 TENT 批量分配、提交、完成与释放的可选路径，同时完整保留原有 classic 路径。
  - **设备与大页注册精准化**：
    - **DMA-BUF 按范围导出**（[#4364](https://github.com/kvcache-ai/Mooncake/pull/4364)）：仅导出实际注册的显存子范围而非整块 GPU 分配，直接缓解大 GPU 缓冲区的 BAR1 空间压力。
    - **SHM/SPDK 与 HugeTLB 修正**（[#3717](https://github.com/kvcache-ai/Mooncake/pull/3717)、[#3845](https://github.com/kvcache-ai/Mooncake/pull/3845)）：SHM 两端可凭 `MC_STORE_REGISTER_SPDK=1` 注册 SPDK 所需内存（依赖合适的 HugeTLB 内存；若注销失败会保留映射以防仍在 DMA 期间释放内存）；HugeTLB RDMA 注册现覆盖实际物理段，修复部分范围注册报错。
    - **EFA 主机段与外部缓冲补齐**（[#4393](https://github.com/kvcache-ai/Mooncake/pull/4393)）：EFA 主机段改用对齐 mmap、透明大页（THP）及适用场景下的 NUMA 交错分配（本月亦补充 512MB hugepage 客户端分配支持、Dummy 外部缓冲注册与 Tensor `_from` 多缓冲写入）。
  - **RDMA 空闲自旋可调**（[#4325](https://github.com/kvcache-ai/Mooncake/pull/4325)）：新增 `RDMA_WORKER_IDLE_SPIN_US`（默认 `100000` 微秒），设为 `0` 可关闭空闲忙等以节省 CPU（有在途任务时照常轮询）。
  - **Soft-Pin ABI 破坏性更新**（[#3881](https://github.com/kvcache-ai/Mooncake/pull/3881)）：C 语言 `replicate_config` 中的 `with_soft_pin` 被替换为 `soft_pin_action`（明确支持 `PRESERVE`/`ENABLE`/`DISABLE`）及可选 TTL，Go 与 Rust 绑定已同步改造；同时明确**读操作不会顺延写入时设定的 soft-pin 过期时间**。
  - **嵌入式 Master 测试模式**（[#3665](https://github.com/kvcache-ai/Mooncake/pull/3665)）：新增按需开启的 embedded master，方便本地测试评估，不用于替代生产 HA Master。
- **使用影响与注意事项**：
  - **强兼容提醒**：依赖 C/Go/Rust 绑定的下游如果使用旧 Soft-Pin ABI，**必须修改适配并重新编译**。
  - 仅使用 TCP 和普通主机内存的集群不必逐项跟进硬件传输特性；关闭 RDMA 空闲自旋在不同业务负载下可能影响首包延迟，需实测权衡；外部缓冲区注册也不等同于所有设备自动实现零拷贝。
- **建议验证**：对应硬件环境重点核验 MR/DMA-BUF 注册范围与 GPU BAR1 峰值、EFA/NUMA 带宽、调节 `RDMA_WORKER_IDLE_SPIN_US` 前后的空闲 CPU 与首包 p99，以及 TENT 取消与释放的异常路径。

## 三、模块演进与场景影响速查

### 1. 按 Store 子系统汇总

| 子系统 | 本期关键变化 |
| :--- | :--- |
| **数据路径（PUT/GET/Cache）** | GET 新增租约内快照复用、CUDA 目标直读、重复 Key fan-out、读后 lease 校验与全介质文件副本 Session；PUT 补齐 Tensor `_from` 多缓冲写、LOCAL_DISK 悬空自愈与租户水位触发；缓存侧提供免租约 `ProbeKey` 和介质级事件（并非自动缓存一致性协议） |
| **存储后端（SSD / DFS / 对象存储）** | DFS 支持只增不减的在线 shard 扩容与按需启用的不可变 Bucket 整桶淘汰；LOCAL_DISK 强制目录进程互斥、Offload 幂等闭环与 `O_DIRECT` 修正；新增 OSS 适配器与请求级有界并发 IO |
| **内存管理与淘汰** | 租户级水位线、免租约探测与语义清晰的 Soft-Pin 期限共同细化了对象可淘汰性；有界过期句柄清理与 metadata map 收缩缓解高 churn 压力；DFS 整桶 LRU 区别于对象级淘汰；512MB hugepage 分配与 EFA THP 仅改变底层内存分配而非淘汰策略 |
| **网络传输与异构设备** | 新增可选原生 TENT 批量调用路径；修复 HugeTLB 物理段 RDMA 注册、DMA-BUF 精准范围导出（减缓 BAR1 压力）与 SHM/SPDK 注册释放保护；优化 EFA 主机段内存布局；支持通过 `RDMA_WORKER_IDLE_SPIN_US` 调节空闲 CPU 占用 |
| **高可用（HA）与稳定性** | 形成带 View Fencing 的批量 OpLog、校验后日志裁剪、落后备机快照 Rebootstrap 与双指针保护快照 GC 的 HA 闭环；客户端引入 `Active/Suspected/Offline` 宽限下线与安全 RPC teardown；另修复本地 `MEMORY` 副本优选不再依赖列表顺序（[#3662](https://github.com/kvcache-ai/Mooncake/pull/3662)）、`BatchReplicaClear` 保留租户上下文（[#4278](https://github.com/kvcache-ai/Mooncake/pull/4278)）及 UDS acceptor 跨线程状态写入问题（[#4384](https://github.com/kvcache-ai/Mooncake/pull/4384)） |
| **API、配置与兼容性** | **破坏性/行为变更**：C/Go/Rust `replicate_config` 的 `with_soft_pin` 替换为 `soft_pin_action` + TTL（需重编译）；LOCAL_DISK 同目录多进程改为 fail-fast 互斥；DFS Bucket 复用 `shard_idx` 需 Master/Client 配套升级。**新增入口**：`ProbeKey`、ranged-read session、CUDA tensor API、`/api/v1/dfs/shard_count`、Segment `OK/DRAINING` 管理 API、KV 事件与 HA/权重能力配置、测试用 embedded master（[#3665](https://github.com/kvcache-ai/Mooncake/pull/3665)） |

> **可观测性与性能验证提示**：本月代码层面的提效点主要来自减少 Master 元数据查询、消除重复读与中间缓冲拷贝、缩短写锁清理耗时、重叠 OSS 网络 RTT 及降低 RDMA 空闲忙等。同步新增了 **DFS 容量、Offload 任务生命周期、心跳新鲜度、分配器/进程内存、HA 日志与快照保留（retention）** 等观测指标，建议直接结合这些指标在测试集群量化真实收益。

### 2. 对推理业务场景的影响

| 推理场景 | 关注度 | 影响判断与落地建议 |
| :--- | :--- | :--- |
| **KV Cache Pool 与大规模对象管理** | 🔥 高 | 免租约探测、租户级水位、事件推送、HA 日志裁剪/GC 与 metadata map 收缩均直接受益；Tenant-first 细粒度锁仍待后续接线，暂不按已上线评估 |
| **vLLM / SGLang 与 PD 分离** | 🔥 高 | Decode 侧范围快照、CUDA 直读、GPU 范围注册与多 Rank 独立本地盘目录最关键；注意推理框架 Connector 不会自动切换全部新 API，也不代表新增了完整 PD 编排能力 |
| **高并发 KV GET / PUT** | 🔥 高 | 读侧受益于快照复用、重复 Key fan-out、DFS 批量 LRU 更新与 lease 校验；写侧受益于租户回收、Offload 闭环与悬空盘副本自愈，但需关注文件副本并发 Upsert 受在途租约返回 `OBJECT_HAS_LEASE` 的约束 |
| **DRAM + SSD 多级缓存与回读** | 🔥 高 | 文件副本 Session、DFS Bucket 策略、幂等 Offload 与容量指标补齐多级链路；回读经 owner 侧恢复后范围传输，其中 `DISK` 路径仍经过主机暂存，不能一律视为零拷贝 |
| **内存压力与淘汰治理** | 🔥 高 | `ProbeKey` 防止扫描误保活、租户水位防止单租户饿死或拒写、Soft-Pin 期限清晰化与有界过期清理协同改善淘汰可预期性 |
| **RDMA / GPU / 高性能网络** | ⭐ 高（条件性） | 仅在对应硬件集群按需启用 HugeTLB/SPDK/EFA/DMA-BUF 与 `RDMA_WORKER_IDLE_SPIN_US`，不建议纯 TCP/常规主机集群无差别切换 |

- **建议验证与升级顺序**：优先验证 **LOCAL_DISK 多进程目录隔离与 Lease 正确性** -> 其次对比 **GET 范围快照复用与租户级水位淘汰** -> 最后评估 **DFS Bucket、OSS 并发及 HA 快照恢复与 GC**。升级时务必同步核对目标 commit/tag 以及 Master、Client 与多语言绑定的版本一致性。

## 四、值得跟踪的在途工作（未合入）

以下为官方公开 Issue 中值得持续关注的方向（基于调研时公开网页状态，**截至 9 月底均尚未合入主分支**）：

- **[Tenant-first 对象级元数据锁 #3670](https://github.com/kvcache-ai/Mooncake/issues/3670)**（Open）：旨在解决分片锁竞争与租户归属问题。本月已合入底座组件，后续重点看何时正式接入主 Master 运行路径，以及租户隔离与对象锁的加锁顺序设计。
- **[多盘 SSD Bucket Offload #4230](https://github.com/kvcache-ai/Mooncake/issues/4230)**（Open）：关系到本地盘容量扩展、多盘并行 IO 与单盘故障域隔离，需待分配与恢复语义定型（当前版本尚未支持多盘）。
- **[心跳与数据面隔离 #4181](https://github.com/kvcache-ai/Mooncake/issues/4181)**（Open）：与本月客户端存活宽限期机制形成互补，重点关注高并发 GET/PUT 满载时是否仍会挤压或延误心跳探测。

## 五、统计口径与代码基线

- **时间与提交口径**：覆盖 2026-09（Asia/Shanghai）完整自然月。在既有 4 篇周报基础上，重新核对官方仓库主分支整个自然月的 first-parent 提交与关键 diff，补齐 9 月 1–7 日变更；跨月周报涉及的 10 月 1–4 日经核对主分支 first-parent 历史无新增提交，相关实际变更均已归入本月。
- **代码基线与官方发布**：期末基线为 [`0d1a804`](https://github.com/kvcache-ai/Mooncake/commit/0d1a804)，全文严格描述截至 9 月 30 日的合入行为，不以更晚的 main 默认值回溯覆盖。官方 [Releases](https://github.com/kvcache-ai/Mooncake/releases) 中本月发布的 `v0.3.14-rc1` 为预发布版本，未包含月底全部 Store 特性，生产部署请核对目标 tag 的实际提交范围。
- **收录过滤原则**：同一特性的连续 PR 已合并归类；Store 目录之外的 Python 集成、权重快照与传输代码仅在直接调用 Store 或改变其数据路径时收录；过滤普通格式化、CI、测试整理、单纯配置结构体搬迁、NVMe 目录重组以及纯 TransferEngine / Conductor / Reshard 改动。
- **验证边界说明**：本报告基于代码合入状态与实现机制整理，未包含本地端到端压测结果，不以静态机制推断替代实机吞吐、p99 延迟或推理引擎端到端收益数据。
