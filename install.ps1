# Install the ai-screen skill for Claude Code on Windows.
# Usage: powershell -ExecutionPolicy Bypass -File .\install.ps1 [-Dest DIR]
param(
    [string]$Dest = (Join-Path $env:USERPROFILE ".claude\skills\ai-screen")
)
$ErrorActionPreference = "Stop"
$src = $PSScriptRoot

function Find-Python {
    foreach ($cand in @(@("py", "-3"), @("python"), @("python3"))) {
        $exe = $cand[0]
        if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
        $args_ = @($cand | Select-Object -Skip 1) + @("-c", "import sys; sys.exit(sys.version_info < (3, 8))")
        & $exe @args_ 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) { return , $cand }  # the Microsoft Store stub fails here
    }
    return $null
}

$srcFull = (Resolve-Path $src).Path.TrimEnd('\')
New-Item -ItemType Directory -Force -Path $Dest | Out-Null
$destFull = (Resolve-Path $Dest).Path.TrimEnd('\')
if ($srcFull -ne $destFull) {
    $cfg = Join-Path $Dest "config.json"
    $keep = if (Test-Path $cfg) { Get-Content $cfg -Raw } else { $null }
    # the frame and the app run from scripts\ (their current folder), so Windows would refuse to delete it
    $running = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.CommandLine -and $_.CommandLine -like "*$destFull*screenctl.py*" -and
        ($_.CommandLine -like "*_overlay*" -or $_.CommandLine -like "*_app*") })
    foreach ($p in $running) {
        Write-Host "stopping the running ai-screen process $($p.ProcessId) before the update"
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    }
    if ($running.Count) { Start-Sleep -Milliseconds 500 }
    if (Test-Path (Join-Path $Dest "scripts")) { Remove-Item -Recurse -Force (Join-Path $Dest "scripts") }
    if (Test-Path (Join-Path $Dest "assets")) { Remove-Item -Recurse -Force (Join-Path $Dest "assets") }
    foreach ($item in @("SKILL.md", "README.md", "README.ru.md", "LICENSE", "config.example.json", "scripts", "assets", "browser-extension", "install.sh", "install.ps1")) {
        $p = Join-Path $src $item
        if (Test-Path $p) { Copy-Item -Recurse -Force $p $Dest }
    }
    if ($keep) { Set-Content -Path $cfg -Value $keep -Encoding UTF8 }
    Get-ChildItem -Path $Dest -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
    Write-Host "installed to $Dest"
} else {
    Write-Host "already in place: $Dest"
}

# From here on we run native commands and check $LASTEXITCODE ourselves. In Windows PowerShell 5.1
# "Stop" turns any stderr line of a native command (e.g. the ImportError of a missing module) into
# a terminating error even with 2>$null, so the probes below would abort the install.
$ErrorActionPreference = "Continue"

$py = Find-Python
if (-not $py) {
    Write-Host "Python 3.8+ not found. Install it from https://www.python.org/downloads/ (tick 'Add to PATH'), then re-run."
    exit 1
}
$exe = $py[0]; $pre = @($py | Select-Object -Skip 1)
& $exe @($pre + @("-c", "import PIL")) 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host "installing Pillow for the current user..."
    & $exe @($pre + @("-m", "pip", "install", "--user", "pillow"))
    if ($LASTEXITCODE -ne 0) { Write-Host "pip failed; install Pillow manually: $exe -m pip install --user pillow"; exit 1 }
}
& $exe @($pre + @("-c", "import tkinter")) 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host "note: tkinter is missing - confirmation will use a plain MessageBox without the preview image"
}
# the app window: pywebview on Edge WebView2 (without it permission requests use the plain dialog)
& $exe @($pre + @("-c", "import webview")) 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host "installing pywebview for the app window..."
    & $exe @($pre + @("-m", "pip", "install", "--user", "pywebview"))
    if ($LASTEXITCODE -ne 0) { Write-Host "note: pywebview did not install; permission requests will use the plain dialog" }
}

# Start menu shortcut, started with pythonw so no console window appears
$pyexe = (& $exe @($pre + @("-c", "import sys; print(sys.executable)"))).Trim()
$pyw = Join-Path (Split-Path $pyexe) "pythonw.exe"
if (-not (Test-Path $pyw)) { $pyw = $pyexe }
$lnk = Join-Path ([Environment]::GetFolderPath("Programs")) "ai-screen.lnk"
$sh = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$sh.TargetPath = $pyw
$sh.Arguments = '"' + (Join-Path $Dest "scripts\screenctl.py") + '" _app'
$sh.WorkingDirectory = Join-Path $Dest "scripts"
$sh.IconLocation = (Join-Path $Dest "assets\ai-screen.ico") + ",0"
$sh.Description = "ai-screen: choose the window for the AI agent, stop it, see the log"
$sh.Save()
Write-Host "app: added to the Start menu as 'ai-screen'"

& $exe @($pre + @((Join-Path $Dest "scripts\screenctl.py"), "doctor"))

# a ready MCP config for other agents (Codex, Cursor, Claude Desktop, Gemini CLI)
$mcpPy = $pyexe.Replace('\', '/')
$mcpScript = (Join-Path $Dest "scripts\mcp_server.py").Replace('\', '/')
Write-Host ""
Write-Host "MCP config for other agents:"
Write-Host "  { `"mcpServers`": { `"ai-screen`": { `"command`": `"$mcpPy`", `"args`": [`"$mcpScript`"] } } }"

