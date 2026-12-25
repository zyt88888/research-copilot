# 竞赛提交速查表（README 精简版）

> 本文件汇总大赛 2.1 / 2.2 / 2.3 / 2.4 的提交项与当前状态。详细技术说明见 `README.md`，技术文档见 `docs/tech-doc.pdf`。

## 一、材料状态总览

| 提交项 | 大赛要求 | 文件位置 | 状态 |
|---|---|---|---|
| 代码仓库 | GitHub / Gitee，Public，完整 Git 历史 | https://github.com/zyt88888/research-copilot（Public）；`git log` 完整提交历史，与远端一致 | ✅ |
| 代码规范 | 结构清晰、有效注释、主流规范 | `backend/`（Python 类型标注 + docstring）、`web/`（Next.js 14 + TS） | ✅ |
| README | 项目介绍、技术架构、安装运行、团队信息 | `README.md` | ✅ |
| 环境配置 | 环境变量模板 + 依赖清单 | `backend/.env.example`、`backend/requirements.txt`、`web/package.json` + 锁文件 | ✅ |
| 技术文档 | PDF，≤30 页，含 AI 选型与创新点 | `docs/tech-doc.pdf`（26 页，v1.4） | ✅ |
| 演示视频 | 5–8 分钟，MP4，≥1080p，普通话 | 待重新录制后替换；现有 `docs/demo-video-1080p.mp4` 为旧版占位，不作为最终成片；脚本见 `docs/demo-video-script.md` | ⏳ |
| 在线演示 | 公网可访问，评审期可用 | https://research-copilot-demo-35667.app.workbuddy.host/?sharecode=KDLPLBD2OB （浏览器实测登录页正常、`/api/health` 返回 ok:true） | ✅ |
| 体验账号 | 需登录时提供评审专用账号 | `15182200051` / `kyxzs12345678`（23 篇论文 + 8,527 切片；登录实测 200） | ✅ |
| 敏感信息 | 不得出现密钥，须用环境变量 | 已扫描：源码无硬编码 Key，模板全为空 | ✅ |

## 二、需你确认/补充的项

1. **仓库内容同步**：✅ 已推送完成 —— 远端 `https://github.com/zyt88888/research-copilot` 已是最新版（完整历史、完整测试、个人赛实名；演示视频待重新录制后替换），远端 HEAD 与本地一致。

2. **在线演示**：✅ 已重新发布 —— https://research-copilot-demo-35667.app.workbuddy.host/?sharecode=KDLPLBD2OB （公网访问；浏览器实测登录页正常渲染、`/api/health` 返回 `ok:true`）。体验账号 `15182200051` / `kyxzs12345678`（登录实测 200，23 篇论文演示库已铺入）。旧链接 `research-copilot-demo.app.workbuddy.host` 已失效，请改用新链接。

3. **演示视频成片**：⏳ 待重新录制后替换 —— 现有 `docs/demo-video-1080p.mp4`（6 分 14 秒 / 1920×1080 / MP4，含 SRT 中文字幕）为旧版占位，不作为最终提交成片；`docs/demo-video-script.md` 为已备好的分镜脚本与讲解词，拿到新录制文件后直接替换即可。

4. **团队信息**：✅ 已按个人赛实名填写（见 README §12）：参赛者 张郁婷，指导教师 刘天强。

## 三、本地复现演示数据（随提交压缩包提供）

`data/demo/` 内含预置演示库（23 篇论文 / 8,527 切片 / 1,139 参考文献 / 796 译文）与对应 PDF、缩略图，用 `15182200051` 账号即可看到完整数据：

```bash
cd backend
DATA_DIR=../data/demo DB_PATH=../data/demo/app.db \
  python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
# 前端见 README §7.0；打开 /login，账号 15182200051，密码 kyxzs12345678（仅本地演示）
```

> 注：**演示数据（约 60 MB）不收录进 Git 仓库**，随竞赛提交压缩包 `research-copilot_2026-12-26_v15-competition.zip` 一并提供，解压即在位。GitHub 仓库里的 `data/app.db` 是运行期主库，也已移出版本控制（部署时由后端按需创建，是线上多用户部署的正确初始状态：每位注册者从空库开始）。评审若只想立刻看效果，直接访问在线演示站用评审账号登录，线上预置的正是同一份演示数据。

## 四、本次改造已完成

