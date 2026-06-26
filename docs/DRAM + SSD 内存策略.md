你的问题本质上不是“淘汰策略不够好”，而是 **PUT 与 GET 共享同一个无边界准入的内存池**，导致两类请求都可能把内存占满。

当前方案优先保证 PUT，通过删除已卸载到 SSD 的内存 block 腾空间，但 GET 从 SSD 回读时仍然需要重新申请内存；当 PUT 长期高压时，GET 没有最低保障空间，最终会出现：

* GET 无法分配回读 buffer；
* 已经发起的 SSD 读取完成后无处落盘到内存；
* GET block 被用户长时间持有，无法及时释放；
* PUT、GET、SSD 回写互相阻塞，甚至形成资源死锁。

要同时保证 PUT 和 GET，建议采用：

> **硬保底分区 + 弹性借用 + 请求准入控制 + 有界并发 + 回压机制 + SSD 带宽隔离**

---

# 一、先明确一个事实：无限压力下无法真正保证“永不报错”

假设：

* PUT 输入速度长期大于 SSD 回写速度；
* GET 输入速度长期大于 SSD 读取速度；
* 用户 GET 完成后迟迟不释放；
* 内存、SSD 容量和队列都是有限的。

那么任何系统最终都会耗尽资源。

所以工程上“PUT 和 GET 都不报错”应定义为：

1. 内存不足时不立即返回 OOM；
2. 请求先进入有界等待队列；
3. 对上游进行阻塞或回压；
4. 系统始终保留处理 GET、PUT 和 SSD 回写的最低资源；
5. 只有超过明确的超时、队列上限或 SSD 故障时才报错。

也就是说，目标不是无限吞入请求，而是 **过载时降低吞吐、延长延迟，但系统不崩溃、不饿死某类请求**。

---

# 二、推荐的内存池结构

不要让所有 block 完全竞争同一个可用空间。把总内存 `M` 按用途进行逻辑预算：

```text
总内存 M
├── PUT 区域 P
├── GET 回读区域 G
├── SSD 写回区域 W
└── 紧急保留区域 R
```

例如：

```text
PUT 区域：         55%
GET 回读区域：     25%
SSD 写回区域：     10%
紧急保留区域：     10%
```

比例不是固定的，需要根据实际负载调整，但一定要满足：

```text
P + G + W + R = M
```

这里不一定要真的建立四个物理内存池，可以使用同一个 allocator，通过 token、计数器或者 quota 进行逻辑隔离。

## 每个区域的意义

### PUT 区域

存放：

* 新 PUT block；
* 尚未写入 SSD 的 dirty block；
* 正在等待刷盘的 block。

PUT 不允许吃掉 GET 的最低保障空间。

### GET 回读区域

专门用于：

* SSD 回读中的 block；
* 正在被用户读取、处于 pinned 状态的 block。

即使 PUT 压力再大，也必须给 GET 保留这部分内存。

### SSD 写回区域

用于：

* 序列化、压缩、校验；
* SSD 写入 staging buffer；
* 异步写回任务。

如果不保留写回空间，可能出现：

```text
内存已满
→ 需要写回 SSD 才能释放
→ 但写回 SSD 又需要申请 buffer
→ buffer 申请失败
→ 永远无法释放内存
```

这是典型的资源死锁。

### 紧急保留区域

只用于系统内部关键路径，例如：

* block 元数据；
* I/O completion；
* 释放路径；
* 重试；
* 小型控制消息。

普通 PUT 和 GET 都不能直接使用。

---

# 三、使用“保底额度 + 弹性借用”，不要完全静态切割

完全静态分区会浪费内存。例如 GET 很少时，GET 区域空闲，PUT 却在等待。

更好的方式是：

* GET 至少保证 `G_min`；
* PUT 至少保证 `P_min`；
* 剩余部分作为共享弹性区；
* 一类请求可以临时借用另一类的空闲额度；
* 被借用的一方出现压力时，逐步收回借用额度。

例如：

```text
总 block 数：10000

GET 最低保障：2000
PUT 最低保障：5000
写回最低保障：1000
共享弹性区：1000
紧急保留：1000
```

当 GET 压力小时：

```text
PUT 可以使用 PUT 5000 + 弹性 1000 + 部分空闲 GET 空间
```

但要设置一个硬限制：

```text
PUT 无论如何不能让 GET 可用空间低于 2000 个 block
```

