# KV Cache 大小与模型、并行策略的关系

混合模型需要分别计算按位置保留的 KV 和按序列维护的状态。两类缓存的存储粒度、检查点数量与命中条件见 [推理缓存的两种存储方式与前缀复用](推理缓存的两种存储方式与前缀复用.md)。

## 主流模型 KV Cache 大小计算公式

### GQA/MHA

```sh
KV Cache per Token = num_layers × kv_heads × head_dim × 2 × dtype_size
```

| 参数 | 说明 |
| --- | --- |
| `num_layers` | 模型层数 |
| `kv_heads` | KV 注意力头数（GQA 中通常少于 Q 头） |
| `head_dim` | 每个头的维度（通常为 64、128 或 256） |
| `2` | K 和 V 两个矩阵 |
| `dtype_size` | 数据类型字节数（BF16/FP16=2，FP8/INT8=1） |

### Full + Linear 混合注意力（以 Qwen3.5 / 3.6 / 3.8 为例）

Qwen3.5 / 3.6 / 3.8 只有 Full Attention 层产生随 token 数增长的 KV Cache；DeltaNet（GDN）层使用按活跃序列分配的固定卷积与循环状态，不计入此处的 `KV Cache per Token`。

```text
full_attention_layers = 配置中 Full Attention 层的实际数量

KV Cache per Token = full_attention_layers × kv_heads × head_dim × 2 × dtype_size
```

只有当 Full Attention 严格按固定间隔出现时，才可用 `num_layers / full_attention_interval`；优先读取配置中的 `layer_types` 确定实际层数。若为 **Qwen3.8-Flash-Next** 的 QSA 稀疏全注意力层，除常规 K/V 外还额外保存 4:1 压缩的 `index_head_dim = 128` 索引（任意长度 `T` 下每层保存 `⌊T / 4⌋` 条完整的 128 维压缩索引，摊销到每个原始 token 另加 `full_attention_layers × (index_head_dim / 4) × indexer_dtype_size`；索引原始行环形缓存与 PLE 卷积状态另计）。GDN 的卷积与循环状态属于固定运行时状态，容量规划时应按单序列另行累加（见文末状态速查表）。

### Full + Sliding Window 混合注意力

设序列长度为 `T`，Full Attention 与 Sliding Window Attention 的 KV 头数及 K/V 单头维度允许不同：

```text
full_kv_bytes = T × full_layers
              × full_kv_heads × (full_k_head_dim + full_v_head_dim)
              × dtype_size

sliding_kv_bytes = min(T, sliding_window)
                 × sliding_layers
                 × sliding_kv_heads × (sliding_k_head_dim + sliding_v_head_dim)
                 × dtype_size

total_bytes = full_kv_bytes + sliding_kv_bytes
```

其中 `full_layers` / `sliding_layers` 指**独立保存 KV 的层数**（不含 KV 共享层，例如 Gemma 4 E2B 共 35 层，其中 20 层共享 KV，实际计入 3 个 Full 层与 12 个 SWA 层）；`full_kv_heads` / `sliding_kv_heads` 为对应层型的 KV 头数，`*_head_dim` 为单头维度（如 MiMo-V2.5 全注意力为 4 个 KV 头、滑窗为 8 个 KV 头，K/V 单头维度分别为 192 与 128）。`min(T, sliding_window)` 计算的是滑窗有效数据量；序列超过 `sliding_window` 后逻辑负载不再线性增长，但设备实际保留的页数还取决于块边界与后端的滑窗页回收策略。Gemma 4、MiMo-V2.5 和部分 Cohere 模型属于这一类。

### MLA（以 DeepSeek / GLM 为例）

**标准 MLA（DeepSeek-V2 / V3 / V3.1 / R1）**

```text
KV Cache per Token = num_layers × (kv_lora_rank + qk_rope_head_dim) × dtype_size
```

**MLA + Indexer / DSA**

Indexer 是独立于 MLA 共享 KV 的键缓存，二者的数据类型也可能不同，因此应分别计算：

```text
MLA bytes per token
  = mla_layers × (kv_lora_rank + qk_rope_head_dim) × kv_dtype_size

Indexer bytes per token
  = indexer_cache_layers × index_head_dim × indexer_dtype_size

total bytes per token = MLA bytes per token + Indexer bytes per token
```

| 参数 | 说明 |
| --- | --- |
| `mla_layers` | 产生 MLA 共享 KV 的层数 |
| `kv_lora_rank` | MLA 压缩后的 KV 潜在维度 |
| `qk_rope_head_dim` | 解耦 RoPE 的维度 |
| `indexer_cache_layers` | 实际保存完整 Indexer key 的层数，不能默认等于总层数 |
| `index_head_dim` | Indexer key 的维度 |
| `kv_dtype_size` / `indexer_dtype_size` | KV 与 Indexer 的元素字节数，允许分别量化 |

> DeepSeek-V3.2 的 61 层均保存 Indexer key；GLM-5 / 5.1 的 78 层均保存；GLM-5.2 / 5.3 只有 21 层保存完整 Indexer key，另 57 层复用共享表示。按总层数统一估算会高估 GLM-5.2 / 5.3。

### Kimi KDA / MLA 混合注意力

Kimi-K3 / K3.1-Pro 的 24 个 MLA 层产生随 token 增长的可复用 KV（K3.1-Pro 另含 24 层 Indexer）；69 个 KDA 层使用固定的卷积与循环状态。应把两部分分开：

