# vLLM-Ascend 与 SGLang 的 KDA 特性对比

## 一、核心差异总览

| 对比维度 | SGLang | vLLM-Ascend |
| --- | --- | --- |
| **状态存储架构** | `UnifiedRadixCache` 关联 MLA 和 KDA 两个独立缓存池。 | 按层分组，统一协调 KV 页和状态页。`MambaManager` 按块管理 KDA。 |
| **Prefill 切分控制** | `chunked-prefill-size` 控制 Prefill 分段大小。 | `max-num-batched-tokens` 限制整个批次的 token 总数。单请求独占时，常规分段按该值切分。 |
| **快照保留策略** | Level 2 保留已识别的分叉点和请求末尾。Level 3 额外保留对齐的分段末尾和解码跟踪点。 | `align` 在实际块边界记录状态。本例保留每个对齐分段末尾的快照。 |
| **32K 请求分 4 段** | Level 2 保留 **1 份**（32K）。Level 3 保留 **4 份**（8K、16K、24K、32K）。 | **4 份分段快照**，分别位于 8K、16K、24K、32K。 |
| **首次共享前 8K** | Level 2 缺少 `S_8K`。Level 3 可以复用前 8K。 | 保留了 `S_8K`，前 8K 的 MLA KV 齐全时可以直接复用。 |
| **单 TP 分片写入** | 按**张量类型**拆分，69 层循环矩阵与卷积历史各写 1 个 Key。 | 按**层组**拆分，69 层分为 3 组，每组 23 层，两类数据合写 1 个 Key。 |
| **TP8 单份快照** | **16 个 Key**（8 个 51.750 MiB + 8 个 1.819 MiB）。 | **24 个 Key**（每个约 17.856 MiB，粒度均匀）。 |

### 同一份 KDA 快照，两种写入布局

![每个 TP 分片内，vLLM-Ascend 的 69 层分为三组，每组 23 层。SGLang 将 69 层按循环矩阵和卷积历史拆成两个 Key。](assets/kda-comparison/kda-keys.svg)

> **关键提示**　`block_size` 决定快照可以落在哪些块边界，`max-num-batched-tokens` 影响一次前向实际处理多少 token。8K 分段跨过 8 个 1K 块，在段末保留 1 份 KDA 快照。

---

## 二、KDA 状态怎么存，前缀怎么复用？

### 1. 一份 KDA 快照包含什么？

用 `S_t` 表示处理完前 `t` 个 token 后，全部 69 层 KDA 的完整状态。每一层由两部分组成：

| 分量 | 保存的内容 | Kimi-K3 存法（单层） | 精度 |
| --- | --- | --- | --- |
| `temporal` | 每个注意力头的循环状态矩阵 | 每个头一张 `128 × 128` 矩阵 | FP32（4 B） |
| `conv` | Q、K、V 三路短卷积的历史输入 | 卷积核宽度为 4，每路保留最近 3 个位置，三路合并为一个张量 | BF16（2 B） |

### 2. 两套框架的状态管理方式

- **SGLang（双池独立 + 前缀树关联）**：用两个独立缓存池分别管理 Kimi-K3 的状态——24 层 MLA 进 KV Cache Pool（逐 token 追加历史 KV），69 层 KDA 进 Mamba Pool（原地更新循环矩阵与卷积历史）。两者通过 `UnifiedRadixCache` 按同一前缀关联，并由 `HiCache` 统一管理设备显存（L1）、主机内存（L2）与池化后端（L3）之间的数据传输。
- **vLLM-Ascend（统一页管理 + 按层分组）**：采用统一页大小、按层分组的布局；`MambaManager` 按块管理 KDA 状态，混合缓存管理器统一协调各层组的 KV 页与状态页命中位置。

![Kimi-K3 的 MLA 和 KDA 使用独立缓存池。统一前缀树关联同一前缀的两类数据，HiCache 管理设备、主机和池化后端之间的传输。](assets/kda-comparison/sglang-kda-pools.svg)

### 3. 前 8K 的 MLA KV 命中，能直接从 8K 继续吗？

**还要看 `S_8K` 是否可用。** 两套框架都只能从 **MLA KV 与 KDA 快照同时可用** 的位置继续推理。

- 在 SGLang 中，`UnifiedRadixCache` 会先匹配连续的 MLA KV，再由 `MambaComponent` 检查对应位置是否存在 KDA 快照；要从 8K 继续，必须同时恢复 `S_8K`。
- 在 vLLM-Ascend 的 8K 分段典配下，首段结束就保留 `S_8K`。只要各层组的 KV 和状态块都在，下一条请求便能复用前 8K。
- 因为 KDA 状态是原地覆盖更新的，只保留 `S_32K` **无法倒推出 `S_8K`**。

---

## 三、什么时候保留 KDA 快照？

### 1. SGLang 按检查点级别保留快照

SGLang 每次前向都会更新状态。`hybrid-cache-checkpoints-level` 决定前缀树保留哪些快照。

| 检查点级别 | 快照保留位置 | 适用场景 |
| --- | --- | --- |
| **Level 2** | 已识别的分叉点和请求末尾。在预填充与解码分离（PD）部署中，Prefill 节点以完整提示词末尾为准。 | 多轮对话在上一条请求末尾继续追加内容。 |
| **Level 3** | 额外保留对齐的 Prefill 分段末尾和 Decode 跟踪点。解码跟踪间隔由 `mamba-track-interval` 控制。 | 不同请求常从长提示词中段分叉。 |

