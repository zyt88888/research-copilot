# 科研小助手 Agent（Research Copilot）

面向科研文献工作流的本地优先 Agent 系统：**PDF 细粒度解析 → 语义去重与版本比对 → 抗幻觉 RAG 问答 → 中英对照翻译 → 引用图谱与前沿挖掘 → 论文写作 Copilot**，六模块由 Agent 统一编排。

Lite 版零外部依赖即可启动（无 API Key 自动降级离线模式），配置 DeepSeek 后全部模块切换为 LLM 模式。

> **提交信息**：源代码仓库 <https://github.com/zyt88888/research-copilot>（Public，含完整提交历史）　·　技术文档 `docs/tech-doc.pdf`（25 页）　·　演示视频 待重新录制后替换（脚本见 `docs/demo-video-script.md`）　·　个人赛：张郁婷（指导教师 刘天强）
>
> **在线演示**：<https://research-copilot-demo-35667.app.workbuddy.host/?sharecode=KDLPLBD2OB>（公网可访问，Lite 离线模式）。评审体验账号：`15182200051` / 密码 `kyxzs12345678`（23 篇论文、8,527 切片演示库）。

---

## 1. 功能一览

| 模块 | 能力 | 关键实现 |
|---|---|---|
| PDF 管理 | 单篇 / 批量上传（多选、拖拽；异步受理、任务条统一跟踪解析进度），基于内容的语义去重与版本确认 | MinHash 指纹 + arXiv 系列判定；重复任务在任务条内提供「覆盖旧记录 / 并存入库 / 不入库」三选一，提交后复用解析缓存秒级入库，失败条目逐条展示 |
| PDF 解析 | 双栏还原、字号聚类标题树、标题/作者/机构、表格转 MD、公式与图注抽取、参考文献识别、阅读器内联原图 | PyMuPDF + 版面规则，解析结果缓存；机构信息优先取原 PDF 首页文本（OCR 回退），图表按 bbox 2× 裁剪后懒加载 |
| 语义去重 | 同一论文不同版本的自动归并与差异比对 | 64-permutation MinHash + shingle(5)，`DUP_THRESHOLD=0.45`，arXiv 底号强关联 |
| 抗幻觉 RAG | 检索 → 证据约束作答 → 引用校验 | BM25 + 稠密向量 + RRF；低置信拒答；生成后剔除无依据引用 |
| 翻译 | 全文/段落翻译，中英对照阅读（左右双栏 + 同步滚动 + 可拖拽分隔条）、划词/悬停翻译 | 公式、代码块、URL、`[12]` 引用做占位符保护；分隔条 0.3–0.7 可调，双击复位 |
| 引用图谱 | PageRank 分层（bedrock / frontier / normal）、Future Work 状态判定、一键生成领域综述 | NetworkX DiGraph + 关键词重合度；综述仅用库内元数据，LLM 引用 `[P#]` 逐条校验，离线走抽取式模板 |
| 学术写作 Copilot | 大纲、Mermaid/TikZ/Graphviz/Matplotlib 图、CSV→图表（ECharts 预览 / TikZ / Mermaid 源码）、中→英学术翻译 | 证据驱动生成，输出附真实参考文献；CSV 转图可选三种目标格式；中→英需在线模型，离线明确提示不伪造译文 |
| Agent | 规划 → 工具调用 → 观察 → 汇总（SSE 流式）；文献 / 写作 / 代码 / 综合四类专家按关键词自动路由 | 15 个工具，最多 6 步，JSON function calling；专家只暴露自己的工具子集；按「工具+关键参数」语义去重；每次执行落库，可回放 trace |
| 图表理解 | 「图 N 展示了什么」定位图注、裁剪原图、OCR 图内文字并作答 | 图注正则定位 + PyMuPDF 区域渲染 + PaddleOCR，问答页与 Agent `figure_lookup` 双入口 |
| 长文档分层检索 | 章节级粗索引 → 块级下钻 → 与全局检索 RRF 合并 | 百页长文 recall@1 0.80（全局 hybrid 0.75），问答页可开关 |
| 版本比对 | 同一 arXiv 系列两版的差异 | 正文重合度 + 章节增删 + 可选 LLM 多维对比，独立 `/compare` 页 |
| 元数据补全 | 上传后自动补全题录 | 后台线程调 arXiv metadata 补 title/authors/year/abstract，失败降级不阻塞上传 |
| 论文检索 | arXiv / Semantic Scholar 双源关键词检索与一键入库 | 双源合并去重、S2 限流退避 + 结果缓存，单源失败不拖垮另一源 |
| 参考文献下钻 | 按论文名称或参考文献列表自动检索并下载入库 | 引用含金量打分（正文提及 + 语义线索 + 章节位置），默认剔除应付式引用；标题相似度 ≥0.55 才入库；后台任务可查进度 |
| arXiv 动态追踪 | 从本地库提炼主题 → 定时抓最新论文 → 相关度排序 → 推荐理由 / 点赞踩 | 进程内调度 + SQLite 租约（多 worker 不重复执行）；开源代码优先；`feedback` 表按用户画像重排 |

前端 8 个页面：文库 / 追踪推荐 / 问答 / 阅读器（划词与悬停翻译、证据 bbox 高亮、正文 [n] ↔ References 双向跳转、左右对照同步滚动、Markdown/HTML/原版 PDF 导出）/ 图谱（力导向交互）/ 写作 Copilot / Agent（执行 + 历史）/ 版本比对。
统一空态 / 错误态 / 骨架屏组件（`web/components/State.tsx`）；≤768px 移动端适配：导航横向滑动、卡片单列、图谱画布横向拖看、划词浮层宽度自适应。

---

## 2. 目录结构

```
research-copilot/
├── backend/
│   ├── app/
│   │   ├── api/            # papers.py / chat.py（问答、比对、Agent 执行历史）
│   │   ├── services/       # pdf_parser, dedup, store, rag, translate, graph, survey, copilot, agent, arxiv, scholar, figures, insights, codeexec, enrich, llm, embeddings, citation_quality, drill, tracking
│   │   ├── main.py         # FastAPI 入口（app.main:app）
│   │   ├── db.py           # SQLite（WAL，无 ORM）
│   │   └── settings.py     # 环境变量
│   ├── scripts/            # fetch_papers.py / bench_agent.py / bench_retrieval.py / demo_e2e.py
│   ├── tests/              # pytest，隔离临时库
│   ├── requirements.txt
│   └── .env.example
├── web/                    # Next.js 14 App Router + TypeScript
│   ├── app/                # page.tsx / track / chat / reader / graph / copilot / agent / compare
│   └── components/         # State.tsx（统一空态 / 错误态 / 骨架屏）
├── data/                   # SQLite 与 PDF（Docker 时挂载到 /app/data）
├── docs/                   # 技术文档、演示视频脚本、截图与运行指南
│   ├── tech-doc.pdf          # 技术文档（≤30 页，见文档头部标注）
│   ├── tech-doc.html         # 技术文档源文件（可重新生成 PDF）
│   ├── demo-video-script.md  # 演示视频分镜脚本 + 讲解词
│   ├── run-guide.md          # 运行指南
│   └── browser-support.md    # 浏览器兼容性说明
├── deploy/Caddyfile        # TLS 终止 + 安全响应头（生产入口）
├── docker-compose.yml
├── Dockerfile.backend
├── Dockerfile.web
├── LICENSE
└── AGENT_BENCHMARK.md      # Agent 评测报告
```

---

## 3. 快速开始

### 3.1 Docker（推荐，已实测）

```bash
cd research-copilot
docker compose build          # 首次约 3–5 分钟
docker compose up -d
docker compose ps             # backend 应为 Up (healthy)
```

打开 <http://localhost:3000>。

#### 生产入口（Caddy 终止 TLS）

`docker compose up -d` 起的是**生产形态**：只有 `caddy` 发布 80/443，`web`/`backend`/`db`
都在 compose 内网里（`expose`，不映射宿主端口）。域名在 `deploy/Caddyfile` 里改，
或用环境变量覆盖，Caddy 自动申请并续期证书。

没有真域名也能先验证 TLS、安全响应头与反代是否通了（自签证书，浏览器需信任一次）：

```bash
docker run --rm -p 8443:8443 \
  -e SITE_ADDRESS=https://localhost:8443 \
  -e TLS_DIRECTIVE="tls internal" \
  -e UPSTREAM=host.docker.internal:3000 \
  -v "$PWD/deploy/Caddyfile:/etc/caddy/Caddyfile:ro" caddy:2-alpine
```

实测（本地自签）：`https://localhost:8443/login` 返回 200，响应头含
`Strict-Transport-Security` / `X-Content-Type-Options` / `X-Frame-Options` /
`Referrer-Policy` / `Permissions-Policy` / `Content-Security-Policy`，`Server` 头被剔除；
`/api/health` 经同源反代 200。

> CSP 有一处**开发态例外**：`script-src` 在 `NODE_ENV != production` 时额外放行
> `'unsafe-eval'`。原因是 Next 的 dev 运行时用 `new Function` 跑热更新补丁，不含
> `'unsafe-eval'` 时浏览器直接拒绝执行，症状不是「热更新失效」而是整页白屏
> （Playwright 回归里表现为 32 条用例全红，pageerror 明确写着
> `Content-Security-Policy ... 'unsafe-eval' is not an allowed source`）。
> 生产构建不打 eval，所以生产 CSP 仍是严格版。

> **容器内的后端地址由 `BACKEND_INTERNAL` 决定**（compose 已设为
> `http://backend:8000`）。前端所有 `/api/*` 都由 `app/api/[...path]/route.ts`
> 在服务端转发，容器里**不能写 `127.0.0.1:8000`**——那指向 web 容器自己，
> 症状是页面能打开、接口全 502、登录页一直提示发送失败。自己写 compose
> 或 k8s 清单时记得带上这个变量，它只在服务端使用，不需要 `NEXT_PUBLIC_` 前缀。

> 国内网络需先给 Docker 配镜像加速（`~/.docker/daemon.json` 的 `registry-mirrors`），否则拉基础镜像会卡住。> 后端镜像默认用阿里云 PyPI 镜像装依赖，可加 `--build-arg PIP_INDEX_URL=...` 覆盖。
> 中文 OCR 模型（PP-OCRv6 det + rec）已预下载并烘进后端镜像，**断网也能识别扫描件**，无需额外挂卷。
> 启动后可通过 <http://localhost:8000/api/health> 检查后端状态，通过 <http://localhost:8000/docs> 查看接口文档。

**PostgreSQL + pgvector（阶段 2）**：`docker compose up -d` 会同时启动 `db`（pgvector/pgvector:pg16，数据卷 `data/pg`），backend 通过 `DATABASE_URL` 连接。首次从旧 SQLite 库迁移：

```bash
# 1) 预演（只读，打印逐表计划）
DATABASE_URL=postgresql://research:research@localhost:5432/research \
  python backend/scripts/migrate_sqlite_to_pg.py

# 2) 执行（自动备份 SQLite 到 data/backup/，逐表校验行数）
DATABASE_URL=postgresql://research:research@localhost:5432/research \
  python backend/scripts/migrate_sqlite_to_pg.py --run --truncate

# 3) 验收（pgvector 版本、维度、HNSW、检索重合度、内存对比）
DATABASE_URL=postgresql://research:research@localhost:5432/research \
  python backend/scripts/verify_pg.py
python backend/scripts/compare_retrieval.py   # PG SQL 路径 vs SQLite 内存路径 top10 重合
```

不设 `DATABASE_URL` 时后端自动回退 SQLite（本地无 Docker 也能跑、pytest 默认走此路径）。迁移前自动 `sqlite3 .backup`；回滚：停 backend → 删 `data/pg` → 恢复 `data/backup/app_pre_migration_*.db` 到 `data/app.db` → 取消 `DATABASE_URL`。迁移报告在 `data/reports/migration_YYYYMMDD.md`。

### 3.2 本地启动（不用 Docker）

前置：Python 3.10、Node 18+。

```bash
# 后端
cd backend
python -m pip install -r requirements.txt
copy .env.example .env          # 填入 LLM_API_KEY（可留空，自动离线模式）
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

# 前端（另开一个终端）
cd web
npm install
npm run dev
```

Windows 可直接双击 `scripts/start.bat` 与 `scripts/start-all.bat`。

> 注意：后端必须在 `backend` 目录下以 `app.main:app` 启动；在 `backend` 里新建 `main.py` 再跑 `uvicorn main:app` 只会得到一个空壳服务。

**阶段 B 起需要先登录才能看到文库**。演示库随包的 23 篇论文归属在不可登录的系统账号
`legacy@local` 下，所以初次启动看到的文库是空的。把它们的归属转到一个能登录的账号上：

```bash
cd backend
# 建演示账号并接管全部存量；密码会随机生成并打印一次
python scripts/migrate_add_users.py --owner 15182200051 --create --take-over-legacy
# 想把存量挂到自己已注册的账号上（先在界面注册）：
python scripts/migrate_add_users.py --owner you@example.com --take-over-legacy
```

只想离线看数据、不关心账号时，也可以直接用脚本读库：

```bash
python scripts/acceptance.py      # 检索/图谱/去重等离线自检，不需要登录
```

想在不打开前端的情况下走一遍完整闭环（上传 → 去重 → 覆盖 → 问答 → 图谱 → Agent SSE）：

```bash
python scripts/demo_e2e.py                    # 默认连 127.0.0.1:8000
RC_BASE=http://127.0.0.1:8011 python scripts/demo_e2e.py   # 换端口
```

脚本用**游客**拿会话 cookie，不需要邮箱验证码、也不需要配 SMTP；跑完会主动登出，
顺带验证一遍游客数据真删。

---

## 4. 配置项（`backend/.env`）

| 变量 | 说明 | 默认 |
|---|---|---|
| `LLM_BASE_URL` | OpenAI 兼容网关 | `https://api.deepseek.com/v1` |
| `LLM_API_KEY` | 留空则离线模式 | 空 |
| `LLM_MODEL` | 模型名 | `deepseek-chat` |
| `EMBEDDING_PROVIDER` | `hash`（零依赖）或 `http` | `hash` |
| `DATA_DIR` / `DB_PATH` | 数据目录 / SQLite 数据库路径（回退模式） | `./data` |
| `DATABASE_URL` | 设置后启用 PostgreSQL + pgvector；空则回退 SQLite | 空 |
| `DUP_THRESHOLD` | 去重阈值 | `0.45` |
| `RETRIEVE_TOP_K` | 检索条数 | `8` |
| `OCR_ENABLED` / `OCR_LANG` | 扫描件 OCR | `1` / `ch` |
| `S2_API_KEY` | Semantic Scholar Graph API 提额（可空） | 空 |
| `TRACKING_ENABLED` | 是否开启 arXiv 定时追踪 | `1` |
| `TRACKING_INTERVAL_HOURS` | 追踪刷新周期（小时） | `6` |
| `TRACKING_LIMIT_PER_QUERY` | 每条主题查询抓取条数 | `12` |
| `TRACKING_MAX_ITEMS` | 单次刷新最多保留候选数 | `40` |
| `SESSION_TTL_DAYS` | 登录会话有效期（天） | `7` |
| `GUEST_TTL_HOURS` | 游客数据保留时长（小时） | `24` |
| `SESSION_COOKIE` | 会话 cookie 名 | `rc_session` |
| `COOKIE_SECURE` | 置 `1` 时 cookie 只走 HTTPS（**生产必须开**） | `0` |
| `CORS_ORIGINS` | 允许的前端来源，逗号分隔；同时用于 POST 的 Origin 校验 | `http://localhost:3000` |
| `SMTP_HOST` / `SMTP_PORT` | 发验证码的 SMTP（465 走 SSL，587 走 STARTTLS） | 空 / `465` |
| `SMTP_USER` / `SMTP_PASSWORD` | 发信账号 / **邮箱授权码**（不是登录密码） | 空 |
| `SMTP_FROM_NAME` / `SMTP_FROM_ADDR` | 发件人显示名 / 地址 | `科研小助手` / 同 `SMTP_USER` |
| `SMTP_TIMEOUT` | 发信超时（秒） | `10` |
| `SMS_PROVIDER` | `aliyun` / `tencent`；空则手机号通道置灰 | 空 |
| `SMS_SIGN_NAME` / `SMS_TEMPLATE_CODE` | 短信签名 / 模板号（需备案） | 空 |
| `SMS_ACCESS_KEY_ID` / `SMS_ACCESS_KEY_SECRET` | 云厂商子账号密钥 | 空 |
| `WECHAT_APP_ID` / `WECHAT_APP_SECRET` | 微信开放平台「网站应用」凭据（需企业主体 + 备案域名，见 6.15.2） | 空 |
| `QQ_APP_ID` / `QQ_APP_KEY` | QQ 互联网站应用凭据（同上） | 空 |
| `OAUTH_REDIRECT_BASE` | 扫码回调地址前缀，必须与平台登记域名逐字一致；空则用 `FRONTEND_ORIGIN` | 空 |
| `OAUTH_STATE_TTL` | 扫码票据有效期（秒） | `600` |
| `OAUTH_DEMO_ENABLED` | 演示扫码通道开关。**生产默认关**，打开等于放开「扫码即可建号」入口；`scripts/start.bat` 为本地演示会置 `1` | `0` |