借用额度中的 block 应当被标记为“可回收借用”，GET 压力上升时优先淘汰这些 block。

---

# 四、GET 必须在发起 SSD 读取前预留内存

这是非常关键的一点。

错误流程通常是：

```text
收到 GET
→ 发起 SSD read
→ SSD read 完成
→ 再申请内存
→ 申请失败
```

这时数据已经读回来了，却没有空间承载。

正确流程：

```text
收到 GET
→ 获取 GET memory token
→ 获取 SSD read token
→ 预留一个 block 的内存
→ 发起 SSD read
→ 数据读入预留内存
→ 用户读取
→ 用户完成
→ 释放 block 和 token
```

如果没有 GET token：

```text
GET 进入等待队列
```

而不是继续向 SSD 提交读请求。

这样 GET 对内存的最大占用是严格可控的：

```text
最大并发 GET 回读数
<= GET 区域大小 / 单个 block 大小
```

例如：

```text
GET 区域：4 GB
block 大小：1 MB

理论最大 GET resident block 数：4096
```

实际可以设置为 3500，留下完成队列和管理余量。

---

# 五、GET block 必须使用 pin/refcount 管理

从 SSD 回读的 block 至少应有这些状态：

```text
SSD_ONLY
    ↓
GET_QUEUED
    ↓
LOADING
    ↓
RESIDENT_PINNED
    ↓
RELEASABLE
    ↓
SSD_ONLY / FREE
```

建议给 block 增加：

```text
state
refcount
pin_count
owner_class
last_access
dirty
io_inflight
```

规则：

* `LOADING` 的 block 不能被淘汰；
* `RESIDENT_PINNED` 的 block 不能被淘汰；
* 用户完成读取后减少 `pin_count`；
* `pin_count == 0` 且没有其他引用时才能释放；
* GET block 释放后立即归还 GET token；
* 同一个 block 的并发 GET 应合并，而不是重复从 SSD 加载多份。

例如多个用户同时读取同一个 block：

```text
第一个 GET：发起 SSD 读取
后续 GET：挂载到同一个 loading future
SSD 完成：所有等待者共享同一个 resident block
全部完成：refcount 降为 0 后释放
```

这能显著减少内存和 SSD 读流量。

---

# 六、GET 数据最好不要进入普通缓存淘汰链

你描述的是：

> 从 SSD 读取数据，等待用户读完后删除。

这说明 GET 回读数据本质上是临时数据，不一定需要进入普通内存缓存。

建议将 block 分成两类：

```text
Cache Resident Block
Transient GET Block
```

`Transient GET Block`：

* 只服务当前 GET；
* 不进入 PUT 的 LRU；
* 不参与普通缓存竞争；
* 用户读完立即释放；
* 使用独立的 GET token。

这比把 GET block 放进统一 LRU 后再淘汰更稳定。

---

# 七、能绕过内存池的 GET，尽量直接绕过

如果接口和硬件允许，最优方式是：

```text
SSD → 用户 buffer
```

而不是：

```text
SSD → 内存池 block → 用户 buffer
```

可以考虑：

* 直接读入用户提供的 buffer；
* 使用固定大小的 I/O buffer pool；
* 分片流式读取；
* 使用 scatter-gather I/O；
* 支持时使用 zero-copy 或异步 direct I/O。

如果 block 很大，而用户可以流式消费，可以把一个 block 切成较小 chunk：

```text
1 MB block
→ 每次使用 64 KB 或 128 KB buffer 流式读取
```

原来 1000 个并发 GET 可能需要：

```text
1000 × 1 MB = 1 GB
```

流式读取后可能只需要：

```text
1000 × 64 KB = 64 MB
```

但要注意流式方案会增加 I/O 次数，适合大 block 和顺序读取场景。

---

# 八、PUT 不应只靠“强制淘汰”，还要做准入和降级

PUT 流程也应先申请额度：

```text
PUT 到达
→ 申请 PUT token
→ 成功后分配 block
→ 写入数据
→ 标记 dirty
→ 进入写回队列
→ SSD 写回完成
→ block 可释放或变成 clean cache
```

当 PUT 区达到高水位时，不要继续无条件接受并分配内存。

应该按顺序处理：

## 第一层：加速写回

提高 SSD writeback 调度权重，优先清理 dirty block。

## 第二层：淘汰 clean block

