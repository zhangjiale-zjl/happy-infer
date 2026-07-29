
## 主流模型 KV Cache 大小计算公式
### GQA/MHA
```sh
KV Cache per Token = num_layers × kv_heads × head_dim × 2 × dtype_size
```

| 参数         | 说明                         |
| ---------- | -------------------------- |
| num_layers | 模型层数                       |
| kv_heads   | kv 注意力头数（GQA 中通常少于 Q 头）    |
| head_dim   | 每个头的维度（通常为 64 或 128）       |
| 2          | K 和 V 两个矩阵                 |
| dtype_size | 数据类型字节数（BF16/FP16=2，FP8=1） |

### Full + Linear 混合注意力（以 Qwen3.5/3.6 为例）

Qwen3.5/3.6 只有 Full Attention 层产生随 token 数增长的 KV Cache；DeltaNet 层使用固定的 recurrent/conv state，不计入此处的 `KV Cache per Token`。

```text
full_attention_layers = 配置中 Full Attention 层的实际数量

KV Cache per Token = full_attention_layers × kv_heads × head_dim × 2 × dtype_size
```

只有当 Full Attention 严格按固定间隔出现时，才可用 `num_layers / full_attention_interval`；优先读取配置中的实际层类型/层数。Qwen 的 linear-attention recurrent/conv state 是按序列分配的固定运行时状态，不应摊进普通 token-linear KV；需要容量规划时应单列。

### Full + Sliding Window 混合注意力

设序列长度为 `T`，Full Attention 与 Sliding Window Attention 的 K/V 宽度允许不同：

```text
full_kv_bytes = T × full_layers × (full_k_dim + full_v_dim) × dtype_size

sliding_kv_bytes = min(T, sliding_window)
                 × sliding_layers
                 × (sliding_k_dim + sliding_v_dim)
                 × dtype_size

total_bytes = full_kv_bytes + sliding_kv_bytes
```

因此序列超过 `sliding_window` 后，SWA 部分不再随 token 数线性增长。Gemma 4、MiMo-V2.5 和部分 Cohere 模型属于这一类。

### MLA（以 DeepSeek 为例）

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

> DeepSeek-V3.2 的 61 层均保存 Indexer key；GLM-5/5.1 的 78 层均保存；GLM-5.2 只有 21 层保存完整 Indexer key，另 57 层复用共享表示。旧公式把 GLM-5.2 也按 78 个完整 Indexer 层计算会高估。

### Kimi KDA / MLA 混合注意力

Kimi-K3 的 24 个 MLA 层产生随 token 增长的可复用 KV；69 个 KDA 层主要使用固定的卷积与 recurrent state。应把两部分分开：

```text
reusable_mla_bytes = T × mla_layers × (kv_lora_rank + qk_rope_head_dim) × dtype_size

active_state_bytes = kda_conv_state_bytes + kda_recurrent_state_bytes

total_active_memory = reusable_mla_bytes + active_state_bytes
```

`active_state_bytes` 按活跃序列分配，不能当成普通 KV block，也不能用“每 token 平均值”外推到任意上下文长度。

### MiniMax MSA 稀疏注意力

MiniMax-M3 的所有注意力层都保存常规 GQA K/V，稀疏层还会额外保存 key-only Indexer：

```text
KV bytes per token
  = num_layers × 2 × kv_heads × head_dim × kv_dtype_size

Indexer bytes per token
  = sparse_layers × index_head_dim × indexer_dtype_size

total bytes per token = KV bytes per token + Indexer bytes per token
```

Indexer 不是 K/V 的替代项；漏掉它会低估 M3，错误地把它再乘以 2 则会高估。

**DeepSeek-V4（混合压缩注意力）**

DeepSeek-V4 不能沿用 V3.2 的 `(kv_lora_rank + qk_rope_head_dim + index_head_dim)` 逐 token 公式。V4 将 K/V 合并为一个 `head_dim = 512` 的共享缓存向量，并混合使用：