> 短信 SDK（阿里云 `alibabacloud_dysmsapi20170525` / 腾讯云 `tencentcloud-sdk-python`）
> **默认不装**：未开通时 `sms.py` 根本不会 import 它们，装了只是白占镜像体积。
> 拿到资质并填好 `SMS_PROVIDER` 之后再 `pip install -r backend/requirements-sms.txt`
> （Docker 里取消 `Dockerfile.backend` 里那行注释）。漏装的表现是发送时日志报
> `ImportError`，前端只有一句「验证码发送失败，请稍后重试」——因为原始异常不外露。

Docker 运行时，`docker-compose.yml` 会把 `DATA_DIR=/app/data`、`DB_PATH=/app/data/app.db` 覆盖进容器，避免读到宿主机的绝对路径。

---

## 5. 主要 API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康检查，返回 `llm` / `embedding` 状态 |
| GET | `/api/health/deep` | 深度自检：DB / pgvector 版本 / 磁盘剩余 / OCR 可加载性 / 近 5 分钟 worker 心跳；单项失败独立记录，不整体 500 |
| GET | `/api/auth/channels` | 通道就绪矩阵：`email` / `sms`（含 `sms_missing`）/ `oauth.{wechat,qq,demo}`（各含 `ready`、`missing`）。前端据此决定哪个入口能点 |
| GET | `/api/auth/oauth/{wechat\|qq}/start?next=` | 开票据 → 302 到厂商授权页（微信 `qrconnect` / QQ `oauth2.0/show?display=pc`）；未配齐时 302 回 `/login?oauth_error=` 并列出缺项 |
| GET | `/api/auth/oauth/{wechat\|qq}/callback?code=&state=` | 厂商回调：作废 state → code 换 openid → 绑定或建号 → 302 到 `next` 或 `/onboard` |
| POST | `/api/auth/oauth/demo/ticket` | 演示通道出码，返回 `{tid, scan_path, expires_in}` |
| GET | `/api/auth/oauth/demo/peek/{tid}` | 手机端确认页读取票据（不含身份，匿名可访问） |
| POST | `/api/auth/oauth/demo/confirm` | 手机端确认；身份按设备 cookie 签发，同一台手机复用同一账号 |
| POST | `/api/auth/oauth/demo/deny` | 手机端拒绝（「不是我」的明确动作）；只有 pending 可拒，确认后再拒 410，拒绝后 PC 轮询收到 `denied` |
| GET | `/api/auth/oauth/demo/poll?tid=` | 电脑端轮询；确认后一次性取走票据并种会话，返回 `redirect`（资料未补完则为 `/onboard?next=`） |
| PATCH | `/api/auth/profile` | 改昵称 / 身份 / 学校 / 院系 / 研究方向；昵称不能为空串（400）；三项文本补齐后 `onboarded` 自动置真，解锁问答与上传 |
| GET | `/api/auth/identities` | 已绑定的第三方身份（provider / label / nickname / 绑定与最近登录时间）与 `has_password` |
| DELETE | `/api/auth/identities/{provider}` | 解绑；没有密码且只剩这一条时返回 **409**（解绑即锁死账号），未知或未绑定 404 |
| PATCH | `/api/auth/password` | 有密码时校验 `old_password` 后修改；无密码（扫码建号/哨兵哈希）时按「设置」处理，返回 `was_set` |
| GET | `/api/papers?q=&category=&subcategory=&year=&status=&has_translation=&is_scanned=&per_category=&cursor=&limit=` | 文库列表：只回 10 个瘦字段（id/title/category/subcategory/year/num_pages/status/created_at/is_scanned/has_translation）。**数据库层**完成分页 / 学科方向两级过滤 / 关键词 / 年份 / 状态 / 译文 / 扫描件筛选；`per_category=5` 时概览模式用窗口函数按一级学科每类最多 5 篇（切换一级学科或二级方向仍是概览、类内也只 5 篇），加任一额外限制条件（关键词/年份/状态/译文/扫描件）即自动解除上限看全部；`year` 支持多选（`year=2022,2021` → `p.year IN (...)`），响应里的 `available_years` 是全库 distinct 年份（不随筛选变化），供前端渲染年份多选控件；返回 `total/total_all/per_category/next_cursor`，limit 默认 30、上限 100 |

| GET | `/api/papers/categories` | 分类字典树（12 个一级学科，每个带 0–8 个二级方向），前端筛选条按它渲染 |
| GET | `/api/papers/stats` | 单条聚合 SQL 统计 papers / chunks / refs / translations / vectors / ready_papers / ocr_chunks |
| GET | `/api/papers/{id}` | 论文详情；主键索引命中，只取必要列 |
| GET | `/api/papers/{id}/summary` | 折叠行展开时调用：摘要前 200 字、作者、venue、封面 URL、TOC 前 10 条、分类与来源 |
| PATCH | `/api/papers/{id}/category` | 手动改分类（`{category, subcategory}`，只传方向也能自动补一级）；写入后 `category_source='manual'`，重跑分类不覆盖 |
| POST | `/api/papers/upload` | 上传 PDF：**202 受理**，返回 `job_id` + `status_url`；解析在后台进行，`sync=true` 时同步导入 |
| POST | `/api/papers/batch-delete` | 批量删除论文（body `{ids:[]}`，单事务，返回逐条删除计数与失败原因） |
| GET | `/api/papers/discover?source=arxiv\|s2\|both` | arXiv / Semantic Scholar 双源在线检索 |
| POST | `/api/papers/fetch-arxiv` | 按 arXiv id 下载 PDF 并入库（`exists` / `duplicate` / `ok` 三种状态） |
| DELETE | `/api/papers/{id}?missing=error\|ignore` | 删除论文及切片/引用/译文/封面/PDF；返回 `deleted_chunks` / `deleted_refs`，`ignore` 可幂等重删 |
| DELETE | `/api/papers` | 清空文库（需前端两步确认） |
| GET | `/api/jobs?limit=50&status=` | 后台任务列表（跨 worker 持久化） |
| GET | `/api/jobs/{job_id}` | 任务进度：`status` / `stage` / `stage_code` / `stage_index` / `stage_total` / `progress` / `error_code` / `eta_seconds` |
| GET | `/api/jobs/{job_id}/events` | SSE 进度推送（含 `: keep-alive` 注释帧）；不可用时前端自动降级 1s→2s→3s 退避轮询 |
| GET | `/api/jobs/{job_id}/log` | 失败任务的子进程 stderr 尾部（最多 200 行） |
| DELETE | `/api/jobs/{job_id}?purge=false\|true` | 取消任务 / 清除任务记录并删除临时 PDF |
| GET | `/api/papers/{id}/chunks?from_page=1&to_page=20` | 阅读器按页区间取正文块（默认 20 页），返回 `total_pages` / `has_more`；541 页那篇首屏从 1851KB 降到 52KB |
| GET | `/api/papers/{id}/export?format=md\|html&lang=both` | 整篇导出 Markdown / HTML，可附加已缓存中文译文 |
| GET | `/api/papers/{id}/pdf` | 下载原始 PDF（保持原版式） |
| GET | `/api/papers/{id}/figures?limit=40` | 图文列表：图号 / 页码 / 图注（无 figure 块时退化为编号图注） |
| GET | `/api/papers/{id}/figures/{n}/image` | 按需裁切第 N 张图为 PNG（阅读器内联展示，禁用 OCR 避免内存峰值） |
| POST | `/api/chat` | RAG 问答（返回 sources / 置信度 / mode；`hierarchical=true` 走长文档分层检索；问「图 N」自动走图表理解通道） |
| GET | `/api/figures/{paper_id}/{n}?q=` | 定位第 N 张图：图注 + 裁剪原图 + 图内 OCR 文字 |
| GET | `/api/figures/img/{name}` | 图表裁剪产物（文件名白名单校验） |
| POST | `/api/compare` | 多论文多维度对比 |
| GET | `/api/graph` | 引用图谱 + PageRank 分层（结果版本化缓存，返回 `cached`） |
| GET | `/api/future` | Future Work 抽取与 open/resolved 判定 |
| POST | `/api/survey` | 基于图谱与库内元数据生成领域综述（`mode=llm\|offline`，引用逐条校验） |
| POST | `/api/translate` | 段落 / 整篇翻译（`target=en` 中→英需在线模型，离线返回明确提示） |
| POST | `/api/copilot/{outline,diagram,csv}` | 大纲 / 图表（mermaid、tikz、graphviz、matplotlib）/ CSV 转图表（`target=echarts\|tikz\|mermaid`） |
| POST | `/api/code/run` | 受限 Python 沙箱执行（返回 stdout / 图片产物） |
| GET | `/api/code/artifact/{name}` | 读取沙箱产出的图片 |
| GET | `/api/insights/reproducibility?paper_id=` | GitHub 仓库复现性评分（stars / License / 维护状态） |
| GET | `/api/insights/recommend?paper_id=&top_k=5` | 库内相关论文推荐：混合检索召回 + 引用关系/共同作者/开源代码加权，附推荐理由 |
| GET | `/api/papers/{id}/refs/quality` | 参考文献引用含金量打分（正文提及 / 语义线索 / 章节位置） |
| POST | `/api/papers/{id}/drill` | 参考文献批量下钻（`limit` / `min_score` / `quality_filter` / `ref_ids`），返回后台任务 id |
| GET | `/api/papers/drill-jobs/{job_id}` | 下钻任务进度与逐条结果 |
| POST | `/api/papers/drill-title` | 按论文名称检索（标题相似度 ≥0.55）并下载入库 |
| DELETE | `/api/papers/drill-jobs/{job_id}` | 取消参考文献下钻任务 |
| GET | `/api/tracking?user_id=` | arXiv 追踪推荐列表（相关度 + 代码加分 + 用户反馈重排） |
| POST | `/api/tracking/refresh` | 立即抓取最新论文（不传 `queries` 则按本地库自动提炼主题） |
| POST | `/api/tracking/feedback` | 点赞 / 踩 / 取消（`vote=1/-1/0`，多用户互不影响） |
| GET | `/api/tracking/status` | 定时任务状态、上次运行、主题词与个人反馈统计 |
| POST | `/api/tracking/{id}/add` | 把追踪到的 arXiv 论文下载并入库 |
| DELETE | `/api/tracking/{id}` | 删除单条追踪记录 |
| DELETE | `/api/tracking` | 清空全部追踪记录（需前端两步确认） |
| POST | `/api/agent/run` | Agent SSE 流：`start → plan → step_start → tool_result → token → final` |
| GET | `/api/agent/runs?limit=30` | 执行历史列表（状态 / 耗时 / 摘要） |
| GET/DELETE | `/api/agent/runs/{run_id}` | 回放单次 trace 与最终答案 / 删除记录 |
| DELETE | `/api/agent/runs` | 清空 Agent 执行历史（需前端两步确认） |
| POST | `/api/cache/clear?kind=figures\|translations\|thumbnails` | 清理派生缓存（图表 / 译文 / 缩略图，需前端两步确认） |
| POST | `/api/compare/version-diff` | 两版正文重合度 + 章节增删 + 差异摘要 |

---

## 6. 评测

Agent 基准测试（10 个固定任务，真实调用 DeepSeek）：**成功率 10/10，平均 1.4 步，平均 23.7 秒，8/10 任务带页码引用**。

```bash
cd backend
python scripts/bench_agent.py
```

完整环境、逐任务明细与局限见 [AGENT_BENCHMARK.md](AGENT_BENCHMARK.md)。

检索质量基准（`backend/scripts/bench_retrieval.py`，BEIR 风格 qrels，可换公开数据集）在演示库 20 条冒烟查询上实测：

| 模式 | Recall@1 | Recall@5 | Recall@10 | MRR@10 |
|---|---|---|---|---|
| hybrid（BM25+向量+RRF） | 0.75 | 0.95 | 1.00 | 0.833 |
| hierarchical（长文档分层） | **0.80** | 0.95 | 1.00 | **0.867** |

```bash
docker exec research-copilot-backend python /app/scripts/bench_retrieval.py --mode hierarchical
# 自定义评测集：--qrels your_qrels.jsonl（每行 {"qid","query","relevant_papers":[...]}）
```

### 6.1 OCR 扫描件实测

把 FlashAttention 前 2 页渲染为纯图片 PDF（无文本层）模拟扫描件，上传后：

- `page_flags`：第 1、2 页均为 `ocr`（PaddleOCR 3.x，`enable_mkldnn=False` 规避 oneDNN 崩溃）；
- 切片：2 个，`kind` 全部为 `ocr`，页码正确；
- 基于该论文提问：`mode=llm`，答案与引用均来自 OCR 文本。

> PaddleOCR 模型已固化在后端镜像中，断网可直接识别；库内无模型且离线时降级为 `needs_ocr`，阅读器给出「扫描页未识别」提示。

---

## 6.2 定期抓取最新论文

赛题要求的「长时间自主科研监控」通过**计划任务 + 已有入库管线**实现，无需常驻进程：

```bash
# 抓最近 7 天投稿的 RAG 论文（按投稿时间倒序，日期过滤后入库）
docker exec research-copilot-backend python /app/scripts/fetch_papers.py \
    --query "retrieval augmented generation" --days 7 --limit 10
```

Windows 一键注册每日任务（默认每天 09:00）：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_schedule.ps1 `
    -Query "retrieval augmented generation" -Days 7 -Limit 10 -Time 09:00
# 立即跑一次：Start-ScheduledTask -TaskName research-copilot-fetch-arxiv
# 取消：Unregister-ScheduledTask -TaskName research-copilot-fetch-arxiv -Confirm:$false
```

Linux/macOS 用 cron 等价实现：

```cron
0 9 * * * docker exec research-copilot-backend python /app/scripts/fetch_papers.py --query "retrieval augmented generation" --days 7 --limit 10
```

已入库的论文按 arXiv 底号判重，重复抓取不会产生副本；抓取的新论文自动进入检索、图谱与问答范围。

---

## 6.3 代码执行沙箱

Agent 内置 `run_python` 工具，可在隔离环境中做数据处理与绘图（`pandas` / `numpy` / `scipy` / `matplotlib`）：

- 独立临时工作目录，工作目录预置 `papers.json`（库内题录：`id/title/year/num_pages`）
- 20 秒超时、环境变量白名单（不传递任何 API Key）、`-I` 隔离模式
- AST 静态检查拦截危险模块/调用/逃逸链属性（`__mro__`/`__globals__` 等），POSIX 下另加 `setsid` + CPU 30s / 地址空间 3GB 资源限制（兼容 numpy/pandas 正常导入）
- 生成的图片由系统回收，在 Agent 页面「工具返回」里直接预览

直接调用：

```bash
curl -X POST http://localhost:8000/api/code/run \
  -H "content-type: application/json" \
  -d '{"code":"import numpy as np, matplotlib.pyplot as plt\nplt.bar([1,2,3],[3,1,2])\nplt.savefig(\"c.png\")"}'
# → {"ok":true,"stdout":"","images":[{"name":"c.png","url":"/api/code/artifact/xxxx_c.png"}]}
```

---

## 6.4 GitHub 复现性评估与相关推荐

阅读器页面的「🔬 学术洞察」卡片自动给出两项信息，Agent 也可通过工具查询：

- **复现性评分（0–100）**：从摘要与正文中抽取 `github.com/owner/repo`，调用 GitHub API 拉取 stars / forks / License / 最近推送时间，按「存在仓库、社区规模、维护活跃度、License 明确」加权打分并给出结论。
- **相关论文推荐**：以标题+摘要为查询走 `hybrid_search`（`per_paper=1` 保证跨论文覆盖），聚合去重后返回 Top‑K，点击「阅读 →」直接跳转。

```bash
curl "http://localhost:8000/api/insights/reproducibility?paper_id=<id>"
# → {"score":100,"verdict":"找到 2 个可访问仓库；最高 25258 stars；近期仍在维护；含明确 License",...}

curl "http://localhost:8000/api/insights/recommend?paper_id=<id>&top_k=5"
# → {"items":[{"paper_id":"...","title":"...","score":0.31}, ...]}
```

GitHub API 结果缓存 600 秒；未配置网络或仓库无法访问时 `found=false`，评分相应下调，不影响页面其余部分渲染。

---

## 6.5 图表理解（多模态）

对「FlashAttention 论文的图 1 展示了什么？」这类问题，系统自动走图表理解通道（也可由 Agent `figure_lookup` 工具调用）：