- **数据库层分页与分类**：已核实代码实现完整（SQL `WHERE` 下推 + `LIMIT/OFFSET` 游标 + `COUNT(*) OVER()` + 复合索引 + 瘦字段 + 分桶缓存），并在技术文档 §3.2.1 与 README 中补写说明，作为竞赛加分点明确呈现。
- **每类最多 5 篇 + 多维筛选（v1.6→v1.10）**：概览模式用窗口函数 `ROW_NUMBER() OVER (PARTITION BY category)` 在 SQL 层按一级学科每类只取前 5 篇；**分类（一级学科与二级方向）都只是「在哪一类里看」的浏览维度，不解除上限**，选中「计算机科学」或「自然语言处理」都仍是每类 5 篇；只有施加额外限制条件（关键词/年份/状态/译文/扫描件）才解除上限看全部。全部在数据库层完成，前端零内存过滤。
- **筛选交互（v1.10→v1.11）**：年份支持**多选**（`year=2022,2021` → `p.year IN (...)`）；年份选项取自后端返回的 `available_years`（该用户**全库** distinct 年份，与当前筛选无关），避免「选了 2026 → 结果为空 → 下拉只剩 2026 → 再也换不回别的年份」的死循环；筛选条 `sticky` 固定在视口顶部 + 筛选后视口保持在筛选条下方，改条件不再把人弹回页面顶部。`backend/tests/test_library_per_category.py` 7 条测试全过，前端 `tsc --noEmit` 与 `next build` 均通过。前端确认走 API 游标翻页，无全量拉取绕过。
- **交互收口（v1.11→v1.15）**：①**年份改成浮层下拉**——点「年份」弹出浮层菜单（`position:absolute`，与「全部状态」原生下拉同一观感），可多选、点外部或 Esc 关闭，**展开前后筛选条高度不变**，既不占整行也不引起跳屏；②**改筛选不再换骨架屏**——旧列表保留原位、只亮一行「筛选中…」，列表区 `min-height` 兜底防页面塌缩，这是「刷新跳屏」的真凶；③**一级学科条去掉「全部」，进文库默认显示「计算机科学」**。
- **首屏不再被引导遮罩挡住（v1.12）**：原来进文库 900ms 后自动弹出 8 步高亮引导（localStorage 标记只弹一次），评测时这层遮罩正好盖住第一屏的文库列表。现在改为顶栏新增「功能导览」按钮手动唤起，可随时重复播放；首屏直接露出可用的文库。
- **README**：团队信息改为个人赛实名（张郁婷 / 刘天强）；修正失效的视频/评分映射引用；新增 §14 提交材料自查清单。
- **技术文档**：v1.0 → v1.2 → v1.3 → v1.4，更新封面/目录/数据模型（新增数据库分页分类、每类限量、年份多选）/创新点（T8）/测试与部署/总结/附录与筛选交互说明，并在 v1.3 同步异步上传受理与重复确认交互；v1.4 追加全栈架构审计章节与最新测试矩阵，重新生成 26 页 PDF（≤30 页）。
- **上传链路与数据安全修复（v1.16）**：① 修复清空 `<input value>` 导致 live `FileList` 变空、`await` 后读 `files[0].name` 触发 `Cannot read properties of undefined (reading 'name')` 页面崩溃；② 重复任务在任务条内补齐「覆盖旧记录 / 并存入库 / 不入库」，SSE 终态按状态分别提示；③ 修复 `resolve_pdf_path` 后缀模糊兜底在删除并存论文时误删库内原 PDF 的问题，新增 `strict=True` 删除路径解析与回归测试；④ 上传受理超时提高至 120s；⑤ 同步生成器与 `web/lib/taxonomy.ts`，消除前后端分类字典漂移。`web/scripts/verify_upload_ui.cjs` 与 `verify_filter_ui.cjs` 双回归通过，详见 `README.md` §14。
- **全栈底层架构审计（v1.17）**：不点状修补，改做全栈审计——脚本化静态审计 + 真实浏览器遍历 10 个业务页面 + **全新账号**端到端跑完整业务流（演示账号有 23 篇论文且已登录，已掩盖了最严重的问题）。定位并修复 7 个问题：
  1. **【最严重】上传后在自己的文库里看不到论文**——文库默认视图锁定「计算机科学」，论文按内容自动归类，用户传数学论文被归到「数学」后默认视图下根本不出现，界面却提示「已加入文库」，用户据此判定「上传失败」。修复为任务终态带分类 → 前端自动切换视图 → 分类条篇数徽标 → 空态指引其它分类并一键跳转；
  2. `apiJson` 在 200 但响应体非 JSON 时返回 `null`，调用方直接取属性即白屏——统一在 HTTP 层收口抛错；
  3. `compare` / `chat` / `copilot` 三处渲染期未校验解引用，改为进 state 前补齐安全形状；
  4. **译文复读与半中半英**——学术术语正则缺词边界（`paragraph` 里的 `rag` 被从单词中间切开）+ 含术语的句子从不整体翻译；改为加 `\b` 词边界 + 整句翻译优先；
  5. 解析失败时临时 PDF 永不回收（先校验论文未落库，避免误删已入库论文原 PDF），并新增 24 小时过期重复任务清理；
  6. arXiv 检索入库未传分类，全部落到「其他」分类——与上传路径共用分类逻辑；
  7. 「清除筛选」硬切到「计算机」导致空列表——改为切到论文最多的分类。

  新增验证资产：`verify_fresh_user.cjs`（全新账号全链路）、`verify_paper_visibility.cjs`（上传后可见性与空态引导）、`verify_all_pages.cjs`（10 页巡检）、`test_library_category_visibility.py`、`test_nmt_term_boundaries.py`。**后端 549 项测试全绿、10 个页面零 `pageerror`**。详见 `README.md` §6.16。