优先淘汰已经在 SSD 上有完整副本的 clean block。

## 第三层：PUT 直写 SSD

如果业务允许，在内存紧张时使用降级路径：

```text
PUT → 小型 staging buffer → SSD/WAL
```

而不是要求整个 block 长期驻留内存。

可以表现为：

```text
正常模式：
PUT → memory resident → async SSD

高压模式：
PUT → bounded buffer → SSD → memory metadata only
```

## 第四层：上游回压

如果：

* PUT token 用尽；
* 写回队列已满；
* SSD 写入速度赶不上；

则 PUT 应等待，而不是继续申请内存。

可以通过：

* 阻塞生产者；
* 减小窗口；
* 返回可重试状态；
* 降低网络读取速度；
* 暂停从 socket 消费请求体；
* 协议层 credit。

真正稳定的系统必须让压力最终反馈到请求源头。

---

# 九、不要简单“删除淘汰到 SSD 的 block”

需要区分你说的“删除”是哪种删除。

如果是：

```text
删除内存中的 resident block，但 SSD 副本保留
```

这是正常的 clean eviction。

如果是：

```text
连 SSD 上的数据也删除
```

那么 GET 后续一定无法保证，除非数据已经不再需要。

建议采用明确的生命周期：

```text
DIRTY_MEMORY
    ↓ SSD 写入成功
CLEAN_MEMORY_AND_SSD
    ↓ 内存淘汰
SSD_ONLY
    ↓ GET 回读
TRANSIENT_MEMORY_AND_SSD
    ↓ GET 完成
SSD_ONLY
```

只有数据明确过期、覆盖或业务删除时，才能删除 SSD 副本。

---

# 十、SSD 的读写带宽也要隔离

即使内存分区做对了，SSD 调度不隔离仍然可能出问题。

例如 PUT 持续大量写回：

```text
SSD write queue 占满
→ GET read 长时间排队
→ GET block 和请求长期占用资源
→ 系统延迟恶化
```

反过来，大量 GET 读取也可能饿死写回，导致 dirty block 无法释放。

建议在 SSD 调度器中设置：

```text
读 IOPS 最低保障
写 IOPS 最低保障
```

例如：

```text
正常状态：
读 50%，写 50%

PUT 高水位：
读最低 30%，写最多 70%

GET 延迟超标：
读最多 70%，写最低 30%
```

不要让任何一方降到 0。

可以使用：

* weighted fair queue；
* deficit round robin；
* deadline scheduler；
* read/write token bucket；
* 优先级队列加最低配额。

GET 通常对延迟更敏感，可以获得更高优先级，但仍要保留写回最低带宽。

---

# 十一、推荐使用三级水位

总内存和每个子区域都设置低、中、高水位。

例如：

```text
LOW：  65%
MID：  80%
HIGH： 90%
CRITICAL：95%
```

不同水位采取不同动作。

## LOW 以下

* 正常接收 PUT；
* 正常处理 GET；
* 正常后台写回。

## MID

* 提高写回速度；
* 开始淘汰 clean block；
* 降低预取；
* 禁止非必要缓存提升。

## HIGH

* PUT 必须通过严格 token；
* GET 只允许使用 GET 保底额度；
* 禁止 PUT 借用 GET 区；
* GET 回读并发下降；
* PUT 优先使用直写 SSD；
* 强化上游回压。

## CRITICAL

* 停止新的普通内存分配；
* 只允许释放路径和关键 I/O；
* PUT、GET 新请求进入等待队列；
* 保留紧急区域用于处理完成事件；
* 不允许通过无限排队掩盖过载。

低水位和高水位之间必须有滞回，避免系统不断在两种模式间震荡。

---

# 十二、避免用户 GET 长时间不释放内存

你的 GET block 需要“等待用户读完删除”。这里用户持有时间可能成为最大风险。

必须增加约束：

* 每个用户最大 pinned block 数；
* 每个连接最大在途 GET 数；
* GET lease 或超时；
* 慢消费者检测；
* 流式发送的最大窗口；
* 用户级内存 quota。

例如：

```text
每个连接最多持有 16 个 GET block
每个租户最多持有 256 个 GET block
全局最多 3000 个 GET block
```

否则一个慢用户就可能占满整个 GET 保留区，导致其他 GET 全部阻塞。

如果不能强制用户及时释放，可以采用小窗口流控：

