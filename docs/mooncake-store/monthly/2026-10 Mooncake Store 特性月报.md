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

> **统计周期**：2026-10-01 ～ 2026-10-31（Asia/Shanghai） ｜ **期末基线**：[`d014478`](https://github.com/kvcache-ai/Mooncake/commit/d01447808d10af78011e9203d53796a15a032a03) ｜ **官方发布**：测试预发布 [v0.3.14-pre-3](https://github.com/kvcache-ai/Mooncake/releases/tag/v0.3.14-pre-3)（稳定 Latest 仍为 [v0.3.13.post1](https://github.com/kvcache-ai/Mooncake/releases/tag/v0.3.13.post1)） ｜ **覆盖提交**：269 条 `main` 提交

## 一、核心速览

| 主题 | 一句话总结 | 默认生效 | 关注度 |
| :--- | :--- | :--- | :--- |
| **C++ Master 架构切换** | 租户隔离、单 Key 细粒度锁、版本校验与统一淘汰引擎正式切入运行路径 | 是（多租户配额按需启用） | 🔥 必看 |
| **高可用、安全与稳定性加固** | 慢 RPC 移出 IO 线程、优雅退主释放租约、校验和贯穿 HA、etcd 支持 TLS、旧快照入口下线 | 部分默认（TLS 等需配置） | 🔥 必看 |
| **冷层闭环与 SSD 预取** | 新增 S3 卸载、修复跨心跳延迟任务丢失、支持由存在性探测触发后台 SSD→DRAM 预热 | 否（S3/预取/尾桶均需配置） | 🔥 必看 |
| **共享盘（DFS/3FS）与 NoF 升级** | 支持纯共享盘副本与 3FS 按桶批处理；NoF 解耦 SPDK 依赖并修复 DMA 生命周期隐患 | 部分默认（DFS-only 等需配置） | ⭐ 重点 |
| **GPU 与异构传输路径优化** | EGM 支持本地中转缓冲区、GPU 范围读有条件直读、新增 HCA/NUMA 亲和与按端点合批 | 多数需显式配置 | ⭐ 重点 |
| **精细化缓存控制与读写 API** | 新增 LastHitOnly 按需授租、软固定接口、Session 标签、结构化范围直读与 C/Rust 多缓冲区批读写 | 按接口调用启用 | ⭐ 重点 |
| **托管权重生命周期管理** | 将模型权重纳入控制面，支持版本发现、租约保护、冷热驻留切换与 v2 快照恢复 | 否（按需接入） | 📌 关注 |
| **无中心化 Rust 路线（Store-RS）** | 合入独立 Rust 原生实现，提供无专用 Master 的路由与冷层实验入口 | 否（默认不构建、不启用） | 📌 关注 |

- **架构真正“动了大手术”**：月底 C++ Master 已将对象管理切换至租户命名空间 + 单 Key 细粒度锁 + 统一淘汰与配额引擎，高并发读写与大规模对象淘汰的基础路径发生了实质变化；不过集中式 Master 与部分全局锁仍存在，不能理解为已去中心化或完全无锁。
- **生产升级先过 HA 与兼容性关**：本月补齐了慢 RPC 隔离、长恢复续租、优雅停机退主和校验和连续性，同时也删除了旧版 Master 快照入口、收紧了 Python HTTP 元数据鉴权，并在 RPC/FFI 与权重快照上引入配套升级要求。
- **冷热分层开始形成闭环，但边界明确**：冷层新增 S3 兼容卸载和后台 SSD→DRAM 预取（默认关闭），GET 命中冷盘时可顺带触发后台提升但不会阻塞当前请求；S3 依然挂在本地盘代理路径下，不会自动组成“DRAM → 本地 SSD → S3”三级联动。
- **存储与异构硬件扩展需看清限制**：DFS 已支持纯共享盘副本，但**尚不支持跨 Master 重启或 HA 恢复**，不可当作持久化主存储；Store-RS 是独立架构实验，不能直接切环境变量替代现有 C++ 集群；10 月发布的三个 `v0.3.14-pre*` 均为测试预发布，不等同于月底 `main` 基线。

## 二、重点特性详解

### 1. C++ Master 架构切换：租户隔离、单 Key 细粒度锁与统一淘汰引擎

> **类型**：架构演进 / 性能优化 ｜ **默认生效**：是（多租户配额在开启多租户时挂载） ｜ **关注度**：🔥 必看
>
> **关联**：运行切换 [#4887](https://github.com/kvcache-ai/Mooncake/pull/4887)、路由 [#4585](https://github.com/kvcache-ai/Mooncake/pull/4585)、访问器 [#4717](https://github.com/kvcache-ai/Mooncake/pull/4717)、命名空间 [#4721](https://github.com/kvcache-ai/Mooncake/pull/4721)、淘汰器 [#4811](https://github.com/kvcache-ai/Mooncake/pull/4811)、配额策略 [#4809](https://github.com/kvcache-ai/Mooncake/pull/4809)（[`45bbc5d`](https://github.com/kvcache-ai/Mooncake/commit/45bbc5d)、[`f8c9007`](https://github.com/kvcache-ai/Mooncake/commit/f8c9007)、[`cc6b43e`](https://github.com/kvcache-ai/Mooncake/commit/cc6b43e)）｜ 设计文档：[metadata-management.md](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/design/store/metadata-management.md)

- **解决什么痛点**：旧版 Master 依赖全局元数据分片管理所有对象生命周期，在百万级 KV 对象、多租户隔离和高并发淘汰场景下，容易出现大范围分片锁竞争和全量扫描开销；同时同名 Key 在并发删除重建时，延迟到达的异步回调容易误操作新对象。
- **核心改动**：Master 元数据层正式切换为“租户命名空间 + 独立 Key 槽位 + 统一淘汰与配额引擎”的新架构，将对象内容与运行中状态解耦：
  - **细粒度锁与版本保护**：路由层通过 1024 个条带（`ObjectRoute`）定位、创建和移除独立 Key 槽位（`KeySlot`），槽位自带对象级锁和自增版本号（generation）。异步任务持有对象引用并在回调时校验版本号，避免旧任务回调误伤重建后的新对象。
  - **按租约时间桶淘汰**：每个租户命名空间独立维护在途对象链表与按 100ms 租约分桶的淘汰索引，淘汰时按租约到期先后顺序挑选候选，对象组（group）联动处理；策略判定、实际回收（直接回收、HA OpLog 或 SSD 卸载）与指标观察三者分离。
  - **多租户配额闭环**：配额策略（`TenantQuotaPolicy`）统一接管 PUT、copy/move 和 promotion 的准入、扩容结算、Upsert 替换记账与水位维护；**HA 模式下，由租户配额触发的淘汰也会通过 OpLog 持久化**，不再绕开同步路径。

```mermaid
flowchart LR
    Req["客户端读写请求"] --> Route["ObjectRoute (1024 条带路由)"]
    Route --> Slot["KeySlot (对象级锁 + Generation 版本号)"]
    Slot --> NS["租户 Namespace"]
    NS --> Async["异步回调校验 Generation (防删除重建误伤)"]
    NS --> Evict["Evictor (100ms 租约桶索引)"]
    Quota["TenantQuotaPolicy (多租户配额准入/记账)"] --> Evict
    Evict --> Action["回收路径 (直接回收 / HA OpLog / SSD 卸载)"]
```

- **使用影响与注意事项**：
  - **并非无锁或去中心化**：集中式 Master 形态和全局状态锁（`master_state_mutex_`）仍然存在；NoF 淘汰仍有独立遍历逻辑，并未在所有存储介质上完全统一。
  - **生命周期与已知瓶颈**：租户命名空间一旦创建会一直保留到 Master 服务结束；被软固定（soft pin）或正在卸载的对象目前仍可能反复排在淘汰索引最前方，相关跳过优化（[#4962](https://github.com/kvcache-ai/Mooncake/pull/4962)）尚未合入。
  - 虽然锁粒度与扫描结构已有明显变化，但实际吞吐和尾延迟收益仍需结合真实并发压测验证。
- **建议验证**：重点回归多租户同名 Key 读写、并发删除/重建、HA 下配额淘汰一致性、对象组租约与软固定行为，以及百万级对象下 PUT/GET p99、Master CPU、单对象元数据内存占用和单轮淘汰耗时。

---

### 2. 生产高可用、安全与稳定性加固：慢 RPC 隔离、优雅退主与旧快照退场

> **类型**：可靠性修复 / 安全加固 ｜ **默认生效**：核心 HA 与修复默认生效；TLS/鉴权等按配置启用 ｜ **关注度**：🔥 必看
>
> **关联**：RPC 线程池 [#4601](https://github.com/kvcache-ai/Mooncake/pull/4601)、追平续租 [#4559](https://github.com/kvcache-ai/Mooncake/pull/4559)、优雅排空 [#4745](https://github.com/kvcache-ai/Mooncake/pull/4745)、主动退主 [#4814](https://github.com/kvcache-ai/Mooncake/pull/4814)、恢复状态机 [#4736](https://github.com/kvcache-ai/Mooncake/pull/4736)、HA 校验和 [#4889](https://github.com/kvcache-ai/Mooncake/pull/4889)、CRC-32C 加速 [#4821](https://github.com/kvcache-ai/Mooncake/pull/4821)、旧快照移除 [#4406](https://github.com/kvcache-ai/Mooncake/pull/4406)、etcd TLS [#4945](https://github.com/kvcache-ai/Mooncake/pull/4945)、HTTP 元数据鉴权 [#4472](https://github.com/kvcache-ai/Mooncake/pull/4472)、实验性 Redis OpLog [#4295](https://github.com/kvcache-ai/Mooncake/pull/4295)、数据安全修复 [#4764](https://github.com/kvcache-ai/Mooncake/pull/4764) / [#4334](https://github.com/kvcache-ai/Mooncake/pull/4334) / [#4947](https://github.com/kvcache-ai/Mooncake/pull/4947)（[`049d887`](https://github.com/kvcache-ai/Mooncake/commit/049d887)、[`17b414a`](https://github.com/kvcache-ai/Mooncake/commit/17b414a)、[`ac6b494`](https://github.com/kvcache-ai/Mooncake/commit/ac6b494)、[`dd4371a`](https://github.com/kvcache-ai/Mooncake/commit/dd4371a)、[`83f8f87`](https://github.com/kvcache-ai/Mooncake/commit/83f8f87)、[`342c8ae`](https://github.com/kvcache-ai/Mooncake/commit/342c8ae)、[`99d2614`](https://github.com/kvcache-ai/Mooncake/commit/99d2614)、[`93bc4ff`](https://github.com/kvcache-ai/Mooncake/commit/93bc4ff)、[`f7baeb1`](https://github.com/kvcache-ai/Mooncake/commit/f7baeb1)、[`981f287`](https://github.com/kvcache-ai/Mooncake/commit/981f287)）｜ 关联文档：[HA shutdown RFC #4710](https://github.com/kvcache-ai/Mooncake/issues/4710)、[HA 部署指南](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/deployment/mooncake-store-deployment-guide.md)

- **解决什么痛点**：生产环境中，耗时 RPC 容易占满网络 IO 线程导致节点心跳超时误摘；Master 追平历史日志耗时超过租约 TTL 时可能中途失主；计划内停机若不排空并主动交出租约，会放大缓存失效窗口；同时生产部署缺乏 etcd TLS 加密与 HTTP 元数据服务鉴权，且存在设备写误写热缓存、并发读误关共享传输句柄等隐患。
- **核心改动**：
  - **RPC 与心跳隔离**：常规业务请求改由独立工作线程池（`RpcWorkerPool`）处理，仅 `Ping` 和 `ServiceReady` 留在 IO 线程；`handler_worker_thread_num=0` 时默认复用 `rpc_thread_num` 数量。
  - **长恢复续租与优雅退主**：抢占主节点（leader）后即刻开启后台续租，覆盖耗时的 OpLog 追平与恢复。收到 `SIGTERM`/`SIGINT` 后依次停接新请求、排空在途请求（drain）、关闭监控/OpLog 写入/管理面/远端元数据清理，最后停止续租并主动向 etcd 释放一次主租约（`ha_leader_lease_ttl_sec` 默认 `5` 秒，范围 `2–60` 秒）。进程退出码明确：`0` 为排空且确认释放（或无需释放），`2` 为 etcd 释放未确认，`1` 为 15 秒看门狗超时，再次收到信号立即退出。
  - **恢复生命周期与校验和连续性**：引入 `Constructed → Recovering → Ready → Serving / Failed` 状态机，恢复期约束后台任务且进入 Serving 后拒绝同实例重复恢复。可选的分片校验和（checksum）贯通 OpLog、备节点、快照与提升流程（旧记录缺失校验和不会被伪造），恢复时自动过滤未加载内存段的残留副本。配套合入 CRC-32C 优化（[#4821](https://github.com/kvcache-ai/Mooncake/pull/4821)），x86-64 GCC/Clang 按运行时 CPU 能力启用 SSE4.2，其余走 slice-by-8 软件回退。
  - **安全连接与鉴权**：etcd 客户端统一读取 `MOONCAKE_ETCD_CA_CERT`、`MOONCAKE_ETCD_CLIENT_CERT`、`MOONCAKE_ETCD_CLIENT_KEY`、`MOONCAKE_ETCD_SERVER_NAME`（直接读 libc 环境，避免 Python 导入后改动被 Go 快照漏掉），覆盖 Store、快照、reset 与独立保活。Python HTTP 元数据服务若监听非回环地址且未配令牌，默认拒绝启动；需在服务端与所有 engine 统一配置 `MC_METADATA_HTTP_TOKEN`（客户端自动带 Bearer），可信内网兼容可显式设置 `MC_METADATA_HTTP_ALLOW_INSECURE`。默认保护上限为 65536 个 key、1GiB 键值总量、1MiB PUT 请求体、8 路并发读体。
  - **三项关键数据安全修复**：写入设备显存目标时跳过宿主机热缓存回写（[#4764](https://github.com/kvcache-ai/Mooncake/pull/4764)）；扫描不再访问已分离的填充 Key（[#4334](https://github.com/kvcache-ai/Mooncake/pull/4334)）；scatter 读取完成后不再关闭并发读写共享的 TENT segment 句柄（[#4947](https://github.com/kvcache-ai/Mooncake/pull/4947)，因 `openSegment` 并非引用计数租约）。
- **使用影响与注意事项**：
  - **旧 Master 快照入口已删除（破坏性变更）**：旧版由主节点生成快照/恢复的逻辑及相关参数（如 `enable_snapshot`、`enable_snapshot_restore`、catalog/backup/child-timeout 等）已彻底移除，统一改用备节点生成的批量 OpLog 快照（如 `enable_oplog_snapshot`），升级前须核对配置，旧快照不会自动转换。
  - **不要高估边界**：优雅退主后新主仍需 warmup/catch-up，并非零停顿；进程崩溃或释放未确认时仍依赖 TTL 过期；成功 drain 不保证客户端收到全部响应或所有进程内任务与 payload 已完全落盘。RPC 隔离会增加线程开销，共享锁等待仍可能存在；etcd TLS 暂不支持热重载证书，配置不全或 TLS 搭 `http://` 地址会直接报错拒绝；CRC-32C 优化不等于 payload CRC64 的 GPU/RDMA 通用加速；Python HTTP 元数据限制不是 Store KV 容量配额或进程 RSS 上限。
  - **Redis OpLog（[#4295](https://github.com/kvcache-ai/Mooncake/pull/4295)）** 仅为实验性元数据/日志后端，不能替代 etcd 主备与批量快照的持久性保证，也不是 KV 数据本体后端。
- **建议验证**：生产集群升级优先验收——模拟慢 RPC 叠加心跳、超 TTL 的日志追平、在途 PUT 时发送 `SIGTERM`（验证排空/看门狗/退出码/释放失败）、etcd 证书错误与保活、校验和跨主备连续性、GPU 热缓存混合写及 scatter 并发读写。

---

### 3. 冷层闭环：S3 对象存储卸载、延迟任务保活与可选 SSD→DRAM 预取

> **类型**：新特性 / 可靠性修复 ｜ **默认生效**：否（S3、尾桶刷盘与 SSD 预取均默认关闭） ｜ **关注度**：🔥 必看
>
> **关联**：S3 卸载 [#4494](https://github.com/kvcache-ai/Mooncake/pull/4494)、延迟任务保活 [#3009](https://github.com/kvcache-ai/Mooncake/pull/3009)、尾桶刷盘 [#4673](https://github.com/kvcache-ai/Mooncake/pull/4673)、SSD 预取 [#4272](https://github.com/kvcache-ai/Mooncake/pull/4272)、本地盘自愈 [#3889](https://github.com/kvcache-ai/Mooncake/pull/3889)（[`3aa0f71`](https://github.com/kvcache-ai/Mooncake/commit/3aa0f71)、[`20196fc`](https://github.com/kvcache-ai/Mooncake/commit/20196fc)、[`3cf058d`](https://github.com/kvcache-ai/Mooncake/commit/3cf058d)、[`f751cff`](https://github.com/kvcache-ai/Mooncake/commit/f751cff)、[`09a570d`](https://github.com/kvcache-ai/Mooncake/commit/09a570d)）｜ 关联文档：[#3006](https://github.com/kvcache-ai/Mooncake/issues/3006)、[#3709](https://github.com/kvcache-ai/Mooncake/issues/3709)、[SSD prefetch 设计](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/design/store/ssd-prefetch.md)、[对象存储卸载指南](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/deployment/object-storage-offload.md)

- **解决什么痛点**：此前卸载到冷层的数据若未凑满一个桶，容易在跨心跳周期时丢失任务身份，导致对象“该落盘却丢任务”；同时冷层后端缺少 S3 兼容选项，且冷盘数据只能等真正 GET 时被动慢读，推理前缀探测阶段无法提前把热数据预热回内存。
- **核心改动**：
  - **S3 兼容冷层卸载**：在 FileStorage 初始化时通过 `MOONCAKE_DISTRIBUTED_FS_TYPE=s3` 启用（保留原有 OSS 适配器）。实现 SigV4 签名、iovec 上传、range 读、有界 curl multi 并发和 LIST/XML 校验；瞬时错误最多重试 3 次，但已发出后超时的 PUT 不盲目重发。
  - **跨心跳延迟任务保活与可选尾桶刷盘**：未满一桶的待卸载对象会将 key、尺寸与任务身份一起延续到后续心跳周期，新任务或尺寸变更同步覆盖旧条目，异常终止则走清理或 NACK。设置 `MOONCAKE_OFFLOAD_FLUSH_PARTIAL_BUCKETS=1`（默认 `0`）可在本周期直接写出非空尾桶，适合低流量场景及时落盘。
  - **可选 SSD→DRAM 后台预取**：开启 `enable_ssd_prefetch=true`（默认 `false`）后，支持两种触发方式：一是在存在性探测中设置 `ExistOptions.prefetch_to_memory=true`，由后台只读查询筛选“仅有完整冷盘副本、无内存副本、尺寸大于 0”的对象，通知实际数据持有者（owner）按 `PromotionAllocStart → BatchLoad → PromotionWrite → NotifyPromotionSuccess` 路径异步读入本机内存；二是 GET 命中冷盘副本时顺带触发后台提升（demand-kick）。后台任务受固定线程池、租户+Key 去重冷却和 Master 在途上限约束，只读筛选本身不发读租约也不增加命中热度。
  - **本地盘读取条件自愈**：buffer GET 读本地盘失败时可向 owner 核实；确认文件确实缺失后，按副本 ID 和租户范围精准清理旧记录并重新查询/重读一次（防止误删并发 Upsert 产生的新副本）；若文件仍在则重试，状态不明不贸然删记录。

```mermaid
flowchart LR
    Exist["Exist 探测 (prefetch_to_memory=true)"] --> Filter["只读筛选 (仅冷盘且无内存副本)"]
    Filter --> Queue["后台预热队列 (去重 / 冷却 / 限流)"]
    Get["GET 命中冷盘副本"] --> Direct["主路径：立即读冷盘返回 (不阻塞等待)"]
    Get -.->|"开启预取时旁路触发"| Queue
    Queue --> Promote["Owner 后台提升 (BatchLoad 写入 DRAM)"]
    Promote --> NextGet["后续 GET 直接命中内存"]
```

- **使用影响与注意事项**：
  - **当前 GET 不会等待预取完成**：GET 命中冷盘触发的后台提升主要服务于后续请求；内存紧张、限流或 owner 丢失时仍可能提升失败或回退 miss，能否降低端到端首字延迟（TTFT）需实测。
  - **不是自动三级存储**：每个 FileStorage 实例只能选择一种冷层后端，S3 仍走 owner 代理的 LOCAL_DISK 路径（只需 owner 配置凭证且凭证不支持初始化后热刷新），**不会自动形成“DRAM → 本地 SSD → S3”三级缓存**；SSD 预取设计面向本地盘到内存，挂 S3 时的实际表现需单独评估。
  - **代价与范围**：开启 `MOONCAKE_OFFLOAD_FLUSH_PARTIAL_BUCKETS=1` 会产生更多小文件和元数据；本地盘条件自愈仅针对 buffer GET 路径，不是所有 raw/ranged 接口的通用保障。
- **建议验证**：实测 Exist 到 GET 的提前时间窗、重复/过期预取任务、队列及内存打满、远端 owner 故障、跨租户同名 Key、文件缺失叠加并发 Upsert、尾桶刷盘小文件数，以及 S3 限流/PUT 超时/凭证轮换；务必对比命中层级、SSD IO、回读放大与 TTFT，而非只测预取提交耗时。

---

### 4. 共享盘（DFS/3FS）与远端盘（NoF）后端升级

> **类型**：新特性 / 性能优化 / 可靠性修复 ｜ **默认生效**：3FS 批处理、NoF 解耦与修复随对应后端生效；DFS-only 需显式配置 ｜ **关注度**：⭐ 重点
>
> **关联**：DFS-only [#4637](https://github.com/kvcache-ai/Mooncake/pull/4637)、3FS 批处理 [#4498](https://github.com/kvcache-ai/Mooncake/pull/4498)、分片空间 [#4753](https://github.com/kvcache-ai/Mooncake/pull/4753)、路径缓存 [#4755](https://github.com/kvcache-ai/Mooncake/pull/4755)、拓扑快照 [#4770](https://github.com/kvcache-ai/Mooncake/pull/4770)、POSIX 重开 [#4512](https://github.com/kvcache-ai/Mooncake/pull/4512)、NoF 接口解耦与修复 [#3424](https://github.com/kvcache-ai/Mooncake/pull/3424)、NoF 客户端指标 [#4506](https://github.com/kvcache-ai/Mooncake/pull/4506)（[`c6f1d08`](https://github.com/kvcache-ai/Mooncake/commit/c6f1d08)、[`2ac4086`](https://github.com/kvcache-ai/Mooncake/commit/2ac4086)、[`7d07515`](https://github.com/kvcache-ai/Mooncake/commit/7d07515)、[`d782a59`](https://github.com/kvcache-ai/Mooncake/commit/d782a59)、[`ad546de`](https://github.com/kvcache-ai/Mooncake/commit/ad546de)、[`0afc417`](https://github.com/kvcache-ai/Mooncake/commit/0afc417)、[`28aac0d`](https://github.com/kvcache-ai/Mooncake/commit/28aac0d)）｜ 关联文档：[DFS 部署与限制](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/deployment/mooncake-store-deployment-guide.md)、NoF Issue [#3131](https://github.com/kvcache-ai/Mooncake/issues/3131)、[RFC #3397](https://github.com/kvcache-ai/Mooncake/issues/3397)

- **解决什么痛点**：共享盘此前必须搭配内存副本占用 DRAM，大批量读盘时频繁开关文件且路径解析、分片对齐与拓扑锁均有冗余开销；另一边，远端 NVMe-oF（NoF）强绑定 SPDK/DPDK 接口，且在并发注册、任务提交失败、迟到回调和内存释放上存在潜在踩内存风险。
- **核心改动**：
  - **DFS/3FS 共享盘方向**：支持通过 `replica_num=0, nof_replica_num=0, dfs_replica_num=1` 将对象**仅存放于共享盘**；文件系统适配层新增批量定位读写（`BatchReadAt`/`BatchWriteAt`），3FS 适配器（`Hf3fsAdapter`）开启后按桶汇聚请求、每轮最多打开 64 个文件并复用同桶 fd；同时去掉分片分配器的冗余头部对齐预留、命中精确缓存路径时跳过重复解析、拓扑查询改为无重锁的快照读取，并允许 POSIX 缓存 fd 报错后受控重开一次（短 IO 不误判为成功）。
  - **NoF 远端盘方向**：Store 改经中性的发起端与 DMA 分配器接口访问 NoF，将 SPDK/DPDK 收拢到内部实现并新增客户端读写指标；支持 `MC_NOF_BACKEND=spdk`（默认）或 `none`（显式禁用），以及面向容器环境的 `MC_NOF_IOVA_MODE=va`。修复栈上计数、提交失败槽位泄漏、迟到回调与 probe 超时回收问题；共享重叠内存注册改为按 2MB 页加引用计数追踪，**若清理结果无法确认，则隔离内存页并保留映射**，避免 DMA 仍在进行时发生 `munmap`。
- **使用影响与注意事项**：
  - **DFS 生产红线（截至 10 月底）**：**严禁把基于 descriptor 的 DFS 当作可跨 Master 重启、HA 切换或 OpLog/快照恢复的持久化存储层**——分配器重建、DFS 专属超时/取消及 fsync 持久化均尚未完成。此外，DFS 仅支持 `default` 租户、单对象最多 1 份副本且须完整落入单分片；同尺寸 Upsert 需保持拓扑一致；DFS-only 对象被淘汰后无其他副本；传统 C ABI/Rust 包装层未支持 descriptor DFS 配置；PUT session 暂不支持 DFS（拦截修复 [#5097](https://github.com/kvcache-ai/Mooncake/pull/5097) 尚在途）。
  - **3FS 与分片细节**：默认文件系统适配器批处理仍逐条执行，3FS 未获得原生并发批处理覆写，POSIX 不走批处理分流；分片 size-class 取整与碎片仍消耗空间。
  - **NoF 生命周期边界**：传输引擎 MR 注册成功不代表 SPDK 的 DMA 地址翻译注册成功；普通注册失败会告警并保留 TE 注册，遇到 `NOF_REGISTRATION_STUCK` 必须保持受影响内存有效，不能以 `register_buffer` 成功证明 NoF 就绪，也不能以 client close 推断底层资源已全部释放。`MC_NOF_BACKEND=none` 只是禁用而非第二种可用后端；SPDK 环境虽按需初始化，但 setup 阶段分配 NoF DMA 缓冲区仍可能触发，初始化后常驻进程。
- **建议验证**：DFS 侧验证纯盘读写、淘汰后 miss、同尺寸 Upsert、跨 64/65 桶批读、fd 异常与短 IO、空间碎片及扩容时拓扑读；NoF 侧验证重叠注册、告警/stuck 隔离、关闭重开、IO 提交失败、超时回调、容器 `va` 模式及客户端读写指标。

---

### 5. GPU 与异构硬件数据路径：EGM 容量扩展、条件直读、HCA 亲和与按端点合批

> **类型**：新特性 / 性能优化 ｜ **默认生效**：Ascend 端点合批默认生效；EGM、HCA/NUMA 亲和、MemFabric、XPU 均需显式启用或特定构建 ｜ **关注度**：⭐ 重点
>
> **关联**：EGM [#3335](https://github.com/kvcache-ai/Mooncake/pull/3335)、EGM 本地 buffer [#4859](https://github.com/kvcache-ai/Mooncake/pull/4859)、GPU 范围直读 [#3431](https://github.com/kvcache-ai/Mooncake/pull/3431)、HCA 亲和 [#4631](https://github.com/kvcache-ai/Mooncake/pull/4631)、允许 NUMA 过滤 [#4915](https://github.com/kvcache-ai/Mooncake/pull/4915)、按端点合批 [#4799](https://github.com/kvcache-ai/Mooncake/pull/4799)、MemFabric [#4682](https://github.com/kvcache-ai/Mooncake/pull/4682)、Intel XPU [#4270](https://github.com/kvcache-ai/Mooncake/pull/4270)（[`a2c6c5b`](https://github.com/kvcache-ai/Mooncake/commit/a2c6c5b)、[`829d95f`](https://github.com/kvcache-ai/Mooncake/commit/829d95f)、[`9c0528d`](https://github.com/kvcache-ai/Mooncake/commit/9c0528d)、[`868a6d0`](https://github.com/kvcache-ai/Mooncake/commit/868a6d0)、[`a69bdd4`](https://github.com/kvcache-ai/Mooncake/commit/a69bdd4)、[`b46254d`](https://github.com/kvcache-ai/Mooncake/commit/b46254d)、[`129c961`](https://github.com/kvcache-ai/Mooncake/commit/129c961)、[`3739fbd`](https://github.com/kvcache-ai/Mooncake/commit/3739fbd)）｜ 关联文档：[Python API 与 EGM 配置](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/api-reference/python/mooncake-store.md)、[HCA-local Store 设计](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/design/store/mooncake-store.md)

- **解决什么痛点**：异构推理集群中，KV 数据搬运常因为绕行宿主机中转缓冲区、跨 NUMA/跨网卡（HCA）通信、或逐 Key 提交传输任务而浪费显存拷贝和网卡带宽；同时昇腾与 Intel XPU 也缺少 Store 层的直接缓冲区与内存适配。
- **核心改动**：
  - **EGM 内存池完善**：支持将 EGM 用作全局内存池，允许 `egm_numa_nodes=auto` 按可见 GPU 的 `HOST_NUMA_ID` 自动推导节点；现允许 Provider 同时配置非零 `local_buffer_size` 用于 `put`/`get_buffer` 中转（不计入 EGM 池容量）。
  - **GPU 范围读有条件直读**：读取内存副本至 GPU 时，NVLink 路径可直接写入普通 CUDA 显存分配；RDMA 路径在目标区域已注册且可写时绕过中转直接写入。
  - **HCA 与 NUMA 亲和调度（实验性）**：开启 `MC_STORE_HCA_AFFINITY=1`（需配合 classic TE 的 `MC_ENABLE_DEST_DEVICE_AFFINITY=1`）后，按当次注册的源/目标地址生成逐 Key 亲和提示，影响写入放置和现有副本优选；再开启 `MC_STORE_HCA_NUMA_SEGMENTS=1` 才启用按 NUMA 分区管理内存池。RDMA 分区会自动过滤 `cpuset.mems` 与 `MPOL_BIND` 禁用的 NUMA 节点（内核查询失败时保留原网卡节点并告警）。
  - **按对端端点合批与多芯片适配**：多缓冲区 PUT/Upsert/GET 面对精确尺寸的内存副本时，按目标端点（endpoint）合批提交，降低逐 Key 调度开销——Ascend/`ascend_direct` 默认启用，其他协议在开启 `prefer_alloc_in_same_node` 时启用；Ascend 本地拷贝改用有界线程与异步流（`ASCEND_USE_MEMCPY_BATCH` 为独立可选项，宿主机间拷贝保持同步）。此外，昇腾缓冲区正式接入 MemFabric 分配/释放（[#4682](https://github.com/kvcache-ai/Mooncake/pull/4682)），Intel XPU 接入 SYCL 指针识别、宿主机中转及 vLLM-XPU/PD 冒烟验证（[#4270](https://github.com/kvcache-ai/Mooncake/pull/4270)）。
- **使用影响与注意事项**：
  - **并非全路径零拷贝**：命中热缓存等条件时 GPU 读取仍会回退中转，Intel XPU 同样走宿主机中转。
  - **前置依赖与限制**：EGM 默认关闭，强依赖 `USE_MNNVL`、classic 非 TENT 引擎、`protocol=nvlink` 和非零 global segment，容量受 slab/CUDA 粒度及 MR 分块约束。HCA 亲和仅做放置/优选，不会迁移或额外复制已有副本，启用 NUMA 分区后单个对象必须完整放进单个分区；上游尚未验证其 RL 端到端加速，小对象存在额外开销。
  - **资源释放安全**：MemFabric quiesce 超时不能当作任务已取消或内存可安全释放的证明；EGM/异构设备在 close 或 unmount 失败时可能保留底层分配，须单独验收清理行为。
- **建议验证**：在对应硬件上核验 GPU 偏移/范围读、未注册 RDMA 目标回退、热缓存混合设备写、EGM 本地缓冲与容量对齐、容器 `cpuset` 约束、多网卡亲和与单分区最大对象、按端点合批的部分失败处理以及服务退出清理。

---

### 6. 精细化缓存控制与多语言读写 API：按需授租、软固定、Session 标签与范围直读

> **类型**：新特性 / API 扩展 ｜ **默认生效**：按接口参数调用启用 ｜ **关注度**：⭐ 重点
>
> **关联**：LastHitOnly 探测 [#4314](https://github.com/kvcache-ai/Mooncake/pull/4314)、软固定 [#4858](https://github.com/kvcache-ai/Mooncake/pull/4858)、Session 标签 [#4683](https://github.com/kvcache-ai/Mooncake/pull/4683)、结构化范围读 [#3954](https://github.com/kvcache-ai/Mooncake/pull/3954)、C/Rust 多缓冲区 API [#4984](https://github.com/kvcache-ai/Mooncake/pull/4984)（[`5d77d34`](https://github.com/kvcache-ai/Mooncake/commit/5d77d34)、[`e764353`](https://github.com/kvcache-ai/Mooncake/commit/e764353)、[`0e626c5`](https://github.com/kvcache-ai/Mooncake/commit/0e626c5)、[`81b3694`](https://github.com/kvcache-ai/Mooncake/commit/81b3694)、[`679ae25`](https://github.com/kvcache-ai/Mooncake/commit/679ae25)）｜ 关联文档：[probe RFC #4255](https://github.com/kvcache-ai/Mooncake/issues/4255)、[HTTP 管理接口](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/api-reference/http/http-service.md)、[Python API](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/api-reference/python/mooncake-store.md)

- **解决什么痛点**：推理调度器在前缀匹配时，若对所有候选块盲目续租会造成大量无效租约占用内存；外部缓存控制器缺乏保护热点 Key 的独立管理接口和事件会话标记；大对象按片段读取或跨层多缓冲区读写也需要更少拷贝的直读接口。
- **核心改动**：
  - **LastHitOnly 候选探测**：`batch_probe_key(keys, policy="none", candidate_size=1)` 新增 `LastHitOnly` 策略——先免租约快查，再逆序复核完整候选组并授租约，减少对未被选中候选的无效租约保护（默认仍免租约）。
  - **独立软固定（Soft Pin / Unpin）**：HTTP 管理面新增 `POST /api/v1/soft_pin` 与 `soft_unpin`，按精确 Key 批量操作（每批 1–4096 个，返回逐 Key 结果）。通过 `ttl_ms` 设定保护截止时间（`0` 清除，默认上限 7 天）。
  - **KV 事件携带 Session 标签**：`ReplicateConfig` 支持逐 Key 传入 `session_ids`（UTF-8，单项 ≤ 256 字节）。首份可读副本提交后发布并随 HA 元数据保存；重复 Put 跳过不改标签，Upsert 传非空值替换、传空或省略保留。
  - **结构化字节范围直读**：Python 结构化对象层支持按成员字节范围直接读入调用方借用的预注册原始缓冲区；先通过 `prepare` 编译相对分块几何，执行时再绑定实际 Key/目标并校验布局（独立 Reshard planner 不算 Store 新特性）。
  - **C ABI 与传统 Rust 包装层多缓冲区批读写**：支持单 Key 绑定多个已注册缓冲区进行批量 PUT/GET（扁平指针/长度/计数传参，GET 返回逐 Key 字节数或错误码）。
- **使用影响与注意事项**：
  - **升级兼容**：LastHitOnly 改动跨越 client、daemon 与 Master RPC 签名，升级必须配套；新版 Rust 动态加载器会解析新增多缓冲区符号，须匹配新版动态库（该接口不补齐 descriptor DFS 能力，也与 Store-RS 无关）。
  - **容易误解的语义**：
    - `LastHitOnly` 返回的是逐 Key 存在结果，**不是“仅被选中候选”的掩码**（未选中候选也可能全为 1，失败候选可能残余部分租约），且物理 Key 编组由调用方定义，Store 不推断 rank/prefix。
    - Soft Pin 只是淘汰偏好（`allow_evict_soft_pinned_objects` 默认 `true`），且 HTTP 200 不等于每个 Key 都成功；它**不是引用计数、不保证跨 HA 保留，也不等于硬固定或读租约**。
    - `session_ids` 仅保留单个标签而非共享该块的所有 session，也不影响租约、淘汰或事件重放；结构化范围读不能与 `member_slices` 混用，且借用的目标缓冲区须在传输结束前持续有效；vLLM 等推理框架 connector 是否已自动调用这些新接口，需结合具体集成代码核对。
- **建议验证**：核验候选缺失 rank/重复 Key/并发淘汰、软固定淘汰排序与 HA 切换行为、Session 标签在重复 Put/Upsert 下的变化、prepare 后布局变化与范围越界处理、多缓冲区内容一致性以及共享库符号匹配。

---

### 7. 托管权重控制面：版本发现、租约保护与冷热驻留管理

> **类型**：新特性 / 控制面能力 ｜ **默认生效**：否（按需调用，纯 KV 业务无需启用） ｜ **关注度**：📌 关注（权重与 KV 共池时 🔥 必看）
>
> **关联**：[#4313](https://github.com/kvcache-ai/Mooncake/pull/4313)（[`2e533c9`](https://github.com/kvcache-ai/Mooncake/commit/2e533c9)）｜ 设计文档：[weight-management.md](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/design/mooncake-reshard/weight-management.md)

- **解决什么痛点**：当模型权重与 KV Cache 共用同一个 Store 集群时，把权重当成一堆散落的匿名 KV 难以整体校验完整性、防止被 KV 淘汰误删，也缺乏统一的冷热驻留切换与版本级清理手段。
- **核心改动**：
  - **版本级生命周期建模**：不可变权重版本（revision）可按 `tenant/namespace/resource/revision/generation` 发现，并在 Master RPC 与 C++ 客户端接入显式导入、发布、租约保护、冷热驻留切换与删除能力。版本元数据、不可变 manifest 与每 Key 副本元数据分工管理不同事实。
  - **事务化导入与状态追踪**：导入分为 `Begin → 写入数据组与 manifest → Commit`（严格校验精确成员、类型、数量、字节数与摘要后发布 `READY`）。系统分开记录可读性、`HOT`/`COLD`/`MIXED` 驻留状态与操作进度，由专职后台 worker 复用单对象淘汰/提升流程逐项确认；利用 generation 栅栏和版本租约拦截并发删除，超时导入走显式清理。
  - **持久恢复**：权重状态依托“先落盘再可见”的 OpLog 与带校验和的 v2 批量快照完成 HA 恢复；同时 `RemoveAll` 不再下发无法区分租户/权重的整客户端 SSD 清盘命令。
- **使用影响与注意事项**：
  - **严格升级顺序**：在 HA + etcd 批量 OpLog 环境下，启用新权重变更前必须人工显式设置 `weight_management_oplog_capability_confirmed=true`（用以确认所有备节点均已升级，事后关闭该开关不会清除已写入的新格式）。**必须先升级全部读端/备节点，再启用新写端或取消操作。**
  - **尚未收口的关键缺口**：通用淘汰的部分路径已保护托管权重组，但 **DFS 桶淘汰目前仍会漏检托管组（在途修复 [#4977](https://github.com/kvcache-ai/Mooncake/pull/4977)）**，因此冷权重在所有淘汰路径下尚无完备保护；元数据删除也不保证磁盘空间立刻回收。此外，Store 仅管理权重资源生命周期，不负责推理框架的 GPU 绑定或全局切流；Python 托管门面（WeightStore facade）、可配置驻留策略、自动迁移与 REPAIRING 流程均留待后续迭代。
- **建议验证**：如计划共池托管权重，重点测试导入中途异常、错误 manifest 拦截、租约过期/续约、COLD 状态末副本保护、删除与回热竞争、同桶混放隔离以及 v2 快照连续提升；同时评估权重常驻对通用 KV 容量的挤压。

---

### 8. 独立架构路线：Rust 原生无中心化存储（Store-RS）

> **类型**：架构演进（实验性） ｜ **默认生效**：否（默认不构建、不启用） ｜ **关注度**：📌 关注
>
> **关联**：新增 Store-RS [#4254](https://github.com/kvcache-ai/Mooncake/pull/4254)、TENT FFI 布局修复 [#4732](https://github.com/kvcache-ai/Mooncake/pull/4732)、租户强绑定 [#4833](https://github.com/kvcache-ai/Mooncake/pull/4833)（[`d46e56e`](https://github.com/kvcache-ai/Mooncake/commit/d46e56e)、[`7e4fc11`](https://github.com/kvcache-ai/Mooncake/commit/7e4fc11)、[`edd3239`](https://github.com/kvcache-ai/Mooncake/commit/edd3239)）｜ 设计文档：[store-rs/architecture.md](https://github.com/kvcache-ai/Mooncake/blob/d014478/docs/source/design/store/store-rs/architecture.md)

- **解决什么痛点**：集中式 C++ Master 在超大规模扩展和单点故障模型上存在天然演进边界，社区需要探索一条无专用 Master、控制面更轻量的替代实现路线。
- **核心改动**：
  - **独立 Rust 原生实现**：内置对象/批量/注册缓冲区 API、分布式路由权威、冷层状态机以及 client/admin/bench 入口。它并非现有 C++ Store 的 Rust 封装层，而是并行的新实现。
  - **路由与冷层机制**：基于加权 Rendezvous 哈希（`EmbeddedWrh`）对活跃兼容节点排序，通过路由权威配合控制面 CAS 与镜像机制协同路由，数据传输继续复用 Transfer Engine；冷层以 `PendingOffload`/`Materialized`/`PendingDelete` 状态机独立管理 owner/device 及目录/extent/NoF 流程。
  - **多租户隔离与 FFI 对齐**：每个 runtime/client 固定绑定单一租户，跨租户请求在路由与存储前直接拒绝（多租户需独立初始化）；同步补齐 TENT Request FFI 布局中的 `priority`/`transport_hint` 并校验 64 位下 48 字节对齐，避免批量请求跨步错位。
- **使用影响与注意事项**：
  - **不是平滑替代品**：需在编译时指定 `WITH_STORE_RS=ON`，且 Python 在首次 `import` 前设置 `MOONCAKE_STORE_BACKEND=rs`（默认仍为 `cpp`）。它与 C++ Store 导出 API 不完全一致，已有数据、HA 体系和运维工具无法通过切环境变量直接迁移。
  - “无专用 C++ Master”不意味着零协调成本，成员关系、租约和路由元数据仍需控制面协同；相对 C++ Store 的吞吐和尾延迟表现需在目标集群独立实测对比。
- **建议验证**：如开展技术预研，重点检验路由权威丢失、CAS 冲突、跨租户隔离、纯冷层恢复、覆盖写/删除清理、注册缓冲区生命周期以及与 C++ Store 的 API 差异。

## 三、模块演进与场景影响速查

### 1. 按 Store 子系统汇总

| 子系统 | 本期关键变化 |
| :--- | :--- |
| **数据路径（PUT/GET/Cache）** | PUT 新增 DFS-only、逐 Key HCA 亲和提示、按端点多缓冲区合批及延迟卸载任务保活；GET 新增 GPU 条件直读、本地盘条件自愈、Exist/GET 触发后台预取（不阻塞当前 GET）及结构化字节范围直读。C++ Master 元数据切入命名空间/单 Key 槽位，Store-RS 为独立路由路径。 |
| **存储后端（SSD / DFS / 对象存储）** | 冷层新增 S3 兼容卸载（保留 OSS）；共享盘新增纯 DFS 副本、3FS 按桶批处理与 POSIX 受控重开（但 descriptor DFS 仍不支持重启/HA 恢复）；NoF 解耦 SPDK 并加固 DMA 生命周期（尚无第二种可用 NoF IO 后端）。注意 EGM 属 DRAM 分配、Redis 属实验性 OpLog，均非 SSD 后端。 |
| **内存管理与淘汰** | 租户命名空间独立维护在途状态与 100ms 租约淘汰索引；多租户配额接入统一策略且 HA 配额淘汰走 OpLog；新增易失性软固定与 LastHitOnly 按需授租；SSD 预取受队列与内存上限约束；托管权重有独立租约但 DFS 桶淘汰尚存缺口；EGM/NoF 清理不确定时保留底层分配。 |
| **网络传输与异构设备** | Store 数据面接入 NVLink/RDMA GPU 条件直读、HCA/NUMA 亲和与 cpuset 过滤、Ascend 端点合批与 MemFabric 分配器、Intel XPU 宿主机中转、NoF 注册及共享 TENT segment 保护；另有 TCP 空闲重连与 TENT RDMA slice 所有权修复在对应路径生效。未新增通用异步确认或全介质零拷贝承诺。 |
| **高可用（HA）与稳定性** | 慢 RPC 移出 IO 线程、长追平持续续租、SIGTERM 优雅排空并释放主租约、明确恢复生命周期状态机、校验和贯穿 HA（配套 x86-64 SSE4.2 CRC-32C 加速）、etcd 支持 TLS/mTLS、Python HTTP 元数据强制鉴权；同步修复 GPU 热缓存回写、已分离填充 Key 扫描与共享 TENT 句柄误关。 |
| **API、配置与兼容性** | 旧 Master 快照入口与参数已删除；LastHitOnly RPC、托管权重 v2 快照（先升读端/备节点）、Store-RS TENT FFI 布局与传统 Rust 新增多缓冲区符号均需配套升级；Store-RS 与 C++ 后端导出集合不同。 |

**关键配置与兼容要点速查**：

| 维度 | 核心开关 / 约束 |
| :--- | :--- |
| **后端选择** | 默认 `cpp`；Store-RS 需 `WITH_STORE_RS=ON` 且 Python 首次 `import` 前设 `MOONCAKE_STORE_BACKEND=rs` |
| **冷层与预取** | `MOONCAKE_DISTRIBUTED_FS_TYPE=s3`；`MOONCAKE_OFFLOAD_FLUSH_PARTIAL_BUCKETS` 默认 `0`；`enable_ssd_prefetch` 默认 `false` |
| **DFS / NoF** | `dfs_replica_num=0/1`（仅 `default` 租户，不可跨重启/HA 恢复）；`MC_NOF_BACKEND=spdk` 或 `none`；`MC_NOF_IOVA_MODE=va` |
| **GPU / NUMA** | EGM 显式开启并可配 `local_buffer_size`；`MC_STORE_HCA_AFFINITY=1`（配 `MC_ENABLE_DEST_DEVICE_AFFINITY=1`）与 `MC_STORE_HCA_NUMA_SEGMENTS=1` 分别 opt-in |
| **Master / HA** | `handler_worker_thread_num`、`ha_leader_lease_ttl_sec`（2–60s，默认 5s）、`MOONCAKE_ETCD_*` TLS 变量、`MC_METADATA_HTTP_TOKEN`（兼容模式 `MC_METADATA_HTTP_ALLOW_INSECURE`）；旧快照参数已移除 |
| **权重与协议** | `weight_management_oplog_capability_confirmed=true` 须在全部备节点升级后开启；LastHitOnly RPC、传统 Rust 动态库需同步升级 |

### 2. 对推理业务场景的影响

| 推理场景 | 影响判断与建议 |
| :--- | :--- |
| **KV Cache Pool & 大规模对象** | **高影响**。Master 命名空间/单 Key 版本锁、多租户配额、Session 标签与 HA 稳定性直接决定大池可靠性。建议先回归并发删除重建、租户隔离、连续 promotion 与内存开销，再独立评估 Store-RS 实验路线。 |
| **vLLM / SGLang 与 PD 分离** | **高影响**。Decode 侧 GPU 条件直读、多缓冲区合批、HCA 亲和与 Intel XPU 中转直接作用于数据搬运，但未新增通用 PD 编排能力；实际落地前需核对推理框架 connector 与发布 wheel 的对应提交和构建开关。 |
| **高并发 GET/PUT** | **高影响**。GET 侧受益于单 Key 锁、RPC 隔离、按端点合批、条件直读、SSD 预取与共享句柄修复；PUT 侧关注配额记账、按端点合批、延迟卸载保活与尾桶策略。需按真实块大小、命中介质与并发做对照，注意预取读放大与尾桶小 IO 代价。 |
| **DRAM + SSD 多级缓存、回读与压力淘汰** | **高影响**。S3 卸载、延迟任务保活与 Exist/GET 预取补齐了冷热闭环（默认关闭，且 S3 不自动串联本地 SSD）；压力淘汰已切至租约桶索引与 HA OpLog，但软固定/卸载中对象退避（[#4962](https://github.com/kvcache-ai/Mooncake/pull/4962)）尚未合入，需重点测预取提前量、回读放大与内存打满时的淘汰延迟。 |
| **RDMA / GPU / NPU / NoF 传输** | **高影响（对应硬件）**。已注册 RDMA 目标直读、HCA/NUMA 亲和过滤、Ascend 端点合批/MemFabric 与 NoF DMA 生命周期修复均直接贴合硬件数据面，端到端带宽和延迟收益需在目标集群实测确认。 |

> **升级回归建议**：先验收 HA 退主/恢复/校验和、热缓存与 NoF 生命周期等稳定性红线，再分别对 SSD 预取、按端点合批、GPU 直读与 HCA 亲和做单变量对照测试；Store-RS、S3 卸载与托管权重建议按各自故障模型独立试点；若生产对 Master 故障恢复有强连续性要求，切勿因纯盘容量收益而放宽 descriptor DFS 的恢复限制。

## 四、值得跟踪的在途工作（未合入）

以下 PR 截至 11 月 1 日核对为 **Open、非 Draft、尚未合入**，不计入 10 月已可用能力：

- **DFS 桶淘汰补齐托管权重保护（[#4977](https://github.com/kvcache-ai/Mooncake/pull/4977)）**：补齐 DFS 桶淘汰对托管权重组的检查。由于冷权重可能仅剩 DFS 副本，该修复直接关系数据安全；受保护成员会顺带保住同桶 KV，后续需关注混放隔离与容量代价。
- **淘汰索引跳过长期不可回收 Key（[#4962](https://github.com/kvcache-ai/Mooncake/pull/4962)）**：计划对处于软固定或卸载中的单 Key 候选执行退避，避免内存压力循环反复加写锁重试，直接影响新 `Evictor` 的 Master CPU 与压力淘汰尾延迟。
- **PUT session 拦截 DFS 配置（[#5097](https://github.com/kvcache-ai/Mooncake/pull/5097)）**：session 范围写当前只落内存，若接受 DFS 配置会遗留 `PROCESSING` 态 DFS 副本、阻碍删除并造成错误冷副本预期，拟在 session 启动前直接拒绝（需要写 DFS 应改用文档支持的普通 PUT/batch 路径）。

## 五、统计口径与代码基线

- **时间范围与提交覆盖**：按 Asia/Shanghai 自然月统计官方 `main` 分支 committer 时间 `[2026-10-01 00:00, 2026-11-01 00:00)` 内全部 **269 条 first-parent 提交**（核查确认 10 月 1–4 日无符合该范围的提交）。报告整合了 10 月 5–11、12–18、19–25 日周报并补全 26–31 日合入改动，全部结论统一以月底有效代码为准，11 月提交不计入。
- **代码基线**：月初前置基线 [`0d1a804`](https://github.com/kvcache-ai/Mooncake/commit/0d1a8040faebb7c127c8901840a38c2ff57e80c5) → 期末基线 [`d014478`](https://github.com/kvcache-ai/Mooncake/commit/d01447808d10af78011e9203d53796a15a032a03)。
- **官方 Release 核对**：10 月官方发布了 [v0.3.14-pre](https://github.com/kvcache-ai/Mooncake/releases/tag/v0.3.14-pre)、[v0.3.14-pre-2](https://github.com/kvcache-ai/Mooncake/releases/tag/v0.3.14-pre-2)、[v0.3.14-pre-3](https://github.com/kvcache-ai/Mooncake/releases/tag/v0.3.14-pre-3) 三个测试预发布（其中 pre-3 关联 `f3d8166`，早于且不等同于本报告月底 `main`）；发布页稳定版 Latest 仍为 [v0.3.13.post1](https://github.com/kvcache-ai/Mooncake/releases/tag/v0.3.13.post1)。选用预编译 wheel 时请核对其 source commit、编译开关及实际导出 API。
- **过滤原则与调研边界**：仅纳入 Mooncake Store、Store-RS 及直接改变 Store 数据/控制面的集成与传输改动，纯 TE/Conductor/Reshard、CI、格式化、普通文档与测试整理不单列。因 Store-RS 改动规模较大，采用路由、后端选择、冷层与运行入口抽查方式审阅。本文基于源码分析，未开展 RDMA、SPDK、GPU/NPU/XPU、S3 或推理端到端实测，各项吞吐、尾延迟及资源开销收益均需在目标环境中实测确认。