1. 图注正则（`Figure N` / `图 N`）在解析期抽取的 figure/caption 块中定位目标图；
2. PyMuPDF 按 bbox 外扩裁剪，2× 渲染 PNG（经 `/api/figures/img/...` 提供，文件名白名单防目录穿越）；
3. PaddleOCR 识别图内文字（坐标轴、图例），与图注、同页正文一起作为作答唯一依据；
4. 问答页直接渲染裁剪原图 + 解释 + 图内识别文字，并附页码溯源。

阅读器另提供图表内联：`GET /api/papers/{id}/figures` 列出图号/页码/图注，正文中的图注块按图号懒加载 `/api/papers/{id}/figures/{n}/image` 原图；该接口以 `with_ocr=False` 裁图，避免批量打开论文时反复触发 OCR 造成内存峰值，问答通道仍保留 OCR 作为作答依据。

PDF 路径按「原路径 → DATA_DIR 相对 → uploads 多模式回退」解析，容器与换机场景均可定位原文件。

## 6.6 Semantic Scholar 双源检索

`GET /api/papers/discover?source=arxiv|s2|both` 同时查询 arXiv 与 Semantic Scholar（Graph API），结果合并去重（arXiv id 优先），候选卡展示 S2 的被引数与 venue：

- S2 无 Key 共享配额有限，客户端做 5/15/30s 指数退避 + 300 秒结果缓存；可配 `S2_API_KEY` 提额；
- `source=both` 时单源失败只进 `partial_errors`，不拖垮另一源；
- 无 arXiv id 的 S2 结果暂不可一键入库（无公开 PDF 直链），在候选卡上明确标注。

---

## 6.7 参考文献下钻与 arXiv 动态追踪（赛题模块四）

**引用含金量**（`GET /api/papers/{id}/refs/quality`）：对每条参考文献统计

1. 正文提及（数字引用标记 `[n]` + 标题关键词命中，排除参考文献块本身）；
2. 上下文语义线索（提出/改进/采用/对比/启发/指出局限，中英文均可）；
3. 引用章节位置（方法/实验 > 相关工作/引言）。

加权得 0-100 分：≥60 高价值、30-59 一般、1-29 弱引用、0 为「仅列入参考文献、正文零提及」的应付式引用。
`POST /api/papers/{id}/drill` 默认只下钻 ≥30 分的文献，逐条解析 arXiv id → 下载解析入库，进度可通过任务 id 轮询。
演示库实测：T5 论文 27 条参考文献分析耗时 **1.5 s**，识别高价值 3 条、一般 8 条、弱引用 11 条、应付式 5 条。

**arXiv 动态追踪**（`/track` 页）：从本地库标题/摘要提炼 3 组主题词 → arXiv 按投稿时间倒序检索 → 与库内每篇论文算词面覆盖 + 向量相似度（0.75/0.25）→ 给出可核实理由（最相近的库内论文、共同作者、开源仓库、投稿时间）→ 点赞/踩写入 `feedback` 表并按用户画像重排。
演示库 23 篇实测：3 组主题、单次抓取 22 篇最新论文约 **18 s**；附带 GitHub 仓库的论文有 0.18 推荐加分，排在同等相关度论文之前。
定时刷新默认 6 小时一次，用 SQLite 租约保证 2 个 uvicorn worker 同一时刻只有一个真正执行；断网时失败只记录 `track_runs`，不影响在线功能。

## 6.8 阶段 3：任务细分、单条 SQL 与性能验收

阶段 3 覆盖「后台任务细分 + 全站 10 秒可感知」中的任务模型、进度通道与接口预算，不含阶段 4 的 locust / Playwright / 浏览器兼容清单。

**任务模型**：`backend/app/services/jobs.py` 定义 11 个真实阶段
`uploaded → hashing → parsing:layout → parsing:text → parsing:ocr → parsing:tables → dedup → embedding → indexing → enriching → done`。
`papers.py::_run_job()` 在哈希校验、逐页解析、表格统计、判重、`save_paper()` 的 `embedding`/`indexing` 回调、元数据补全等真实动作切换点上报；解析页内进度来自子进程写出的 `done/total`，`eta_seconds` 只按已观测页数速率或已用进度外推，终态与无可观测进度时返回 `null`，不伪造数字。多 worker 用 `FOR UPDATE SKIP LOCKED` 抢任务（阶段 1 已落库）。

**进度通道**：`GET /api/jobs/{id}/events` 为 SSE 优先通道，含 `: keep-alive` 注释帧；`web/lib/http.ts::subscribeJobEvents()` 用 `fetch + ReadableStream` 解析，首页最多订阅 3 条活跃任务，连接失败降级为 1s→2s→3s 退避轮询，SSE 正常时保留 10s 低频兜底。封面改为 `IntersectionObserver` 视口懒加载（提前 200px），全局并发上限 4。

**单条 SQL**：`store.list_papers()` 用 `EXISTS` 相关子查询在一条 SQL 里判定中文译文；`store.library_stats()` 用单条聚合 SQL 统计 7 项计数，不再逐篇 `chunks_of()` 或触发 BM25 索引构建；`GET /api/papers/{id}` 只取 `_DETAIL_COLUMNS` 必要列。`GET /api/health/deep` 逐项自检 DB、pgvector 版本、磁盘剩余、OCR 模块可加载性、近 5 分钟 worker 心跳，单项失败独立记录，不整体 500。

**接口预算实测**（`backend/scripts/bench_stage3.py`，TestClient 打真实 ASGI 路由与真实数据库，预热 3 次后测 N 次；P95 单位 ms）：

| 接口 | 预算 | SQLite P95 | PostgreSQL P95 | 结论 |
|---|---:|---:|---:|:---:|
| `GET /api/papers` | ≤ 800 | 96.46 | 180.59 | 达标 |
| `GET /api/papers/stats` | ≤ 300 | 194.58 | 52.42 | 达标 |
| `GET /api/papers/{id}` | ≤ 500 | 86.78 | 68.14 | 达标 |
| `GET /api/health/deep` | — | 51.17 | 53.29 | 达标 |
| `POST /api/chat` | ≤ 2000 | 333.33 | 331.59 | 达标 |
| `POST /api/agent/run` | ≤ 1000 | 115.01 | 61.84 | 达标 |
| `POST /api/papers/upload` | ≤ 3000 | 86.95 | 101.64 | 达标 |

`stats` 由「逐篇读入 Python + `index_stats()`」改为单条聚合 SQL 后：SQLite 平均 746.99ms → 124.95ms（下降 83.3%），PostgreSQL 平均 2753.16ms → 34.04ms（下降 98.8%）。报告与机器可读结果见 `data/reports/stage3_perf_20261206_1749_sqlite.md`、`data/reports/stage3_perf_20261206_1750_pg.md` 及同名 `.json`。压测脚本会清理自造 job、临时 PDF 与 `/api/agent/run` 受理产生的未终态 `runs` 记录，不污染演示库。

**验收命令与结果**：

```bash
cd backend
python -m pytest -q                                   # SQLite：135 passed（阶段 3 结束时）
DATABASE_URL=postgresql://research:research@localhost:5432/research \
  python -m pytest -q                               # PG：135 passed
python scripts/bench_stage3.py                       # SQLite 预算报告
DATABASE_URL=postgresql://research:research@localhost:5432/research \
  python scripts/bench_stage3.py                    # PG 预算报告
cd ../web
npx tsc --noEmit                                     # 通过
npm run build                                        # 11 个页面构建通过
```

新增 `backend/tests/test_stage3.py`（12 项）覆盖阶段常量、ETA、单条 SQL、`health/deep` 单项失败隔离、SSE 首帧与 `on_phase` 回调；演示库 23 篇论文 / 8527 chunks / 51 条 runs 在双后端均保持原状。

## 6.9 阶段 4：压测、浏览器兼容与并发缺陷修复

阶段 4 只做两件事：把「并发下会坏」变成「并发下有数」，把「浏览器兼容」变成可枚举清单。**检索质量参数一个都没动**，这条用等价性比对证明（见本节末）。

**压测暴露的真问题**：50 并发下 388 个上传任务里 **207 个查不到（404，53.35%）**，整体错误率 **12.97%**。根因不是算力，是三个串行阻塞点：

| 问题 | 根因 | 修法 |
|---|---|---|
| 列表接口 22ms 花在序列化 | `list_papers()` 每次现查 + FastAPI `jsonable_encoder` 逐字段编码 | 按 `graph_version()` 缓存**预序列化的 JSON 字节 + gzip**，命中直接 `Response(content=...)` |
| 检索 P95 1.8s 而 CPU 只有 188% | `_load_index()` 每 2s 过期重建 BM25，重建期间持锁，检索全排队 | 改 **stale-while-revalidate**：过期后旧索引继续服务，只让一个后台线程重建 |
| 任务 404 一半 | 基线把 job 存在进程内字典，多 worker 之间不共享 | 阶段 1 的 `jobs` 表 + 每受理即落库（本阶段补的是压测侧不再丢样本） |
| 启动偶发死锁 | PG 初始化每条语句抢一次池连接 | 单连接顺序建表；池上限 8 → `DB_POOL_MAX=24` |
| OpenBLAS `MemoryError` | 多进程解析各自开满线程 | `app/__init__.py` 钉住 `OMP_NUM_THREADS`，解析进程池改 `spawn` + `max_workers=1` |

**两轮压测实测**（locust，同机，写克隆库 `research_load`，跑完即清理；预算按提示词口径）：

| 指标 | 50 并发 × 300s | 100 并发 × 180s | 预算 |
|---|---:|---:|:---:|
| 总请求 / 失败 | 5375 / 0（0.00%） | 3228 / 0（0.00%） | 错误率 <1% ✅ |
| 吞吐 | 17.93 req/s | 17.98 req/s | — |
| `GET /api/papers` P95 / P99 | 890 / 1700ms | 4100 / 7200ms | <800 / <1500 ❌ |
| `POST /api/chat` P95 | 5400ms | 15000ms | <2000 ❌ |
| `GET /api/papers/{id}` P95 | 900ms | 4400ms | <500 ❌ |
| `POST /api/papers/upload` P95 | 3500ms | 18000ms | <3000 ❌ |
| job 可查终态 | 100%（569/569，404 **0**） | 40%（122/305，404 **0**） | 100% ❌ |
| RSS 峰值 / CPU 峰值 | 624MB / 194% | 663MB / 215% | 无 OOM ✅ |

结论要分开说：**正确性达标，延迟预算未达标**。404 从 53% 归零、错误率从 12.97% 归零是这一阶段真正修掉的东西；延迟没进预算的原因写在报告里——100 并发下 CPU 只有 215%（12 核），瓶颈是 embedding 推理与解析进程池串行排队，不是 CPU 打满，也不是检索权重的问题（检索质量另有用例锁死）。100 并发那轮 183 个任务结束时仍在 `queued/running`，属于吞吐上限而非丢任务，报告里如实标成 ❌ 而不是抹平。

**改造前后对照的读法**：基线 P95 看着更低（列表 500ms vs 890ms），但它有 53% 的请求在「查不到任务」上快速失败、13% 直接报错——**失败比成功快**，两者不可直接比。可比的是错误率（12.97% → 0%）、404 比例（53.35% → 0%）与吞吐（20.94 → 17.93 req/s，-14.4%）。

**检索质量硬约束**：`store.hybrid_search` 为性能改过实现（只物化可能入结果的候选，不再为 8527 个 chunk 都建字典），所以不靠「没动常量」自证，而是用基线跑出的 5 条固定查询做等价性比对——**top-10 逐条完全一致，顺序也一致，top-1 全对**。脚本 `backend/tests/load/retrieval_equiv.py`，基线数据 `data/reports/_retrieval_before.json`。

**浏览器兼容**：`compat.spec.ts` 6 条 + `library.spec.ts` 3 条 × 4 个项目（chromium / firefox / webkit / 375×812）+ 1 条登录夹具 = **37 passed（2.0m）**，覆盖首页渲染、列表非空、上传入口可聚焦、375px 无横向溢出、窄屏弹窗不超出视口、流式前提能力、折叠列表与两级分类筛选。清单与降级策略见 [`docs/browser-support.md`](docs/browser-support.md)。注意 `webkit` 是 Windows 上的 WebKit + 视口模拟，**不是真机 iOS**，文档里单独列了「这套冒烟测不到什么」。

**验收命令**：

```bash
cd backend
python -m pytest -q                                   # SQLite：140 passed（阶段 4 结束时）
DATABASE_URL=postgresql://research:research@localhost:5432/research \
  python -m pytest -q                               # PG：140 passed
python tests/load/run_load.py --mode new --users 50 --duration 300 --port 8010
python tests/load/run_load.py --report                # 出 data/reports/report_*.md
python tests/load/retrieval_equiv.py                  # 检索质量等价性
cd ../web
npm run typecheck
npm run test:compat                                   # 独立启动测试服务、运行并收尾
```

Windows 上请使用 `npm run test:compat`，不要直接让 Playwright 自行启动和关闭测试服务。每轮的隔离数据库、日志和失败产物位于 `data/pw/`，不会使用演示库。若默认 Python 未安装后端依赖，在 PowerShell 先设置 `$env:PYTHON = "解释器的完整路径"`。测试项目和真机验收范围见 [浏览器兼容说明](docs/browser-support.md)。

### 账号体系后的压测复测（6.9 的结论对新架构不再成立，重跑）

上面那两轮是**账号体系之前**跑的：所有接口匿名可打。加完鉴权后，原来的
`locustfile.py` 一个会话都不建，312 个请求会全部 401——量到的是「鉴权中间件
有多快」，业务延迟一条都没有。改造三处：

1. `on_start` 先拿会话：配了 `LOAD_ACCOUNT` / `LOAD_PASSWORD` 走真实登录
   （顺带压 argon2 这个 CPU 热点），没配则 `POST /api/auth/guest`。游客与
   注册用户权限相同，且每个虚拟用户一份数据，天然隔离；
2. 论文 id 缓存从模块级 `_STATE` 挪到实例上——跨用户共享会拿到别人的 id，
   详情请求全 404，看起来像接口坏了；
3. 进度轮询只查**自己**创建的 job。第一版共用全局 `_JOBS`，60 秒就积了
   **14 条 404**，全是「A 拿 B 的 job_id」——这恰恰证明隔离是对的，记成
   「任务查不到」属于误报。

复测（10 并发 × 60s，SQLite + 独立数据目录）：

```
Aggregated  312 reqs  0 failed (0.00%)  P50 82ms  P95 220ms  P100 350ms
POST /api/auth/guest (setup)  P50 190ms  P95 270ms
GET  /api/papers             P50 63ms   P95 120ms
POST /api/chat               P50 110ms  P95 160ms
POST /api/papers/upload      P50 140ms  P95 230ms
GET  /api/jobs/{id}          P50 66ms   P95 116ms     ← 404 归零
```

两条 SLA（第 5 节）：

```bash
python scripts/bench_auth_sla.py --base http://127.0.0.1:8000 \
  --data-dir ../data/sla --create --n 60
# 登录接口 60 次成功 / 0 次失败
# min 280ms  p50 337ms  p95 388ms  max 397ms   PASS  P95 < 500ms

node web/scripts/measure_login_perf.mjs      # 生产构建，每次新建上下文避开缓存
# 中位数：LCP 168ms / load 174ms / 墙钟 179ms  PASS 首屏 < 1500ms
```

首屏不能只看 TTFB（18–42ms）：登录页是 client component，`curl` 量到的是
HTML 到手，真正「看得见」要等 hydration 后的 LCP。


---

## 6.10 阶段 A：文库折叠、按页加载与自动分类

这一阶段解决的是「文库一打开就把所有东西塞给浏览器」：列表带着整份页面几何、
每张卡片都去拉封面、541 页那篇进阅读页一次性拉 3605 个块。改造后：

| 位置 | 改造前 | 改造后 | 实测 |
|---|---|---:|---:|
| `GET /api/papers` 响应体 | 245KB（含 meta）/ 100KB（阶段 4 瘦身后） | 只回 9 个字段 | **6.2KB**（23 篇） |
| 首屏封面请求 | 一屏 N 个 `/api/thumbnails/` | 折叠时不请求，展开才 1 个 | 浏览器断言为 0 |
| 541 页论文首屏 chunks | 1851KB / 3605 块 | 20 页一片，滚动再取 | **52.2KB / 79 块** |

**列表 → 折叠行**：一行 48px，只放「序号 · 标题 · 分类徽标 · 页数 · 状态」，
点击原地展开（accordion，同时只开一行），展开时才调 `/summary` 拿作者、venue、
摘要前 200 字与封面。作者/摘要为什么不在列表里：23 篇里同时最多 1 篇展开，
合进列表等于为 22 篇白算。

**分类**（`services/taxonomy.py` + `services/classify.py`）：**两级**，一级是学科、
二级是方向（可空），入库时在 `dedup` 之后、`embedding` 之前多一个 `classifying` 阶段。