32K 请求在 PD Prefill 节点按 `chunked-prefill-size = 8K` 切分。假设各段均对齐，所发布的快照全部保留。

![32K 的提示词按 8K 分成四段。Level 2 只在 32K 留下一份快照。Level 3 在 8K、16K、24K、32K 各留一份。](assets/kda-comparison/sglang-kda-32k.svg)

### 2. vLLM-Ascend 在 `align` 下按 Prefill 分段留存状态

Kimi-K3 的池化 Prefill 部署模板开启前缀缓存，A3 采用 `max-num-batched-tokens = 8192`，950DT 采用 `16384`。下表只改变这个参数，沿用本文的 TP8 容量口径和中间快照保留策略。

| `max-num-batched-tokens` | 32K 请求的常规分段快照 | 份数 | 首次共享前 8K |
| --- | --- | ---: | --- |
| 8K | `S_8K`、`S_16K`、`S_24K`、`S_32K` | **4** | 命中 `S_8K` |
| 16K | `S_16K`、`S_32K` | **2** | 缺少 `S_8K` |

单请求独占且无额外切分时，常规快照数为 `ceil(T / max-num-batched-tokens)`。这里请求长度 `T` 和分段上限均为实际块长的整数倍。并发时按每条请求的实际分段统计。

> **尾部检查点另计。** 重发整条提示词时要重算最后一个 token。对恰好 32K 的提示词，本例按 1K 对齐，调度器还会在 31K 处切分。若所有快照均写入池化后端，8K 这组共 5 份，16K 这组共 3 份。

### 3. 同一条 32K 请求，共享前 8K 能否首次命中？

假设下一条请求在 8K 后追加不同内容，前 8K 的 MLA KV 完整，已保存的快照均可读取。

| 方案 | 首次命中前 8K | 原因 |
| --- | --- | --- |
| **SGLang · Level 2** | 不能 | 未知分叉时只保留 `S_32K`。重算时可补存 `S_8K`。 |
| **SGLang · Level 3** | 能 | 首段结束时已经保存 `S_8K`。 |
| **vLLM-Ascend · 8K** | 能 | 8K 是第一段对齐的结束位置。 |
| **vLLM-Ascend · 16K** | 不能 | 第一段直接算到 16K，没有 `S_8K`。 |

---

## 四、一份 KDA 快照写成多少个 Key？

### 1. SGLang：按 TP 分片与张量类型拆分（16 个 Key）

SGLang 的池化后端以检查点所在节点的末页哈希（记为 `hash`）为前缀，按 **TP Rank** 与 **状态分量** 生成 Key。由于 Kimi-K3 将 Q、K、V 三路卷积历史合并为一个张量，因此 `conv_num = 1`，每个 TP 分片固定生成 2 个 Key（`{hash}_{rank}_temporal` 与 `{hash}_{rank}_conv_0`）：

```python
if getattr(mamba_pool, "temporal_state_elem_size", 1) > 0:
    suffixes = [f"{base_suffix}_temporal"]
suffixes += [f"{base_suffix}_conv_{i}" for i in range(conv_num)]
```

在 TP8 下，8 个分片合计写入 `2 × 8 = 16` 个 Key：

![同一个检查点的哈希记为 hash。各 TP Rank 写入两个 Key，后缀分别为 temporal 和 conv_0。8 个分片合计 16 个 Key。](assets/kda-comparison/sglang-kda-ranks.svg)

### 2. vLLM-Ascend：按 TP 分片与层组拆分（24 个 Key）

vLLM-Ascend 在每个 TP 分片内将 69 层 KDA 均分为 **3 组（每组 23 层）**，每组内的循环矩阵与卷积历史合并写入 **1 个 Key**。在 TP8 下，8 个分片合计写入 `3 × 8 = 24` 个 Key。

### 3. Kimi-K3（TP8）单 Key 与总容量核算

在统一算例口径下（每卡 `12` 个头），单个 TP 分片内两类张量的有效字节数如下：

```text
# 单卡 69 层 temporal（FP32，4 字节）
# 层数(69) × 单卡头数(12) × 矩阵高(128) × 矩阵宽(128) × 字节数(4)
69 × 12 × 128 × 128 × 4 = 54,263,808 B  (= 51.750 MiB)

# 单卡 69 层 conv_0（BF16，2 字节）
# 层数(69) × Q/K/V路数(3) × 历史长度(kernel-1=3) × 单卡头数(12) × 头维度(128) × 字节数(2)
69 × 3 × 3 × 12 × 128 × 2 = 1,907,712 B  (≈ 1.819 MiB)

# 单卡合计：54,263,808 + 1,907,712 = 56,171,520 B  (≈ 53.569 MiB)
# TP8 合计：56,171,520 × 8 = 449,372,160 B  (≈ 428.555 MiB，保留两位小数为 428.55 MiB)
```

两套框架的 Key 数量与单 Key 大小对照如下：

| 框架 | Key 划分方式 | 单 Key 有效大小 | Key 总数（TP8） | 合计有效大小 |
| --- | --- | ---: | ---: | ---: |
| **SGLang** | `temporal`（69 层循环矩阵） | 51.750 MiB | 8 | 414.000 MiB |
| **SGLang** | `conv_0`（69 层卷积历史） | 1.819 MiB | 8 | 14.555 MiB |
| **SGLang 小计** | 按张量类型（2 Key / Rank） | — | **16** | **428.55 MiB** |
| **vLLM-Ascend** | 按层分组（每组 23 层，合并写入） | 17.856 MiB | **24** | **428.55 MiB** |
