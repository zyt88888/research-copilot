# 阶段 3 接口预算实测报告（sqlite）

- 生成时间：2026-12-06 17:49:09
- 后端：`sqlite`；数据：23 篇论文 / 真实 chunks 表
- 方法：FastAPI TestClient 打真实 ASGI 路由 + 真实数据库，预热 3 次后测 N 次；数字为 `time.perf_counter()` 实测，无 mock、无估算。
- 上传测的是**受理**（校验→落盘→插 job→202），不等待 PDF 解析；测后已清理自造 job、临时 PDF 与 `/api/agent/run` 受理产生的未终态 runs 记录。

## 接口 P95 对照预算表

| 接口 | N | P50(ms) | P95(ms) | P99(ms) | 平均(ms) | 最大(ms) | 预算P95 | 结论 |
|---|---:|---:|---:|---:|---:|---:|---:|:---:|
| `GET /api/papers` | 50 | 47.13 | 96.46 | 121.88 | 54.64 | 121.88 | ≤ 800ms | ✅ 达标 |
| `GET /api/papers/stats` | 50 | 111.72 | 194.58 | 205.41 | 124.95 | 205.41 | ≤ 300ms | ✅ 达标 |
| `GET /api/papers/{id}` | 50 | 44.15 | 86.78 | 92.51 | 49.78 | 92.51 | ≤ 500ms | ✅ 达标 |
| `GET /api/health/deep` | 30 | 45.07 | 51.17 | 52.98 | 45.16 | 52.98 | — | ✅ 达标 |
| `检索 /api/chat` | 15 | 256.61 | 333.33 | 359.72 | 238.86 | 359.72 | ≤ 2000ms | ✅ 达标 |
| `POST /api/agent/run` | 8 | 88.63 | 115.01 | 115.01 | 83.83 | 115.01 | ≤ 1000ms | ✅ 达标 |
| `POST /api/papers/upload` | 20 | 55.0 | 86.95 | 108.28 | 59.47 | 108.28 | ≤ 3000ms | ✅ 达标 |

> 说明：`POST /api/agent/run` 为 SSE 流接口，用 `client.stream()` 测到「响应头建立」即受理时间，不消费完整推理流；完整推理耗时不计入受理预算。检索 `/api/chat` 在离线模式下走本地 BM25 + 向量融合，不调用外部 LLM。

## 改造前 vs 改造后：stats 单条 SQL

| 版本 | 做法 | N | P50(ms) | P95(ms) | 平均(ms) |
|---|---|---:|---:|---:|---:|
| 改造前 | 逐篇 `chunks_of()` 全量读入 Python + `index_stats()` | 20 | 754.1 | 949.93 | 746.99 |
| 改造后 | 单条聚合 SQL（COUNT/GROUP BY，零行读入内存） | 50 | 111.72 | 194.58 | 124.95 |

- 平均耗时下降 **83.3%**（746.99ms → 124.95ms）。

## 复现命令

```bash
cd research-copilot/backend
python scripts/bench_stage3.py
# PG 路径：
DATABASE_URL=postgresql://research:research@localhost:5432/research python scripts/bench_stage3.py
```
