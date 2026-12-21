# 起一套「真发信」的本地环境：本地 SMTP 收信 + 后端（配好 SMTP）+ 前端生产服务。
# 供 4.11 第 10 条的前端验收使用；跑完用 scripts/stop_smtp_ui.ps1 收尾。
#
# 为什么单独写脚本：三个进程各有七八个环境变量，写在命令行里会超过
# Windows ConPTY 的长度上限（报 0x800700CE），而且以后还要重复用。

param(
  [string]$Repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path,
  [string]$Python = "python",
  [int]$BackendPort = 8000,
  [int]$FrontendPort = 3100,
  [int]$SmtpPort = 2525
)

$ErrorActionPreference = "Stop"
$Logs = Join-Path $Repo "data\reports"
$MailDir = Join-Path $Repo "data\smtp_ui\mail"
$DataDir = Join-Path $Repo "data\smtp_ui\db"
$Cert = Join-Path $Repo "data\smtp_e2e\certs\cert.pem"
$Key = Join-Path $Repo "data\smtp_e2e\certs\key.pem"

foreach ($d in @($Logs, $MailDir, $DataDir)) {
  New-Item -ItemType Directory -Force -Path $d | Out-Null
}
# 逐个 .Delete()：某些环境把 Remove-Item 的管道输入换成删除钩子后，管道传参
# 会报 InputObjectNotBound，导致整套环境起不来
Get-ChildItem $MailDir -Filter *.eml -ErrorAction SilentlyContinue | ForEach-Object { $_.Delete() }

# 沙箱会往每个 node 进程塞 NODE_OPTIONS 的 require 垫片，next 的子进程加载它会
# 直接死；本机若配了 http_proxy，Firefox/WebKit 会拿它去代理 127.0.0.1 反而白屏
foreach ($n in @("http_proxy","https_proxy","all_proxy","no_proxy",
                 "HTTP_PROXY","HTTPS_PROXY","ALL_PROXY","NO_PROXY")) {
  if ($null -ne [Environment]::GetEnvironmentVariable($n, "Process")) {
    [Environment]::SetEnvironmentVariable($n, $null, "Process")
  }
}
[Environment]::SetEnvironmentVariable("NODE_OPTIONS", $null, "Process")

$env:SMTP_HOST = "127.0.0.1"
$env:SMTP_PORT = "$SmtpPort"
$env:SMTP_USER = "no-reply@local.test"
$env:SMTP_PASSWORD = "fake-auth-code"
$env:SMTP_TIMEOUT = "15"
$env:SMTP_FROM_NAME = "科研小助手"
# 自签证书放进信任库：mailer.py 用 ssl.create_default_context()，读这个变量
$env:SSL_CERT_FILE = $Cert
$env:DATA_DIR = $DataDir
$env:BACKEND_INTERNAL = "http://127.0.0.1:$BackendPort"
$env:NODE_ENV = "production"
$env:PYTHONIOENCODING = "utf-8"

$smtp = Start-Process -FilePath $Python -PassThru -WindowStyle Hidden `
  -ArgumentList "scripts/fake_smtp.py", "--port", "$SmtpPort", "--out", $MailDir, "--cert", $Cert, "--key", $Key `
  -WorkingDirectory (Join-Path $Repo "backend") `
  -RedirectStandardOutput (Join-Path $Logs "smtp_ui_smtp.log") `
  -RedirectStandardError  (Join-Path $Logs "smtp_ui_smtp.err.log")

$be = Start-Process -FilePath $Python -PassThru -WindowStyle Hidden `
  -ArgumentList "-m","uvicorn","app.main:app","--host","127.0.0.1","--port","$BackendPort","--log-level","info" `
  -WorkingDirectory (Join-Path $Repo "backend") `
  -RedirectStandardOutput (Join-Path $Logs "smtp_ui_backend.log") `
  -RedirectStandardError  (Join-Path $Logs "smtp_ui_backend.err.log")

$fe = Start-Process -FilePath "node" -PassThru -WindowStyle Hidden `
  -ArgumentList "node_modules/next/dist/bin/next","start","-p","$FrontendPort" `
  -WorkingDirectory (Join-Path $Repo "web") `
  -RedirectStandardOutput (Join-Path $Logs "smtp_ui_web.log") `
  -RedirectStandardError  (Join-Path $Logs "smtp_ui_web.err.log")

"smtp=$($smtp.Id) backend=$($be.Id) frontend=$($fe.Id)"
@{
  smtp = $smtp.Id; backend = $be.Id; frontend = $fe.Id
  smtpPort = $SmtpPort; backendPort = $BackendPort; frontendPort = $FrontendPort
  mailDir = $MailDir
} | ConvertTo-Json | Set-Content -Encoding utf8 (Join-Path $Logs "smtp_ui_pids.json")

$okB = $false
$okF = $false
for ($i = 0; $i -lt 60; $i++) {
  if (-not $okB) {
    try { if ((Invoke-WebRequest "http://127.0.0.1:$BackendPort/api/health" -UseBasicParsing -TimeoutSec 4).StatusCode -eq 200) { $okB = $true } } catch {}
  }
  if (-not $okF) {
    try { if ((Invoke-WebRequest "http://127.0.0.1:$FrontendPort/login" -UseBasicParsing -TimeoutSec 4).StatusCode -eq 200) { $okF = $true } } catch {}
  }
  if ($okB -and $okF) { "ready after $($i*2)s"; break }
  Start-Sleep -Seconds 2
}
"backend=$okB frontend=$okF"
if (-not ($okB -and $okF)) {
  "---- backend 日志尾部 ----"
  Get-Content (Join-Path $Logs "smtp_ui_backend.err.log") -Tail 15 -ErrorAction SilentlyContinue
  "---- web 日志尾部 ----"
  Get-Content (Join-Path $Logs "smtp_ui_web.err.log") -Tail 15 -ErrorAction SilentlyContinue
  exit 1
}
