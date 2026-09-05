# Prefix Cache 复用间隔数据集生成

这个目录用于生成 prefix-cache / KV Cache 复用间隔 benchmark 数据集。它适合用来压测推理服务在 Agent 多轮上下文场景下的前缀复用、TTFT、分层缓存命中和 SSD 回读表现。

## 文件

- `prefix_cache_generation.py`：数据集生成脚本。
- `推理Agent场景Benchmark数据集说明.md`：复用间隔和 benchmark 场景说明。

## 依赖

脚本只依赖 Transformers。用户只需通过 `--tokenizer-dir` 指定模型或 tokenizer 目录，不需要了解或指定模型类型、tokenizer class 或底层 backend。

脚本首先让 `AutoTokenizer` 根据目录配置自动选择实现；若当前 Transformers 版本尚未识别新配置，则自动使用通用 fast tokenizer backend 加载目录中的 `tokenizer.json`；最后为旧模型保留 slow tokenizer 支持。整个选择过程对用户透明。

## 基本用法

默认生成 ABCCBA 折返复用序列，适合在一批请求中混合不同复用距离：

```bash
python prefix_cache_generation/prefix_cache_generation.py \
  --tokenizer-dir /models/MiniMax-M2.5-w8a8-QuaRot/ \
  --num_prompts 192 \
  --tokens 64000 \
  --num_diff_prefix 16 \
  --fraction 95
```

生成 ABCABC 顺序复用序列时增加 `--seq`：

```bash
python prefix_cache_generation/prefix_cache_generation.py \
  --tokenizer-dir /models/MiniMax-M2.5-w8a8-QuaRot/ \
  --num_prompts 192 \
  --tokens 64000 \
  --num_diff_prefix 16 \
  --fraction 95 \
  --seq
```

生成 vLLM bench 可直接读取的 `prompt` 字段时增加 `--gen_type vllm_bench`：

```bash
python prefix_cache_generation/prefix_cache_generation.py \
  --tokenizer-dir /models/MiniMax-M2.5-w8a8-QuaRot/ \
  --num_prompts 192 \
  --tokens 64000 \
  --num_diff_prefix 16 \
  --fraction 95 \
  --gen_type vllm_bench
```

## 输出目录

输出会按模型名多包一层目录：

```text
<model-name>/<tokens>_<seed>_dataset_np<num_diff_prefix>_prompts<num_prompts>/
<model-name>/<tokens>_<seed>_dataset_np<num_diff_prefix>_prompts<num_prompts>_sequential/
```

以上面 MiniMax 示例为例，默认会生成：

```text
MiniMax-M2.5-w8a8-QuaRot/64000_202508167_dataset_np16_prompts192/
  64000_202508167_bs1_95_prefix.jsonl
  64000_202508167_bs192_95_prefix.jsonl
```

目录名各部分含义：

- `MiniMax-M2.5-w8a8-QuaRot`：`--tokenizer-dir` 末级目录名，也就是模型名。
- `64000`：`--tokens`，每条请求的目标输入 token 长度。
- `202508167`：`--seed`，随机种子。
- `dataset`：数据集目录固定标识。
- `np16`：`--num_diff_prefix 16`，不同可复用前缀数量。
- `prompts192`：`--num_prompts 192`，实际压测请求数。
- `_sequential`：只有指定 `--seq` / `--sequential` 时才追加，表示 ABCABC 顺序复用；默认没有该后缀，表示 ABCCBA 折返复用。

文件名各部分含义：

- `64000`：同 `--tokens`。
- `202508167`：同 `--seed`。
- `bs1`：前缀集合文件，固定 1 条前缀一个 batch 标识，不用于表示压测请求总数。
- `bs192`：实际压测数据文件，`192 = num_prompts`。
- `95`：`--fraction 95`，可复用前缀占比。
- `prefix`：前缀复用数据集固定标识。
- `_vllm_bench`：只有指定 `--gen_type vllm_bench` 时才追加，表示 JSONL 字段为 `prompt`。

目录内包含两份 JSONL：

- `*_bs1_*_prefix.jsonl`：可复用前缀集合。
- `*_bs<N>_*_prefix.jsonl`：实际压测请求数据，`N = num_prompts`。`--gen_type vllm_bench` 会生成 `*_prefix_vllm_bench.jsonl`。

## 常用参数

- `--tokens`：每条请求的目标 token 长度。
- `--fraction`：可复用前缀占比，例如 `95` 表示 95% token 是共享前缀。
- `--num_diff_prefix`：不同可复用前缀数量，也就是主要复用间隔控制项。
- `--num_prompts`：实际生成的数据行数，也就是压测请求数。
- `--group_size`：每个前缀组内的请求数量，默认 `1`，一般不用改。
- `--workers`：生成数据行的线程数，默认 `min(32, CPU 核数)`。
- `--gen_type`：输出 JSONL 字段格式，默认 `ais_bench`；`vllm_bench` 输出 `{"prompt": "..."}`。
- `--seq` / `--sequential`：切换为 ABCABC 顺序复用；默认是 ABCCBA 折返复用。

生成过程中会打印中文 step、进度条、`token/s`、`prefix/s` 和 `row/s`，方便确认脚本没有卡住。日志里的 `suffix_marker_len` 是脚本用于区分同一前缀组内不同请求的标记 token 数，不是模型量化 bit 数。

## AISBench 使用示例

```bash
ais_bench \
  --models vllm_api_stream_chat \
  --custom-dataset-path <model-name>/<dataset-dir>/<tokens>_<seed>_bs<N>_<fraction>_prefix.jsonl \
  --mode perf \
  --debug
```

## vLLM bench 使用示例

生成 vLLM bench 格式数据：

```bash
python prefix_cache_generation/prefix_cache_generation.py \
  --tokenizer-dir /models/MiniMax-M2.5-w8a8-QuaRot/ \
  --num_prompts 192 \
  --tokens 64000 \
  --num_diff_prefix 16 \
  --fraction 95 \
  --gen_type vllm_bench
```

压测时使用带 `_vllm_bench` 后缀的文件：

```bash
vllm bench serve \
  --backend openai \
  --model <model_path_or_model_id> \
  --host 127.0.0.1 \
  --port 8000 \
  --endpoint /v1/completions \
  --dataset-name custom \
  --dataset-path <model-name>/<dataset-dir>/<tokens>_<seed>_bs<N>_<fraction>_prefix_vllm_bench.jsonl \
  --num-prompts <N> \
  --request-rate inf \
  --max-concurrency 64 \
  --custom-output-len 1 \
  --skip-chat-template \
  --disable-shuffle \
  --save-result \
  --save-detailed
```

`--disable-shuffle` 用来保持脚本生成的复用顺序；`--skip-chat-template` 用来避免 benchmark 客户端额外改写 prompt。

## 场景选择

默认 ABCCBA 折返序列更适合观察多级缓存的分层命中：靠近折返点的前缀复用距离短，更容易命中高层缓存；靠近窗口起点的前缀复用距离长，更容易压到 DRAM/SSD 层。

`--seq` 的 ABCABC 顺序序列更适合固定复用间隔对比实验：请求按前缀顺序循环，复用距离更规整，便于横向比较不同 `num_diff_prefix` 下的 SSD 命中变化。