```text
reusable_mla_bytes = T × mla_layers × (kv_lora_rank + qk_rope_head_dim) × kv_dtype_size
                   [+ T × indexer_layers × index_head_dim × indexer_dtype_size]

active_state_bytes = kda_conv_state_bytes + kda_recurrent_state_bytes

total_active_memory = reusable_mla_bytes + active_state_bytes
```

`active_state_bytes` 按活跃序列分配，单份大小由张量形状、精度和实际 TP/PCP 分片决定。前缀缓存还需按保留的检查点份数计算历史状态。

### MiniMax MSA 稀疏注意力

MiniMax-M3 / M3.1-Flash 的所有注意力层都保存常规 GQA K/V，稀疏层还会额外保存 key-only Indexer（M3 为 57 层，M3.1-Flash 为 60 层）：

```text
KV bytes per token
  = num_layers × 2 × kv_heads × head_dim × kv_dtype_size

Indexer bytes per token
  = sparse_layers × index_head_dim × indexer_dtype_size

total bytes per token = KV bytes per token + Indexer bytes per token
```

Indexer 不是 K/V 的替代项；漏掉它会低估容量，错误地把它再乘以 2 则会高估。

### DeepSeek-V4 / V4.1（混合压缩与源层共享注意力）

DeepSeek-V4 不能沿用 V3.2 的逐 token 公式。V4 将 K/V 合并为一个 `head_dim = 512` 的共享缓存向量，并混合使用：

- `c4a`：每 4 个原生 token 产生一个压缩条目，同时缓存一个 `index_head_dim = 128` 的 Indexer 条目；
- `c128a`：每 128 个原生 token 产生一个压缩条目，不使用 Indexer；
- 所有层均保留最近 `sliding_window = 128` 个未压缩共享 KV 条目；
- 上游 vLLM（CUDA）使用 `block_size = 256` 作为统一逻辑块；vLLM-Ascend 按 cache family 维护组内 block/page 映射（常见全局 `block_size = 128`，部分场景为 `32`）。

设 `D = 512`、`D_idx = 128`、`s = dtype_size`、`B` 为后端的逻辑块跨度（且可被压缩率整除），则每层每个新增逻辑块为：

```text
c4a_block_per_layer   = (B / 4) × (D + D_idx) × s
c128a_block_per_layer = (B / 128) × D × s

KV block growth per rank
  = n_c4a × c4a_block_per_layer + n_c128a × c128a_block_per_layer
```

BF16 下（以上游 vLLM CUDA 的 `B = 256` 为例）：

```text
c4a_block_per_layer   = 64 × (512 + 128) × 2 = 80 KiB
c128a_block_per_layer =  2 × 512 × 2         =  2 KiB

DeepSeek-V4-Pro:   30 × 80 KiB + 31 × 2 KiB = 2,462 KiB = 2.404 MiB / logical block / rank
DeepSeek-V4-Flash: 21 × 80 KiB + 20 × 2 KiB = 1,720 KiB = 1.680 MiB / logical block / rank
```

长度达到 128 后，每个活跃序列还需保留固定的短滑窗工作集：

```text
SWA working set per sequence per rank = num_layers × 128 × 512 × 2

DeepSeek-V4-Pro   = 61 × 128 × 512 × 2 = 7.625 MiB
DeepSeek-V4-Flash = 43 × 128 × 512 × 2 = 5.375 MiB
```

用 1,048,576-token 上下文交叉校验 CUDA `B = 256` 算例：V4-Pro 为 `7.625 MiB + 4096 × 2.404296875 MiB = 9.625 GiB`（与官方约 `9.62 GiB` 一致）；V4-Flash 约为 `6.724 GiB`。

**DeepSeek-V4.1-Flash** 进一步改为“全层 SWA128 + 少量共享源层长程 KV / Indexer”：40 层均保留 128-token 滑窗；配置中的 8 个 `index_source_layer_ids` 均参与索引计算，但实际只有 4 个 KV 源层（`kv_source_layer_ids`，参考拓扑为 3×C2 + 1×C1）各自独立保存长程 KV 与 Indexer K，另外 4 个索引源层复用已有 K（候选源层的 folded cache 另计）。

> **口径说明**：以上算例使用 BF16 理论口径；压缩器滚动状态另计。实际部署中两代精度路径不同：
> - **DeepSeek-V4**：上游 CUDA 推荐示例对主 KV 使用 FP8、对 Indexer 使用 FP4；Ascend 路径常见 BF16 主 KV + INT8 Indexer（含 FP16 scale）。
> - **DeepSeek-V4.1**：以 vLLM-Ascend A5 packed 路径为例，长程共享源层 KV 使用 FP4（含 scale 为 `320 B/行`）、Indexer 为 `68 B/行`，SWA 使用 FP8（含分组 BF16 scale 为 `544 B/行`）；候选源层的 folded cache 单独计量。
> - DeepSeek-V4 / V4.1 的共享 KV 与 Indexer 不按 TP 切分，每个 rank 持有完整副本。

## 不同并行策略与运行配置对 KV Cache 大小的影响

### 并行策略（以单 rank 常驻负载计）

下表按单条序列计。批次逻辑负载按各序列分别计算后求和；估算设备上的物理块占用时，同一 rank 内被多个请求共享的前缀块只计一次。设 `C_token` 为随 token 线性增长缓存组的未切分每 token 字节数，`T` 为单序列全局长度，`T_rank` 为当前 rank 对该序列实际常驻留存的 token 数。

