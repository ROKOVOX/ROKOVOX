param([string]$InstallRoot = (Join-Path $env:LOCALAPPDATA 'ROKOVOX-Community\1.0.0'))

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
if ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64') { throw 'Windows x64 is required.' }
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Assert-Hash($File, $Expected) {
    if ((Get-FileHash -LiteralPath $File -Algorithm SHA256).Hash -ne $Expected) {
        throw "SHA-256 mismatch: $(Split-Path -Leaf $File)"
    }
}

function Receive-VerifiedFile($Url, $File, $Expected) {
    if (Test-Path -LiteralPath $File) { throw 'Unexpected existing download.' }
    Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $File -TimeoutSec 180
    Assert-Hash $File $Expected
}

function Invoke-Checked($Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Failed: $(Split-Path -Leaf $Program) ($LASTEXITCODE)" }
}

$InstallRoot = [IO.Path]::GetFullPath($InstallRoot).TrimEnd('\')
$managedRoot = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'ROKOVOX'))
if ($InstallRoot -eq $managedRoot -or $InstallRoot.StartsWith($managedRoot + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'The target overlaps the managed ROKOVOX installation.'
}
if (Test-Path -LiteralPath $InstallRoot) { throw 'Choose a new installation directory.' }
for ($parent = [IO.Directory]::GetParent($InstallRoot); $parent; $parent = $parent.Parent) {
    if (!(Test-Path -LiteralPath $parent.FullName)) { continue }
    $item = Get-Item -LiteralPath $parent.FullName -Force
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        (Test-Path -LiteralPath (Join-Path $parent.FullName '.rokovox-personal.json'))) {
        throw 'Choose a target outside managed data and directory links.'
    }
}

$ffmpegHash = '58866b2215c059c407c00b776b95ce47775ef4ca22cdba0db74cf40da0ac77ea'
$bundledFFmpeg = Join-Path $PSScriptRoot 'tools\ffmpeg\ffmpeg.exe'
Assert-Hash $bundledFFmpeg $ffmpegHash

[object[]]$wheels = ConvertFrom-Json -InputObject (Get-Content -LiteralPath (Join-Path $PSScriptRoot 'wheels.json') -Raw)
if ($wheels.Count -eq 0) { throw 'Missing runtime manifest.' }
$bootstrap = @($wheels | Where-Object { $_.pkg -eq 'pip==26.3.1' })
if ($bootstrap.Count -ne 1) { throw 'Missing pinned pip wheel.' }
foreach ($wheel in $wheels) {
    if ($wheel.wheel -notmatch '^[A-Za-z0-9._+-]+\.whl$' -or
        $wheel.sha -notmatch '^[a-f0-9]{64}$' -or
        $wheel.url -notmatch '^https://files\.pythonhosted\.org/packages/[a-z0-9/]+/[A-Za-z0-9._+-]+\.whl$' -or
        !$wheel.url.EndsWith('/' + $wheel.wheel, [StringComparison]::Ordinal)) {
        throw 'Invalid wheel manifest.'
    }
}

# Create the venv at its final path. Windows venv entry points embed this path.
New-Item -ItemType Directory -Path $InstallRoot | Out-Null
$downloads = Join-Path $InstallRoot 'verified-downloads'
New-Item -ItemType Directory -Path $downloads | Out-Null
Write-Host 'Downloading verified Python and dependency wheels. / Загрузка проверенных зависимостей.'
$pythonZip = Join-Path $downloads 'python.3.14.11.zip'
Receive-VerifiedFile 'https://api.nuget.org/v3-flatcontainer/python/3.14.11/python.3.14.11.nupkg' $pythonZip '8a4fa1ea5416120d30b6488ac4757cd0ccca3f132e3b7da22d696ccad30090ae'
$runtime = Join-Path $InstallRoot 'python-package'
Expand-Archive -LiteralPath $pythonZip -DestinationPath $runtime
$python = Join-Path $runtime 'tools\python.exe'
$signature = Get-AuthenticodeSignature -LiteralPath $python
if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch '^CN=Python Software Foundation,') {
    throw 'CPython publisher verification failed.'
}
$wheelDir = Join-Path $downloads 'wheels'
New-Item -ItemType Directory -Path $wheelDir | Out-Null
foreach ($wheel in $wheels) {
    Receive-VerifiedFile $wheel.url (Join-Path $wheelDir $wheel.wheel) $wheel.sha
}

$venv = Join-Path $InstallRoot 'env'
Invoke-Checked $python @('-I','-B','-m','venv','--without-pip',$venv)
$envPython = Join-Path $venv 'Scripts\python.exe'
$env:PIP_CONFIG_FILE = 'nul'
$env:PYTHON_JIT = '0'
$pipCode = "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); runpy.run_module('pip', run_name='__main__')"
Invoke-Checked $envPython @('-I','-B','-c',$pipCode,(Join-Path $wheelDir $bootstrap[0].wheel),
    '--isolated','--disable-pip-version-check','install','--only-binary=:all:','--no-index','--no-cache-dir',
    '--find-links',$wheelDir,'--require-hashes','-r',(Join-Path $PSScriptRoot 'runtime.lock'))
Invoke-Checked $envPython @('-I','-B','-m','pip','--isolated','--disable-pip-version-check','check')
Invoke-Checked $envPython @('-I','-B','-c',
    "import ssl,sys,sysconfig; assert sys.version_info[:3]==(3,14,11) and sysconfig.get_platform()=='win-amd64' and sys._is_gil_enabled() and not sys._jit.is_enabled(); import PySide6.QtWidgets, winrt.windows.media.ocr, numpy, PIL.Image, sounddevice, rapidfuzz")

foreach ($name in @('app','tools','licenses','Launch.cmd','START.ru.md','START.en.md')) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination $InstallRoot -Recurse
}
Assert-Hash (Join-Path $InstallRoot 'tools\ffmpeg\ffmpeg.exe') $ffmpegHash
$wsh = New-Object -ComObject WScript.Shell
$linkPath = Join-Path $InstallRoot 'ROKOVOX.lnk'
$link = $wsh.CreateShortcut($linkPath)
$link.TargetPath = Join-Path $InstallRoot 'Launch.cmd'
$link.WorkingDirectory = $InstallRoot
$link.WindowStyle = 7
$link.Description = 'ROKOVOX 1.0.0'
$link.Save()
if (!(Test-Path -LiteralPath $linkPath -PathType Leaf)) { throw 'Shortcut creation failed.' }
New-Item -ItemType File -Path (Join-Path $InstallRoot 'install.complete') | Out-Null
Write-Host "Ready / Готово: $linkPath"
