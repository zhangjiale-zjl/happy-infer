# vLLM 多DP场景端到端命中率统计

## 背景与痛点

vLLM 在多 DP（数据并行）部署时，每个 DP 组独立输出日志，无法直观获得整体命中率（Prefix Cache + External Prefix Cache 合并后的端到端命中率）。本脚本通过聚合所有 DP 组（Engine0..N）的 `/metrics` 指标，一键计算加权总命中率。

## 适用场景

- 多 DP 组 vLLM 服务
- 需要快速评估前缀缓存整体收益
- 自动化测试或监控集成

## 脚本功能

1. 请求 vLLM 的 `/metrics` 端点
2. 提取所有 Engine 的 `prefix_cache_queries_total`、`prefix_cache_hits_total`、`external_prefix_cache_queries_total`、`external_prefix_cache_hits_total` 指标
3. 输出三个维度：
   - **Prefix Cache** 命中率
   - **External Prefix Cache** 命中率
   - **End-to-End Combined Cache** 命中率

## 使用方法

### 基本命令

```bash
# 默认 localhost:8000
python collect_e2e_hit_rate.py

# 指定地址和端口
python collect_e2e_hit_rate.py --host 192.168.1.100 --port 8080
```

### 参数说明

| 参数     | 默认值      | 说明          |
| -------- | ----------- | ------------- |
| `--host` | `localhost` | vLLM 服务地址 |
| `--port` | `8000`      | 服务端口      |

## 输出示例

```text
正在从 http://localhost:8000/metrics 获取数据...

========== Prefix Cache ==========
  Engine0: queries=256096, hits=50048, hit_rate=19.54%
  Engine1: queries=256096, hits=50048, hit_rate=19.54%
  Total: queries=512192, hits=100096, hit_rate=19.54%

========== External Prefix Cache ==========
  Engine0: queries=206048, hits=164838, hit_rate=80.00%
  Engine1: queries=206048, hits=164838, hit_rate=80.00%
  Total: queries=412096, hits=329676, hit_rate=80.00%

========== End-to-End Combined Cache ==========
# 计算公式: (prefix_hits + external_hits) / prefix_queries
  Engine0: prefix_queries=256096, total_hits=214886, hit_rate=83.92%
  Engine1: prefix_queries=256096, total_hits=214886, hit_rate=83.92%
  Total: prefix_queries=512192, total_hits=429772, hit_rate=83.92%
```

### 输出字段解释

- **EngineX**：对应 vLLM 进程中的 DP 组 ID（指标中的 `engine="X"`）
- **queries**：该 Engine 累计缓存查询次数（包括所有请求的前缀匹配尝试）
- **hits**：命中次数（成功复用缓存）
- **hit_rate**：命中率 = hits / queries × 100%
- **End-to-End 中 total_hits** = prefix_hits + external_hits
- **End-to-End 中 prefix_queries** 即总查询次数（不重复加 external_queries）

## 注意事项

- ✅ 仅适用于 **vLLM**（指标名固定为 `vllm:prefix_cache_*`、`vllm:external_prefix_cache_*`）
- ✅ 需要开启 `--enable-prefix-caching` 参数（vLLM 启动时配置）
- ✅ 无需安装额外依赖，Python 标准库即可运行
- ❌ 如果 External Prefix Cache 未配置，其相关指标显示为 0，不影响合并后的总命中率
- ❌ 本脚本不处理 vLLM 的 `engine=""` 空标签情况（单 DP 组时 engine 可能为空字符串），但依然可以正确统计总数