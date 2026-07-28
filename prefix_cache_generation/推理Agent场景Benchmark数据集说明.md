# 推理三级池化 Benchmark 复用间隔说明

## 背景

推理 Agent 场景通常不是一次性问答，而是围绕同一个任务持续进行多轮交互。一次任务中可能包含系统提示词、工具描述、历史对话、检索结果、工具调用结果和用户新问题。随着轮次增加，请求上下文会不断变长，但其中很大一部分内容在后续请求中保持不变。

这类场景的核心特征是 KV Cache 具备复用价值：相同会话、相同任务或相似任务中的历史上下文已经完成过 Prefill 计算，后续请求如果能命中历史 KV Cache，就可以减少重复 Prefill，降低 TTFT，并提升端到端吞吐。

推理三级池化关注的是 HBM、DRAM、SSD 多级缓存协同，而不是单次读写 SSD 的带宽。为了测出 SSD 缓存层的价值，benchmark 数据集不能只制造“刚写入就复用”的热缓存命中，也不能完全随机到没有复用；它需要让可复用 KV Cache 在再次访问前经历一段可控的访问距离，这就是复用间隔。

## 什么是复用间隔

复用间隔用于描述一段可复用上下文从首次写入缓存，到下一次被请求命中的距离。它可以按请求条数、会话轮次或时间间隔理解，但在三级池化 benchmark 中，最推荐按“中间隔了多少条会产生新 KV Cache 的请求”来定义。

例如复用间隔为 `4` 时，可以理解为第 `N` 条请求写入了一段可复用 KV Cache，这段 KV Cache 不会立即在第 `N+1` 条请求中复用，而是在经过其他请求写入后，于第 `N+4` 条请求再次访问。

这个概念和缓存理论中的 `reuse distance` / `stack distance` 是同一类问题：它们都用来刻画数据两次访问之间隔了多少其他数据访问，从而判断缓存容量是否足以保留这份数据。间隔越小，数据越热，越容易命中高层缓存；间隔越大，数据越冷，越可能被从 DRAM 下沉到 SSD，甚至被淘汰。

需要注意的是，复用间隔不是简单“等待几秒”。如果等待期间没有新的 KV Cache 写入，缓存容量压力并不会明显增加，数据仍可能留在内存里。三级池化 benchmark 需要的是在两次访问之间插入其他有效请求，让这些请求持续写入新的 KV Cache，真实制造工作集容量压力。

## 为什么增大复用间隔能测到 SSD 命中

在数据集总长度和单条请求长度基本固定时，可以用循环访问的方式构造复用间隔：

```text
复用间隔 K = 4:
A B C D A B C D ...

复用间隔 K = 8:
A B C D E F G H A B C D E F G H ...
```

其中 `A`、`B`、`C` 表示不同的可复用上下文，第二次出现时复用第一次写入的 KV Cache。`K` 越大，第二次访问同一上下文之前，中间写入的新 KV Cache 越多。

如果每个可复用上下文对应的 KV Cache 大小近似为 `S`，复用间隔为 `K`，那么再次访问前需要保留的活跃工作集可以粗略估算为：

```text
活跃工作集容量 ~= K * S
```

当 `K * S` 小于 DRAM 可承载缓存容量时，后续请求大概率命中内存，SSD 层参与不明显。继续增大 `K` 后，活跃工作集超过 DRAM 容量，较早写入的 KV Cache 会从内存下沉到 SSD。此时再次访问同一上下文，如果数据仍在 SSD 层，就能观察到 SSD 命中。

因此，三级池化 benchmark 中调大复用间隔的目的不是单纯降低命中率，而是把命中位置从内存层推向 SSD 层：

| 复用间隔 | 工作集关系 | 典型现象 |
| --- | --- | --- |
| 较小 | `K * S <= DRAM 有效容量` | 主要命中内存，TTFT 改善明显，但测不到 SSD 层收益 |
| 适中 | `DRAM 有效容量 < K * S <= DRAM + SSD 有效容量` | 部分 KV Cache 下沉到 SSD，后续请求可观察 SSD 命中和回温延迟 |
| 过大 | `K * S` 超过整体缓存容量或触发磁盘淘汰 | SSD 也保不住数据，命中率下降，容易退化为重新 Prefill |

