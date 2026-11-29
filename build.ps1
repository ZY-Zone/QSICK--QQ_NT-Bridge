#Requires -Version 5.1
<#
.SYNOPSIS
    构建 QSICK 的分发版本：一个 QSICK.exe 加若干配套目录。

.DESCRIPTION
    用 uv 管理环境与依赖，用 PyInstaller 冻结解释器与第三方依赖，再把**被 git 跟踪的**运行时
    资源按原目录结构复制到产物旁边。

    为什么资源是复制而不是打进 exe：QSICK 用 `Path(__file__)` 的 `parents[2]` 定位项目根，
    `runtime/`、`temp/`、`downloads/`、`protocols/`、`native/` 都挂在它下面。打进 exe 会让
    `__file__` 指向退出即删的临时目录，那些路径全部指向不存在的地方。复制到 exe 旁边，
    冻结运行看到的目录结构与源码检出完全一致。

    一条硬规则：资源清单来自 `git ls-files`，不是文件系统遍历。这样 .gitignore 排除的东西
    （`runtime/`、`headlessClient/`、`data/`、`__pycache__`、本地探针脚本……）一定不会混进产物，
    而被跟踪的文件也不会漏。缺什么、多什么都由 git 说了算。

.PARAMETER Clean
    先删掉 dist 下的旧产物再构建。不加这个参数时 PyInstaller 也会覆盖，但残留的旧文件会留下。

.PARAMETER NoSync
    跳过 uv sync，直接用现有环境构建（依赖已装好时省一次解析）。

.PARAMETER AllowUntrackedSrc
    允许 `src/` 下存在未被 git 跟踪的文件并继续构建。

    默认是**不允许**：`src/` 是要被导入的 Python 代码，少一个被 import 的模块不是"少了个可选
    资源"，而是动作加载失败。见下面「未跟踪文件」那一段。

.EXAMPLE
    .\build.ps1

.EXAMPLE
    .\build.ps1 -Clean -NoSync