| 并行策略 | 缓存切分口径 | 每 rank KV Cache | 关键限制 |
| --- | --- | --- | --- |
| **TP（GQA/MHA）** | 按各组 KV 头切分 | `Σ(C_group × T_group / kv_shards_group)`（全注意力且头数统一时为 `C_token × T / kv_shards`） | 各组 `kv_shards = min(TP, kv_heads)` 且需整除（`TP > kv_heads` 时复制，单 rank 至少存 1 个头）；各组保留自身有效长度 `T_group`（Full 组取 `T`，SWA 组取 `min(T, W)`），Full 与 SWA 均需逐组计算后求和 |
| **TP（MLA/Indexer）** | 共享压缩向量通常不切 | 标准 MLA / Indexer 为 `C_token × T`；V4 / V4.1 按完整压缩条目 + 滑窗计 | DeepSeek / GLM 的共享 MLA KV 与 Indexer 在普通 TP 下各 rank 保留完整副本；DeepSeek-V4 / V4.1 沿用前文的压缩条目数与滑窗长度计算 |
| **TP（GDN/KDA 状态）** | 按线性状态头切分 | `State_seq / state_shards` | 分片数须整除受切分的状态头；部分实现支持按 `TP × PCP` 切分状态头 |
| **DP** | 每个副本处理不同请求 | 本副本 local batch 内各序列求和 | 同一 local batch 下单副本总负载按各序列分别计算后相加；仅当固定 global workload 均匀拆给 DP ranks 时，单 rank 才近似缩小为 `1 / DP` |
| **PP** | 按层切分 | `Σ(本 stage 各缓存组的实际保留量)`（线性组为 `T × Σ C_layer`） | SWA 组按 `min(T, W)`、压缩组按实际压缩条目计算；仅当各 stage 均为线性全注意力且层宽与层数均衡时才近似 `C_token × T / PP`；草稿层通常计入末 stage（Ascend 可通过 `VLLM_PP_LAYER_PARTITION` 指定划分） |
| **SP** | 通常切激活，不切持久 KV | 通常仍为 `C_token × T` | 训练 SP 不能直接套用到推理 KV；是否切 KV 取决于后端实现 |
| **CP / PCP** | 按上下文切分计算/缓存 | `C_token × T_rank` | 理想按上下文切分持久 KV 时 `T_rank ≈ T / CP`；PCP 主要切分 Prefill 计算，常驻 KV 是否随之切分由后端决定，另需考虑边界重叠与通信缓冲 |
| **DCP** | Decode 阶段按缓存组决定切分或复制 | 切分组单 rank 每调度块存 `B_local` 行 | **仅对按 DCP 切分 token 的缓存组**，单 rank 每调度块存 `B_local` 行，逻辑块跨度为 `B_local × DCP`；复制组（如 GLM-5.1 的 Indexer）在每个 rank 为同一调度块保留全部 `B_local × DCP` 行不同 token 的索引并按该行数计字节（如 `B_local = 128`、`DCP = 8` 时按 1,024 行计字节，Ascend 内核视图再展开为 8 个 128-token 分段；Kimi-K3.1-Pro 的 Indexer 则与 MLA 同分片）。Ascend 中 `PCP = 1` 时普通 MLA 要求 DCP 整除 TP、稀疏 SFA 启用 DCP 时取 `DCP = TP`（支持 PCP 与 DCP 联用的 MLA/SFA 后端可取 `PCP` 或 `TP × PCP`）；当前 Ascend 的 GQA/MQA 保持 `DCP = 1` |
| **KVPP** | Stage 内按层分发历史 KV | 按实际分到的层数求和 | vLLM-Ascend 非混合 MLA/SFA 在 stage 内将历史 KV 分配给 `TP × PCP` 个 rank；启用时 `DCP = 1`，草稿缓存单独分配 |
| **PD 分离** | Prefill 与 Decode 独立部署 | 与同并行度混部相同 | 若 Prefill 与 Decode 采用不同并行度，需分别按各自配置计算 |

### 块长、精度与投机推理的影响

| 运行配置 | 影响口径 | 关键说明 |
| --- | --- | --- |
| **块长（`block_size`）** | 普通全注意力组对长度为 `T` 的序列按 `⌈T / B⌉` 个基础块预留 | `B` 为该缓存组每块覆盖的逻辑 token 数（与 DCP 行的 `B_local` 区分，取缓存管理器对齐后的有效块长）。滑窗、压缩及混合状态组按各自缓存组的块跨度与回收策略分配；混合模型（如 Qwen3.5/3.8、GLM-5.3-Flash）的页大小需至少覆盖一份循环状态并按后端粒度向上对齐（如 Ascend 按 128 token 对齐，可能得到 B640 / B896 / B1152） |
| **精度与量化 Scale** | GQA、MLA、Indexer、循环状态分别计量 | W8A8 / W4A8 等权重激活量化与 KV 精度独立配置。低精度布局需计入 scale 与对齐填充（如 DeepSeek-V4.1 的 Ascend A5 packed 路径中，FP4 长程源层 KV 为 `320 B/行`、Indexer 为 `68 B/行`，FP8 滑窗含分组 BF16 scale 为 `544 B/行`，候选源层 folded cache 另计；C8 需另计 RoPE 精度与 FP32/Indexer scale） |
| **投机推理（MTP / EAGLE3 / DSpark / DFlash2）** | 草稿缓存、目标模型前瞻预留与状态槽额外叠加 | 设 `K` 为配置的 `num_speculative_tokens`。草稿层按自身的层数、头数、滑窗与精度单独计算 KV；前瞻（lookahead）位置会影响目标模型的设备块分配（如块长 128 时，128 个已确认 token 再预留 3 个前瞻位置就会触发申请第 2 块，而已确认前缀仍按确认 token 数计量）；GDN/KDA 卷积状态按 `kernel - 1 + K` 分配；GLM-5.3-Flash 的 KPool 尾环在 vLLM-Ascend 按 `4 + K` 槽分配，在上游 vLLM 按 `next_power_of_2(4 + K)` 槽分配 |