## 数据集设计建议

构造复用间隔数据集时，建议固定输入长度、输出长度、请求并发和请求速率，只改变复用间隔。否则 TTFT、吞吐和 SSD 命中变化可能同时受到 prompt 长度、decode 长度或调度压力影响，结论会变脏。

推荐做法是为每个可复用上下文准备一个长前缀，再追加不同 suffix 形成多条请求。这样后续请求不是完全相同的文本，但可以复用前缀 KV Cache，更接近 Agent 场景中“历史上下文不变，新问题变化”的访问模式。

一个可用的数据集序列如下：

```text
prefix_001 + question_001
prefix_002 + question_001
...
prefix_K   + question_001
prefix_001 + question_002
prefix_002 + question_002
...
prefix_K   + question_002
```

这里每个 `prefix_i` 的两次访问间隔约为 `K` 条请求。增大 `K` 就是在同样请求长度下增大同时活跃的可复用 KV Cache 数量，从而让 DRAM 装不下全部 KV Cache，推动冷数据进入 SSD。

如果测试目标还要求 L2 DRAM 中保留一部分 KV Cache 命中，可以使用折返访问序列，把常规的 `A B C D A B C D` 调整为 `A B C D D C B A`：

```text
常规复用序列：
A B C D A B C D ...

折返复用序列：
A B C D D C B A ...
```

折返序列会在同一轮数据中混合不同复用距离：靠近折返点的 `D`、`C` 复用距离短，更容易留在 L1 / L2 中命中；靠近窗口起点的 `A`、`B` 复用距离更长，在工作集超过 DRAM 容量时更容易下沉到 SSD。这样可以避免 benchmark 只测到 SSD 回读，而看不到中间层 DRAM 命中。

这种序列适合验证三级池化的分层命中分布；如果目标是单独评估某个固定复用间隔 `K` 对 SSD 命中的影响，仍建议使用顺序循环序列，避免不同复用距离混在一起影响对比结论。

如果数据集总长度固定，复用间隔变大后，每个上下文能重复出现的次数会减少，统计样本也会变少。因此需要保证总请求数足够大，至少覆盖每个 `K` 下的多轮复用，否则偶然的调度和冷启动波动会影响结果。

## Benchmark 观测指标

三级池化 benchmark 不建议只看 token 吞吐。复用间隔变化后，需要同时观察以下指标：

- TTFT：更直接反映 Prefill 是否被 KV Cache 复用减少。
- KV Cache 命中率：确认请求是否真的命中历史缓存。
- 命中位置：区分 HBM、DRAM、SSD 命中，避免把内存命中误判为 SSD 收益。
- SSD 读写带宽：确认是否发生了缓存下沉和 SSD 回读。
- 内存水位和磁盘水位：判断当前间隔是否刚好越过 DRAM 容量，还是已经压到磁盘淘汰。
- 淘汰日志：确认未命中是因为数据从未写入、仍在回写中，还是已经被 SSD 层淘汰。

理想的验证曲线应该是：小复用间隔下主要内存命中；复用间隔增大后，内存命中下降、SSD 命中上升；复用间隔继续增大到超过 SSD 可承载范围后，总命中率下降，TTFT 接近重新 Prefill。

## 参考资料

- [vLLM Automatic Prefix Caching](https://docs.vllm.ai/en/latest/features/automatic_prefix_caching/)：说明共享前缀请求可以复用已有 KV Cache，从而跳过共享部分的重复计算。
- [vLLM Benchmark CLI](https://docs.vllm.ai/en/latest/benchmarking/cli/)：提供 `vllm bench serve`、`prefix_repetition` 和 `timed_trace` 等 benchmark 用法。
- [Cache performance measurement and metric](https://en.wikipedia.org/wiki/Cache_performance_measurement_and_metric)：介绍 stack distance profile 用于刻画缓存容量变化对 miss 的影响。
- [LIRS caching algorithm](https://en.wikipedia.org/wiki/LIRS_caching_algorithm)：介绍 reuse distance 作为衡量访问局部性和缓存替换的指标。