```text
用户消费一个 chunk
→ 服务端再读取下一个 chunk
```

而不是一次性为用户加载多个完整 block。

---

# 十三、调度上使用公平队列，避免大请求饿死小请求

建议至少设置：

```text
PUT_WAIT_QUEUE
GET_WAIT_QUEUE
WRITEBACK_QUEUE
```

调度器不要简单 FIFO 混在一起。

可以使用加权公平策略，例如：

```text
GET：4
PUT：4
WRITEBACK：2
```

但在不同水位动态变化：

```text
内存高水位时：
GET：3
PUT：2
WRITEBACK：5
```

写回必须获得足够调度机会，因为它是释放 PUT 内存的关键路径。

也可以将 GET 再分为：

```text
小 GET
大 GET
慢用户 GET
高优先级 GET
```

防止大量大 block GET 阻塞所有小请求。

---

# 十四、一个推荐的完整方案

## 1. 内存侧

```text
总内存池
├── PUT 保底额度
├── GET 保底额度
├── 写回保底额度
├── 共享弹性额度
└── 系统紧急额度
```

规则：

* PUT 不得侵占 GET 保底；
* GET 不得侵占写回保底；
* 普通请求不得侵占紧急额度；
* 弹性额度可借用，但高水位时必须归还。

## 2. GET 路径

```text
收到 GET
→ 查询内存是否已有 block
    → 有：增加 pin/refcount
    → 无：
        → 申请 GET token
        → 申请 SSD read token
        → 预留内存
        → 发起 SSD read
        → 用户读取
        → 用户完成
        → 释放内存和 token
```

无 token 时进入有界 GET 队列。

## 3. PUT 路径

```text
收到 PUT
→ 申请 PUT token
→ 写入内存
→ 标记 dirty
→ 加入写回队列
→ SSD 写入完成
→ 标记 clean
→ 根据压力决定保留或释放内存
```

无 PUT token 时：

```text
优先尝试直写 SSD
否则触发上游回压
```

## 4. SSD 路径

```text
READ_QUEUE 和 WRITE_QUEUE 分离
```

为两者设置最低带宽和最大在途数。

## 5. 用户级限制

```text
per-user GET quota
per-user PUT quota
per-connection inflight quota
GET pinned timeout
```

---

# 十五、一个可用于初始实现的参数示例

假设：

```text
总内存：64 GB
block：1 MB
总 block：65536
```

可以先尝试：

```text
PUT 最低保障：       32 GB
GET 最低保障：       12 GB
写回最低保障：        6 GB
共享弹性区：          8 GB
紧急保留：            6 GB
```

GET 最大在途回读：

```text
12 GB / 1 MB = 12288 个 block
```

实际限制在 10000 左右，保留余量。

同时设置：

```text
单个用户最大 pinned GET：128 blocks
单连接最大在途 GET：16 blocks
SSD read 最大并发：根据设备队列深度设置
SSD write 最大并发：根据设备队列深度设置
```

这些数字只是启动值，最终应根据以下指标动态调整：

* PUT 到达速率；
* GET 到达速率；
* SSD 读写吞吐；
* 平均 GET 持有时长；
* dirty block 数量；
* GET queue wait；
* PUT queue wait；
* SSD p95/p99 延迟。

---

# 十六、你当前方案最需要改的三点

第一，不要允许 PUT 把可用内存压缩到 GET 无法完成一次回读的程度。必须给 GET 设置硬保底。

第二，GET 必须先拿到内存 token，再发 SSD read。不能先读 SSD，等完成后才尝试申请内存。

第三，内存满时不要只做删除，还要把压力反馈给请求入口。使用有界队列、并发限制和上游回压，避免系统接受超过实际处理能力的请求。

最终可以把系统原则概括为：

```text
不让 PUT 饿死 GET；
不让 GET 饿死写回；
不让慢用户占死 GET；
不在没有内存承诺时启动 SSD I/O；
不通过无限制排队伪装系统可用；
不让任何普通请求使用紧急释放资源。
```

在你的场景里，最优先落地的组合是：

> **GET 独立保底池 + GET 预留后读盘 + PUT 高水位回压 + GET 并发限制 + SSD 读写配额 + GET block pin/refcount。**

这套方案无法让系统在无限过载下仍无限接收请求，但可以保证在高压状态下系统以排队和延迟代替 OOM 和某一类请求彻底失败。