- **演示视频脚本**：新建 `docs/demo-video-script.md`，5–8 分钟分镜 + 逐段讲解词 + 录制自查清单。
- **提交规范文件**：补齐 README、`.env.example`、`docker-compose.yml`、Dockerfile、LICENSE、`.gitignore`，并做敏感信息扫描（无硬编码密钥）。

## 五、技术文档与评分标准对应（节选）

| 评分维度 | 权重 | 文档/代码落点 |
|---|---|---|
| Agent 与大模型技术深度 | 35% | 文档 §4 / §5.7 / §7；`backend/app/services/agent.py`（Task Planning、多专家路由、function calling、SSE、可回放） |
| 科研场景创新性 | 25% | 文档 §5.5 / §7；`graph.py`（PageRank/Centrality）、`dedup.py`（语义去重/版本比对）、双向联动阅读 |
| 全栈工程质量与鲁棒性 | 10% | 文档 §3 / §6；TypeScript/Python、Docker、数据库层分页分类、离线降级 |
| 科研实用性与业务闭环 | 10% | 文档 §5 / §6；六模块闭环、扫描件识别、CSV→TikZ/Mermaid |
| 学术级 UI/UX | 10% | 双栏对照、标题树、Token 级流式、Agent 思考可视化 |
| 学术价值与应用广度 | 10% | 个人赛实名、模块化架构、开源许可（LICENSE）、可扩展部署 |

---

## 六、仓库推送（✅ 已完成）

仓库 `https://github.com/zyt88888/research-copilot` 为 Public，**已推送完成**：远端 HEAD 与本地完全一致，完整历史（从最初的目录结构重构、阶段 A/B/C 演进到竞赛提交版 v1.1～v1.17）全部保留，未做任何历史压缩或强推覆盖。

推送时遇到并已解决的网络问题（供后续维护参考）：

- 现象：Windows 默认的 `schannel` TLS 后端在本机网络下被中断，报 `Recv failure: Connection was reset` / `server closed abruptly (missing close_notify)`。
- 原因：TLS 后端与中间网络设备的兼容问题，非账号/凭据问题。
- 解法：改用 OpenSSL 后端即可连通，无需代理 —— `git -c http.sslBackend=openssl push -u origin master --force`。仓库根目录旁的 `push-to-github.bat` 已内置该参数、连通性预检与 3 次自动重试。
- 若你的网络需要代理：先开代理，再执行 `git config --global http.proxy http://127.0.0.1:7890`（端口按你的代理软件实际监听端口替换）。
- 推送到 GitHub 的链路本身也会间歇性中断（`Failed to connect to github.com:443` / 代理隧道 502），重试 2～3 次通常即可成功；重试期间不会损坏仓库。

> 演示视频待重新录制后替换，其余交付物均已同步到远端。

---

## 七、附：本地提交包（备份用）

`research-copilot_2026-12-26_v15-competition.zip` = 完整源码 + `docs/`（技术文档 PDF 与演示视频成片）+ `data/demo/`（演示库与论文 PDF）+ 测试与环境模板，已剔除 `.git`（完整历史以 GitHub 仓库为准）、`node_modules` 与构建产物。

重新打包：`python make-competition-zip.py v15`（脚本在工作区根目录）。