#>
[CmdletBinding()]
param(
    [switch]$Clean,
    [switch]$NoSync,
    [switch]$AllowUntrackedSrc
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# --------------------------------------------------------------------------- 常量

$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$DistRoot = Join-Path $RepoRoot 'dist'
$WorkDir = Join-Path $DistRoot '.pyinstaller'
$SpecFile = Join-Path $RepoRoot 'packaging\qsick.spec'

#: 版本号只从 `pyproject.toml` 读。
#:
#: 它是打包工具认的那一份。`src/qsick/__init__.py` 里还有一份 `__version__`，是运行时真正读的，
#: 两处互不相干——所以下面会比对，不一致就让构建失败，而不是产出一个自称版本 A、元数据版本 B 的东西。
$PyprojectPath = Join-Path $RepoRoot 'pyproject.toml'
$VersionMatch = Select-String -Path $PyprojectPath -Pattern '^version\s*=\s*"([^"]+)"' | Select-Object -First 1
if (-not $VersionMatch) {
    throw "无法从 $PyprojectPath 读出 version"
}
$Version = $VersionMatch.Matches[0].Groups[1].Value

#: 产物目录带上版本号：`dist/QSICK-1.0/`。
#:
#: 同一个 dist 下放多个版本不会互相覆盖，出问题时也能一眼看出手上这份是哪一版。
#: exe 本身仍叫 QSICK.exe——版本靠目录区分，改 exe 名会让快捷方式、脚本里的引用全部失效。
$AppName = "QSICK-$Version"
$AppDir = Join-Path $DistRoot $AppName

#: 构建用的独立虚拟环境。
#:
#: 不用 `.venv`：QSICK 若正在运行，它的 `Scripts\qsick.exe` 被占用，`uv sync` 会以
#: `failed to remove file ... os error 32` 失败。构建也不该改动开发环境。
#:
#: `UV_PROJECT_ENVIRONMENT` 是 uv 自己的开关，让它把"本项目的环境"指向这里，
#: 于是 `uv sync --group build` 仍然按 pyproject 解析依赖，只是装到别处去。
$BuildVenv = Join-Path $RepoRoot '.venv-build'

#: 需要在产物里保留原目录结构的运行时资源。
#:
#: 每一项都有明确理由：
#:   src/        代码、模板、静态资源、注入用的 .cjs —— 少一个就起不来或者打不开页面
#:   protocols/  协议注册表，network_profiles 按文件路径读它
#:   native/     qsick_pipe.dll（注入用）、qsick_payload.dll、inithook.node（群文件下载的原生钩子）
#:   build/      QQNT.dll —— headless 实例的宿主垫片，缺失时创建实例会报错
#:   plugins/    随发行提供的内置插件
#:   sentences/  `src/qsick/quotes.py` 按 `parents[2]` 读 `sentences/meaningfulsentences.txt`
#:
#: `sentences/` 漏掉时**不会报错**：quotes.py 把读不到当成"没有可展示的句子"，仪表盘上少一块
#: 装饰而已。正因为失败是静默的，它才容易被忘掉——所以写在这里，和其余几项一样带理由。
$ResourceRoots = @('src', 'protocols', 'native', 'build', 'plugins', 'sentences')

#: 单独复制的根目录文件。
#:
#: `qqnt_get.py` 是 `QSICK.exe --fetch-runtime` 的实现，等同原来的 `获取QQnt.bat`：从腾讯官方安装包
#: 解出客户端，纯标准库，支持 `--source` 用本地安装包离线解。它与启动时自动下载是两条不同的路
#: （那条走项目自己的发布包，可续传、校验 sha256），留着是因为发布服务器不可达时只剩这条能用。
$ResourceFiles = @('qsick.example.json', 'qqnt_get.py')

#: 产物里预先建好的空目录。exe 启动后按需写入；预先建出来，运维一眼能看出哪些是可写数据。
$DataDirs = @('data', 'logs', 'downloads', 'temp')

# --------------------------------------------------------------------------- 工具函数

function Write-Step([string]$Message) {
    Write-Host ''
    Write-Host "== $Message" -ForegroundColor Cyan
}

function Write-Info([string]$Message) {
    Write-Host "   $Message"
}

function Invoke-Checked([string]$Exe, [string[]]$Arguments) {
    Write-Info "$Exe $($Arguments -join ' ')"
    # 原生程序的 stderr 不是错误。
    #
    # 本脚本全局是 Stop，而 uv / pyinstaller 把进度和警告都写 stderr。默认设置下 PowerShell 会把
    # 那些行当成终止性错误抛出来，于是"Using CPython 3.13.14"这样一句提示就让构建失败了。
    # 这里只按退出码判断成功与否，输出原样转印出来供人看。
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $Exe @Arguments 2>&1 | ForEach-Object { Write-Host "     $_" -ForegroundColor DarkGray }
    }
    finally {
        $ErrorActionPreference = $previous
    }
    if ($LASTEXITCODE -ne 0) {
        throw "$Exe 退出码 $LASTEXITCODE"
    }
}

# --------------------------------------------------------------------------- 前置检查

Write-Step '检查构建前提'

if (-not (Test-Path $SpecFile)) {
    throw "找不到 PyInstaller 配置：$SpecFile"
}
Write-Info "spec      $SpecFile"

# 版本一致性：`pyproject.toml` 与 `src/qsick/__init__.py` 各有一份，互不关联。
#
# 只改一边的后果是静默的：`pip`/`uv` 认为的版本和 `qsick --version`、OneBot `get_version_info`
# 报的版本不同，而且没有任何地方会报错。在构建这一步拦下来，代价最小。
$InitPath = Join-Path $RepoRoot 'src\qsick\__init__.py'
$InitMatch = Select-String -Path $InitPath -Pattern '^__version__\s*=\s*"([^"]+)"' | Select-Object -First 1
if (-not $InitMatch) {
    throw "无法从 $InitPath 读出 __version__"
}
$InitVersion = $InitMatch.Matches[0].Groups[1].Value
if ($InitVersion -ne $Version) {
    throw @"
版本号不一致，已停止构建。

  pyproject.toml        version     = "$Version"
  src/qsick/__init__.py __version__ = "$InitVersion"

两处都要改：前者是打包元数据，后者是运行时真正读的那份。
"@
}
Write-Info "version   $Version（pyproject.toml 与 __init__.py 一致）"
Write-Info "产物目录  dist\$AppName"