> 下方模型表统一给出**未分片的完整逻辑缓存**，不是任意 TP/PP/DCP 配置下的 `per_rank` 值。换算到每 rank 时，需结合上述并行切分、块对齐、精度与草稿配置计算。

## 常见模型 KV Cache 大小

以下模型统一使用 `tokens = 128`、`sequences = 1`、BF16/FP16 注意力与索引精度；结果为未做 TP/PP/CP 分片的完整逻辑缓存。Draft/MTP 草稿缓存与 GDN/KDA 固定运行时状态均不混入下表（固定状态与常见草稿规格见下文独立章节）。

缩写：`L`=总层数，`full`=Full Attention 层，`SWA`=Sliding Window Attention 层，`linear`=GDN 线性注意力层，`KDA`=KDA 线性注意力层，`kvh`=KV 头数，`hd`=head dimension，`kv_rank`=MLA KV rank，`rope`=RoPE 维度，`idx`=Indexer 维度，`W`=滑窗大小。

> 对 Full+SWA 与 DeepSeek-V4 / V4.1 模型，表中的 `BF16 / token` 仅是 `T = 128` 时的平均值；序列超过滑窗后 SWA 部分按 `min(T, W)` 封顶，不能用该平均值线性外推。

### GLM

| Model | 计算类型 | 关键配置 | BF16 / token | BF16 cache @ 128 tokens |
| --- | --- | --- | ---: | ---: |
| [GLM-5.3-Flash](https://huggingface.co/zai-org/GLM-5.3-Flash/blob/46a050bec13002ad29ee795c16e61cf4fa3c4a9c/config.json) | MLA/KPool+KDA | L=45; full=11; KDA=34; kv_rank=512; rope=0; idx=128 (4:1) | 11.688 KiB | 1.46094 MiB |
| [GLM-5.3](https://huggingface.co/zai-org/GLM-5.3/blob/ba32f8c19c8738e2c57c71798c601d477a7bf844/config.json) | MLA+Indexer | L=78; kv_rank=512; rope=64; idx=128; idx_full=21; idx_shared=57 | 93.000 KiB | 11.62500 MiB |
| [GLM-5.2](https://huggingface.co/zai-org/GLM-5.2/blob/cf457fa734ab149ffef225f80893eb38c6ff5cdc/config.json) | MLA+Indexer | L=78; kv_rank=512; rope=64; idx=128; idx_full=21; idx_shared=57 | 93.000 KiB | 11.62500 MiB |
| [GLM-5.1](https://huggingface.co/zai-org/GLM-5.1/blob/26e1bd6e011feb778d25ae34b09b07074139d92d/config.json) | MLA+Indexer | L=78; kv_rank=512; rope=64; idx=128 | 107.250 KiB | 13.40625 MiB |
| [GLM-5](https://huggingface.co/zai-org/GLM-5/blob/c183ef8c61faee82855eca1ed9bb3a9a7ce3b0b2/config.json) | MLA+Indexer | L=78; kv_rank=512; rope=64; idx=128 | 107.250 KiB | 13.40625 MiB |

### DeepSeek

| Model | 计算类型 | 关键配置 | BF16 / token | BF16 cache @ 128 tokens |
| --- | --- | --- | ---: | ---: |
| [DeepSeek-V4.1-Flash-1017](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1017/blob/08c8657f02291e11b6f6b63e0e16014f8e748518/config.json) | V4.1 共享源层+SWA | L=40; kv_src=4 (3×C2, 1×C1); hd=512; idx=128; W=128 | 43.125 KiB | 5.39063 MiB |
| [DeepSeek-V4.1-Flash](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash/blob/314133f8a7dadb388215396ba5fbee2c610a04d6/config.json) | V4.1 共享源层+SWA | L=40; kv_src=4 (3×C2, 1×C1); hd=512; idx=128; W=128 | 43.125 KiB | 5.39063 MiB |
| [DeepSeek-V4-Pro-0813](https://huggingface.co/deepseek-ai/DeepSeek-V4-Pro-0813/blob/72e1d3230f6c080a530b0a1d46f8eb4602340597/config.json) | V4 hybrid | L=61; c4a=30; c128a=31; hd=512; idx=128; W=128 | 70.617 KiB | 8.82715 MiB |
| [DeepSeek-V4-Pro](https://huggingface.co/deepseek-ai/DeepSeek-V4-Pro/blob/b5968e9190ef611bbf34a7229255be88a0e937c1/config.json) | V4 hybrid | L=61; c4a=30; c128a=31; hd=512; idx=128; W=128 | 70.617 KiB | 8.82715 MiB |
| [DeepSeek-V4-Flash-0731](https://huggingface.co/deepseek-ai/DeepSeek-V4-Flash-0731/blob/7872f01b1d1fe23eabc4c98b48bffcef5a386062/config.json) | V4 hybrid | L=43; c4a=21; c128a=20; ratio0=2; hd=512; idx=128; W=128 | 49.719 KiB | 6.21484 MiB |
| [DeepSeek-V4-Flash](https://huggingface.co/deepseek-ai/DeepSeek-V4-Flash/blob/60d8d70770c6776ff598c94bb586a859a38244f1/config.json) | V4 hybrid | L=43; c4a=21; c128a=20; ratio0=2; hd=512; idx=128; W=128 | 49.719 KiB | 6.21484 MiB |
| [DeepSeek-V3.2](https://huggingface.co/deepseek-ai/DeepSeek-V3.2/blob/a7e62ac04ecb2c0a54d736dc46601c5606cf10a6/config.json) | MLA+Indexer | L=61; kv_rank=512; rope=64; idx=128 | 83.875 KiB | 10.48438 MiB |
| [DeepSeek-V3](https://huggingface.co/deepseek-ai/DeepSeek-V3/raw/main/config.json) | MLA | L=61; kv_rank=512; rope=64 | 68.625 KiB | 8.57813 MiB |
| [DeepSeek-R1](https://huggingface.co/deepseek-ai/DeepSeek-R1/blob/56d4cbbb4d29f4355bab4b9a39ccb717a14ad5ad/config.json) | MLA | L=61; kv_rank=512; rope=64 | 68.625 KiB | 8.57813 MiB |

### Qwen

| Model | 计算类型 | 关键配置 | BF16 / token | BF16 cache @ 128 tokens |
| --- | --- | --- | ---: | ---: |
| [Qwen3.8-2.4T-A95B](https://huggingface.co/Qwen/Qwen3.8-2.4T-A95B/blob/4f885e51d6bbfee5866446d56d3f96f336c39723/config.json) | Full+Linear | L=92; full=23; linear=69; kvh=4; hd=256 | 92.000 KiB | 11.50000 MiB |
| [Qwen3.8-27B](https://huggingface.co/Qwen/Qwen3.8-27B/blob/37561816e66b5b9153b1b64c10968c18c1e6f4a0/config.json) | Full+Linear | L=64; full=16; linear=48; kvh=4; hd=256 | 64.000 KiB | 8.00000 MiB |
| [Qwen3.8-Flash-Next](https://huggingface.co/Qwen/Qwen3.8-Flash-Next/blob/812d96e10a0dd82b69d749e68693698cf6c36daa/config.json) | QSA+Linear+PLE | L=48; full=12; linear=36; kvh=2; hd=256; idx=128 (4:1) | 24.750 KiB | 3.09375 MiB |
| [Qwen3.6-27B](https://huggingface.co/Qwen/Qwen3.6-27B/blob/1cda14dd71a3f47115850eb790f416f165da1cb5/config.json) | Full+Linear | L=64; full=16; linear=48; kvh=4; hd=256 | 64.000 KiB | 8.00000 MiB |
| [Qwen3.6-35B-A3B](https://huggingface.co/Qwen/Qwen3.6-35B-A3B/blob/345d467b117d1fd5eda9b879a5988de9ae5f47a7/config.json) | Full+Linear | L=40; full=10; linear=30; kvh=2; hd=256 | 20.000 KiB | 2.50000 MiB |
| [Qwen3.5-397B-A17B](https://huggingface.co/Qwen/Qwen3.5-397B-A17B/blob/8472618112abcbd45acbcdc58436aff4233c23f7/config.json) | Full+Linear | L=60; full=15; linear=45; kvh=2; hd=256 | 30.000 KiB | 3.75000 MiB |
| [Qwen3.5-122B-A10B](https://huggingface.co/Qwen/Qwen3.5-122B-A10B/raw/main/config.json) | Full+Linear | L=48; full=12; linear=36; kvh=2; hd=256 | 24.000 KiB | 3.00000 MiB |
| [Qwen3.5-35B-A3B](https://huggingface.co/Qwen/Qwen3.5-35B-A3B/raw/main/config.json) | Full+Linear | L=40; full=10; linear=30; kvh=2; hd=256 | 20.000 KiB | 2.50000 MiB |
| [Qwen3.5-27B](https://huggingface.co/Qwen/Qwen3.5-27B/blob/81a287ca484a5e71148f5beb7f367bb5286d70f9/config.json) | Full+Linear | L=64; full=16; linear=48; kvh=4; hd=256 | 64.000 KiB | 8.00000 MiB |
| [Qwen3.5-9B](https://huggingface.co/Qwen/Qwen3.5-9B/blob/c202236235762e1c871ad0ccb60c8ee5ba337b9a/config.json) | Full+Linear | L=32; full=8; linear=24; kvh=4; hd=256 | 32.000 KiB | 4.00000 MiB |
| [Qwen3.5-4B](https://huggingface.co/Qwen/Qwen3.5-4B/blob/851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a/config.json) | Full+Linear | L=32; full=8; linear=24; kvh=4; hd=256 | 32.000 KiB | 4.00000 MiB |
| [Qwen3.5-2B](https://huggingface.co/Qwen/Qwen3.5-2B/blob/15852e8c16360a2fea060d615a32b45270f8a8fc/config.json) | Full+Linear | L=24; full=6; linear=18; kvh=2; hd=256 | 12.000 KiB | 1.50000 MiB |
| [Qwen3.5-0.8B](https://huggingface.co/Qwen/Qwen3.5-0.8B/raw/main/config.json) | Full+Linear | L=24; full=6; linear=18; kvh=2; hd=256 | 12.000 KiB | 1.50000 MiB |
| [Qwen3-235B-A22B](https://huggingface.co/Qwen/Qwen3-235B-A22B/raw/main/config.json) | MHA/GQA | L=94; kvh=4; hd=128 | 188.000 KiB | 23.50000 MiB |
| [Qwen3-32B](https://huggingface.co/Qwen/Qwen3-32B/blob/9216db5781bf21249d130ec9da846c4624c16137/config.json) | MHA/GQA | L=64; kvh=8; hd=128 | 256.000 KiB | 32.00000 MiB |
| [Qwen3-30B-A3B](https://huggingface.co/Qwen/Qwen3-30B-A3B/raw/main/config.json) | MHA/GQA | L=48; kvh=4; hd=128 | 96.000 KiB | 12.00000 MiB |
| [Qwen3-14B](https://huggingface.co/Qwen/Qwen3-14B/raw/main/config.json) | MHA/GQA | L=40; kvh=8; hd=128 | 160.000 KiB | 20.00000 MiB |
| [Qwen3-8B](https://huggingface.co/Qwen/Qwen3-8B/raw/main/config.json) | MHA/GQA | L=36; kvh=8; hd=128 | 144.000 KiB | 18.00000 MiB |
| [Qwen3-4B](https://huggingface.co/Qwen/Qwen3-4B/raw/main/config.json) | MHA/GQA | L=36; kvh=8; hd=128 | 144.000 KiB | 18.00000 MiB |
| [Qwen3-1.7B](https://huggingface.co/Qwen/Qwen3-1.7B/raw/main/config.json) | MHA/GQA | L=28; kvh=8; hd=128 | 112.000 KiB | 14.00000 MiB |
| [Qwen3-0.6B](https://huggingface.co/Qwen/Qwen3-0.6B/raw/main/config.json) | MHA/GQA | L=28; kvh=8; hd=128 | 112.000 KiB | 14.00000 MiB |
| [Qwen2.5-72B](https://huggingface.co/Qwen/Qwen2.5-72B-Instruct/raw/main/config.json) | MHA/GQA | L=80; kvh=8; hd=128 | 320.000 KiB | 40.00000 MiB |
| [Qwen2.5-32B](https://huggingface.co/Qwen/Qwen2.5-32B-Instruct/raw/main/config.json) | MHA/GQA | L=64; kvh=8; hd=128 | 256.000 KiB | 32.00000 MiB |
| [Qwen2.5-14B](https://huggingface.co/Qwen/Qwen2.5-14B-Instruct/raw/main/config.json) | MHA/GQA | L=48; kvh=8; hd=128 | 192.000 KiB | 24.00000 MiB |
| [Qwen2.5-7B](https://huggingface.co/Qwen/Qwen2.5-7B-Instruct/raw/main/config.json) | MHA/GQA | L=28; kvh=4; hd=128 | 56.000 KiB | 7.00000 MiB |
| [Qwen2.5-Coder-32B](https://huggingface.co/Qwen/Qwen2.5-Coder-32B-Instruct/raw/main/config.json) | MHA/GQA | L=64; kvh=8; hd=128 | 256.000 KiB | 32.00000 MiB |

### MiniMax

| Model | 计算类型 | 关键配置 | BF16 / token | BF16 cache @ 128 tokens |
| --- | --- | --- | ---: | ---: |
| [MiniMax-M3.1-Flash](https://huggingface.co/MiniMaxAI/MiniMax-M3.1-Flash/blob/ce7f4df87d2e05262f5775f373dac4772f134041/config.json) | GQA+MSA Indexer | L=60; sparse=60; kvh=4; hd=128; idx=128 | 135.000 KiB | 16.87500 MiB |
| [MiniMax-M3](https://huggingface.co/MiniMaxAI/MiniMax-M3/blob/8f11016727d9e05be3ca12d45ce8ad88ccb2bafe/config.json) | GQA+MSA Indexer | L=60; full=3; sparse=57; kvh=4; hd=128; idx=128 | 134.250 KiB | 16.78125 MiB |
| [MiniMax-M2.7](https://huggingface.co/MiniMaxAI/MiniMax-M2.7/blob/0a6536713b0b03f3be97494e5cf8d22f668a3164/config.json) | MHA/GQA | L=62; kvh=8; hd=128 | 248.000 KiB | 31.00000 MiB |
| [MiniMax-M2.5](https://huggingface.co/MiniMaxAI/MiniMax-M2.5/blob/36f171c15db66576b4b40a4011eb77fe9ac770c2/config.json) | MHA/GQA | L=62; kvh=8; hd=128 | 248.000 KiB | 31.00000 MiB |
| [MiniMax-M2.1](https://huggingface.co/MiniMaxAI/MiniMax-M2.1/raw/main/config.json) | MHA/GQA | L=62; kvh=8; hd=128 | 248.000 KiB | 31.00000 MiB |
| [MiniMax-M2](https://huggingface.co/MiniMaxAI/MiniMax-M2/raw/main/config.json) | MHA/GQA | L=62; kvh=8; hd=128 | 248.000 KiB | 31.00000 MiB |

### Kimi

| Model | 计算类型 | 关键配置 | BF16 / token | BF16 cache @ 128 tokens |
| --- | --- | --- | ---: | ---: |
| [Kimi-K3.1-Pro](https://huggingface.co/moonshotai/Kimi-K3.1-Pro/blob/80aff651e9b2d2f5b9f70f92a0a7a77054418e16/config.json) | SFA+KDA | L=93; full=24; KDA=69; kv_rank=512; rope=64; idx=128 | 33.000 KiB | 4.12500 MiB |
| [Kimi-K3](https://huggingface.co/moonshotai/Kimi-K3/blob/c7945ea0e737dcaddd22c68ddb7639b1407c081c/config.json) | MLA+KDA | L=93; full=24; KDA=69; kv_rank=512; rope=64 | 27.000 KiB | 3.37500 MiB |
| [Kimi-K2.6](https://huggingface.co/moonshotai/Kimi-K2.6/raw/main/config.json) | MLA | L=61; kv_rank=512; rope=64 | 68.625 KiB | 8.57813 MiB |
| [Kimi-K2.5](https://huggingface.co/moonshotai/Kimi-K2.5/raw/main/config.json) | MLA | L=61; kv_rank=512; rope=64 | 68.625 KiB | 8.57813 MiB |

### Cohere

| Model | 计算类型 | 关键配置 | BF16 / token | BF16 cache @ 128 tokens |
| --- | --- | --- | ---: | ---: |
| [Cohere Command R v01](https://huggingface.co/CohereLabs/c4ai-command-r-v01/raw/main/config.json) | MHA/GQA | L=40; kvh=64; hd=128 | 1280.000 KiB | 160.00000 MiB |
| [Cohere Command R+](https://huggingface.co/CohereLabs/c4ai-command-r-plus/raw/main/config.json) | MHA/GQA | L=64; kvh=8; hd=128 | 256.000 KiB | 32.00000 MiB |
| [Cohere Command R7B 12-2024](https://huggingface.co/CohereLabs/c4ai-command-r7b-12-2024/raw/main/config.json) | Full+SWA GQA | L=32; full=8; SWA=24; kvh=8; hd=128; W=4096 | 128.000 KiB | 16.00000 MiB |
| [Cohere Command A 03-2025](https://huggingface.co/CohereLabs/c4ai-command-a-03-2025/raw/main/config.json) | Full+SWA GQA | L=64; full=16; SWA=48; kvh=8; hd=128; W=4096 | 256.000 KiB | 32.00000 MiB |
| [Cohere Command A Plus 05-2026](https://huggingface.co/CohereLabs/command-a-plus-05-2026-bf16/raw/main/config.json) | Full+SWA GQA | L=32; full=8; SWA=24; kvh=8; hd=128; W=4096 | 128.000 KiB | 16.00000 MiB |

### Gemma

| Model | 计算类型 | 关键配置 | BF16 / token | BF16 cache @ 128 tokens |
| --- | --- | --- | ---: | ---: |
| [Gemma 4 E2B](https://huggingface.co/google/gemma-4-E2B/raw/main/config.json) | Full+SWA GQA | L=35; full=3; SWA=12; kvh=1; hd=256; ghd=512; W=512 | 18.000 KiB | 2.25000 MiB |
| [Gemma 4 E4B](https://huggingface.co/google/gemma-4-E4B/raw/main/config.json) | Full+SWA GQA | L=42; full=4; SWA=20; kvh=2; hd=256; ghd=512; W=512 | 56.000 KiB | 7.00000 MiB |
| [Gemma 4 26B-A4B](https://huggingface.co/google/gemma-4-26B-A4B/raw/main/config.json) | Full+SWA GQA | L=30; full=5; SWA=25; kvh=8; gkvh=2; hd=256; ghd=512; W=1024 | 220.000 KiB | 27.50000 MiB |
| [Gemma 4 31B](https://huggingface.co/google/gemma-4-31B/raw/main/config.json) | Full+SWA GQA | L=60; full=10; SWA=50; kvh=16; gkvh=4; hd=256; ghd=512; W=1024 | 880.000 KiB | 110.00000 MiB |

### Llama

| Model | 计算类型 | 关键配置 | BF16 / token | BF16 cache @ 128 tokens |
| --- | --- | --- | ---: | ---: |
| [Llama 3.1 8B](https://huggingface.co/meta-llama/Llama-3.1-8B-Instruct/raw/main/config.json) | MHA/GQA | L=32; kvh=8; hd=128 | 128.000 KiB | 16.00000 MiB |
| [Llama 3.1 70B](https://huggingface.co/meta-llama/Llama-3.1-70B-Instruct/raw/main/config.json) | MHA/GQA | L=80; kvh=8; hd=128 | 320.000 KiB | 40.00000 MiB |
| [Llama 3.3 70B](https://huggingface.co/meta-llama/Llama-3.3-70B-Instruct/raw/main/config.json) | MHA/GQA | L=80; kvh=8; hd=128 | 320.000 KiB | 40.00000 MiB |

### MiMo

| Model | 计算类型 | 关键配置 | BF16 / token | BF16 cache @ 128 tokens |
| --- | --- | --- | ---: | ---: |
| [MiMo-V2.5](https://huggingface.co/XiaomiMiMo/MiMo-V2.5/raw/main/config.json) | Full+SWA GQA | L=48; full=9; SWA=39; kvh=4; hd=192; vhd=128; swa_kvh=8; swa_hd=192; swa_vhd=128; W=128 | 217.500 KiB | 27.18750 MiB |
| [MiMo-V2.5-Pro](https://huggingface.co/XiaomiMiMo/MiMo-V2.5-Pro/raw/main/config.json) | Full+SWA GQA | L=70; full=10; SWA=60; kvh=8; hd=192; vhd=128; swa_kvh=8; swa_hd=192; swa_vhd=128; W=128 | 350.000 KiB | 43.75000 MiB |

## 补充：混合模型固定状态与常见草稿规格

### 线性注意力固定状态（GDN / KDA，TP1 单序列）

下表按 BF16 卷积状态 + FP32 循环状态、关闭投机（`K = 0`）、单份检查点计算（`1 MB = 1,000,000 B`）；多检查点或开启投机时按实际份数与卷积槽数 `kernel - 1 + K` 叠加，TP / PCP 切分时按状态头分片数缩小。

| 模型 | 状态类型 | 线性层数 | 单层状态（MB/层） | 单序列总状态（MiB） |
| --- | --- | ---: | ---: | ---: |
| Qwen3.5-0.8B / 2B | GDN | 18 | 1.08544 | 18.63 |
| Qwen3.5-4B / 9B | GDN | 24 | 2.146304 | 49.12 |
| Qwen3.5 / 3.6-35B-A3B | GDN | 30 | 2.146304 | 61.41 |
| Qwen3.8-Flash-Next | GDN | 36 | 3.207168 | 110.11 |
| Qwen3.5-122B-A10B | GDN | 36 | 4.268032 | 146.53 |
| Qwen3.5-397B-A17B | GDN | 45 | 4.268032 | 183.16 |
| Qwen3.5 / 3.6 / 3.8-27B | GDN | 48 | 3.207168 | 146.81 |
| Qwen3.8-2.4T-A95B | GDN | 69 | 8.511488 | 560.09 |
| GLM-5.3-Flash | KDA | 34 | 4.34176 | 140.78 |
| Kimi-K3 / K3.1-Pro | KDA | 69 | 6.51264 | 428.55 |

> 注：上表「单序列总状态」仅汇总 GDN / KDA 层的卷积与循环状态；Qwen3.8-Flash-Next 的 PLE 卷积状态与 QSA 索引环形缓存、GLM-5.3-Flash 的 KPool 尾环（vLLM-Ascend 按 `4 + K` 槽、上游 vLLM 按 `next_power_of_2(4 + K)` 槽分配，`K = num_speculative_tokens`）均未计入该合计，需单独预留。

### 常见投机推理草稿模型规格

启用投机推理时，需按草稿自身的并行度、精度与滑窗额外计入草稿 KV Cache（PP 场景通常计入末 stage）。

| 目标模型 | 草稿方式 | 草稿结构 | 关键配置 |
| --- | --- | --- | --- |
| Qwen3-32B | [EAGLE3](https://huggingface.co/RedHatAI/Qwen3-32B-speculator.eagle3/blob/dc84fe7ff1db31efa824776f49c141fc8195eb47/config.json) | GQA | L=1; kvh=8; hd=128 |
| GLM-5.3-Flash | MTP / [DFlash2](https://huggingface.co/incoai/GLM-5.3-Flash-DFlash2/blob/6cc6c481eee930a5139619ed919f78726371adbc/config.json) | MLA / 滑窗 GQA | MTP: L=1 MLA；DFlash2: L=5; kvh=8; hd=128; W=2048 |
| DeepSeek-V4 (Flash / Pro) | MTP / [DSpark](https://github.com/vllm-project/vllm-ascend/blob/65e344f91eda8a08fc2a9a9fc4c1e694c5f8ffb5/vllm_ascend/models/deepseek_v4/dspark.py) | 共享 KV + SWA | 原版内置 1 层经典 MTP；Flash-0731 / Pro-0813 使用 DSpark（缺省 L=3，每层滑窗 128×512） |
| DeepSeek-V4.1-Flash | [DSpark](https://github.com/vllm-project/vllm-ascend/blob/main/vllm_ascend/models/deepseek_v41/dspark.py) | 共享 KV + SWA | 内置草稿为 3 层 DSpark（每层滑窗 128×512；vLLM 拒绝经典 MTP 配置） |
| Kimi-K3 | [DSpark](https://huggingface.co/Inferact/Kimi-K3-DSpark-Block5/blob/b6d39a923a1af9570a8990048305214282e3b7c1/config.json) | MLA | L=3; kv_rank=512; rope=64 |
| Kimi-K3.1-Pro | [DSpark](https://huggingface.co/Inferact/Kimi-K3.1-Pro-DSpark/blob/e4e6e6261e9f8b6d5f249f9627eb6b109d762d5f/config.json) | 滑窗 GQA | L=5; kvh=16; hd=64; W=2048 |
| MiniMax-M3 | [EAGLE3](https://huggingface.co/Inferact/MiniMax-M3-EAGLE3-GQA/blob/main/config.json) | GQA | L=1; kvh=4; hd=128 |
| MiniMax-M3.1-Flash | [DSpark](https://modelscope.cn/models/Eco-Tech/Minimax-M3.1-Flash-w8a8/resolve/master/dspark/config.json) | 滑窗 GQA | L=5; kvh=4; hd=128; W=4096 |

## 参考链接

- [KV Cache 容量计算器](https://memcache-cap-calculator.zjl-tool.workers.dev/)
- [vLLM 官方：DeepSeek V4 的缓存布局、统一 256-token 逻辑块与 BF16 算例](https://vllm.ai/blog/2026-04-24-deepseek-v4)
- [vLLM-Ascend：上下文并行（PCP / DCP）说明](https://docs.vllm.ai/projects/ascend/en/latest/user_guide/feature_guide/context_parallel.html)
- [vLLM-Ascend：KVPP 说明](https://docs.vllm.ai/projects/ascend/en/latest/user_guide/feature_guide/kvpp.html#overview)
- [vLLM-Ascend：流水线并行自定义分层](https://docs.vllm.ai/projects/ascend/en/latest/user_guide/feature_guide/pipeline_parallel.html#custom-partitioning)
- [vLLM-Ascend：DeepSeek-V4 的 `32/64/128` block-size 与 page-size 映射](https://github.com/vllm-project/vllm-ascend/blob/main/vllm_ascend/models/layer/attention/layer.py#L28-L45)
- [vLLM-Ascend RFC：DeepSeek-V4 使用 cache-group-specific block size](https://github.com/vllm-project/vllm-ascend/issues/9166)
- [DeepSeek-V4-Pro 官方配置](https://huggingface.co/deepseek-ai/DeepSeek-V4-Pro/blob/main/config.json) / [DeepSeek-V4-Flash 官方配置](https://huggingface.co/deepseek-ai/DeepSeek-V4-Flash/blob/main/config.json)