为什么改成两级：最初的 7 个类目（AI/ML、CV、NLP、系统、数据、HCI、其他）本质是
**计算机科学的子方向**，把它们当大类，数学/物理/化学/生物/医学论文只能显示「其他」，
筛选条形同虚设。现在一级 12 个学科（数学、物理与天文、化学与材料、生命科学、
医学与健康、地球与环境、工程与技术、计算机科学、经济与管理、人文与社会科学、
交叉学科、其他），二级 62 个方向；老的 7 个 key 全部降级为 `cs` 下的方向，
`init_db()` 里就地迁移（幂等），升级后老库不需要手工处理。

LLM 优先（`temperature=0` + 固定候选集，保证同一篇论文重复分类结果一致），
LLM 不可用或返回非法值时降级到关键词规则表（约 200 条，覆盖全部 12 个学科）。
规则表按「专指词 3 分 / 通用词 1 分，标题命中 ×2」加权——不加权会出典型的错判：
ViT 标题里 `transformers` 与 `image recognition` 各命中一次，等权时按优先级会归成
「自然语言处理」。`category_source='manual'` 的论文永不自动覆盖。

前后端的中文名只有一份真相：`taxonomy.py` 生成 `web/lib/taxonomy.ts`，
`tests/test_taxonomy.py` 比对磁盘文件，改分类忘了重新生成会直接测试失败。

**验收命令**：

```bash
cd backend
python -m pytest -q                                   # 全量后端回归（462 passed / 20 skipped）
python scripts/backfill_taxonomy.py                   # 预演：补二级 / 重跑「其他」
python scripts/backfill_taxonomy.py --apply           # 落库
python scripts/backfill_taxonomy.py --all             # 预演：全库重跑（规则表大改后用）
# 浏览器：起服务 → 37 条用例（含登录夹具）→ 收服务
powershell -ExecutionPolicy Bypass -File scripts/uitest.ps1
```

浏览器侧 `web/tests/library.spec.ts` 锁住四条可测量行为：首屏列表响应 <30KB 且零封面请求、
展开才出现 1 个封面 + 1 个 summary 请求、accordion 同时只开一行、375px 展开后无横向溢出。

### 文库筛选交互（v1.6 → v1.11，全部在数据库层）

| 交互 | 实现 | 为什么这么设计 |
| --- | --- | --- |
| **每类最多 5 篇** | 概览模式用 `ROW_NUMBER() OVER (PARTITION BY category)` 在 SQL 里给每个一级学科内部编号，外层 `WHERE rn <= 5` | 截断在数据库完成，不是前端切片；文库再大，首屏也只传一页 |
| **切换学科/方向不解除上限** | 一级学科、二级方向都只是「在哪一类里看」的浏览维度 | 选中「计算机科学」仍是该类概览（5 篇），不会把整类一次铺开 |
| **加限制条件才看全部** | 关键词 / 年份 / 状态 / 译文 / 扫描件任一生效即解除上限，返回**该条件命中的全部** | `total_all` 与返回集同在一个 `WHERE` 下计数，不会混入无关论文 |
| **年份多选** | `year=2022,2021` → `p.year IN (?,?)`；非法值丢弃 | 一次查询命中多年份，顺序无关，缓存桶键按归一化后的逗号串算 |
| **年份选项来自全库** | 响应里的 `available_years` = 该用户全库 distinct 年份，与当前筛选无关 | 若从「当前这页论文」取年份，一筛空下拉就只剩空选项，用户再也换不回别的年份 |
| **不跳屏** | 改筛选时**不换骨架屏**（保留旧列表 + 一行「筛选中…」），列表区 `min-height` 兜底，筛选条 `sticky` 固定视口顶部，改条件后视口留在筛选条下方 | 骨架屏整块替换列表会让内容高度突变，视觉上就是一次跳屏 |
| **年份浮层下拉** | 点「年份」弹出**浮层**（`position:absolute`，不撑开筛选条、不占整行），可多选；点外部或 Esc 关闭 | 与「全部状态」原生下拉同一观感；浮层展开前后筛选条高度不变（实测 88px → 88px），所以不会因开合引起跳屏 |
| **默认落点** | 一级学科条不提供「全部」，进文库默认显示「计算机科学」 | 「全部」会让首屏变成跨学科散列表，看不清文库里到底有什么 |
| **上传后立刻可见**（v1.17 新增） | 任务终态带 `result.category`；前端收到后**自动切到该论文所在分类**；分类条显示各学科篇数徽标；当前分类为空时给出「你的论文在其它学科：数学（1 篇）」+ 一键跳转 | 论文按内容自动归类，默认视图锁定「计算机科学」。用户传一篇数学论文 → 归到「数学」→ **默认视图里这篇根本不出现**，列表空、界面却提示「已加入文库」——用户据此判定「上传失败」。这是「别人用不了、论文传不上去」的真实根因 |
| **分类计数全库口径** | 列表接口返回 `category_counts`（该用户各一级学科篇数，与当前筛选无关） | 用户一眼看出「哪一类有几篇」，不必挨个点分类条去试；空态也能准确区分「文库真空」与「只是当前分类没有」 |

## 6.11 阶段 B：用户体系与数据隔离

这一阶段解决的是「谁能看到哪些论文」。改造前整套系统是单租户的：`papers` 没有
归属，检索索引是全局单例，图片按文件名直接出，`jobs` 无主——任何拿到 id 的人
都能读到别人的文献。现在隔离落在后端，前端不承担任何安全职责。

### 账号模型

四张表：`users` / `sessions` / `login_attempts` / `verification_codes`；
9 张业务表（papers / chunks / refs / translations / runs / jobs / arxiv_tracks /
track_runs / graph_cache）全部加 `user_id` + 复合索引。

| 项目 | 做法 | 为什么 |
|---|---|---|
| 密码哈希 | argon2id，`time_cost=2 / memory_cost=64MB / parallelism=2` | 提示词 5 节的下限；实测单次 40–60ms，`/api/auth/login` P95 不破 500ms 预算 |
| 会话 | 32 字节 `secrets.token_urlsafe`，**库里只存 `sha256(token)`** | 库被拖走也换不出可用 cookie |
| cookie | `httpOnly` + `SameSite=Lax` + `Secure`（`COOKIE_SECURE=1`） | 前端 JS 读不到 token，XSS 拿不走会话 |
| 登录失败 | 连续 6 次锁 15 分钟（账号 + IP 双 key，`login_attempts` 表） | 不引 Redis，单机与多 worker 都能用 |
| 防探测 | 账号不存在也走一遍哈希；失败文案统一「账号或密码错误」 | 否则登录接口就是账号枚举器 |
| CSRF | 非安全方法（POST/PUT/PATCH/DELETE）校验 Origin/Referer，不符 403 | 挂在 `get_current_user` 同一个依赖里，不做中间件，避免新接口漏挂 |
| 注册查重 | `POST /api/auth/register` 409；并发注册由唯一约束兜底 | 4.11 第 8 条 |
| 验证码消费 | `UPDATE ... WHERE id=? AND consumed_at IS NULL` 由 rowcount 定胜负 | 「先查未消费再更新」会让两个并发请求消费同一个码 |

**密码规则**（后端强制，前端只做实时三点提示）：
`^[A-Za-z0-9!.,?]{8,32}$` + 「字母 / 数字 / 符号」至少两类 + 不在弱密码表。
`abc12345` 通过，`12345678` / `abc123@x` / `ab1!` / `password` 全部拒绝。

> **一处规则冲突，按验收走**：提示词 4.4 把 `abc12345` 举为弱密码，而 4.11 第 6 条
> 又要求它能通过。这里以验收样例为准——弱密码表**刻意不含** `abc12345`，
> `backend/tests/test_auth_password.py::test_weak_password_list_does_not_contain_accepted_sample`
> 锁住这一点，避免以后有人「顺手」加回去把验收打穿。

### 游客策略

`POST /api/auth/guest` 建 `guest_` 前缀账号，24 小时后到期。数据是**真删**，
不是打标记（`services/purge.py`）：业务表 10 张逐表 DELETE → 会话 → 用户行 →
`data/users/{uid}` 整个目录 rmtree → 进程内索引缓存 `forget_user`。
三个触发点：游客主动登出、应用启动扫一次、每 10 分钟后台线程兜底
（用户直接关浏览器不发登出请求时靠这个）。会话本身也带 `expires_at` 校验，
所以扫描前超时游客也已经进不来了。

### 越权防护清单（对应 4.9 的 14 个泄漏点）

| # | 泄漏点 | 处置 |
|---:|---|---|
| 1 | `list_papers` 全表 | 所有列表 SQL 首条件 `WHERE user_id=?` |
| 2 | `paper_meta / chunks_of / refs_of / delete_paper` 只按 paper_id | 全部加 `user_id` 参数，双条件查询；接口层先 `paper_meta(user, id, columns="id")` 校验，非本人一律 404 |
| 3 | `delete_all_papers` 全表删 | `DELETE ... WHERE user_id=?`；`batch-delete` 混入别人 id 时只删自己的 |
| 4 | `_load_index()` 全局向量缓存 | 缓存按 put/get 分槽 `_caches[user_id]`，装载 SQL 带 `WHERE user_id=?`；PG 稠密分支 SQL 也带 `AND user_id=%s` |
| 5 | `_sec_cache` | 同上，`_sec_caches[user_id]` |
| 6 | `graph_cache` 全局版本号 | 版本号保持全局单调，但「当前版本」按 `MAX(version) WHERE user_id=?` 取；不重建复合主键 |
| 7 | `/{id}/pdf` | 归属校验 + 路径探测只认 `data/users/{uid}/uploads/`（老 `data/uploads/` 仅在本人的行存在时只读回源） |
| 8 | 图片接口静态文件名 | `/api/figures/img/{name}`、`/api/thumbnails/img/{name}` 只在该用户目录里找；文件名白名单防穿越 |
| 9 | `data/uploads/` 全局目录 | 落盘改 `data/users/{uid}/{uploads,thumbnails,figures,artifacts}` |
| 10 | `jobs` 无主 | `jobs.get_owned(user, id)` 对外唯一入口；SSE 建流前先校验 |
| 11 | `arxiv_tracks` + 定时任务 | 表加 `user_id`，主键编入归属 `base_id@uid[:8]`；定时循环按 `_active_user_ids()` 逐个刷 |
| 12 | `runs` | 列表/详情/删除/清空全部带 `user_id` |
| 13 | `refs.matched_paper_id` 跨用户指向 | 该列目前无人写入；一旦要写，必须同时带 `user_id` 条件（代码注释已标注） |
| 14 | `feedback.user_id` 由前端传 | 改为从会话取，前端传的 `user_id` 一律忽略 |

另外补了两处同类问题：`/api/copilot/csv` 的 `path` 分支原来可读任意本地文件，
现限制在 `DATA_DIR` 内；`/api/code/artifact/{name}` 的产物目录从全局
`data/code_artifacts` 改到 `data/users/{uid}/artifacts`（文件名带随机 token
「猜不到」不等于隔离）。

还有一处不属于越权、但同样会让用户看到「不该看到的东西」：**删除后的缓存失效**。
`DELETE /api/papers` 原来把版本号递增交给后台线程（`async_cleanup=True`），
于是「清空文库已返回 200」和「列表缓存真正失效」之间有窗口——真实 uvicorn 下
紧接着的 `GET /api/papers` 会命中旧缓存桶，把已删的论文照旧列出来，用户以为没删掉
再点一次。现在拆成两半：`bump_version` / `bump_graph_version` / `reset_list_cache`
（内存自增 + 两条小 SQL + 清字典）在**返回前同步**做完，只有删文件这种磁盘 IO
才放后台。`test_authz.py::test_clear_library_invalidates_cache_before_returning`
按**执行线程**断言，改回后台线程立刻红。

### 双后端一致性

数据层同时支持 SQLite 与 PostgreSQL + pgvector，两处方言差异单独收口：

- 占位符：SQLite `?` → PG `%s`（`db._pg_translate`）；
- 布尔列：SQLite `1/0` → PG `TRUE/FALSE`。写库统一走 `db.as_bool()`，
  拼 SQL 走 `db.bool_sql()`——直接写 `is_guest=1` 在 PG 会报
  `operator does not exist: boolean = integer`，游客清理会静默失效。

### 验收输出

```bash
cd backend
python -m pytest -q                                   # SQLite: 371 passed, 22 skipped
# 双后端都跑：
DATABASE_URL=postgresql://research:research@localhost:5432/research \
  python -m pytest -q                                 # PostgreSQL: 371 passed, 22 skipped
python scripts/migrate_add_users.py --dry-run          # 预演
python scripts/migrate_add_users.py                    # 落库
```

4.11 第 1–9 条端到端实测（两个真实注册账号 + 一个游客，跑在独立数据目录上）。
脚本已留在仓库里，可重复跑：

```bash
DATA_DIR=<repo>/data/accept_b python -m uvicorn app.main:app --port 8012   # 终端 1
DATA_DIR=<repo>/data/accept_b python scripts/accept_stage_b.py            # 终端 2
```

```
4.11-1  A 文库 ['821ba5175c23'] / B 文库 ['38f8cf62d889']，无交集
4.11-2  14 条论文接口（papers/{id} / chunks / pdf / summary / refs / refs/quality /
        export / figures / figures/1/image / figures/{id}/{n} / thumbnails /
        category / drill / DELETE）→ 全 404
4.11-3  drill 任务 4 条 + ingest 任务 7 条 → 全 404；B 自己取同一个 id 仍是 200
4.11-4  A 问「RoBERTa 的 dynamic masking…」，sources = 空集，B 的正文没出现
4.11-5  A 清空 deleted=1 → 立刻再读 A 剩 0 篇；B 那篇还在、uploads 目录还在
4.11-6  abc12345 ✅ / abcdefg! ✅ / 12345678 ❌ / abc123@x ❌ / ab1! ❌ / password ❌
4.11-7  游客 1 篇 → 退出 purged={papers:1, chunks:313, files:true}；
        papers/chunks/users 计数全 0，users/{uid} 目录不存在，旧 cookie 401
4.11-8  并发两次：[200, 400]，库里只有 1 个该账号；补一条新码再注册 → 409
4.11-9  前 6 次 401，第 7 次 429「尝试次数过多，请 15 分钟后再试」，
        锁定期内正确密码也拒
```

> 4.11 第 8 条的口径说明：两个请求**同时**打进来时，输家可能拿到 409（对方已把账号
> 建出来）或 400「验证码已使用」（同一个码只能被消费一次，输家抢先消费时账号还没
> 提交）。两者都是明确的 4xx、都不会建出第二个账号；顺序重试（拿到新码再注册）
> 稳定返回 409。这里没有为了凑一个固定的 409 去放宽验证码语义。

演示库（23 篇）存量归属实测：

```
待归属行数：papers 23 / chunks 8527 / refs 1139 / translations 1177
          runs 51 / jobs 0 / arxiv_tracks 67 / graph_cache 1 / feedback 0   合计 10985
已创建系统账号 legacy@local（is_active=false，不可登录）
已把 10985 行挂到 legacy@local（86d17d11776277595a8c781ba3e37bc8）
剩余未归属：0
```

再跑一次输出「待归属行数」全 0，确认幂等。`legacy@local` 的 `password_hash` 是
`!disabled` 哨兵，密码校验恒失败——它的作用是「别让老数据变成孤儿」，不是给人登录的。
要把存量挂到真实账号上：`python scripts/migrate_add_users.py --owner you@example.com`。

演示/评测时还需要一步「接管」：第一次迁移已经把存量挂给 `legacy@local` 了，再跑
`--owner` 只会看到「待归属 0 行」。`--take-over-legacy` 负责第二种搬法
（把已归属 legacy 的数据整体转给目标账号），可以配合 `--create` 一条命令建号：

```
$ python scripts/migrate_add_users.py --owner 15182200051 --create --take-over-legacy
待归属行数：全部 0
已创建账号 15182200051（id=87ea22d2…）
  初始密码：Demofb4e8c!2       ← 只显示这一次
已把 legacy@local 名下的 10985 行转给 15182200051
剩余未归属：0
用 15182200051 登录后即可在自己的文库看到这批文献。
```

实测该账号登录后 `/api/papers` 返回 23 篇、`/stats` 为 23、任意一篇的
`/summary` 与 `/chunks?from_page=1`（79 块）均正常。

越权用例（`backend/tests/test_authz.py`）从 OpenAPI 路径表**实时**取全部 77 个接口，
非公开的逐个断言「无 cookie 401 / 伪造 cookie 401」，再用两个用户跑 18 条论文类 +
13 条任务类越权矩阵，全部要求 404。以后新增接口忘了挂鉴权，这个测试会直接红。

`22 skipped` 是显式声明的公开接口（健康检查、登录注册、验证码、登出等）——
白名单写在测试文件里，想公开必须改这里并写清理由。

### 依赖外部资质的可选项（代码已就绪）

