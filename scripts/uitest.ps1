# 阶段 4 浏览器兼容冒烟一键跑（Windows）
#
# 为什么需要这个脚本：`npx playwright test` 自己会通过 webServer 拉起后端和 next dev，
# 但在这台机器上 Playwright 收尾时会一直等这两个进程退出——用例 8 分钟跑完，进程
# 迟迟不退，整套测试就挂在汇总之前（实测多挂 7 分钟到数小时）。gracefulShutdown 和
# 不读 stdout 管道都治不了。
# 所以这里改成：脚本自己起服务 → Playwright 检测到已就绪就不再接管（reuseExistingServer）
# → 跑完脚本按进程树强杀。收尾稳定在 1 秒内。
#
# 用法（仓库根目录下执行）：
#   powershell -ExecutionPolicy Bypass -File scripts\uitest.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\uitest.ps1 -Project webkit
#   powershell -ExecutionPolicy Bypass -File scripts\uitest.ps1 -Grep 375
#   powershell -ExecutionPolicy Bypass -File scripts\uitest.ps1 -KeepServers   # 跑完留着服务，方便手动看页面
param(
    [string]$Project = "",        # chromium / firefox / webkit / mobile-375，空=全部
    [string]$Grep = "",
    [int]$Workers = 1,
    [string]$Python = "python",
    # 测试专用数据目录。用例要建账号、上传论文，不能写进演示库 data\app.db。
    # 必须与 web/tests/auth.setup.ts 里的 DATA_DIR 指同一个目录。
    [string]$DataDir = "",
    [switch]$KeepServers,
    [switch]$NoStart              # 服务已在跑，只跑测试
)

$ErrorActionPreference = "Stop"
# 控制台默认编码是 GBK 时，本脚本的中文提示和 Playwright 的用例名都会显示成乱码。
# 统一按 UTF-8 输出（Windows Terminal / VS Code 终端都吃 UTF-8）。
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
$Repo = Split-Path -Parent $PSScriptRoot
$Web = Join-Path $Repo "web"
$Backend = Join-Path $Repo "backend"
$Logs = Join-Path $Repo "data\reports"
New-Item -ItemType Directory -Force -Path $Logs | Out-Null

# 让 Playwright 的 auth.setup.ts 用同一个解释器去调迁移脚本。
# 不设的话它会自己找 PATH 里的 python，可能与这里起的后端不是同一个
# （本机就有 Python 3.10 没装 argon2、3.13 装了的情况）。
$env:PYTHON = $Python

function Write-Step($msg) { Write-Host "`n=== $msg ===" -ForegroundColor Cyan }
function Fail($msg) { Write-Host "[失败] $msg" -ForegroundColor Red; exit 1 }

function Test-Url($url) {
    try {
        $r = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 5
        return ($r.StatusCode -eq 200)
    } catch { return $false }
}

# 递归杀进程树。不用 taskkill：它依赖 PATH 里有 System32，某些受限环境里取不到；
# 而 cmd.exe → node → next 这条链只杀根进程会留下孤儿占着端口。
function Stop-Tree([int]$TargetId) {
    $kids = Get-CimInstance Win32_Process -Filter "ParentProcessId=$TargetId" -ErrorAction SilentlyContinue
    foreach ($k in $kids) { Stop-Tree -TargetId $k.ProcessId }
    Stop-Process -Id $TargetId -Force -ErrorAction SilentlyContinue
}

# 起隐藏窗口的子进程。
# 坑：PS 5.1 的 Start-Process 在环境里同时存在 HTTPS_PROXY 与 https_proxy 时，会因
# 大小写不敏感的字典撞键抛 ArgumentException（「已添加项。字典中的关键字…」），
# 进程根本起不来。起进程前临时摘掉小写别名，起完立刻恢复。
function Start-Hidden([string]$FilePath, [string[]]$Arguments, [string]$WorkDir,
                      [string]$OutLog, [string]$ErrLog) {
    $dup = @{}
    foreach ($n in @("http_proxy", "https_proxy", "all_proxy", "no_proxy")) {
        $v = [Environment]::GetEnvironmentVariable($n, "Process")
        if ($null -ne $v) {
            $dup[$n] = $v
            [Environment]::SetEnvironmentVariable($n, $null, "Process")
        }
    }
    try {
        return Start-Process -FilePath $FilePath -ArgumentList $Arguments -WorkingDirectory $WorkDir `
            -PassThru -WindowStyle Hidden `
            -RedirectStandardOutput $OutLog -RedirectStandardError $ErrLog
    }
    finally {
        foreach ($k in $dup.Keys) { [Environment]::SetEnvironmentVariable($k, $dup[$k], "Process") }
    }
}