$uv = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uv) {
    throw '找不到 uv。安装：powershell -ExecutionPolicy Bypass -c "irm https://astral.sh/uv/install.ps1 | iex"'
}
Write-Info "uv        $(& uv --version)"

$git = Get-Command git -ErrorAction SilentlyContinue
if (-not $git) {
    throw '找不到 git。资源清单来自 `git ls-files` —— 没有它就无法保证"排除被忽略的文件"。'
}

# 必须在仓库里：资源清单依赖 git 索引。
Push-Location $RepoRoot
try {
    & git rev-parse --is-inside-work-tree *> $null
    if ($LASTEXITCODE -ne 0) {
        throw "$RepoRoot 不是 git 工作树"
    }
    $headShort = (& git rev-parse --short HEAD).Trim()
    Write-Info "repo      $RepoRoot @ $headShort"

    # 资源清单的可用性检查放在这里，**早于**冻结。
    #
    # 这个检查原先写在复制阶段，代价是：PyInstaller 先把上一步的 `dist/QSICK-<版本>` 删掉重建成
    # 半个产物（只有 exe 和 _internal，没有 src\ / protocols\），然后才在这里失败。也就是说一次
    # 本该被很早拦下的错误，会把上一份能用的产物换成一份不能用的。
    #
    # 现在它排在冻结之前：失败时磁盘上什么都不变动。
    #
    # 为什么 `src/` 下未跟踪是致命的：那里是要 import 的 Python 代码，少一个被 import 的模块，
    # 对应动作在加载阶段就失败。实际发生过一次——`actions/extended/_essence_params.py` 被精华
    # 动作 import，未跟踪时打出来的包里精华能力整块消失。一条滚过去的警告拦不住这种事。
    # 其余根目录仍是警告：native\、build\、plugins\ 里的漏网文件通常确实只是本地残留。
    # 曾经的先例：`src/qsick/webui/static/logo.png` 被 `base.html` 引用却从没提交过，第一版产物
    # 的界面因此缺了 logo，而清单本身看起来完全正常——漏掉的东西不在清单里。
    $untracked = & git -c core.quotepath=false ls-files --others --exclude-standard -- $ResourceRoots
    $untracked = @($untracked | Where-Object { $_ -and $_.Trim() })
    if ($untracked.Count -gt 0) {
        $inSource = @($untracked | Where-Object { $_ -match '^src[\\/]' })
        if ($inSource.Count -gt 0 -and -not $AllowUntrackedSrc) {
            $lines = ($inSource | ForEach-Object { "  $_" }) -join [Environment]::NewLine
            throw @"
src\ 下有未被 git 跟踪的文件，已停止构建（尚未改动 dist\）。

$lines

这些东西不会进入产物（资源清单来自 `git ls-files`），而 src\ 是要被 import 的代码，
缺了它构建出来仍然能启动，只是相关能力在运行到那一步时才报错。

处理办法二选一：
  - 它属于项目：git add 它，然后重新构建
  - 它是本地草稿：从 src\ 移走，或加进 .gitignore

确实要带着它构建（例如只是本地试一下）：.\build.ps1 -AllowUntrackedSrc
"@
        }
        Write-Warning "以下文件存在但未被 git 跟踪，不会进入产物："
        foreach ($item in $untracked) {
            Write-Warning "  $item"
        }
        Write-Warning '  如果是运行必需的，请先 `git add` 它。'
    }
}
finally {
    Pop-Location
}