- **公网投递（4.11 第 10 条剩余部分）**：本地已跑到「后端真发信 → SMTP 真收信
  → 从信里取码 → 注册成功并登录」，STARTTLS / AUTH / MIME 双版 / 错码反证全部
  实测，见 6.13。**只差公网这一段**：QQ、163 能否真收到、会不会进垃圾箱，需要
  一组真实授权码。配好 `SMTP_*` 后跑 `python scripts/accept_smtp_e2e.py --real`
  即可补齐，代码路径无需改动。
- **短信通道**：需企业资质，个人主体无法完成模板报备。未配置时
  `GET /api/auth/channels` 返回 `sms:false`，前端手机号选项置灰，后端 400 明确报错。
- **阶段 C（前端登录体验）**：C-0（同源）、C-1（`/login`）、C-2（守卫 / 401 拦截 /
  用户菜单 / 设置页）、C-3（Playwright 登录夹具）、C-4（游客提示条）、
  C-5（375px 复核）、C-6（找回密码入口）、C-7（游客数据迁移）均已完成，见 6.12。

## 6.12 阶段 C：前端登录体验

### C-0 同源：不先做这一步，登录页写了也是假的

阶段 B 的会话 token 只活在 httpOnly cookie 里，属性 `SameSite=Lax`。而浏览器
判定「同站」看的是 registrable domain，**不看端口**——所以前端在
`localhost:3000`、后端在 `127.0.0.1:8000` 时，这是跨站请求，Lax 不发送 cookie。

症状很容易被误判成「后端没存住会话」：登录接口返回 200，紧接着
`GET /api/auth/me` 401。实测复现（真实 Chromium，页面在 `localhost:3100`）：

```
同源   fetch /api/auth/me                    → 200
跨站   fetch http://127.0.0.1:8000/api/auth/me → 401   ← 旧架构的症状
```

**做法**：新增 `web/app/api/[...path]/route.ts`，把所有 `/api/*` 原样转发给后端，
浏览器只看到 `localhost:3100` 这一个源。三处细节不是可选项：

| 细节 | 不这么做会怎样 |
|---|---|
| 透传 `upstream.body` 而不是 `await upstream.text()` | SSE 被整体缓冲，进度条卡住、逐字输出一次性出现 |
| `getSetCookie()` 逐条 append | 多条 `Set-Cookie` 被合并成一条，登录 cookie 丢失 |
| 删除 `content-encoding` / `content-length` | 响应已被 undici 解压，长度对不上，浏览器解析失败 |

**没有用 `next.config.js` 的 rewrites**：实测它会把 `text/event-stream` 整体缓冲
（`app/api/agent/run/route.ts` 当初就是为绕开这一点单独写的，现已合并进 catch-all）。
旧的 `/api/backend/:path*` 前缀一并去掉，`public/health.js` 改走 `/api/health`。

**46 处调用点一行没改**。`lib/apiBase.ts` 改成恒返回 `""`，`${apiBase()}/api/x`
自然变成 `/api/x`。逐处去改反而是最容易出错的做法——`<img src>`（封面、figure）、
`<a href>`（PDF 原文、导出 md/html）这些不走 `fetch` 的地方恰恰是最容易漏、
且漏了就 401 的（图片全白、点开报错）。分布：

| 通道 | 处数 | 同源后是否自动带 cookie |
|---|---|---|
| 裸 `fetch` | 37 | 是（默认 `same-origin`） |
| `<img src>` | 3 | 是（子资源同源） |
| `<a href>` | 4 | 是 |
| `lib/http.ts` 封装内部 | 2 | 是（另显式设了 `credentials:"include"` 兜底跨域部署） |

**代价（如实记录）**：请求经 Node 中转一次，后端看到的 `request.client.host`
统一是 `127.0.0.1`，按 IP 的限流（验证码每小时 10 条）在开发环境会把所有本机
用户算成同一个。生产应在 nginx 层设置 `X-Forwarded-For` 并让后端信任该头。

验收脚本 `backend/scripts/accept_stage_c_proxy.py`，**18/18 通过**，覆盖健康检查、
`Set-Cookie` 四项属性、上传（multipart 流式）、PDF 下载、导出、图片、SSE 逐帧：

```
Set-Cookie: rc_session=…; HttpOnly; Max-Age=604800; Path=/; SameSite=lax
上传 109KB → 200，6.3s
/pdf     200 application/pdf 112084 bytes  disposition="1409.3215.pdf"
缩略图    200 image/png 751615 bytes
SSE      首帧 +0.045s（整段任务 1.1s 才结束）→ 逐帧透传
```

真实浏览器侧另测（`document.cookie` 与 cookie 归属，这两条 curl 证明不了）：

```
document.cookie = ""                                     ← httpOnly 生效
浏览器 cookie: rc_session domain=localhost httpOnly=true sameSite=Lax
```

### C-1 登录页

`web/app/login/page.tsx` + `auth.css`，不引入任何 UI 组件库，复用 `globals.css`
的 CSS 变量。左侧深色渐变 + 网格 + 光斑（纯 CSS，无图片），右侧 16px 圆角卡片。

几个不显眼但影响体验的处理：

- **Tab 共用同一个 `account` 状态**：在登录页填了账号发现没注册、切到注册页，
  账号还在。这是最容易被骂的细节。
- **`next` 参数校验**：只接受以单个 `/` 开头的站内路径。`?next=//evil.com` 是
  协议相对 URL，不校验就是开放重定向。
- **登录页要覆盖全局 `main` 的样式**：`globals.css` 给 `main` 设了
  `padding:28px; max-width:1440px`（正文页需要），不重置的话登录页四周会留一圈
  浅色边、左栏也贴不到屏幕边缘。
- **隐藏顶栏用 `:has()`**：`body:has(.auth-shell) .topbar { display:none }` 在 CSS
  解析阶段就生效，比「挂载后再给 body 加 class」少一次首屏闪烁。
- **本地没配 SMTP 时提前说**：两个通道都没配就显示「暂时无法获取验证码」，
  而不是让用户填完整张表才收到 503。

**密码规则前端复制了一份**（`web/lib/password.ts`），与 `backend/app/auth.py` 的
`ALLOWED / CLASSES / _WEAK` 逐条对应。理由是强度提示必须每次按键就有反馈，
但判定标准不能各写各的——后端仍是唯一权威，前端只用于即时提示与按钮禁用。

实测（真实 Chromium 点击、真实提交、真实跳转，23/23 通过）：

```
[1] 桌面 1440×900   左右两栏 718.6px / 665.4px，顶栏已隐藏
[2] Tab 切换        切到注册后账号仍在（keep@example.com）
[3] 密码三点        "abc"→1 点  "abc123"→2 点  "abc123!"→3 点
[4] 4.11 第 6 条    abc12345 可点 / abcdefg! 可点
                    12345678 禁用（还差一类字符）
                    abc123@x 禁用（只能使用字母、数字和 ! . , ? 四种符号）
                    ab1! 禁用（还差 4 位）/ password 禁用
[5] 验证码前置      空账号点获取 → 「请先填写正确的邮箱或手机号」
[6] 375×667        横向溢出 0px，左栏隐藏，卡片内显示品牌头
[7] 登录失败        「账号或密码错误」，贴在表单内，不是 alert
[8] 注册            /login → /，/api/auth/me 200（注册即登录，不回登录页）
[9] httpOnly        document.cookie 里没有会话 token
```

截图：[桌面登录](docs/screenshots/stage_c_login_desktop.png) ·
[桌面注册](docs/screenshots/stage_c_register_desktop.png) ·
[注册页密码提示](docs/screenshots/stage_c_register_weak.png) ·
[375px 登录](docs/screenshots/stage_c_login_375.png) ·
[375px 注册](docs/screenshots/stage_c_register_375.png)

### C-2 路由守卫、401 拦截与用户菜单

**middleware 不是安全边界**。它只判断 cookie 是否存在，不验签、不查库、不判过期；
删掉它数据一样不会泄漏——真正的权限在后端 `deps.get_current_user`。它的价值只是
省掉一次「白屏 + 401 往返」。

**matcher 必须排除 `/api`**，这条最容易漏：API 请求若被拦成 307 到 `/login`，
`fetch` 拿到的是 HTML，`r.json()` 抛 `Unexpected token '<'`，看着像后端崩了。

**401 拦截的三个约束**（`lib/http.ts`）：

| 约束 | 不做会怎样 |
|---|---|
| 已在 `/login` 就不跳 | 登录密码错的 401 会自己跳自己，页面变刷新循环，还看不到错误提示 |
| 并发只跳一次 | 首屏 5-6 个接口同时 401，`next` 参数被后到的覆盖成别的路径 |
| 用 replace 不用 assign | 后退回到已失效页面又被弹回登录页，像卡死 |

**退出用整页跳转**（`location.replace`）而不是 `router.push`：各页面有模块级缓存
（`app/page.tsx` 的 `coverCache`、`coverPending`），路由跳转清不掉，上一个账号的封面
URL 会带到下一个账号的页面上。

实测（未登录，不跟随重定向）：

```
/            → 307  /login?next=%2F
/settings    → 307  /login?next=%2Fsettings
/chat        → 307  /login?next=%2Fchat
/login       → 200
/api/health  → 200      ← 关键：不能被拦成 307
带会话 / 与 /settings → 200
```

截图：[用户菜单](docs/screenshots/stage_c_usermenu.png) ·
[账号设置](docs/screenshots/stage_c_settings.png) ·
[未登录被重定向](docs/screenshots/stage_c_guard_redirect.png)

### C-3 修好 Playwright 基线（阶段 B 遗留的债）

`web/tests` 原来**没有任何登录步骤**，阶段 B 让接口必须鉴权之后，`.paper-row`
再没出现过，24 条用例集体变红。修法是加登录夹具而不是逐条改断言：

- `tests/auth.setup.ts` 用一次真实登录把 cookie 存进 `tests/.auth/user.json`，
  四个 project 通过 `storageState` 复用；
- 数据走独立的 `data/e2e` 目录，不碰演示库；账号用迁移脚本创建（本地没配 SMTP，
  走不了验证码那条路），论文用真实上传接口灌两篇——accordion 断言需要两行；
- 顺带修了一条**假 skip**：`危险操作弹窗在窄屏可用` 只等 `.paper-row-body` 可见
  就去找删除按钮，而那里此刻还是骨架屏，`PaperCard` 要等 `/summary` 回来才挂载，
  于是每次都 `test.skip`——这条用例从来没真正跑过。改为等 `.paper-row-body .paper`
  之后，它在四个 project 上都真跑了。

```
之前：24 failed / 12 passed
现在：37 passed / 0 failed / 0 skipped（含 setup；复用已起服务时 40.8s）
```

**环境提示**：让 Playwright 自己拉起 `next dev` 时，Windows 上收尾会卡住（实测
20 分钟不退出，用例本身早已跑完）。先手动起前后端再跑（`reuseExistingServer`
会复用且不负责关闭），41 秒完成。

### C-4 游客提示条

顶部常驻一条浅黄提示：`游客模式 · 数据仅保留 24 小时，退出即清除`；右侧
「注册正式账号」直达注册 Tab，末尾标明「当前文库不会自动迁移」。登出后的缓存
清理在 C-2 已经接好（`sessionStorage`、旧 `rp_tracking_user`、整页跳转释放
模块级缓存），这里补的是那条常驻提示本身。

三个不那么直觉的决定：

1. **文案由后端给，前端不硬编码**。改 `GUEST_TTL_HOURS` 时不该还要去改一遍前端
   文案，所以 `GET /api/auth/me` 对游客额外返回 `notice`。只把登录响应里的
   `notice` 存进 state 是不够的：游客一刷新页面，登录那份响应早没了，提示条会
   凭空消失，用户还以为自己是正式账号。
2. **「注册保留数据」从 C-7 起变成真迁移**。C-4 当时只做提示与入口，并明确写
   「不会自动迁移」——按钮写着「保留」却悄悄丢数据，比不做更糟。现在 CTA 带
   `keep=1`，注册请求携带游客会话，后端把数据整体改名到新账号（见 C-7），
   文案才敢写「注册后这些文献会转到新账号」。
3. **登录页不显示黄条**（`body:has(.auth-shell) .guest-banner { display: none }`）。
   登录页是整屏两栏，顶上多一条会把左栏压得贴不到顶边；何况用户站在登录页时，
   「去注册」正是他正在做的事。

实测（`web/scripts/verify_stage_c_guest.mjs`，真实 Chromium，**20/20 通过**）：

```
POST /api/auth/guest → 200  notice=游客模式 · 数据仅保留 24 小时，退出即清除
GET  /api/auth/me    → 200  notice 相同，user.is_guest=true     ← 刷新不丢的依据
黄条文案：游客模式 · 数据仅保留 24 小时，退出即清除 注册并保留 1 篇 注册后这些文献会转到新账号
计算样式：bg rgb(255,251,235) / border-bottom rgb(253,230,138) / color rgb(146,64,14)
位置：在 <header> 之后、<main> 之前
刷新页面 → 黄条仍在（不依赖登录时那份响应）
点「注册正式账号」→ /login?mode=register，注册 Tab aria-selected=true，黄条不显示
退出登录 → 200，再进页面不再出现黄条
375×667：横向溢出 0px，flex-wrap=wrap，条高 60px（两行）
```

截图：[游客提示条（桌面）](docs/screenshots/stage_c_guest_banner.png) ·
[375px](docs/screenshots/stage_c_guest_banner_375.png) ·
[点「注册正式账号」后](docs/screenshots/stage_c_guest_banner_register.png)

**踩到的坑（值得记一笔）**：`next dev` 会给动态段路由 `app/api/[...path]` 现算一次
static paths，这一步要 fork 一个 jest-worker 子进程。在受限环境里那子进程起不来时，
`/api/*` 会整体 500 并在终端抛 `Failed to generate static paths ... Jest worker`，
而 `GET /api/health` 有时又恰好能用——很容易被误判成「代理写错了」。判别方法：
`next build && next start` 下同样的路径全绿，就说明是 dev 模式的 worker 问题，不是代码。
本仓库验收 UI 行为时优先用生产构建（上面这份结果就是 `next start` 下跑的）。

### C-5 375px 复核

窄屏不能只靠「截图看着还行」。这一轮把三条硬约束写成了断言，逐页跑一遍
（`web/scripts/verify_stage_c_mobile.mjs`，375×667 + 触屏）：

1. 页面不能横向滚动（`scrollWidth - clientWidth <= 0`）；
2. 单个元素不能宽出视口——只测 `document` 会漏掉「被某个 `overflow:hidden`
   祖先裁掉」的情况，所以先排除被裁的，再报真正撑开的元素；
3. 可点区域分两档：按钮/输入框 ≥ 36px，分类胶囊这类密集筛选 ≥ 32px
   （WCAG 2.5.8 AA 的线是 24，只是刚及格）。勾选框量的是它外面那层 `<label>`，
   15px 的方块本身不是点击区。

**横向溢出 0 处**（8 个业务页 + 登录/注册），但量出了 5 处偏小的拇指目标，
都修了：

| 位置 | 原来 | 现在 | 怎么改 |
|---|---|---|---|
| 顶栏账号入口 `.user-trigger` | 34px | 40px | 窄屏 `min-height` |
| 身份胶囊 `.role-pill` | 34px | 40px | 窄屏 `min-height` |
| 分类胶囊 `.cat-tab` | 26px | 32px | 窄屏 `min-height` + `inline-flex` 居中 |
| Agent 预设任务 `button.chip` | 26px | 32px | 同上，只对**可点的** chip 生效 |
| 登录页「记住我 / 同意条款」 | 21px | 32px | `.auth-check` 上下补 6px |
| 问答页「长文档分层检索」 | 21px | 36px | 行内 `minHeight` |
| 追踪页「当前用户」输入框 | 32px | 36px | 窄屏统一给 `input` 一个 `min-height` 下限 |

```
node web/scripts/verify_stage_c_mobile.mjs → 42 passed / 0 failed
```

### C-6 找回密码：补上「只有接口、没有入口」的那一半

后端 `/api/auth/reset/send` 与 `/api/auth/reset` 在阶段 B 就写完了，也有
`test_verify.py` 覆盖，但 `web/app/login/page.tsx` 里**一个 `reset` 都没有**——
用户根本点不到。接口测试全绿也测不出这件事，所以这轮补的是入口：

- 登录表单「记住我」右侧加「忘记密码？」，进入同一个卡片的第三个视图
  （`mode="reset"`，此时隐藏 Tab，顶部给「← 返回登录」）；
- 账号从登录框带过来，切视图不清空；
- 发码文案写「**若该邮箱已注册**，验证码已发送」——后端对未注册邮箱也返回
  200 但不发信，文案不能承诺必达，更不能提示「账号不存在」，否则这个接口
  就成了账号探测器；
