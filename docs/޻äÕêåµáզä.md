# 评分点对照表（评委 3 分钟索引）

> 用途：把赛题关注的能力，逐项对应到「可点的页面 → 可复现的接口 → 可核查的代码 → 可对照的截图」。
> 所有路径均相对项目根目录，可直接在仓库中打开。

---

## 1. 功能维度

| # | 能力 | 实现要点 | 代码位置 | 演示入口 | 佐证 |
|---|---|---|---|---|---|
| 1 | PDF 细粒度解析 | 双栏阅读顺序还原、字号聚类定标题层级、表格转 Markdown、公式单独成块、每块带页码与 bbox | [pdf_parser.py](backend/app/services/pdf_parser.py) | 文库 → 任一篇「阅读」 | `docs/screenshots/03-reader.png` |
| 2 | 语义去重 / 版本识别 | MinHash 签名 + arXiv 家族判定 + 结构化版本差异（章节结构、正文重合度、关键词） | [dedup.py](backend/app/services/dedup.py)<br>`POST /api/compare/version-diff` | 顶部「📊 版本比对」 | `docs/screenshots/07-compare.png` |
| 3 | 抗幻觉 RAG | BM25 稀疏 + 384 维稠密向量，RRF(k=60) 融合；中文问题先经 LLM 改写为英文检索关键词并单独参与融合（跨语言检索），希腊字母英文名自动扩展为符号（beta1→β1）；答案带 `[S#]` 证据、生成后再做引用校验、未召回即拒答 | [store.py](backend/app/services/store.py)<br>[rag.py](backend/app/services/rag.py)<br>[utils.py](backend/app/utils.py) | 顶部「💬 问答」 | `docs/screenshots/02-chat.png` |
| 4 | 双语阅读 / 翻译 | 公式 `$...$`、引用 `[12]`、URL、代码块占位符保护，译前替换、译后还原；支持局部划词、段落悬停翻译、左右双栏对照并按比例同步滚动（中间分隔条可拖拽，0.3–0.7 可调，双击复位）；可导出 Markdown/HTML（附中文译文）或下载原版 PDF | [translate.py](backend/app/services/translate.py)<br>[reader/page.tsx](web/app/reader/page.tsx)<br>`GET /api/papers/{id}/export` | 阅读页「显示中文译文」/「左右对照 + 同步滚动」/「💬 悬停翻译」 | `docs/screenshots/03-reader.png` |
| 5 | 引用图谱 | 参考文献与库内论文匹配（1,139 条参考文献，图谱形成 42 条引用边）、PageRank 分层（6 基石 / 1 前沿）、版本关系虚线 | [graph.py](backend/app/services/graph.py)<br>`GET /api/graph` | 顶部「🕸 引用图谱」 | `docs/screenshots/04-graph.png` |
| 6 | 前沿 Idea 挖掘 | 抽取 Future Work 段落并判断是否已被后续论文覆盖（79 条，其中 12 条 open） | `GET /api/future` | 图谱页下方「Future Idea」 | `docs/screenshots/04-graph.png` |
| 7 | 写作 Copilot | 论文框架 / Mermaid·TikZ·Graphviz·Matplotlib 图 / CSV 转图（ECharts 预览、TikZ、Mermaid 三种目标）/ 学术英译；参考文献只从库内真实论文取，杜绝伪造引用；中→英离线时明确提示而不伪造译文 | [copilot.py](backend/app/services/copilot.py)<br>[translate.py](backend/app/services/translate.py) | 顶部「✍ Copilot」 | `docs/screenshots/05-copilot.png` |
| 8 | Agent 闭环 | Task Planning → 工具调用 → 观察 → 再规划 → 汇总；多专家路由（文献 / 写作 / 代码 / 综合，按关键词打分，专家只暴露自己的工具子集，`plan` 事件透出专家标签）；15 个工具；SSE 事件流全程可见；执行历史可审计；按「工具+关键参数」语义去重（默认参数填充后计算键，大小写/空白/列表顺序不敏感） | [agent.py](backend/app/services/agent.py)<br>[route.ts](web/app/api/agent/run/route.ts) | 顶部「🤖 Agent」 | `docs/screenshots/06-agent.png`<br>`docs/screenshots/06b-agent-history.png` |
| 9 | 中文扫描件 | PaddleOCR 中文模型（PP-OCRv6 det/rec）预下载进镜像，断网可用；无文本层页面取 OCR 首行作为标题 | `ocr_page()` in [pdf_parser.py](backend/app/services/pdf_parser.py)<br>[Dockerfile.backend](Dockerfile.backend) | 上传扫描件 PDF | README §6.1 |
| 10 | 自主工具调用与闭环探索 | ① arXiv 在线检索 → 按 id 下载入库（`ok/exists/duplicate` 三态，供 HTTP 与 Agent 复用）② 计划任务定期抓取最新投稿（`--days` 日期过滤，Windows 一键注册）③ Python 沙箱执行数据统计/绘图并回传图片 ④ GitHub 复现性评分 + 相关论文推荐 | [ingest.py](backend/app/services/ingest.py)<br>[codeexec.py](backend/app/services/codeexec.py)<br>[insights.py](backend/app/services/insights.py)<br>[fetch_papers.py](backend/scripts/fetch_papers.py)<br>[setup_schedule.ps1](scripts/setup_schedule.ps1) | 文库页 arXiv 区块<br>阅读器「🔬 学术洞察」<br>Agent 页输入统计/绘图/复现类指令 | `docs/screenshots/08-arxiv.png`<br>`docs/screenshots/09-agent-python.png`<br>`docs/screenshots/10-insights.png` |
| 11 | 图表理解（多模态） | 「图 N 展示了什么」→ 图注正则定位 figure/caption 块 → bbox 裁剪 2× 渲染 PNG → PaddleOCR 识别图内文字 → 仅以图注+同页正文+图内文字作答；问答页自动通道 + Agent `figure_lookup` 工具双入口；PDF 路径多级回退解析（容器/换机可移植） | [figures.py](backend/app/services/figures.py)<br>[figures.py 路由](backend/app/api/figures.py)<br>`GET /api/figures/{paper_id}/{n}` | 问答页提问「图 1 展示了什么」 | `docs/screenshots/11-figure.png` |
| 12 | 长文档分层检索 | 章节级粗索引（无章节按 10 页分带，mean-pooled 向量 + BM25）→ RRF 选 6 节 → 块级下钻 → 与全局结果按 chunk_id RRF 合并，`via` 标记命中路径；实测 recall@1 0.80 优于全局 hybrid 0.75 | `hierarchical_search()` in [store.py](backend/app/services/store.py)<br>[rag.py](backend/app/services/rag.py) | 问答页勾选「长文档分层检索」 | README §6 检索基准表 |
| 13 | Semantic Scholar 双源检索 | `discover?source=arxiv\|s2\|both` 双源合并去重；S2 429 指数退避 5/15/30s + 300s 缓存 + `S2_API_KEY` 提额；单源失败进 `partial_errors` 不拖垮另一源；候选卡展示被引数/venue | [scholar.py](backend/app/services/scholar.py)<br>`GET /api/papers/discover` | 文库页检索源下拉 | `docs/screenshots/13-s2.png` |
| 14 | 移动端适配 | `viewport` meta + ≤768px 媒体查询：按钮 ≥40px 触控、问答双栏退化为堆叠、长文 `overflow-wrap`、图片限宽；390px 实测无横向溢出 | [globals.css](web/app/globals.css)<br>[layout.tsx](web/app/layout.tsx) | 浏览器 DevTools 切 390px | `docs/screenshots/12-mobile.png` |
| 15 | 引用含金量 + 参考文献下钻 | 正文提及（数字标记 `[n]` + 标题关键词，排除参考文献块）+ 语义线索（提出/改进/采用/对比/启发/局限）+ 章节位置，加权 0-100 分；正文零提及判为应付式；下钻默认过滤 <30 分，标题相似度 ≥0.55 才入库，后台任务可轮询逐条结果 | [citation_quality.py](backend/app/services/citation_quality.py)<br>[drill.py](backend/app/services/drill.py)<br>`GET /api/papers/{id}/refs/quality`<br>`POST /api/papers/{id}/drill` | 阅读页「📚 参考文献含金量」<br>文库页「⤓ 按标题入库」 | README §6.7 |
| 16 | arXiv 动态追踪 + 个性化推荐 | 本地库提炼 3 组主题 → 按投稿时间倒序检索 → 词面覆盖 0.75 + 库内最佳向量相似度 0.25 → 可核实推荐理由；开源仓库 +0.18 加分；点赞/踩写 `feedback` 表并按用户画像重排；定时刷新用 SQLite 租约去重（多 worker） | [tracking.py](backend/app/services/tracking.py)<br>[tracking.py 路由](backend/app/api/tracking.py)<br>`GET /api/tracking` | 顶部「📡 追踪推荐」 | README §6.7 |
| 17 | 领域综述自动生成 | 复引用图谱 PageRank 排序 + Future Work open 项 + 真实标题/摘要/年份；在线时 LLM 仅可引用给定 `[P#]`，非法编号与伪造 References 段一律剔除；离线走确定性抽取式模板（时间脉络 / 核心工作 / 主题词 / 开放问题），参考文献均为库内真实条目 | [survey.py](backend/app/services/survey.py)<br>`POST /api/survey` | 图谱页「📝 领域综述」 | README §5 接口表 |
| 18 | Copilot 多格式图表 + 学术英译 | Graphviz DOT 与 Matplotlib 脚本各有离线可运行模板；CSV 转图支持 `target=echarts`（前端 SVG 预览）、`tikz`（pgfplots 源码，LaTeX 特殊字符转义）、`mermaid`（xychart-beta 源码）；中→英入口支持粘贴中文或载入库内论文摘要，公式/引用 `[12]`/URL 占位符保护；无在线模型时返回 `mode=offline` 与提示，不输出伪译文 | [copilot.py](backend/app/services/copilot.py)<br>[translate.py](backend/app/services/translate.py) | 顶部「✍ Copilot」 | `docs/screenshots/05-copilot.png` |
| 19 | 正文 ↔ References 双向跳转 | 正文 `[11]`/`[11,12]`/`[11–13]` 自动渲染为可点击角标，点击滚动并高亮对应条目；参考文献条目「↩ 正文」回到首次引用段落并高亮 | [reader/page.tsx](web/app/reader/page.tsx)<br>`GET /api/papers/{id}/refs` | 阅读页正文 / 「📚 参考文献」卡片 | `docs/screenshots/03-reader.png` |
| 20 | 原生表格渲染 + 标题树 | 解析出的 Markdown 管表格渲染为 HTML `<table>`（保留表头/单元格）；标题按层级缩进成可点击目录，直达页码 | [reader/page.tsx](web/app/reader/page.tsx) | 阅读页「📑 标题树」 | `docs/screenshots/03-reader.png` |
| 21 | 多篇跨文献对比 | 选定论文后按「核心方法 / 参数规模 / 实验结论 / 继承与抛弃关系」分维度对比；在线 LLM 只依据检索证据并标注 `[S#]`，并要求指出承接、改进、被替换的设计及参数量/上下文长度演化；无 LLM 时退回逐篇证据卡片 | [rag.py](backend/app/services/rag.py)<br>`POST /api/compare` | 顶部「📊 版本比对」→「🧠 LLM 多维对比」 | `docs/screenshots/07-compare.png` |
| 22 | PDF 批量管理 + 机构/图表结构化呈现 | ① 批量上传：文件框 `multiple` + 拖拽多文件，前端并发 2 篇入库并汇总成功/重复/失败；重复项走语义去重并提示「建议保留最新版本」② 机构信息：优先解析原 PDF 首页标题至 Abstract 之间的文本（OCR 回退），与作者并列展示 ③ 图表：`/figures` 列出图号/页码/图注，阅读器按图注块懒加载裁剪原图；图片接口 `with_ocr=False` 只裁图，避免内存峰值 ④ 前端提供 `error.tsx` / `not-found.tsx`，异常与 404 有明确回退入口 | [page.tsx](web/app/page.tsx)<br>[store.py](backend/app/services/store.py) `affiliations_of`<br>[papers.py](backend/app/api/papers.py)<br>[figures.py](backend/app/services/figures.py) | 文库页多选/拖拽上传；阅读页标题下 🏛 机构、正文内联原图 | `docs/screenshots/03-reader.png` |