# --------------------------------------------------------------------------- 同步依赖

# 指向独立环境，必须在任何 uv 命令之前设置。
$env:UV_PROJECT_ENVIRONMENT = $BuildVenv
Write-Info "构建环境  $BuildVenv"

if ($NoSync) {
    Write-Step '跳过依赖同步（-NoSync）'
}
else {
    # 先把环境本身建出来。
    #
    # 只设 `UV_PROJECT_ENVIRONMENT` 还不够：uv 见到一个存在但没有 python 的目录时会拒绝
    # （"not a valid Python environment (no Python executable was found)"），而一次中断的 sync
    # 恰好会留下这样的空壳。显式 `uv venv` 是幂等的，也把"用哪个 python"摆在命令里。
    Write-Step '创建独立构建环境（uv venv）'
    Push-Location $RepoRoot
    try {
        Invoke-Checked 'uv' @('venv', $BuildVenv, '--allow-existing')
        Invoke-Checked 'uv' @('sync', '--group', 'build')
    }
    finally {
        Pop-Location
    }
}

$BuildPython = Join-Path $BuildVenv 'Scripts\python.exe'
$BuildPyInstaller = Join-Path $BuildVenv 'Scripts\pyinstaller.exe'
if (-not (Test-Path $BuildPython)) {
    throw "构建环境里没有 python：$BuildPython（去掉 -NoSync 重跑）"
}
if (-not (Test-Path $BuildPyInstaller)) {
    throw "构建环境里没有 pyinstaller：$BuildPyInstaller（去掉 -NoSync 重跑）"
}

# --------------------------------------------------------------------------- 清理

if ($Clean) {
    Write-Step '清理旧产物'
    # 只清当前版本的目录：`dist/` 下允许并存多个版本，把别的版本一起删掉就违背了带版本号的意义。
    #
    # 顺带清掉旧的无版本名 `dist/QSICK/`：它是改名之前的产物，留着会让人以为有两套东西。
    $legacy = Join-Path $DistRoot 'QSICK'
    foreach ($path in @($AppDir, $WorkDir, $legacy)) {
        if (Test-Path $path) {
            Remove-Item -Recurse -Force $path
            Write-Info "已删除 $path"
        }
    }
}

New-Item -ItemType Directory -Force -Path $DistRoot | Out-Null

# --------------------------------------------------------------------------- 冻结

Write-Step '冻结解释器与依赖（PyInstaller）'

Push-Location $RepoRoot
try {
    Invoke-Checked $BuildPyInstaller @(
        '--noconfirm',
        '--distpath', $DistRoot,
        '--workpath', $WorkDir,
        $SpecFile
    )
}
finally {
    Pop-Location
}

$exePath = Join-Path $AppDir 'QSICK.exe'
if (-not (Test-Path $exePath)) {
    throw "PyInstaller 没有产出 $exePath"
}
Write-Info ("QSICK.exe  {0:N1} MB" -f ((Get-Item $exePath).Length / 1MB))

# --------------------------------------------------------------------------- 复制资源

Write-Step '复制被跟踪的运行时资源（清单来自 git ls-files）'