- 重置成功后回登录 Tab，顶部绿色条「密码已重置，请用新密码登录」，账号保留；
- 倒计时逻辑与注册页共用 `useCountdown()`，两处各写一份必然有一处忘了清 interval。

实测（真 SMTP 收信 → 从 `.eml` 取码 → 改密 → 旧密码反证）：

```
node web/scripts/verify_reset_ui.mjs  → 20 passed / 0 failed
  PASS  登录表单里有「忘记密码？」
  PASS  Tab 在找回密码视图里隐藏
  PASS  账号被带过来（切视图不清空）
  PASS  提示「若该邮箱已注册」而不是承诺必达
  PASS  收到找回密码邮件 [【科研小助手】验证码 388674（5 分钟内有效）]
  PASS  回到登录页并提示密码已重置
  PASS  旧密码被拒且文案不区分账号是否存在 [账号或密码错误]
  PASS  新密码登录成功 [/]  顶栏是同一个账号 [找回密码实测]
```

### C-7 游客注册保留数据（4.7 加分项）

游客上传了一堆论文，点「注册」时最怕的是「数据没了」。现在这条路径是真迁移：
CTA 带 `?mode=register&keep=1`，注册请求本身带着游客会话（`optional_user`），
后端建完账号后调 `purge.transfer_user(guest_id, new_id)`。

实现上的两个取舍：

- **改 `user_id` + 搬目录，不复制**。复制要处理论文去重、翻译缓存、向量索引的
  重复写入，任何一处算错都会留下两份互相打架的数据。`transfer_user` 在一个
  事务里把 10 张业务表的 `user_id` 改成新账号，再把 `data/users/{guest}` 整棵
  目录搬过去，最后删游客行——是「改名」，不是「拷贝」。
- **文件搬失败不回滚数据库**。用户已经输过验证码、等过 60 秒，不该因为一张
  缩略图搬不动而白等；论文行已在新账号名下，最坏是封面打不开、重传即可。
  失败目录会打日志，而不是悄悄吞掉。

单元测试 `test_guest_transfer.py` 4 项（含反证：两个游客互不影响、无数据时
注册仍成功、匿名注册响应里不出现 `adopted`）：

```
python -m pytest tests/test_guest_transfer.py -q   → 4 passed
```

浏览器验收 `verify_guest_adopt.mjs`（真 SMTP 收码，11/0）：

```
PASS  CTA 写明保留数量 [注册并保留 1 篇]
PASS  备注承诺会转过去 [注册后这些文献会转到新账号]
PASS  落到注册 Tab 且带 keep=1
PASS  注册页提示会迁移 [检测到游客数据：注册完成后这些文献会自动转到新账号。]
PASS  新账号里能看到那篇 / 游客提示条已消失 / 当前身份是注册用户
```

三个坑，都值得记：

1. **测试库缺 `user_id` 列**。`TestClient` 不是 context manager，app 的 startup
   事件不触发，`init_db()` 从来没在这个临时库上跑过；老库缺列，迁移时直接
   `no such column: user_id`。修法是在测试的 autouse fixture 里显式 `init_db()`
   （幂等）。真实部署不受影响——uvicorn 启动一定走 startup。
2. **沙箱里异步上传会 `BrokenProcessPool`**。解析走 `ProcessPoolExecutor(spawn)`，
   子进程被环境杀掉。验迁移不需要任务队列，脚本改用 `sync=true` 同步解析。
3. **Playwright 的 `hasText` 对中文返回 0**。`locator(sel, {hasText:"游客数据"})`
   和 `.filter({hasText})` 都匹配不到，但 `allTextContents()` 明明拿得到；改成
   读 `textContent()` 再正则断言。

### 两个部署阻断（这轮顺手挖出来的）

**1. `requirements.txt` 漏了 `argon2-cffi`。** `app/auth.py` 直接
`from argon2 import PasswordHasher`，但依赖清单里没有它——本机恰好全局装过，
371 条测试全绿，把这个洞盖住了；`Dockerfile.backend` 只装
`-r requirements.txt`，镜像起来就是 `ModuleNotFoundError`。已补进去。
判别法：用一个**没装过 argon2** 的解释器起一次后端，或者直接看
`python -c "import argon2"` 是否通过。

**2. compose 的 `web` 没传 `BACKEND_INTERNAL`。** C-0 改成服务端代理后，
转发目标默认 `127.0.0.1:8000`——在 web 容器里那是它自己，症状是页面能打开、
所有 `/api/*` 502、登录页永远发不出验证码。已在 compose 里设为
`http://backend:8000`，并把 `route.ts` 的地址读取从模块顶层挪进函数：
`NEXT_PUBLIC_*` 会被 Next 在 build 时内联成字面量，顶层求值等于把 build 机器
的配置焊进产物，改环境变量重启也不生效。

反证（同一份产物，只改环境变量）：

```
BACKEND_INTERNAL=http://127.0.0.1:8021 → /api/health 200，/api/auth/me 401（未登录）
BACKEND_INTERNAL=http://127.0.0.1:9    → 502 {"detail":"后端不可达（http://127.0.0.1:9）：fetch failed"}
同源登录：POST /api/auth/login 200，Set-Cookie HttpOnly; SameSite=lax；/api/auth/me 200
```

### 阶段 C 收尾：回归

```
npx playwright test（chromium / firefox / webkit / mobile-375）→ 37 passed（54.1s）
web/scripts/verify_stage_c_guest.mjs                          → 20 passed
web/scripts/verify_stage_c_mobile.mjs                          → 42 passed
web/scripts/verify_reset_ui.mjs                                → 20 passed（C-6）
web/scripts/verify_guest_adopt.mjs                             → 11 passed（C-7）
```

C-4 的改动对正式账号零影响：`GuestBanner` 在非游客身份下直接返回 `null`，
`/me` 只在 `is_guest=1` 时多一个字段。

**又一个值得记一笔的坑**：加完 C-4 后重跑兼容冒烟，`chromium` 9 条全绿，
`firefox` / `webkit` / `mobile-375` 集体白屏、失败 37 条里占 28 条。trace 里
`/_next/static/css/app/layout.css` 返回 **308**，且 `Location` 少了 scheme，
浏览器把它当相对路径，于是 `/_next/...` → `/127.0.0.1:3100/_next/...` →
`/127.0.0.1:3100/127.0.0.1:3100/_next/...` 一路加长，脚本全部 404，页面白屏。

三条排查线索救了命：

- **服务端日志里连一条 308 都没有**——请求根本没到 Next，说明是浏览器侧的代理；
- `chromium` 全绿而 `firefox`/`webkit` 全红——Playwright 启动 Chromium 时默认带
  `--no-proxy-server`，另外两个内核会沿用环境变量里的 `http_proxy`；
- 沙箱环境确实有 `http_proxy=http://127.0.0.1:56300`。

修法：`playwright.config.ts` 在加载时把这几个代理变量从 `process.env` 删掉。
`proxy: { server: "direct://" }` **不行**——firefox/webkit 会把 `direct` 当代理
主机名，直接 `NS_ERROR_UNKNOWN_PROXY_HOST`。删完之后整套从 2.2 分钟提速到 54 秒
（原来每张页面都在等代理超时）。

## 6.13 验证码邮件实测（4.11 第 10 条）

提示词要的是「用真实邮箱收一次验证码完成注册」。手里没有 SMTP 授权码，所以把
这件事拆成两段做实，而不是含糊过去：

| 环节 | 覆盖方式 | 状态 |
|---|---|---|
| STARTTLS 握手 + AUTH 认证 | 本地自签证书 SMTP，后端仍走 `ssl.create_default_context()` 真实校验 | ✅ 实测 |
| 完整 MIME：text + html 双版、主题、发件人、收件人 | 收下原始报文逐项断言 | ✅ 实测 |
| 从信里取码 → 注册 → 登录 | 接口层与浏览器 UI 各跑一遍 | ✅ 实测 |
| 错码被拒、同一码不能复用 | 反证，防止「注册成功」与「收到信」只是碰巧 | ✅ 实测 |
| 公网投递：QQ / 163 是否真收到、会不会进垃圾箱 | 需要真实授权码 | ⏳ 待凭据 |

`mailer.py` 一个字没改。自签证书通过 `SSL_CERT_FILE` 进信任库，所以跑的是真
TLS、真认证，不是 mock。

### 怎么跑

```bash
# 接口层全链路：脚本自己起 SMTP + 后端，跑完自动退
cd backend && python scripts/accept_smtp_e2e.py

# 浏览器层：点「获取验证码」→ 从 .eml 取码 → 填表 → 注册即登录
pwsh scripts/run_smtp_ui.ps1 -Python <python>
node web/scripts/verify_smtp_register.mjs

# 有真实授权码后补最后一段
SMTP_HOST=smtp.qq.com SMTP_PORT=465 SMTP_USER=you@qq.com SMTP_PASSWORD=<授权码> \
  python scripts/accept_smtp_e2e.py --real
```

`backend/scripts/fake_smtp.py` 只实现 SMTP 里必需的四个命令（EHLO / STARTTLS /
AUTH / DATA），一百多行，不引第三方包——项目对依赖的态度是能不加就不加，验收
脚本也不该例外。

### 接口层实测

```
[1] 通道探测        email=true sms=false sms_provider=null
[2] 请求验证码      200 {ok:true, channel:"email", cooldown:60}  0.15s
[3] SMTP 真收到信   001.eml 2323 字节
    主题    【科研小助手】验证码 495718（5 分钟内有效）
    发件人  =?utf-8?b?56eR56CU5bCP5Yqp5omL?= <no-reply@local.test>
    收件人  smtp.e2e.1796820307@qq.com
    组成    text/plain + text/html
[4] 错码反证        400 验证码错误，还可尝试 4 次
[5] 用信里的码注册  200 user.account=smtp.e2e...@qq.com role=teacher
[6] 新账号直接登录  200
[7] 同码换账号复用  400
结果：17 passed / 0 failed
```

### 浏览器层实测（真实 Chromium）

```
[1] 落在注册 Tab，账号标签写明「仅支持邮箱」
[2] 填 13800138000 → 红字「短信通道未开通，请改用邮箱注册」，
    「获取验证码」禁用，占位符只提示邮箱
[3] 换邮箱 → 提示「验证码已发送到邮箱，5 分钟内有效」，按钮进入倒计时
[4] 从 003.eml 取到 371690
[5] 填码 + 密码 + 身份 + 昵称 + 勾协议，提交按钮可点
[6] 注册即登录：顶栏显示「SMTP 实测 / 教师」，落在 /
[7] 邮件 HTML 版 706 字符、纯文本版含验证码
结果：16 passed / 0 failed
```

截图：`docs/screenshots/stage_c_smtp_mail.png`（邮件原文，HTML 版渲染）、
`stage_c_smtp_registered.png`（注册成功后的顶栏用户区）、
`stage_c_smtp_phone_disabled.png`（手机号被拦住）。

### 两个坑

**一、EHLO 多行响应的最后一行必须用 `250 `（空格）收尾。** 我图省事全用了
`250-`，客户端认定「后面还有一行」，一直等，直到 `SMTP_TIMEOUT` 秒后抛出
`Connection unexpectedly closed: timed out`。最坑的是**服务端日志里一片安静**
——它正处于「等下一个命令」的正常状态，看起来完全健康。同样的症状还有第二个
来源：端口写死被上一次没退干净的进程占着，Windows 的 `SO_REUSEADDR` 让新进程
「绑定成功」但连接落到旧进程，旧进程跑的还是修复前那版代码。所以验收脚本现在
让系统分配端口（`serve(..., 0, ...)`），不再写死。

**二、验收脚本要自己起带 SMTP 配置的后端。** 直接连已经在跑的 8000 没用——
那个进程的 `SMTP_HOST` 是空的，`/api/auth/channels` 会如实返回 `email:false`。
`run_smtp_ui.ps1` 用独立 `DATA_DIR`（`data/smtp_ui`）起一套，不碰演示库。

---

## 6.14 安全加固（代码审查 P0/P1 逐条闭环）

阶段 A–C 交付后做了一次完整代码审查（后端 12,022 行、前端 7,277 行，并在独立
端口起干净实例实测），结论是「功能完成度够，安全与部署不够」。下面每一条都是
**先复现症状、再改代码、最后写测试钉住**，不是「加固了一下」这种模糊说法。

### P0（会被一句话问倒的四条）

| # | 改造前的实际症状 | 修法 | 验收 |
|---|---|---|---|
| 1 | 代码沙箱黑名单挡了 `subprocess/socket/open`，但 `os.open()`、`Path.read_text()`、`io.open()` 全是合法调用。**游客**免注册即可 `POST /api/code/run` 读 `C:/Windows/win.ini`，还能 `os.listdir` 列出别的用户的 PDF 目录 | 改成**模块白名单**（只允许 numpy/pandas/matplotlib/scipy 等）+ **运行时审计钩子**（`sandbox_runner.py`，`sys.addaudithook` 拦 open/listdir/socket/subprocess，写只允许工作目录，读只允许工作目录 + Python + 字体目录） | `tests/test_codeexec_sandbox.py` 26 条：读宿主文件 → `PermissionError`，`import os` → 拒绝，工作目录内读写/绘图仍可用 |
| 2 | `GET /api/auth/check-account` 免鉴权、无限流，直接回答「这个邮箱注册过没有」——而登录接口专门用「账号不存在也走一遍 argon2」防枚举，**一个接口在防、另一个在送** | 删除该接口；已注册邮箱在发码阶段改为收一封「该邮箱已注册」提示信（只有邮箱主人看得到）；注册流程改为**先消费验证码再判存在**，避免换个位置又把枚举装回来 | `test_check_account_endpoint_is_gone`、`test_register_does_not_reveal_existence_before_code` |
| 3 | Origin 校验挂在鉴权依赖里，所有**匿名写接口**天然豁免：`POST /api/auth/guest` 带 `Origin: https://evil.example.com` 返回 200；连点 8 次拿到 8 个游客账号 | 校验上移为 **HTTP 中间件**（所有非 GET 的 `/api/*`）；游客创建加 IP 频控（默认 5/小时）；上传加篇数/空间配额；问答与代码执行加每人限次 | `test_cross_site_writes_are_rejected`（4 个匿名写接口全 403）、`test_guest_creation_is_rate_limited`、`test_paper_count_quota`、`test_storage_quota` |
| 4 | 没有 TLS 终止、`COOKIE_SECURE` 默认 0、db 5432 与 backend 8000 直接映射公网、全仓零安全响应头 | 新增 `deploy/Caddyfile`（自动证书 + HSTS/CSP/X-Frame-Options 等）；compose 只发布 80/443，db/backend/web 改 `expose` 内网；`COOKIE_SECURE` 默认改 1；`next.config.js` 加同款响应头兜底 | `docker compose config` 通过；`test_security_hardening.py` 26 条；**本地实测**：Caddy 自签 → `/login` 200 且 6 项安全头齐全、`Server` 头已剔除、`/api/health` 同源反代 200 |

### P1（逻辑与文档不一致）

| 问题 | 修法 |
|---|---|
| 限流 IP 维度直接信任 `X-Forwarded-For`：固定 IP 第 7 次 429，每次伪造不同 XFF 则 10 次全 401 | `deps.client_ip()` 只在对端属于 `TRUSTED_PROXIES` 时才采信 XFF；`test_spoofed_xff_cannot_bypass_login_lockout` 复现并钉住 |
| 验证码**先插库再发信**：SMTP 抖一次，那行已落库 → `check_cooldown` 命中 → 用户被白锁 60 秒，且「已注册」场景根本不会发信却先插一行 | 先算 `should_send` 再落库；发信失败删除该行；`test_failed_send_leaves_no_cooldown` |
| `sms_configured()` 只看 `SMS_PROVIDER` 非空，与它自己 docstring 写的「三者齐全」不符：填了 provider 但没配签名/模板、或没装 SDK，前端照样放开手机号选项，用户输完才 400/500 | 判定收口到 `services/sms.py:is_configured()` 一处（provider + 必填项 + SDK 可导入）；`channels()` 额外返回 `sms_missing` 指明缺哪几项；`test_sms_not_ready_when_config_incomplete` 等 4 条 |

### P2（工程与可复现）

| 问题 | 修法 |
|---|---|
| `requirements.txt` 漏 `matplotlib`（`codeexec.PRELUDE` 无条件 import），OCR/embedding 又无条件装（镜像 3–4GB），「按 README 本地装依赖」和镜像跑的不是一套东西 | 拆成 `requirements.txt`（核心，含 matplotlib/pandas）+ `requirements-ocr.txt` + `requirements-embed.txt` + `requirements-sms.txt`；Dockerfile 显式装前三个，两条路径一致 |
| 无 CI、无 LICENSE、11 个非 ASCII 文件名（其中 7 个是双重编码乱码，`docs/技术文档.html` 在仓库里叫 `docs/µèǵ£»µûçµíú.html`） | 新增 `.github/workflows/ci.yml`（后端 pytest / 前端 tsc+build / 分类常量同步三道门）、MIT `LICENSE`、`.gitattributes`；11 个文件全部改为 ASCII 名并更新引用 |
| 最危险的 `codeexec` 零测试 | 补 26 条（见 P0-1） |

