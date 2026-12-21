# 阶段 4 压测一键跑（Windows）
#
# 做的事：检查依赖 → 克隆压测库 → 起 uvicorn → 跑 locust → 采样 CPU/RSS →
#         回查每个 job_id 的终态 → 汇总 report_YYYYMMDD.md。
# 压测写的是克隆库（PG `research_load` / SQLite `data/loadtest/app.db`），
# 跑完自动清理，演示库（23 篇 / 8527 chunk）不受影响。
#
# 用法（仓库根目录下执行，需 Docker Desktop 已启动）：
#   powershell -ExecutionPolicy Bypass -File scripts\loadtest.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\loadtest.ps1 -Users 100 -Duration 180
#   powershell -ExecutionPolicy Bypass -File scripts\loadtest.ps1 -Baseline      # 附带改造前对照
#   powershell -ExecutionPolicy Bypass -File scripts\loadtest.ps1 -ReportOnly    # 只重新汇总
#   powershell -ExecutionPolicy Bypass -File scripts\loadtest.ps1 -SkipShort     # 只跑 50 并发
param(
    [int]$Users = 50,
    [int]$Duration = 300,
    [int]$Port = 8010,
    [int]$Workers = 2,
    [string]$Python = "python",
    [switch]$Baseline,       # 额外跑一轮改造前（git 0f76c48 工作树）作对照
    [switch]$SkipLong,       # 跳过第二轮 100 并发
    [switch]$SkipShort,      # 跳过第一轮 50 并发
    [switch]$ReportOnly,
    [switch]$KeepData        # 保留压测库，便于排查失败
)

$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent $PSScriptRoot
$Backend = Join-Path $Repo "backend"

function Write-Step($msg) { Write-Host "`n=== $msg ===" -ForegroundColor Cyan }
function Fail($msg) { Write-Host "[失败] $msg" -ForegroundColor Red; exit 1 }

if (-not $ReportOnly) {
    Write-Step "检查运行环境"
    if (-not (Test-Path (Join-Path $Backend "app\main.py"))) { Fail "找不到 backend\app\main.py，请在仓库内执行" }
    & $Python -c "import locust, psutil, requests" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Fail "缺少压测依赖，先执行：$Python -m pip install locust psutil requests"
    }
    & $Python -c "import locust; print('locust', locust.__version__)"

    # 改造后走 PG，需要容器里的演示库做克隆源
    $containers = docker ps --format "{{.Names}}" 2>$null
    if ($containers -notcontains "research-copilot-db") {
        Fail "找不到容器 research-copilot-db，请先 docker compose up -d db"
    }
    Write-Host "PostgreSQL 容器正常"
}

Push-Location $Backend
try {
    if ($ReportOnly) {
        Write-Step "重新汇总已有结果"
        & $Python "tests\load\run_load.py" --report
        if ($LASTEXITCODE -ne 0) { Fail "汇总失败" }
        Pop-Location
        exit 0
    }

    # ---- 第一轮：50 并发 × 5 分钟（提示词验收口径）----
    if (-not $SkipShort) {
        Write-Step "第一轮：$Users 并发 × ${Duration}s"
        $extra = @()
        if ($KeepData) { $extra += "--keep-data" }
        & $Python "tests\load\run_load.py" --mode new --users $Users --duration $Duration `
            --port $Port --workers $Workers @extra
        if ($LASTEXITCODE -ne 0) { Fail "第一轮压测失败（详见 data\reports\server_*.log）" }
    }

    # ---- 第二轮：100 并发 × 3 分钟（翻倍压测，看拐点）----
    if (-not $SkipLong) {
        Write-Step "第二轮：100 并发 × 180s"
        $extra = @()
        if ($KeepData) { $extra += "--keep-data" }
        & $Python "tests\load\run_load.py" --mode new --users 100 --duration 180 `
            --port $Port --workers $Workers @extra
        if ($LASTEXITCODE -ne 0) { Fail "第二轮压测失败（详见 data\reports\server_*.log）" }
    }

    # ---- 改造前基线：独立 worktree 检出 0f76c48 ----
    if ($Baseline) {
        Write-Step "改造前基线：50 并发 × 180s"
        $wt = Join-Path (Split-Path -Parent $Repo) "_baseline_0f76c48"
        if (-not (Test-Path (Join-Path $wt "backend\app\main.py"))) {
            Write-Host "创建基线工作树 $wt"
            git -C $Repo worktree add $wt 0f76c48
            if ($LASTEXITCODE -ne 0) { Fail "worktree 创建失败（0f76c48 是否存在？）" }
        }
        & $Python "tests\load\run_load.py" --mode old --users 50 --duration 180 `
            --port ($Port + 1) --workers $Workers --root $wt
        if ($LASTEXITCODE -ne 0) { Fail "基线压测失败（详见 data\reports\server_*.log）" }
    }

    Write-Step "汇总报告"
    & $Python "tests\load\run_load.py" --report
    if ($LASTEXITCODE -ne 0) { Fail "汇总失败" }

    $report = Get-ChildItem (Join-Path $Repo "data\reports") -Filter "report_*.md" |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    Write-Host "`n报告：$($report.FullName)" -ForegroundColor Green
    Get-Content $report.FullName -TotalCount 40
}
finally {
    Pop-Location
}