Push-Location $RepoRoot
try {
    # `core.quotepath=false`：否则中文文件名会被转义成 \345\244... 形式，Copy-Item 找不到。
    # `ls-files` 只列被跟踪的文件，.__pycache__、runtime/、headlessClient/ 之类天然不在其中。
    $tracked = & git -c core.quotepath=false ls-files -- $ResourceRoots
    if ($LASTEXITCODE -ne 0) {
        throw 'git ls-files 失败'
    }
    $tracked = @($tracked | Where-Object { $_ -and $_.Trim() })
    Write-Info "被跟踪的资源文件：$($tracked.Count) 个"

    # 未跟踪文件的检查在「前置检查」里做完了——它必须在冻结之前失败，否则会留下半成品产物。

    $copied = 0
    foreach ($relative in $tracked) {
        $source = Join-Path $RepoRoot $relative
        if (-not (Test-Path -LiteralPath $source)) {
            # 索引里有、磁盘上没有：文件被删了但还没提交删除。复制不了，但要说出来。
            Write-Warning "索引中有记录但磁盘上不存在，已跳过：$relative"
            continue
        }
        $target = Join-Path $AppDir $relative
        $targetDir = Split-Path -Parent $target
        if (-not (Test-Path -LiteralPath $targetDir)) {
            New-Item -ItemType Directory -Force -Path $targetDir | Out-Null
        }
        Copy-Item -LiteralPath $source -Destination $target -Force
        $copied++
    }
    Write-Info "已复制：$copied 个文件"

    foreach ($name in $ResourceFiles) {
        $source = Join-Path $RepoRoot $name
        if (Test-Path -LiteralPath $source) {
            Copy-Item -LiteralPath $source -Destination (Join-Path $AppDir $name) -Force
            Write-Info "已复制：$name"
        }
        else {
            Write-Warning "缺少 $name（它没有被 git 跟踪？）"
        }
    }
}
finally {
    Pop-Location
}

# --------------------------------------------------------------------------- 数据目录

Write-Step '预建可写数据目录'

foreach ($name in $DataDirs) {
    $path = Join-Path $AppDir $name
    if (-not (Test-Path -LiteralPath $path)) {
        New-Item -ItemType Directory -Force -Path $path | Out-Null
        Write-Info "新建 $name/"
    }
    else {
        Write-Info "已存在 $name/"
    }
}

# --------------------------------------------------------------------------- 使用说明

Write-Step '写入使用说明'

$readme = @"
QSICK 分发版
============

双击 QSICK.exe 启动。没有黑窗口——启动器会把输出写到 logs\console.log，
出错时会弹一个对话框并给出这个日志路径。

目录说明
--------
  QSICK.exe        启动入口（已并入原 start.bat 与 隐藏窗口启动.bat 的能力：
                   自动打开浏览器、已在运行时直接打开而不是起第二份）
  src\ protocols\  运行时资源，不要移动或删除
  sentences\       仪表盘每次启动随机选一句的来源，可自行编辑
  native\          DLL：注入用 qsick_pipe.dll、qsick_payload.dll、inithook.node
  build\QQNT.dll   headless 实例的宿主垫片
  plugins\         内置插件
  qsick.example.json  配置样板。需要改端口/令牌时，复制成 qsick.json 再改
  仅服务器源下载QQnt.bat  只用项目发布服务器下载客户端（不碰 GitHub），双击即可
  data\ logs\ downloads\ temp\    运行时可写目录，可随时清空（logs 除外）

首次使用
--------
  1. 双击 QSICK.exe，浏览器会打开 http://127.0.0.1:5754/
  2. 在「账户管理」里新增 pipe session 并扫码登录
  3. QQ 客户端副本会在首次用到时自动下载到 runtime\（约 1.1 GB）

获取 / 修复 QQ 客户端副本
-------------------------
  QSICK 启动前会先确认 runtime\ 是完整的客户端（wrapper.node / package.json / major.node 三个文件），
  **不完整就不启动**。缺失时按下面顺序取，前一条失败才走后一条：

      1. GitHub 官方安装包   直连，不用任何镜像或代理；5 秒内没响应就换下一条
      2. 项目发布服务器      tar.gz，带 descriptor.json 与 sha256，支持续传

  也可以手动触发：

      QSICK.exe --fetch-runtime                 同样的两条源，按顺序
      QSICK.exe --fetch-runtime --source X.exe  用本地安装包，不联网
      QSICK.exe --fetch-runtime --force         强制重新下载
      QSICK.exe --fetch-runtime --clean         解压前清空 runtime\

  下载时会另外弹出一个 cmd 窗口显示进度（源码运行与构建版都一样），窗口在完成后自动关闭。
  同时全程写入 logs\console.log。两条源都失败时会弹框说明并拒绝启动。