**验收命令**

```bash
cd backend && python -m pytest -q                    # 见下方最新数字
cd web && npm run typecheck && npm run build
cd backend && python scripts/gen_taxonomy_ts.py --check   # 前后端分类名是否同步
```

---

## 6.15 扫码登录（微信 / QQ）与登录后补身份信息

原来的登录页只有「账号密码 / 邮箱验证码 / 游客」三条路，而**验证码这条路在
没配 SMTP 的环境里是死的**——按钮都在，点「获取验证码」必然 500。演示机上
`GET /api/auth/channels` 长期返回 `{"email": false, "sms": false}`，也就是说
新用户除了点「游客」，没有任何办法进站。这一节把它改成扫码优先。

### 6.15.1 界面与流程

登录页默认页签是「扫码登录」，通道切换为 **微信 / QQ / 演示通道**：

- **微信 / QQ**：`iframe` 加载后端 `/api/auth/oauth/{provider}/start`，后端
  302 到厂商授权页。二维码内容由厂商签发，本站既拿不到也不该伪造，所以只能
  内嵌，不能自己画。
- **演示通道**：后端出票，前端用 `qrcode` 把 `{origin}/o/{tid}` 画成本地二维码。
  手机扫码打开确认页 → 点「确认登录这台电脑」→ 电脑端 2 秒轮询到结果 → 种会话。

两种通道共用同一条状态机（`oauth_tickets` 一张表）：

```
pending ──手机确认──> confirmed ──电脑取走──> claimed
   │├──手机拒绝──> denied（终态，之后不可确认）
   └──────── 超过 TTL（微信/QQ 600s，演示 180s）────────> 过期
```

确认页不再只靠「不是你？请关掉页面」一句提示——确认按钮下面有一个弱化的
「不是我的操作，拒绝登录」入口。拒绝与确认是对称出口：只有 pending 可拒
（确认后再拒返回 410 并说明「已确认过」），拒绝后 PC 端轮询立即收到
`denied` 并提示「手机端已拒绝这次登录」，而不是傻等到二维码过期。

`pending→confirmed` 与 `confirmed→claimed` 都走**条件 UPDATE + 真实影响行数**
（`db.execute_rowcount`），所以手机连点两下确认只算一次，电脑两个标签页同时
轮询只有一个能拿到会话，另一个显示「已在另一处登录完成」。

**登录后强制补身份信息。** 第三方只能证明「这个微信是谁」，拿不到学校、院系、
身份、研究方向。所以扫码建出来的账号 `onboarded=false`：

| 层 | 行为 |
|---|---|
| 回调 / 轮询 | 返回 `redirect: /onboard?next=...`，不直接进站 |
| 前端守卫 | `OnboardGuard` 在任何页面发现 `onboarded=false` 就送去资料页 |
| 服务端 | `deps.require_onboarded` 对 `/api/chat`、`/api/code/run`、`/api/papers/upload` 等**消耗资源**的接口返回 **428** |

资料页收：称呼、身份、学校/机构、院系/专业（必填）+ 研究方向（可选）。判定
只卡三项文本——`role` 的默认值 `other` 与用户主动选「其他」无法区分，拿它当
门槛会把正常人挡在门外。

### 6.15.2 申请资质与配置（微信 / QQ 真实通道）

两家都要求**企业主体 + 已备案的 HTTPS 回调域名**，个人开发者拿不到网站应用：

| 平台 | 入口 | 需要的凭据 | 回调地址填什么 |
|---|---|---|---|
| 微信开放平台 | 「网站应用」→ 创建应用 → 微信登录 | `AppID` + `AppSecret` | `https://你的域名/api/auth/oauth/wechat/callback` |
| QQ 互联 | 创建「网站应用」→ 获取 APP ID/KEY | `QQ_APP_ID` + `QQ_APP_KEY` | `https://你的域名/api/auth/oauth/qq/callback` |

配好 `backend/.env` 后重启后端，`GET /api/auth/channels` 里对应通道会从
`ready:false` 变成 `ready:true`，登录页的入口自动出现：

```bash
WECHAT_APP_ID=wx...
WECHAT_APP_SECRET=...
QQ_APP_ID=100...
QQ_APP_KEY=...
# 必须与平台后台登记的域名逐字一致（含端口）；留空则退回 FRONTEND_ORIGIN
OAUTH_REDIRECT_BASE=https://你的域名
OAUTH_STATE_TTL=600
```

未配齐时 `/start` 会 302 回 `/login?oauth_error=...`，文案直接列出缺哪几项
（例如「微信登录通道未开通，缺少：WECHAT_APP_SECRET」），**不会渲染一个扫不出
东西的二维码**。

### 6.15.3 演示通道的边界（为什么它不是"假登录"）

本项目没有微信/QQ 的企业资质，真实通道无法在评审现场跑起来。演示通道的目的
是让**同一条状态机**能被真的执行、截图和自动化测试，而不是在交付物里留一段
只能读不能验的代码。三条边界写死在实现里：

1. **界面标明来源**：通道名就叫「演示通道」，说明文字写明「本站签发的演示身份，
   不对接任何第三方」，不挂任何厂商 logo，也不说自己是微信；
2. **生产默认关闭**：`OAUTH_DEMO_ENABLED` 默认 `0`。打开它等于对外开放一个
   「扫码即可建号」的入口，必须由部署者显式决定；
3. **身份按设备签发**：手机端第一次打开确认页时种一个长期 httpOnly cookie，
   `subject = sha256(该 cookie)`。同一台手机重复扫码是同一个账号——这是
   `openid` 的语义，而不是每次随机造一个新用户。

> **本地怎么看到它**：`scripts/start.bat` 起后端时会带 `set OAUTH_DEMO_ENABLED=1`，
> 所以按脚本启动（第 2 章）就能看到「演示通道」可用；这是为了本地演示，不是默认值。
> 生产部署请把这一行去掉，或在环境变量里显式覆盖为 `0`——默认值仍然是关。

### 6.15.4 实测

演示站（后端 `8020`、前端 `3101`，`OAUTH_DEMO_ENABLED=1`）用两个独立的
browser context 模拟电脑与手机（不共享 cookie，所以手机确认是真的另一次会话）：

```
通道页签: 微信 | QQ | 演示通道
票据: dxq27tPGQyGt_65cScN1tQ2p 有效期 180 秒
PC 二维码已渲染
微信未开通，缺: ['WECHAT_APP_ID（微信开放平台 · 网站应用 AppID）',
                'WECHAT_APP_SECRET（同一应用的 AppSecret）']
手机页标题: 允许这台电脑登录？
手机端已确认
资料页已打开，预填称呼: 陈老师
填完资料后落地: /
补完资料后 /api/papers: 200
无 JS 报错
```

截图：`docs/screenshots/scan_login_qr.png`（PC 出码）、`scan_notready.png`
（未开通通道的说明）、`scan_phone.png`（手机确认）、`scan_onboard.png`
（资料页）、`scan_done.png`（进站后的文库）。

测试：`backend/tests/test_oauth.py` **31 条**，覆盖就绪判定三态、state 一次性
与过期、票据只能确认/取走一次、领取密钥校验（QRLJacking）、同设备二次扫码
复用账号、昵称不被覆盖、428 强制、开放重定向、未开通通道不开闸。

### 6.15.5 一个必须堵的漏洞：QRLJacking

二维码是**公开可见**的——同屋的人、投屏、截屏、拍照都能拿到它。如果取件只
认 `tid`，攻击者可以在受害者点确认之前先确认，然后**受害者那台电脑轮询到的
就是攻击者的会话**：他一眼看过去是「登录成功」，之后传的论文全进攻击者账号。

所以票据带一个 `claim`（领取密钥，24 字节随机串），只在**出码的那个浏览器
内存里**：`GET /oauth/demo/poll` 必须带对才给会话，对不上的返回
`claimed_elsewhere` 且**不消耗票据**，票据留给真正的主人。取件是
`UPDATE ... WHERE status='confirmed' AND claim_secret=?` 的条件更新，命中 0
行就什么都不给。

微信/QQ 的真实通道不存在这个问题——它由平台把「扫码的手机」和「已登录的
微信账号」绑定，本站拿到 code 时身份已确定。`test_claim_requires_the_secret_held_by_the_issuing_browser`
钉住了这条。

### 6.15.6 改造过程中踩到的三个坑

**一、根布局的 `/me` 把公开页弹走了。** 手机确认页 `/o/{tid}` 必须匿名可访问，
但根布局里的 `UserMenu` 会替每一页请求 `/api/auth/me`，手机端必然 401，而
`lib/http.ts` 的 401 处理**无条件整页跳登录**。症状是「扫码后手机上只看到登录
页」，且完全看不出是谁触发的跳转。修法是把「匿名路径」收成一处定义
（`isAnonymousPath`），401 不跳、顶栏也不发这个请求。

**二、中间件白名单漏了 `/o`。** `middleware.ts` 原来只放行 `/login`，扫码的人
那台手机没有会话，第一个页面就被弹走。注意前缀匹配要写成 `pathname === p ||
pathname.startsWith(p + "/")`——直接 `startsWith("/o")` 会把 `/onboard` 一起放行。

**三、`rate_events` 从来没被测试清理。** SQLite 的测试库是固定路径
（`%TEMP%/research_copilot_test_data/app.db`）**跨 run 复用**，而限流按 IP +
1 小时窗口计数。于是同一个小时里跑第二遍 pytest 就会撞上一遍留下的游客配额，
表现为几条跟限流毫无关系的用例突然 429——「单跑绿、连跑红」。已在
`tests/conftest.py` 加 autouse 夹具，每个用例前清 `rate_events` 与扫码票据。

### 6.15.7 真实通道的最后一跳：iframe 里的回调怎么让整页跳转

微信 / QQ 的二维码只能由厂商渲染，所以授权页是**内嵌在 iframe 里**的
（`ScanPanel` 的 `OAuthFrame`）。厂商授权完成后，回调也落在**同一个 iframe**
上——后端如果直接 `302` 到 `/onboard`，跳的只是那个框，顶层窗口一动不动：
用户看到的是资料表单被塞进一个 300×400 的方框里。

所以后端所有登录跳转（成功回调、失败提示）都先到前端中转页 `/login/done`：

```
厂商 callback → 302 /login/done?next=<urlencode(目标)>
                     ├─ 在 iframe 里：postMessage({type:"rc-oauth-done", next})
                     │                → 父窗口（ScanPanel）getMessage →
                     │                  location.replace(next)   ← 整页跳转
                     └─ 不在 iframe 里（新窗口打开）：自己 replace
```

两个实现上的硬约束：

1. **不能用 `window.top.location`**。iframe 的 `sandbox` 没有授予
   `allow-top-navigation`——给了等于让被嵌进来的厂商页面能劫持整页。而被拦时
   浏览器**不报错、不给任何提示**，只会安静地什么都不发生，这种问题最难查。
2. **只认同源消息**。父窗口按 `event.origin` 判断，并只接受
   `type === "rc-oauth-done"`；`next` 再过一次 `safeNext()`，`//evil.com`
   这类协议相对地址折回 `/`。站内其它功能的 `postMessage` 不会被当成跳转指令。

`/login/done` 还会在 1.8 秒后给出兜底：父窗口没装监听（旧缓存页面）时显示
一条「继续前往」的手点链接，而不是让人对着一个转圈的页面干等。另外
`OAuthFrame` 底下有「二维码没显示出来？在新窗口打开」——万一厂商页面加了
`X-Frame-Options` 拒绝被内嵌，用户还有一条顶层的路。

这一段因为拿不到微信/QQ 凭据**无法用真码实测**，所以用浏览器用例把协议两头
都钉住（`web/tests/oauth-bridge.spec.ts`）：往 `/login` 里注入一个指向
`/login/done` 的 iframe，断言**顶层**地址真的换成了目标页；再断言顶层打开时
自己跳、外部地址被折回站内、别家的 `postMessage` 不触发跳转。

写这几条用例时踩了两个都**只在测试侧**的坑，值得记一笔——它们会让人误判成
「功能坏了」：

1. `page.waitForURL` 在 Firefox 下直接 reject `NS_BINDING_ABORTED`。原因是中转页
   在 `useEffect` 里调 `location.replace()`，此时文档可能还没跑完 load，
   Firefox 把「被新导航顶掉」当成导航失败。Chromium 同一用例通过。
2. 改用 `page.url()` 轮询也不行：Chromium 里地址栏其实已经换了，但 Playwright
   记录的当前地址会停在旧值——失败快照里 DOM 已经渲染出首页上传区，
   `page.url()` 还写着 `/login/done?next=…`。

所以断言一律读页面自己的 `location`（`page.evaluate(() => location.pathname)`），
它反映的是真正在渲染的那份文档；导航途中执行上下文被销毁时 evaluate 会抛异常，
正好当作「还没到位」继续轮询。

### 6.15.8 扫码之后的三件麻烦事：改资料、设密码、解绑

扫码登录把三个原本不存在的问题带了出来，任何一个不处理，用户都会卡在死路上：

1. **学校填错了改不了**。`institution / department / research_field` 接口一直能写，
   但账号设置页只有昵称和身份两块，填错只能重新注册。已把三项并进「基本资料」。
2. **扫码建号的人没有任何密码**。`create_user(password=None)` 存的是 `!disabled`
   哨兵——`verify_password` 遇到它会稳定判失败，所以这批人既不能用密码登录，
   也走不了「找回密码」（那条路依赖邮件通道）。设置页现在会认出「没有可用密码」，
   把卡片标题换成「设置登录密码」、不要求旧密码，设完就能用 `账号 + 密码` 登录。
3. **没有地方解绑**。换微信号之后旧身份永远挂在账号上；扫码建号且没设密码的人，
   那条绑定还是唯一入口。新增 `GET /api/auth/identities` + `DELETE …/{provider}`，
   设置页列出「绑了谁 / 最近什么时候用过」，可解绑。

第 3 点有个必须挡住的组合：**没有密码 + 只剩一条绑定 = 解绑即锁死**。服务端返回
**409**（请求合法、当前状态不允许），前端把按钮置灰并提示「先设置密码」。这里
不能用 400——400 会被理解成参数写错，而用户其实什么都没写错。

改这块时踩到一个真洞，而且是被测试逼出来的：`resolve_session()` 一直把
`password_hash` 从用户字典里 `pop` 掉（防止哈希漏到接口响应）。于是任何
`has_password(user)` 的判断在会话里**永远返回 False**——如果「没有密码就跳过旧密码
校验」直接建在这个判断上，任何已登录用户都能不填旧密码直接换掉密码。
修法是把判断前移到 `resolve_session`（pop 之前算好 `has_password` 布尔值），
要验旧密码的接口再回表取哈希。这条单独有测试钉着：
`test_change_password_still_requires_the_old_one_when_there_is_one`。

---

## 6.16 全栈底层架构审计（v1.17）

前面几轮修的是「用户报上来的那一个症状」。这一轮改成**先把底层架构查一遍**，
再逐个定位。方法是三件事叠加：脚本化静态审计（不靠人眼扫）、真实浏览器遍历
全部页面、**全新账号**端到端跑完整业务流。

最后一条是关键：**演示账号的库里有 23 篇论文、已登录、已补完资料**，
新用户面对的是完全不同的路径——空文库、`onboarded=0`、零任务历史。
「别人用不了」的问题几乎都出在这条路径上，演示账号永远测不出来。

### 审计发现与修复