---

## 2. 工程质量

| 关注点 | 做法 | 位置 |
|---|---|---|
| 三级降级，链路不中断 | LLM 不可用 → 抽取式归纳；向量 API 不可用 → 384 维特征哈希；无 OCR 模型 → 页面标记 `needs_ocr` | [llm.py](backend/app/services/llm.py)、[embeddings.py](backend/app/services/embeddings.py)、[rag.py](backend/app/services/rag.py) |
| 计算结果缓存 | 图谱按 `graph_version` 缓存进 SQLite，论文增删自动失效（首次 8–10s → 命中 0.3s） | [db.py](backend/app/db.py)、[graph.py](backend/app/services/graph.py) |
| 数据一致性 | WAL 模式；`graph_cache` 失效写哨兵值避免 NOT NULL 崩溃；启动时把上次残留的 `running` 执行记录标为 `interrupted` | [db.py](backend/app/db.py#L104-L146) |
| 接口约定 | 30+ 个 REST 接口，统一 `{ok}` / 事件流两种返回形态，见 README §5 | [chat.py](backend/app/api/chat.py)、[papers.py](backend/app/api/papers.py)、[tracking.py](backend/app/api/tracking.py)、[code.py](backend/app/api/code.py)、[insights.py](backend/app/api/insights.py)、[figures.py](backend/app/api/figures.py) |
| 沙箱安全 | AST 静态检查（危险模块/调用/逃逸链属性三类拦截）+ POSIX `setsid` + CPU 30s / 地址空间 3GB 限制；5 种逃逸攻击实测全拦，pandas/matplotlib 正常 | [codeexec.py](backend/app/services/codeexec.py) |
| 回归测试 | pytest 117 条用例（全部通过，0 skipped）：健康检查、入库、检索、图谱、删除、翻译、模块一（机构抽取 / 图表列表与裁切）、模块四（含金量/下钻/追踪/反馈）、模块五/六（综述引用校验、DOT/Matplotlib 模板、CSV 三种目标格式、中→英不伪造、Markdown/HTML 导出）、多专家路由与离线结论去噪 | [test_smoke.py](backend/tests/test_smoke.py)、[test_module4.py](backend/tests/test_module4.py)、[test_module56.py](backend/tests/test_module56.py)、[test_agent_offline.py](backend/tests/test_agent_offline.py) |
| Agent 评测 | 自建 10 任务集，成功率 10/10 | [AGENT_BENCHMARK.md](AGENT_BENCHMARK.md)、[bench_agent.py](backend/scripts/bench_agent.py) |
| 前端零新增依赖 | 力导向布局手写 Fruchterman-Reingold（未引 d3），全部样式为原生 CSS | [graph/page.tsx](web/app/graph/page.tsx)、[globals.css](web/app/globals.css) |
| 一键部署 | `docker compose up -d`，后端健康检查通过后前端才启动；数据目录挂载持久化 | [docker-compose.yml](docker-compose.yml) |

---

## 3. 可当场复现的指标

| 指标 | 实测值 | 复现方式 |
|---|---|---|
| 演示库规模 | 23 篇 / 8,527 切片 / 1,139 条参考文献 / 796 条中文译文 | `GET /api/papers/stats` |
| 检索质量 | 20 条冒烟查询：hybrid recall@1=0.75 / recall@5=0.95 / MRR@10=0.833；分层 recall@1=0.80 / recall@5=0.95 / MRR@10=0.867 | `python scripts/bench_retrieval.py --mode hybrid\|hierarchical` |
| 图表理解 | 问「图 1」返回 mode=figure + 裁剪原图（78KB PNG）+ 图内 OCR 文字 | `GET /api/figures/p220514135/1` 或问答页直接提问 |
| 机构信息抽取 | FlashAttention → `Department of Computer Science, Stanford University` / `University at Buffalo, SUNY`；CoT → `Google Research, Brain Team` | `GET /api/papers/p220514135` 的 `meta.affiliations` |
| 图表列表与内联裁切 | FlashAttention 列出 3 张图；`figures/1/image` 返回 `image/png`（77KB），后端保持 healthy | `GET /api/papers/p220514135/figures`、`GET /api/papers/p220514135/figures/1/image` |
| 批量上传 | 多选/拖拽多个 PDF，前端并发 2 篇入库，汇总成功、重复（建议保留最新版本）与失败条目 | 文库页选择多个文件 |
| S2 双源检索 | `source=both` 返回 arXiv + Semantic Scholar 混合候选（含被引数/venue） | `GET /api/papers/discover?query=flash+attention&source=both` |
| 引用图谱 | 23 节点 / 42 条边 / 6 基石 / 1 前沿 | `GET /api/graph` |
| Future Idea | 79 条抽取，12 条 open | `GET /api/future` |
| 图谱缓存 | 首次 8–10s，命中 < 0.5s | 连续两次 `GET /api/graph` |
| Agent 流式 | Docker 环境首字节 0.287s，56 个分块，事件序列完整 | `POST /api/agent/run` |
| 问答时延 | 约 2–5s（DeepSeek 在线） | `POST /api/chat` |
| 中文 OCR | 断网纯镜像识别通过（`--network none`） | README §6.1 |
| arXiv 自动入库 | `2305.13245` 首次 `ok`（7 页 / 17 条参考文献），二次调用 `exists` 短路 | `POST /api/papers/fetch-arxiv` |
| 定期抓取 | 按投稿时间倒序取 50 条，`--days 7` 过滤后入库 | README §6.2 |
| 代码沙箱 | 库内年份分布统计 + 柱状图，stdout 与图片产物均在 Agent 工具返回中可见 | README §6.3 |
| 复现性评分 | FlashAttention（`p220514135`）评分 100：`HazyResearch/flash-attention` 25258 stars、BSD-3-Clause、当日仍在推送 | `GET /api/insights/reproducibility` |
| 相关推荐 | Top‑5 覆盖不同主题（Reformer / LoRA / DETR / Attention 等），每条附引用/共同作者/仓库理由 | `GET /api/insights/recommend` |
| 引用含金量 | T5 论文 27 条参考文献，分析 1.5s；高价值 3 / 一般 8 / 弱引用 11 / 应付式 5 | `GET /api/papers/p191010683/refs/quality` |
| arXiv 追踪 | 演示库 23 篇 → 3 组主题 → 单次抓取 22 篇最新论文（约 18s），代码论文优先加分 | `POST /api/tracking/refresh` |
| 领域综述 | 离线模式返回 4451 字符 Markdown，含时间脉络 / 核心工作 / 主题词 / 开放问题 / 真实参考文献；在线模式非法 `[P#]` 自动剔除 | `POST /api/survey` |
| 多格式图表 | `kind=graphviz` 返回可渲染 DOT；`kind=matplotlib` 返回可执行 Python（输出 pipeline.png） | `POST /api/copilot/diagram` |
| CSV 三种目标 | `target=echarts/tikz/mermaid` 分别返回 option / pgfplots 源码 / xychart-beta 源码；`tikz` 中 `% # _` 等已转义 | `POST /api/copilot/csv` |
| 多专家路由 | 「用 python 统计并画图」→ `specialist=code`，计划工具为 `run_python`；「写论文框架」→ `writing` | `POST /api/agent/plan` |
| 中→英学术翻译 | 无在线模型时 `mode=offline`、`text=""` 并给出明确说明（不用机器直译冒充） | `POST /api/translate`（`target=en`） |
| 整篇导出 | 演示库 541 页《Understanding Deep Learning》导出 Markdown 约 1.08 MB（含已缓存中文译文）；原版 PDF 22.3 MB 可下载 | `GET /api/papers/{id}/export`、`GET /api/papers/{id}/pdf` |
| 双向引用跳转 | 正文角标支持单个/逗号/区间（`[11]`、`[11,12]`、`[11–13]`），点击滚动并高亮；条目「↩ 正文」定位首次引用段落 | 阅读页正文 / 参考文献卡片 |

---

## 4. 已知不足

1. **移动端未做真机实测**：已完成 ≤768px 响应式适配与 390px 无横向溢出验证，但触控手势（捏合缩放、长按划词）未在真机上逐一回归。
2. **评测集规模有限**：Agent 10 任务与检索 20 条冒烟查询均为自建小集；`bench_retrieval.py` 已支持 BEIR 风格 qrels 文件，可直接换公开数据集跑横向对比。
3. **图表理解依赖图注编号**：无编号图注的论文按出现顺序近似定位；扫描件的图区域需 OCR 质量配合。
4. **极端版式解析**：少量双栏 PDF 会出现单词粘连（如 `otherstrategies`），阅读页可对照原文核对。
5. **OCR 上限**：手写体、低分辨率扫描件识别率有限，页面会明确标记 `needs_ocr` 而不是编造文本。
6. **机构与附录**：机构信息从首页作者区文本/OCR 抽取，部分预印本本身未写机构时会留空；附录未单独打标，若解析出附录标题则出现在标题树中。

---

## 5. 三分钟代码导览路线（可选）

1. `backend/app/services/pdf_parser.py` → 解析产物是什么形状（chunk + page + bbox + section）
2. `backend/app/services/store.py::hybrid_search` → 检索怎么融合
3. `backend/app/services/rag.py::answer` → 拒答 / 引用校验在哪
4. `backend/app/services/graph.py` → PageRank 分层与缓存失效
5. `backend/app/services/agent.py::run` → 规划-调用-观察循环
6. `web/app/api/agent/run/route.ts` → 为什么 SSE 必须自己透传（Next rewrites 会缓冲）