构建信息
--------
  提交      $headShort
  构建时间  $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
"@
$readmePath = Join-Path $AppDir '使用说明.txt'
# UTF-8 with BOM：记事本对无 BOM 的 UTF-8 中文会显示成乱码。
[System.IO.File]::WriteAllText($readmePath, $readme, (New-Object System.Text.UTF8Encoding($true)))
Write-Info '使用说明.txt'

# --------------------------------------------------------------------------- 服务器源专用启动脚本

Write-Step '生成「仅服务器源下载」脚本'

# 为什么单独给一个 bat：
#
# `--fetch-runtime` 按优先级走 GitHub → 服务器，5 秒探测一次 GitHub。GitHub 不可达时那 5 秒是白等的；
# 更要紧的是，运维如果已经知道该走自家服务器（内网、CI、离线机器），就不该让程序还去试一次外网。
# `--server` 是 qqnt_get 的开关，只认 SERVER_BASE_URL。
#
# 这个 bat 放在 exe 旁边，双击即可；不需要系统里有 Python，用的是打包进去的那份 qqnt_get。
$serverBat = @'
@echo off
rem ===========================================================================
rem  Fetch the QQ NT client from QSICK's own release server, server only.
rem
rem  Same download as --fetch-runtime, except GitHub is never contacted:
rem  qqnt_get.py is asked for --server, which goes straight to the project's
rem  release server (descriptor.json + sha256, resumable through HTTP Range).
rem
rem  Use this when GitHub is slow or blocked, or when the machine has no
rem  business reaching out to it at all.
rem
rem  The download runs in its own console window; progress is also written to
rem  logs\console.log. QSICK itself is not started by this script.
rem ===========================================================================
setlocal EnableExtensions
cd /d "%~dp0"
title QSICK - QQ NT (server only)

if not exist "%~dp0QSICK.exe" (
    echo [ERROR] QSICK.exe is missing next to this script.
    pause
    exit /b 1
)

echo Fetching the QQ NT client from the release server only.
echo A separate window shows the progress; this one waits for it to finish.
echo.

rem No `start`: cmd waits for a GUI application when it is invoked from a batch
rem file, so the exit code below is the real one.
"%~dp0QSICK.exe" --fetch-runtime --server
set "RC=%ERRORLEVEL%"

echo.
echo Exit code %RC%
if not "%RC%"=="0" echo See logs\console.log for the reason.
echo.
pause
exit /b %RC%
'@
$serverBatPath = Join-Path $AppDir '仅服务器源下载QQnt.bat'
# CRLF + GBK 之外的写法：bat 里只有 ASCII，编码不成问题，但换行必须是 CRLF，否则 cmd 的
# 标签跳转在某些位置会读错行。
$serverBatText = $serverBat -replace "`r?`n", "`r`n"
[System.IO.File]::WriteAllText($serverBatPath, $serverBatText, (New-Object System.Text.UTF8Encoding($false)))
Write-Info '仅服务器源下载QQnt.bat'

# --------------------------------------------------------------------------- 汇总

Write-Step '完成'

$files = @(Get-ChildItem -LiteralPath $AppDir -Recurse -File)
$bytes = ($files | Measure-Object -Property Length -Sum).Sum
Write-Host "   产物目录  $AppDir"
Write-Host ("   文件数    {0} 个，共 {1:N1} MB" -f $files.Count, ($bytes / 1MB))
Write-Host "   入口      $exePath"
Write-Host ''
Write-Host '   未包含（按 .gitignore 排除，运行时自动提供）：' -ForegroundColor DarkGray
Write-Host '     runtime\        QQ 客户端副本，首次使用时自动下载' -ForegroundColor DarkGray
Write-Host '     headlessClient\ 实例与账号数据，运行时创建' -ForegroundColor DarkGray
Write-Host '     data\ logs\ 等  已在产物中建为空目录' -ForegroundColor DarkGray