| # | 问题 | 根因 | 修复 |
|---|---|---|---|
| 1 | **上传后在自己的文库里看不到论文**（最严重） | 文库默认视图锁定「计算机科学」，论文按内容自动归类。传数学论文 → 归到「数学」→ 默认视图下这篇**根本不出现**，列表空，界面却提示「✓ 已加入文库」。用户据此判定「上传失败」 | 任务终态带 `result.category`；前端自动切到该分类；分类条显示各学科篇数徽标；空态明确指出「你的论文在其它学科」并给一键跳转 |
| 2 | `apiJson` 返回 `null` 导致整页白屏 | 200 但响应体非 JSON（代理返回 HTML 错误页）时，`apiJson` 把 `null` 交给调用方，`j.detail` / `j.job_id` 即崩——与早先的 `files[0].name` 是同一类 | 在 `web/lib/http.ts` 统一收口：非 JSON 响应一律抛 `HttpError`，不在几十个调用点各写判空 |
| 3 | 渲染期未校验解引用 | `compare` 的 `diff.added_sections.length`、`chat` 的 `answer.sources`、`copilot` 的 `chart.table.rows` 都直接取用 | 进 state 前补齐成安全数组形状（`Array.isArray` 校验） |
| 4 | **译文出现复读与半中半英** | ① 学术术语正则缺词边界，`paragraph`/`storage`/`fragment` 里的 `rag` 被当成术语从单词中间切开；② 含术语的句子从不整体翻译，一律拆段，模型把整句吐出来，拼接成「…机制提升了性能。该点积注意力机制提升了性能。」 | 术语正则加 `\b` 词边界；改为**整句翻译优先**，术语由 `_fix_terms` + `_apply_canonical_terms` 事后修正，整句退化才退回分段 |
| 5 | 解析失败时临时 PDF 永不回收 | 任务终态是 failed 后无人再管这个文件，反复上传坏文件会撑爆磁盘 | 失败分支删除临时文件，但**先确认论文未落库**（否则会删掉已入库论文的原 PDF）；另加 `jobs.cleanup_stale_duplicates()` 清理 24 小时前的待确认重复任务 |
| 6 | arXiv 检索入库的论文全在「其他」 | `ingest.fetch_and_ingest` 调 `save_paper` 时没传 `category` → 退回 `other` → 默认视图同样看不到 | 与上传路径共用 `_classify_parsed`，入库即带分类 |
| 7 | 「清除筛选」把分类硬切到「计算机」 | 新用户的论文常在「其他」或别的学科，清空筛选后得到一个空列表，看起来像「清空把论文弄丢了」 | 改为切到**论文最多的那个分类** |

### 为这次审计新增的验证资产

演示账号测不出来的问题，只有这些脚本能测出来：

| 脚本 | 覆盖 |
|---|---|
| `web/scripts/verify_fresh_user.cjs` | **全新账号**全链路：注册 → 空文库上传 → 判重三按钮 → 批量上传 → 两步确认删除 |
| `web/scripts/verify_paper_visibility.cjs` | 上传后论文可见性、分类自动切换、分类计数徽标、空态引导与一键跳转 |
| `web/scripts/verify_all_pages.cjs` | 新账号下遍历 10 个业务页面，逐页记录 `pageerror` / 控制台错误 / 错误兜底 UI |
| `backend/tests/test_library_category_visibility.py` | 分类计数契约（用户隔离、全库口径、空库） |
| `backend/tests/test_nmt_term_boundaries.py` | 术语词边界与整句优先翻译 |

### 审计结论

- 完整后端套件 **549 项全绿**（修复前有 3 项翻译测试失败，现已修复并补了回归）；
- 10 个业务页面在新账号下**零 `pageerror`**；
- 审计中一度被当作「产品缺陷」的删除失败、重复按钮缺失，经实测是**验证脚本的选择器与时序问题**
  （删除按钮在展开行内、删除需两步确认并输入校验词、按钮要等前端刷进 UI 才可见）——
  不是产品 bug。脚本盲区已全部补上，这本身也是这次审计的收获。

---

## 7. 演示

**演示视频**：最终成片待重新录制后替换；仓库内现有 `docs/demo-video-1080p.mp4` 为旧版占位，不作为最终提交成片。配套字幕 `docs/demo-video-1080p.srt`、分镜脚本与逐段讲解词见 [`docs/demo-video-script.md`](docs/demo-video-script.md)。

评分点与代码的对应关系（能力 → 页面 → 接口 → 代码 → 截图）见各章说明；技术文档见 [`docs/tech-doc.pdf`](docs/tech-doc.pdf)（见文档头部标注页数，含架构图、AI 选型理由、集成方式、优化策略与创新点）。

### 7.0 本地跑起来看（演示账号）

```bash
# 1) 后端：用演示数据副本，不碰 data/app.db
cd backend
DATA_DIR=../data/demo DB_PATH=../data/demo/app.db \
  python -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# 2) 前端：同源代理，必须告诉它后端在哪
cd web
BACKEND_INTERNAL=http://127.0.0.1:8000 npm run build
BACKEND_INTERNAL=http://127.0.0.1:8000 npx next start -p 3100
```

打开 <http://127.0.0.1:3100/login>，账号 `15182200051` / 密码 `kyxzs12345678`
（**仅本地演示**，不要用于任何公网部署）。`data/demo` 是 `data/app.db` 的副本，
用 `migrate_add_users.py --owner 15182200051 --create --take-over-legacy` 把
23 篇存量挂到该账号；跑坏了删掉整个目录重建即可。PDF 与缩略图需要一并从
`data/uploads`、`data/thumbnails` 复制过去，否则「阅读原文」会 404。

> **演示数据从哪来**：演示库 `data/demo/`（23 篇论文 / 8,527 切片 / 1,139 参考文献 /
> 796 条中文译文，含扫描件与版本对样例）体积约 60 MB，**不收录进 Git 仓库**，
> 随竞赛提交压缩包 `research-copilot_2026-12-22_v13-competition.zip` 一并提供——
> 解压后 `data/demo/` 就在位，上面这段命令可直接跑通。只 clone 仓库的话，
> 按 §3 的标准流程启动会得到一个空库（新注册用户从零开始，符合多用户部署预期）；
> 想立刻看演示效果，直接访问在线演示站并用上面的评审账号登录即可。

### 7.1 界面截图（演示库 23 篇）

| 文库（去重 + 扫描件标记） | 问答（证据溯源） |
|---|---|
| ![文库](docs/screenshots/01-library.png) | ![问答](docs/screenshots/02-chat.png) |

| 阅读器（页码 + 章节） | 引用图谱（PageRank 分层 + 版本虚线） |
|---|---|
| ![阅读器](docs/screenshots/03-reader.png) | ![图谱](docs/screenshots/04-graph.png) |

| 写作 Copilot | Agent（执行 + 历史） | 版本比对 |
|---|---|---|
| ![Copilot](docs/screenshots/05-copilot.png) | ![Agent](docs/screenshots/06-agent.png) | ![版本比对](docs/screenshots/07-compare.png) |

| 图表理解（图 N 问答 + 裁剪原图） | 移动端 390px | 双源检索（arXiv + S2） |
|---|---|---|
| ![图表理解](docs/screenshots/11-figure.png) | ![移动端](docs/screenshots/12-mobile.png) | ![双源检索](docs/screenshots/13-s2.png) |

---

## 8. 已知局限

- OCR 对低质量 / 手写扫描件识别率有限；中文扫描件需设 `OCR_LANG=ch`。
- 图谱首次计算约 8–10 秒，结果按 `graph_version` 缓存进 SQLite（论文增删自动失效），命中后 < 0.5 秒。
- 演示库随包提供 23 篇（核心论文 + 1 份扫描件 + 1 组版本对），8,527 切片 / 1,139 条参考文献 / 796 条中文译文，图谱写回缓存后二次打开 0.3 秒。
- 图表理解依赖解析期抽取的 figure/caption 块与图注编号；无编号图注的论文按出现顺序近似定位。
- Agent 评测集 10 条为自建小集，不等同公开 benchmark。
- 解析器对极少数双栏 PDF 会出现单词粘连（如 `otherstrategies`），可在阅读页手动核对原文。
- **短信注册需企业资质**：阿里云/腾讯云短信的签名与模板都要求企业主体报备，个人主体无法完成，
  因此手机号通道默认置灰（`GET /api/auth/channels` 返回 `sms:false`）。当前只支持邮箱验证码。
- **账号体系已完整接入**：`/login` 注册登录页、路由守卫、401 拦截、用户菜单与账号设置（阶段 C）均已交付；
  邮箱验证码、手机号密码登录与微信/QQ 扫码登录按配置开放（扫码需企业资质，未配置时登录页不显示入口）。

---

## 9. 技术栈

后端 FastAPI / Uvicorn / PyMuPDF / NetworkX / SQLite（WAL）/ NumPy / pytest；
前端 Next.js 14 (App Router) / React 18 / TypeScript / 手写 SVG 力导向（不引 d3）；
模型 DeepSeek（OpenAI 兼容），Embedding 默认 384 维特征哈希。

---

## 10. 系统架构

```mermaid
flowchart TD
    UI["Web 前端（7 页面，Next.js 14）"] -->|REST / SSE| API["FastAPI（app.main:app）"]
    API --> PARSE["pdf_parser：版式重建 + OCR（PaddleOCR 中文）"]
    PARSE --> DB[("SQLite：papers / chunks / refs / runs / graph_cache")]
    API --> RAG["RAG：BM25 + Dense + RRF 融合"]
    RAG --> GUARD["证据约束 + 引用校验 + 低置信拒答"]
    GUARD --> LLM["LLM 网关（DeepSeek）｜离线摘录降级"]
    API --> GRAPH["graph：被引匹配 + PageRank + Future Work"]
    GRAPH --> DB
    API --> DEDUP["dedup：MinHash + arXiv 系列版本比对"]
    API --> AGENT["agent：规划 → 15 工具调用 → 流式汇总"]
    AGENT --> RAG & GRAPH & DEDUP & TRANS["translate：占位符保护"]
```

**降级链**：无 `LLM_API_KEY` → 抽取式问答；无向量 API → 384 维特征哈希；无 OCR 模型且离线 → `needs_ocr` 标记。

---

## 11. 评审包内容

| 项 | 内容 |
|---|---|
| repo | `backend/` + `web/` + Dockerfile + docker-compose + 测试与脚本 |
| Git 记录 | GitHub 仓库 <https://github.com/zyt88888/research-copilot>（Public），`git log` 保留完整提交历史 |
| 环境配置 | `backend/.env.example`、后端 `requirements.txt`、前端 `package.json` 与锁文件；不包含真实密钥 |
| 自主探索 | arXiv / Semantic Scholar 双源检索与一键入库、定期抓取最新投稿、Python 沙箱、GitHub 复现性与相关推荐、图表理解（README §6.2–6.6） |
| data | 运行期 SQLite 主库 `data/app.db` **不进版本库**（部署时由后端按需创建，是线上多用户部署的初始状态：每位注册者从空库开始）；演示库 `data/demo/app.db`（23 篇：核心论文 + 1 份扫描件 + 1 组版本对，8,527 切片 / 1,139 参考文献 / 796 条中文译文）+ `data/demo/uploads/` 25 个 PDF 随竞赛提交压缩包提供 |
| README | 本文件（项目介绍、技术架构、安装运行、API、评测、局限与团队信息） |
| 技术文档 | `docs/tech-doc.pdf`（v1.1，25 页，含项目概述、需求分析、系统架构、AI 选型/集成/优化、核心功能、测试部署、总结与技术创新/应用创新） |
| 自动化测试 | `backend/tests/`：117 条测试全部通过，0 跳过（2026-11-18 实测） |
| 评测报告 | `AGENT_BENCHMARK.md`（10 任务成功率 10/10） |
| 评分映射 | 见 `README.md` §14 提交材料自查清单与 `SUBMISSION.md`（评分点与文件落点对应） |
| 演示视频 | 待重新录制后替换；现有 `docs/demo-video-1080p.mp4` 为旧版占位，不作为最终成片；分镜脚本与讲解词见 `docs/demo-video-script.md` |

冷启动：

```bash
docker compose up -d --build     # 首次构建较慢，之后秒级
```

中文 OCR 模型已内置镜像，断网可用；无 Key 时全部功能自动走离线降级，仍可完整演示。

---

## 12. 团队信息

本项目为**个人赛**参赛作品。

| 项 | 内容 |
|---|---|
| 参赛形式 | 个人赛 |
| 参赛者 | 张郁婷 |
| 指导教师 | 刘天强 |

代码仓库中的提交历史完整保留了真实的开发过程，可作为开发工作量与工程演进的佐证。

---

## 14. 竞赛提交材料清单与自查（2.1 / 2.4）

> 本节对照大赛「作品提交要求」2.1 与「在线演示」2.4 逐项列出材料位置与自查结论，便于提交前核对。

| 要求项 | 具体要求 | 本仓库对应 | 状态 |
|---|---|---|---|
| 托管平台 | GitHub / Gitee，设为 Public | <https://github.com/zyt88888/research-copilot>（Public）；`git log` 保留完整提交历史 | ✅ |
| 代码规范 | 结构清晰、有效注释、主流规范 | `backend/`（Python，类型标注 + 模块 docstring）、`web/`（Next.js 14 + TypeScript） | ✅ |
| README | 项目介绍、技术架构、安装运行、团队信息 | 本文件 §1/§3/§12 及全文 | ✅ |
| Git 记录 | 完整提交历史 | `git log`（40+ 次提交，含分阶段开发记录） | ✅ |
| 环境配置 | 环境变量模板 + 依赖清单 | `backend/.env.example`、`backend/requirements.txt`、`web/package.json` + 锁文件 | ✅ |
| 在线演示 | 公网可访问地址 | <https://research-copilot-demo-35667.app.workbuddy.host/?sharecode=KDLPLBD2OB>（公网可访问，浏览器实测登录页正常渲染、`/api/health` 返回 `ok:true`） | ✅ |
| 体验账号 | 需登录时提供评审专用账号 | `15182200051` / `kyxzs12345678`（23 篇论文、8,527 切片演示库；登录实测返回 200）；演示站另支持手机号注册 | ✅ |
| 演示视频 | 5–8 分钟、MP4、≥1080p、普通话 | 待重新录制后替换；现有 `docs/demo-video-1080p.mp4` 为旧版占位，不作为最终成片；分镜脚本见 `docs/demo-video-script.md` | ⏳ |
| 技术文档 | PDF、≤30 页、含 AI 选型与创新点 | `docs/tech-doc.pdf`（v1.3，25 页，含 AI 选型与创新点，≤30 页） | ✅ |

### v1.16 上传链路与数据安全修复（2026-12-26）

评审/试用反馈「每次上传文档都报错，有的刷新后又上传成功」，逐层排查前端上传组件、同源代理、后台任务与路径解析后，定位并修复了 5 个真实问题：

1. **页面崩溃 `Cannot read properties of undefined (reading 'name')`**：`<input onChange>` 里 `e.target.value = ""` 会把浏览器 live `FileList` 立即清空，而 `handleFiles` 在 `await /api/papers/upload` 之后仍读 `files[0].name`。后端其实已 202 受理并解析完成，前端却在响应回来时崩溃，刷新后论文「又好了」。修复：进入 `handleFiles` 先做 `Array.from(files)` 静态快照，后续全部使用快照；上传受理超时由 10s 提到 120s，避免大文件假失败。
2. **异步重复任务无确认入口**：后台解析完成后判重会使任务进入 `duplicate` 终态，旧版只在同步上传返回时弹确认框，任务条里只有「清除」，导致重复论文永远卡在「检测到重复，等待确认」。修复：任务条内直接给出「覆盖旧记录 / 并存入库 / 不入库」按钮，共用 `commitDuplicate` 提交路径；SSE 终态提示按 `done / duplicate / failed` 分别处理；「不入库」用 `purge=true` 彻底清除任务。
3. **删除论文误删同目录其它论文原 PDF**：`store.resolve_pdf_path` 原先按 `endswith(fname)` 扫描兜底，并且无前缀 `uploads/{fname}` 参与删除路径解析。删除「并存入库」的 `{pid}_1409.0473.pdf` 时，若文件已由任务清理，就会误删演示库原有的 `1409.0473.pdf`。修复：新增 `strict=True` 删除路径解析，只认 DB 精确记录与 `{pid}_{fname}`，目录兜底仅用于老库无 path 读取且只按精确文件名；新增 `backend/tests/test_delete_asset_safety.py` 回归测试。
4. **SSE 终态一律报成功**：`subscribeJobEvents` 对所有终态触发 `onDone`，旧回调一律弹「✓ 已处理完成」。修复：按状态区分提示，重复/失败给出可操作文案。
5. **前后端分类字典不同步**：`web/lib/taxonomy.ts` 还是旧版 7 大类且缺少自定义学科函数，而生成器 `gen_taxonomy_ts.py` 未同步更新，导致 `test_taxonomy.py` 失败。修复：生成器补齐自定义学科支持，`--check` 与 35 条分类测试全过。

回归验收：`web/scripts/verify_upload_ui.cjs`（单文件新论文、重复覆盖/并存/不入库、批量上传、清理后数据恢复，零 `pageerror`、零页面崩溃）与 `web/scripts/verify_filter_ui.cjs`（年份浮层、多选、不跳屏、导览手动触发）全部通过；后端 530+ 测试通过（仅离线 NMT 环境的 3 条模型用例因无模型文件失败，与上传链路无关）。

**敏感信息自查**：本仓库为公开脱敏版，`.env.example` 中所有密钥字段均为空；`start.sh` 仅注入空值与本地回环配置；已扫描源码，无硬编码的 `sk-` 类 API Key。真实密钥一律由部署环境注入。

---

## 13. 致谢

感谢全国高校 AI 大模型挑战赛提供的赛题与评审机会；感谢 DeepSeek 提供 OpenAI 兼容推理网关；本项目解析、检索、图谱、Agent 编排均为手写实现，参考了 PyMuPDF、NetworkX、PaddleOCR、Next.js 的公开文档。