- `c4a`：每 4 个原生 token 产生一个压缩条目，同时缓存一个 `index_head_dim = 128` 的 Indexer 条目；
- `c128a`：每 128 个原生 token 产生一个压缩条目，不使用 Indexer；
- 所有层均保留最近 `sliding_window = 128` 个未压缩共享 KV 条目；
- vLLM 官方实现使用 `block_size = 256` 个原生 token 作为统一逻辑块。因此一个 `c4a` 块含 64 个压缩条目，一个 `c128a` 块含 2 个压缩条目。

设 `D = 512`、`D_idx = 128`、`s = dtype_size`、`B = 256`，则每层每个新增逻辑块为：

```text
c4a_block_per_layer
  = (B / 4) × (D + D_idx) × s

c128a_block_per_layer
  = (B / 128) × D × s

KV block growth per rank
  = n_c4a × c4a_block_per_layer
  + n_c128a × c128a_block_per_layer
```

BF16 下：

```text
c4a_block_per_layer   = 64 × (512 + 128) × 2 = 80 KiB
c128a_block_per_layer =  2 × 512 × 2         =  2 KiB

DeepSeek-V4-Pro:
  30 × 80 KiB + 31 × 2 KiB = 2,462 KiB = 2.404 MiB / logical block / rank

DeepSeek-V4-Flash:
  21 × 80 KiB + 20 × 2 KiB = 1,720 KiB = 1.680 MiB / logical block / rank
```

上式是随上下文增长的块大小。长度达到 128 后，每个活跃序列还需保留固定的短滑窗工作集：

```text
SWA working set per sequence per rank
  = num_layers × 128 × 512 × 2

DeepSeek-V4-Pro   = 61 × 128 × 512 × 2 = 7.625 MiB
DeepSeek-V4-Flash = 43 × 128 × 512 × 2 = 5.375 MiB
```

用 1,048,576-token 上下文交叉校验：V4-Pro 为 `7.625 MiB + 4096 × 2.404296875 MiB = 9.625 GiB`，与 vLLM 官方给出的约 `9.62 GiB` 一致；V4-Flash 按同一官方方法为约 `6.724 GiB`。

> **口径说明**：以上使用 vLLM 官方附录的 BF16 理论口径。官方推荐部署通常对主注意力缓存使用 FP8、对 Indexer 缓存使用 FP4，因此实际缓存会更小；运行时的量化 scale、对齐填充和 compressor rolling state 不计入表中的理论 `kv_block_size`。DeepSeek-V4 的共享 KV 和 Indexer 缓存不按 TP 切分，因此这里的值是每个 rank 的完整副本。

参考：