function Wait-Url($url, $seconds, $name) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-Url $url) { Write-Host "$name 就绪：$url"; return $true }
        Start-Sleep -Milliseconds 800
    }
    return $false
}

$procs = @()
try {
    if (-not $NoStart) {
        Write-Step "启动后端（:8000）与前端（:3100）"
        if (-not (Test-Path (Join-Path $Backend "app\main.py"))) { Fail "找不到 backend\app\main.py，请在仓库内执行" }

        # 版本标记接口：只有当前代码才有的路由。
        # 只看 /api/health 是不够的——端口上完全可能是上一版遗留的后端，
        # 它同样「健康」，但登录接口会 404，回归会以「登录失败（404）」
        # 这种看不出根因的方式全军覆没（本机实测过一次）。
        if (-not (Test-Url "http://127.0.0.1:8000/api/auth/channels")) {
            if (Test-Url "http://127.0.0.1:8000/api/health") {
                Fail @"
8000 端口上有一个后端，但它不是当前代码（缺少 /api/auth/channels）。
先停掉它再跑，否则用例会以「登录 404」失败：
  Get-NetTCPConnection -State Listen -LocalPort 8000 | ForEach-Object { Stop-Process -Id `$_.OwningProcess -Force }
"@
            }
            # 前端跑在 3100，后端默认只放行 3000；子进程继承这个环境变量
            $env:CORS_ORIGINS = "http://localhost:3000,http://127.0.0.1:3000,http://localhost:3100,http://127.0.0.1:3100"
            # 独立数据目录：用例会上传论文、建账号，写进演示库就脏了
            if (-not $DataDir) { $DataDir = Join-Path $Repo "data\e2e" }
            New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
            $env:DATA_DIR = $DataDir
            Write-Host "数据目录：$DataDir"
            $procs += Start-Hidden -FilePath $Python `
                -Arguments @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000") `
                -WorkDir $Backend `
                -OutLog (Join-Path $Logs "server_uitest_backend.log") `
                -ErrLog (Join-Path $Logs "server_uitest_backend.err.log")
        } else { Write-Host "后端已在运行，复用" }

        # 同样用标记接口而不是 /login：老版本的前端也能把 /login 渲染成 200，
        # 复用上去会得到「页面在、但元素对不上」的假失败。走 /api/auth/channels
        # 还顺带验证了 3100 的 /api 代理确实指向当前后端。
        if (-not (Test-Url "http://127.0.0.1:3100/api/auth/channels")) {
            $procs += Start-Hidden -FilePath "cmd.exe" `
                -Arguments @("/c", "npm run dev -- -p 3100") `
                -WorkDir $Web `
                -OutLog (Join-Path $Logs "server_uitest_web.log") `
                -ErrLog (Join-Path $Logs "server_uitest_web.err.log")
        } else { Write-Host "前端已在运行，复用" }

        if (-not (Wait-Url "http://127.0.0.1:8000/api/health" 180 "后端")) { Fail "后端 180s 未就绪，见 data\reports\server_uitest_backend*.log" }
        if (-not (Wait-Url "http://127.0.0.1:3100/login" 240 "前端")) { Fail "前端 240s 未就绪，见 data\reports\server_uitest_web*.log" }
    }

    Write-Step "运行 Playwright"
    Push-Location $Web
    try {
        $pwArgs = @("playwright", "test", "--workers", $Workers, "--reporter=line")
        if ($Project) { $pwArgs += @("--project", $Project) }
        if ($Grep) { $pwArgs += @("--grep", $Grep) }
        # 不走 CI 环境变量：reuseExistingServer 为真，Playwright 不会接管这两个进程
        $env:PW_OUTPUT_DIR = Join-Path $Repo ("data\pw\run_" + (Get-Date -Format "HHmmss"))
        & npx @pwArgs
        $code = $LASTEXITCODE
    }
    finally { Pop-Location }

    if ($code -ne 0) {
        Write-Host "`n[未通过] 退出码 $code" -ForegroundColor Red
        Write-Host "失败产物：$env:PW_OUTPUT_DIR"
        Write-Host "报告：cd web; npx playwright show-report"
    } else {
        Write-Host "`n全部通过" -ForegroundColor Green
    }
}
finally {
    if (-not $KeepServers -and $procs.Count -gt 0) {
        Write-Step "收服务"
        foreach ($p in $procs) { Stop-Tree -TargetId $p.Id }
        Write-Host "已结束 $($procs.Count) 个进程树"
    }
}

exit $code
