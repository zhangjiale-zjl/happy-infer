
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

### 混合注意力（以 Qwen3.5 为例）

Qwen3.5 只有 Full Attention 层产生随 token 数增长的 KV Cache；DeltaNet 层使用固定的 recurrent/conv state，不计入此处的 `KV Cache per Token`。

```text
full_attention_layers = num_layers / full_attention_interval

KV Cache per Token = full_attention_layers × kv_heads × head_dim × 2 × dtype_size
```

### MLA（以 DeepSeek 为例）

**标准 MLA（DeepSeek-V2 / V3 / V3.1 / R1）**  
```text
KV Cache per Token = num_layers × (kv_lora_rank + qk_rope_head_dim) × dtype_size
```

**DeepSeek-V3.2 及之后（引入 Indexer / DSA）**  
```text
KV Cache per Token = num_layers × (kv_lora_rank + qk_rope_head_dim + index_head_dim) × dtype_size
```

| 参数               | 说明                                            |
| ---------------- | --------------------------------------------- |
| num_layers       | 模型层数（DeepSeek 系列均为 61）                        |
| kv_lora_rank     | MLA 中压缩后的 KV 潜在维度（DeepSeek 系列为 512）           |
| qk_rope_head_dim | 解耦 RoPE 的维度（DeepSeek 系列为 64）                  |
| index_head_dim   | **DeepSeek-V3.2 新增**：Indexer 模块的隐层维度（通常为 128） |
| dtype_size       | 数据类型字节数（BF16/FP16=2，FP8=1）                    |

> **说明**：Indexer 是 DeepSeek 稀疏注意力（DSA）的核心组件，用于快速筛选重要 token，需要独立的键缓存，因此额外占用 `indexer_hidden_size` 维度的存储空间。

## 不同并行策略对 KVCache 大小的影响（以page_first为例）

| 并行策略                       | 注意力机制类型   | 切分方式           | KV Cache 大小（每卡）    | 典型通信                    | 主要用途                                         |
| -------------------------- | --------- | -------------- | ------------------ | ----------------------- | -------------------------------------------- |
| **TP (Tensor Parallel)**   | GQA / MHA | 按 KV 头/隐向量维度切分 | `C_token × B / TP` | All-Reduce (前向/反向)      | 减少单卡参数和激活内存，加速计算，适合单节点多卡                     |
| **TP (Tensor Parallel)**   | MLA       | 不切分（完整副本）      | `C_token × B`      | All-Reduce              | MLA 本身已压缩 KV，无需切分；TP 仍用于 MLP 部分              |
| **DP (Data Parallel)**     | -         | 不切分（完整副本）      | `C_token × B`      | 梯度 All-Reduce           | 增加吞吐量，处理更大 batch size，每个 GPU 处理不同数据          |
| **PP (Pipeline Parallel)** | -         | 按层切分           | `C_token × B / PP` | 点对点 Send/Recv（激活传递）     | 解决单卡放不下整个模型（超大模型），减少参数内存，但引入流水线气泡            |
| **SP (Sequence Parallel)** | -         | 按序列维度切分（配合 TP） | `C_token × B / SP` | All-Reduce 或 All-to-All | 减少激活内存（LayerNorm/Dropout），配合 TP 训练大模型，改善内存瓶颈 |
| **CP (Context Parallel)**  | -         | 按连续序列块切分       | `C_token × B / CP` | 点对点环形通信（Send/Recv）      | 处理超长序列（如百万 token），降低 KV Cache 显存，减少预填充首字延迟   |

> **说明**：
> - `C_token` 单个 token 在推理或训练时需要存储的 Key（K）和 Value（V）数据所占用的显存字节数。
> 	
> - `B` 代表未切分时设备需要处理的总 token 数量。
>     
> - `TP`/`PP`/`SP`/`CP` 分别表示对应的并行度大小。
>     
> - 对于 **MLA**，因其采用低秩 K/V 压缩且跨头共享，通常不在 KV 维度做张量并行，故每卡仍存完整 KV Cache（但绝对值已很小）。


## 常见模型 KV Cache 大小（page_first，block_size = 128）

| Model                     | 架构     | (kv_lora_rank,qk_rope_head_dim,index_head_dim) | num_layers | full_attention_interval | kv_heads | head_dim | dtype | TP  | kv_block_size/per_ rank |
| ------------------------- | ------ | ---------------------------------------------- | ---------- | ----------------------- | -------- | -------- | ----- | --- | ----------------------- |
| DeepSeek-V4-pro           | MLA    | (512，64，128)                                   | 61         | -                       | -        | -        | BF16  | -   | 10.484 MB               |
| DeepSeek-V4-Flash         | MLA    | (512，64，128)                                   | 61         | -                       | -        | -        | BF16  | -   | 10.484 MB               |
| **DeepSeek-V3.2**         | MLA    | (512，64，128)                                   | 61         | -                       | -        | -        | BF16  | -   | 10.484 MB               |
| **DeepSeek-V3.1**         | MLA    | (512，64，/)                                     | 61         | -                       | -        | -        | BF16  | -   | 8.578 MB                |
| **DeepSeek-V3**           | MLA    | (512，64，/)                                     | 61         | -                       | -        | -        | BF16  | -   | 8.578 MB                |
| **DeepSeek-R1**           | MLA    | (512，64，/)                                     | 61         | -                       | -        | -        | BF16  | -   | 8.578 MB                |
| **DeepSeek-V2-Lite-Chat** | MLA    | (512，64，/)                                     | 27         | -                       | -        | -        | BF16  | -   | 3.797 MB                |
| **Kimi-K2.5**             | MLA    | (512，64，/)                                     | 61         | -                       | -        | -        | BF16  | 16  | 8.578 MB                |
| **GLM-5.1**               | MLA    | (512，64，128)                                   | 78         | -                       | -        | -        | BF16  | 8   | 13.406 MB               |
| **GLM-4.7**               | GQA    | -                                              | 92         | -                       | 8        | 128      | BF16  | 8   | 5.750 MB                |
| **Qwen3-32B-W8A8**        | GQA    | -                                              | 64         | -                       | 8        | 128      | BF16  | 4   | 8.000 MB                |
| **Qwen3.5-397B-A17B**     | Hybrid | -                                              | 60         | 4                       | 2        | 256      | BF16  | 8   | 1.875 MiB               |
| **MiniMax-M2.5**          | GQA    | -                                              | 62         | -                       | 8        | 128      | BF16  | 16  | 3.875 MB                |
> **说明**：
> - '-'：表示该参数对`kv_block_size`无影响
> - '/'：表示当前模型没有此参数