- [vLLM 官方：DeepSeek V4 的缓存布局、统一 256-token 逻辑块与 BF16 算例](https://vllm.ai/blog/2026-04-24-deepseek-v4)
- [DeepSeek-V4-Pro 官方配置](https://huggingface.co/deepseek-ai/DeepSeek-V4-Pro/blob/main/config.json) / [DeepSeek-V4-Flash 官方配置](https://huggingface.co/deepseek-ai/DeepSeek-V4-Flash/blob/main/config.json)

## 不同并行策略对 KV Cache 大小的影响（以 page_first 为例）

下表讨论的是**每个 rank 实际常驻的 KV 负载**。设 `C_token` 为未切分模型每 token 的缓存字节数，`B` 为该 rank 负责的 token 数。

| 并行策略 | 缓存切分口径 | 每 rank KV Cache | 关键限制 |
| --- | --- | --- | --- |
| **TP（GQA/MHA）** | 按 KV 头切分 | `C_token × B / kv_shards` | 常见 `kv_shards = min(TP, kv_heads)`，且要求可整除；`TP > kv_heads` 时 KV 头会复制，不能继续除以 TP |
| **TP（MLA/Indexer）** | 共享压缩向量通常不切 | `C_token × B` | DeepSeek/GLM 的共享 MLA KV 与 Indexer 通常在 TP ranks 间复制 |
| **DP** | 每个副本处理不同请求 | 同一 local batch 下为 `C_token × B` | 只有在固定 global workload 被均匀拆给 DP ranks 时，单 rank 才近似缩小为 `1 / DP` |
| **PP** | 按层切分 | `B × Σ(本 stage 各层 C_layer)` | 仅当各 stage 的 KV 层宽和层数完全均衡时才近似 `C_token × B / PP` |
| **SP** | 通常切激活，不切推理持久 KV | 通常仍为 `C_token × B` | 训练 SP 不能直接套用到推理 KV；是否切 KV 取决于后端实现 |
| **CP** | 按上下文 token 切分 | 理想情况下约 `C_token × B / CP` | 还需考虑边界重叠、元数据、通信缓冲与后端是否真正分片持久 KV |

> 本文后面的 KVCache.AI 对照表给出**未分片的完整逻辑缓存**，不是任意 TP/PP 配置下的 `per_rank`。换算到每 rank 时必须根据实际后端的 KV 头复制、层切分和上下文切分方式处理。DeepSeek-V4 的官方共享 KV/Indexer 布局在 TP ranks 间复制，其 256-token 逻辑块可直接视为 per-rank 增量。

## KVCache.AI 模型对照表（BF16，128 tokens，1 sequence）

以下 53 个条目逐一按 [KVCache.AI KV Cache Size Calculator](https://kvcache.ai/tools/kv-cache-size-calculator/) 当前记录重算。统一输入为 `tokens = 128`、`sequences = 1`、KV/Indexer 精度为 BF16/FP16；结果是**未做 TP/PP/CP 分片的完整逻辑缓存**。Draft/MTP cache 不计；Qwen 可选 linear-attention state 不计；Kimi-K3 行则按计算器默认包含固定 KDA active state。

缩写：`L`=总层数，`full`=Full Attention 层，`SWA`=Sliding Window Attention 层，`linear`=线性注意力层，`kvh`=KV 头数，`hd`=head dimension，`kv_rank`=MLA KV rank，`rope`=RoPE 维度，`idx`=Indexer 维度，`W`=滑窗大小。

> 对 Full + SWA 和 DeepSeek-V4 模型，表中的“平均每 token”仅是 `T = 128` 时的总量除以 128；超过窗口后 SWA 部分封顶，不能按该平均值线性外推。对 Kimi-K3，固定 KDA state 占主导，也同样不能用总平均值外推。

### Cohere

| Model                                                                                                               | 计算类型         | 关键配置                                         | BF16 / token | BF16 cache @ 128 tokens |
| ------------------------------------------------------------------------------------------------------------------- | ------------ | -------------------------------------------- | -----------: | ----------------------: |
| [Cohere Command R v01](https://huggingface.co/CohereLabs/c4ai-command-r-v01/raw/main/config.json)                   | MHA/GQA      | L=40; kvh=64; hd=128                         | 1280.000 KiB |           160.00000 MiB |
| [Cohere Command R+](https://huggingface.co/CohereLabs/c4ai-command-r-plus/raw/main/config.json)                     | MHA/GQA      | L=64; kvh=8; hd=128                          |  256.000 KiB |            32.00000 MiB |
| [Cohere Command R7B 12-2024](https://huggingface.co/CohereLabs/c4ai-command-r7b-12-2024/raw/main/config.json)       | Full+SWA GQA | L=32; full=8; SWA=24; kvh=8; hd=128; W=4096  |  128.000 KiB |            16.00000 MiB |
| [Cohere Command A 03-2025](https://huggingface.co/CohereLabs/c4ai-command-a-03-2025/raw/main/config.json)           | Full+SWA GQA | L=64; full=16; SWA=48; kvh=8; hd=128; W=4096 |  256.000 KiB |            32.00000 MiB |
| [Cohere Command A Plus 05-2026](https://huggingface.co/CohereLabs/command-a-plus-05-2026-bf16/raw/main/config.json) | Full+SWA GQA | L=32; full=8; SWA=24; kvh=8; hd=128; W=4096  |  128.000 KiB |            16.00000 MiB |

### DeepSeek

| Model                                                                                          | 计算类型        | 关键配置                                                     | BF16 / token | BF16 cache @ 128 tokens |
| ---------------------------------------------------------------------------------------------- | ----------- | -------------------------------------------------------- | -----------: | ----------------------: |
| [DeepSeek V4 Pro](https://huggingface.co/deepseek-ai/DeepSeek-V4-Pro/raw/main/config.json)     | V4 hybrid   | L=61; c4a=30; c128a=31; hd=512; idx=128; W=128           |   70.617 KiB |             8.82715 MiB |
| [DeepSeek V4 Flash](https://huggingface.co/deepseek-ai/DeepSeek-V4-Flash/raw/main/config.json) | V4 hybrid   | L=43; c4a=21; c128a=20; ratio0=2; hd=512; idx=128; W=128 |   49.719 KiB |             6.21484 MiB |
| [DeepSeek V3.2](https://huggingface.co/deepseek-ai/DeepSeek-V3.2/raw/main/config.json)         | MLA+Indexer | L=61; kv_rank=512; rope=64; idx=128                      |   83.875 KiB |            10.48438 MiB |
| [DeepSeek V3](https://huggingface.co/deepseek-ai/DeepSeek-V3/raw/main/config.json)             | MLA         | L=61; kv_rank=512; rope=64                               |   68.625 KiB |             8.57813 MiB |
| [DeepSeek R1](https://huggingface.co/deepseek-ai/DeepSeek-R1/raw/main/config.json)             | MLA         | L=61; kv_rank=512; rope=64                               |   68.625 KiB |             8.57813 MiB |

### GLM

| Model | 计算类型 | 关键配置 | BF16 / token | BF16 cache @ 128 tokens |
| --- | --- | --- | ---: | ---: |
| [GLM-5](https://huggingface.co/zai-org/GLM-5/raw/main/config.json) | MLA+Indexer | L=78; kv_rank=512; rope=64; idx=128 | 107.250 KiB | 13.40625 MiB |
| [GLM-5.1](https://huggingface.co/zai-org/GLM-5.1/raw/main/config.json) | MLA+Indexer | L=78; kv_rank=512; rope=64; idx=128 | 107.250 KiB | 13.40625 MiB |
| [GLM-5.2](https://huggingface.co/zai-org/GLM-5.2/raw/main/config.json) | MLA+Indexer | L=78; kv_rank=512; rope=64; idx=128; idx_full=21; idx_shared=57 | 93.000 KiB | 11.62500 MiB |

### Gemma

| Model | 计算类型 | 关键配置 | BF16 / token | BF16 cache @ 128 tokens |
| --- | --- | --- | ---: | ---: |
| [Gemma 4 E2B](https://huggingface.co/google/gemma-4-E2B/raw/main/config.json) | Full+SWA GQA | L=35; full=3; SWA=12; kvh=1; hd=256; ghd=512; W=512 | 18.000 KiB | 2.25000 MiB |
| [Gemma 4 E4B](https://huggingface.co/google/gemma-4-E4B/raw/main/config.json) | Full+SWA GQA | L=42; full=4; SWA=20; kvh=2; hd=256; ghd=512; W=512 | 56.000 KiB | 7.00000 MiB |
| [Gemma 4 26B-A4B](https://huggingface.co/google/gemma-4-26B-A4B/raw/main/config.json) | Full+SWA GQA | L=30; full=5; SWA=25; kvh=8; gkvh=2; hd=256; ghd=512; W=1024 | 220.000 KiB | 27.50000 MiB |
| [Gemma 4 31B](https://huggingface.co/google/gemma-4-31B/raw/main/config.json) | Full+SWA GQA | L=60; full=10; SWA=50; kvh=16; gkvh=4; hd=256; ghd=512; W=1024 | 880.000 KiB | 110.00000 MiB |

### Kimi

| Model | 计算类型 | 关键配置 | BF16 / token | BF16 cache @ 128 tokens |
| --- | --- | --- | ---: | ---: |
| [Kimi K3](https://huggingface.co/moonshotai/Kimi-K3/blob/main/config.json) | MLA+KDA | L=93; full=24; KDA=69; kv_rank=512; rope=64; kda_h=96; kda_hd=128; kda_conv=4 | 27.000 KiB（仅 MLA） | 431.930 MiB（含 428.555 MiB KDA state） |
| [Kimi K2.5](https://huggingface.co/moonshotai/Kimi-K2.5/raw/main/config.json) | MLA | L=61; kv_rank=512; rope=64 | 68.625 KiB | 8.57813 MiB |
| [Kimi K2.6](https://huggingface.co/moonshotai/Kimi-K2.6/raw/main/config.json) | MLA | L=61; kv_rank=512; rope=64 | 68.625 KiB | 8.57813 MiB |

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

### MiniMax

| Model | 计算类型 | 关键配置 | BF16 / token | BF16 cache @ 128 tokens |
| --- | --- | --- | ---: | ---: |
| [MiniMax M2](https://huggingface.co/MiniMaxAI/MiniMax-M2/raw/main/config.json) | MHA/GQA | L=62; kvh=8; hd=128 | 248.000 KiB | 31.00000 MiB |
| [MiniMax M2.1](https://huggingface.co/MiniMaxAI/MiniMax-M2.1/raw/main/config.json) | MHA/GQA | L=62; kvh=8; hd=128 | 248.000 KiB | 31.00000 MiB |
| [MiniMax M2.5](https://huggingface.co/MiniMaxAI/MiniMax-M2.5/raw/main/config.json) | MHA/GQA | L=62; kvh=8; hd=128 | 248.000 KiB | 31.00000 MiB |
| [MiniMax M2.7](https://huggingface.co/MiniMaxAI/MiniMax-M2.7/raw/main/config.json) | MHA/GQA | L=62; kvh=8; hd=128 | 248.000 KiB | 31.00000 MiB |
| [MiniMax M3](https://huggingface.co/MiniMaxAI/MiniMax-M3/raw/main/config.json) | GQA+MSA Indexer | L=60; full=3; sparse=57; kvh=4; hd=128; idx=128; idx_h=4 | 134.250 KiB | 16.78125 MiB |

### Qwen

| Model                                                                                            | 计算类型        | 关键配置                                    | BF16 / token | BF16 cache @ 128 tokens |
| ------------------------------------------------------------------------------------------------ | ----------- | --------------------------------------- | -----------: | ----------------------: |
| [Qwen3.6-27B](https://huggingface.co/Qwen/Qwen3.6-27B/raw/main/config.json)                      | Full+Linear | L=64; full=16; linear=48; kvh=4; hd=256 |   64.000 KiB |             8.00000 MiB |
| [Qwen3.6-35B-A3B](https://huggingface.co/Qwen/Qwen3.6-35B-A3B/raw/main/config.json)              | Full+Linear | L=40; full=10; linear=30; kvh=2; hd=256 |   20.000 KiB |             2.50000 MiB |
| [Qwen3.5-397B-A17B](https://huggingface.co/Qwen/Qwen3.5-397B-A17B/raw/main/config.json)          | Full+Linear | L=60; full=15; linear=45; kvh=2; hd=256 |   30.000 KiB |             3.75000 MiB |
| [Qwen3.5-122B-A10B](https://huggingface.co/Qwen/Qwen3.5-122B-A10B/raw/main/config.json)          | Full+Linear | L=48; full=12; linear=36; kvh=2; hd=256 |   24.000 KiB |             3.00000 MiB |
| [Qwen3.5-35B-A3B](https://huggingface.co/Qwen/Qwen3.5-35B-A3B/raw/main/config.json)              | Full+Linear | L=40; full=10; linear=30; kvh=2; hd=256 |   20.000 KiB |             2.50000 MiB |
| [Qwen3.5-27B](https://huggingface.co/Qwen/Qwen3.5-27B/raw/main/config.json)                      | Full+Linear | L=64; full=16; linear=48; kvh=4; hd=256 |   64.000 KiB |             8.00000 MiB |
| [Qwen3.5-9B](https://huggingface.co/Qwen/Qwen3.5-9B/raw/main/config.json)                        | Full+Linear | L=32; full=8; linear=24; kvh=4; hd=256  |   32.000 KiB |             4.00000 MiB |
| [Qwen3.5-4B](https://huggingface.co/Qwen/Qwen3.5-4B/raw/main/config.json)                        | Full+Linear | L=32; full=8; linear=24; kvh=4; hd=256  |   32.000 KiB |             4.00000 MiB |
| [Qwen3.5-2B](https://huggingface.co/Qwen/Qwen3.5-2B/raw/main/config.json)                        | Full+Linear | L=24; full=6; linear=18; kvh=2; hd=256  |   12.000 KiB |             1.50000 MiB |
| [Qwen3.5-0.8B](https://huggingface.co/Qwen/Qwen3.5-0.8B/raw/main/config.json)                    | Full+Linear | L=24; full=6; linear=18; kvh=2; hd=256  |   12.000 KiB |             1.50000 MiB |
| [Qwen3-235B-A22B](https://huggingface.co/Qwen/Qwen3-235B-A22B/raw/main/config.json)              | MHA/GQA     | L=94; kvh=4; hd=128                     |  188.000 KiB |            23.50000 MiB |
| [Qwen3-32B](https://huggingface.co/Qwen/Qwen3-32B/raw/main/config.json)                          | MHA/GQA     | L=64; kvh=8; hd=128                     |  256.000 KiB |            32.00000 MiB |
| [Qwen3-30B-A3B](https://huggingface.co/Qwen/Qwen3-30B-A3B/raw/main/config.json)                  | MHA/GQA     | L=48; kvh=4; hd=128                     |   96.000 KiB |            12.00000 MiB |
| [Qwen3-14B](https://huggingface.co/Qwen/Qwen3-14B/raw/main/config.json)                          | MHA/GQA     | L=40; kvh=8; hd=128                     |  160.000 KiB |            20.00000 MiB |
| [Qwen3-8B](https://huggingface.co/Qwen/Qwen3-8B/raw/main/config.json)                            | MHA/GQA     | L=36; kvh=8; hd=128                     |  144.000 KiB |            18.00000 MiB |
| [Qwen3-4B](https://huggingface.co/Qwen/Qwen3-4B/raw/main/config.json)                            | MHA/GQA     | L=36; kvh=8; hd=128                     |  144.000 KiB |            18.00000 MiB |
| [Qwen3-1.7B](https://huggingface.co/Qwen/Qwen3-1.7B/raw/main/config.json)                        | MHA/GQA     | L=28; kvh=8; hd=128                     |  112.000 KiB |            14.00000 MiB |
| [Qwen3-0.6B](https://huggingface.co/Qwen/Qwen3-0.6B/raw/main/config.json)                        | MHA/GQA     | L=28; kvh=8; hd=128                     |  112.000 KiB |            14.00000 MiB |
| [Qwen2.5-72B](https://huggingface.co/Qwen/Qwen2.5-72B-Instruct/raw/main/config.json)             | MHA/GQA     | L=80; kvh=8; hd=128                     |  320.000 KiB |            40.00000 MiB |
| [Qwen2.5-32B](https://huggingface.co/Qwen/Qwen2.5-32B-Instruct/raw/main/config.json)             | MHA/GQA     | L=64; kvh=8; hd=128                     |  256.000 KiB |            32.00000 MiB |
| [Qwen2.5-14B](https://huggingface.co/Qwen/Qwen2.5-14B-Instruct/raw/main/config.json)             | MHA/GQA     | L=48; kvh=8; hd=128                     |  192.000 KiB |            24.00000 MiB |
| [Qwen2.5-7B](https://huggingface.co/Qwen/Qwen2.5-7B-Instruct/raw/main/config.json)               | MHA/GQA     | L=28; kvh=4; hd=128                     |   56.000 KiB |             7.00000 MiB |
| [Qwen2.5-Coder-32B](https://huggingface.co/Qwen/Qwen2.5-Coder-32B-Instruct/raw/main/config.json) | MHA/GQA     | L=64; kvh=8; hd=128                     |  256.000 KiB |            32.00000 MiB |

> 对于 Full+SWA 模型，128-token 结果只代表该序列长度；当序列超过滑窗后，SWA 部分按 `min(tokens, sliding_window)` 封顶，不能继续用该行的平均 `/ token` 值线性外推。
