# SQLite → PostgreSQL 迁移报告

- 时间：2026-12-06 16:41:01
- 源库：`C:\Users\21772\WorkBuddy\2026-12-06-15-20-10\research-copilot\data\app.db`
- 目标：`localhost:5432/research`
- 模式：实际执行
- 总耗时：61.05s
- 备份：SQLite `C:\Users\21772\WorkBuddy\2026-12-06-15-20-10\research-copilot\data\backup\app_pre_migration_20261206_164001.db` / PG `无`

## 逐表迁移结果

| 表 | 源行数 | 目标行数 | 一致 | 耗时(s) | NUL 清洗字段 |
|---|---:|---:|:---:|---:|---:|
| papers | 23 | 23 | ✓ | 0.419 | 0 |
| chunks | 8527 | 8527 | ✓ | 55.918 | 1 |
| refs | 1139 | 1139 | ✓ | 0.462 | 6 |
| translations | 1177 | 1177 | ✓ | 0.61 | 0 |
| runs | 51 | 51 | ✓ | 0.391 | 0 |
| graph_cache | 1 | 1 | ✓ | 0.211 | 0 |
| arxiv_tracks | 34 | 34 | ✓ | 0.507 | 0 |
| feedback | 0 | 0 | ✓ | 0.234 | 0 |
| track_runs | 8 | 8 | ✓ | 0.195 | 0 |
| scheduler_lease | 1 | 1 | ✓ | 0.238 | 0 |
| jobs | 0 | 0 | ✓ | 0.207 | 0 |

## 数据校验

| 校验项 | 结果 | 详情 |
|---|---|---|
| papers.content_hash 集合 | ✓ | {"name": "papers.content_hash 集合", "ok": true, "source": 22, "target": 22} |
| 随机 20 条 chunk 文本 md5 | ✓ | {"name": "随机 20 条 chunk 文本 md5", "ok": true, "matched": 20, "total": 20} |
| 向量维度/数量 | ✓ | {"name": "向量维度/数量", "ok": true, "dim": 384, "vectors": 8527, "expected_dim": 384} |

## 回滚

1. 停掉 backend，删除 `data/pg` 数据目录（或 `DROP SCHEMA public CASCADE;`）。
2. 用备份恢复：`cp data/backup/app_pre_migration_*.db data/app.db`。
3. 取消 `DATABASE_URL` 环境变量，backend 自动回退 SQLite。
