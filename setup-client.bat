@echo off
setlocal EnableExtensions
title OpenCode IP Rotator - Client Setup

set "OC_SCRIPT_PATH=%~f0"
set "OC_DEFAULT_PORT=8000"

powershell -NoProfile -ExecutionPolicy Bypass -Command "$raw = [System.IO.File]::ReadAllText($env:OC_SCRIPT_PATH, [System.Text.Encoding]::UTF8); $m = '#___OPENCODE_PS_START___' + [Environment]::NewLine; $i = $raw.IndexOf($m); if ($i -lt 0) { $m = '#___OPENCODE_PS_START___' + [char]10; $i = $raw.IndexOf($m) }; if ($i -lt 0) { Write-Host '[ERROR] Embedded setup script not found.' -ForegroundColor Red; exit 1 }; $code = $raw.Substring($i + $m.Length); Invoke-Expression $code"
set "EXIT_CODE=%ERRORLEVEL%"

if not defined ROTATOR_NO_PAUSE (
    echo.
    pause
)
endlocal & exit /b %EXIT_CODE%

#___OPENCODE_PS_START___
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

function Remove-JsonComments {
    param([string]$InputText)

    $sb = [System.Text.StringBuilder]::new($InputText.Length)
    $len = $InputText.Length
    $i = 0
    $inString = $false

    while ($i -lt $len) {
        $ch = $InputText[$i]
        $next = if ($i + 1 -lt $len) { $InputText[$i + 1] } else { [char]0 }

        if ($inString) {
            [void]$sb.Append($ch)
            if ($ch -eq '\' -and $i + 1 -lt $len) {
                $i++
                [void]$sb.Append($InputText[$i])
            } elseif ($ch -eq '"') {
                $inString = $false
            }
            $i++
            continue
        }

        if ($ch -eq '"') {
            $inString = $true
            [void]$sb.Append($ch)
            $i++
            continue
        }

        # Single-line comment //
        if ($ch -eq '/' -and $next -eq '/') {
            $i += 2
            while ($i -lt $len -and $InputText[$i] -ne "`n" -and $InputText[$i] -ne "`r") {
                $i++
            }
            continue
        }

        # Block comment /* ... */
        if ($ch -eq '/' -and $next -eq '*') {
            $i += 2
            while ($i + 1 -lt $len -and -not ($InputText[$i] -eq '*' -and $InputText[$i + 1] -eq '/')) {
                $i++
            }
            $i += 2
            continue
        }

        [void]$sb.Append($ch)
        $i++
    }

    # Remove trailing commas before } or ] (outside strings)
    $stripped = $sb.ToString()
    $out = [System.Text.StringBuilder]::new($stripped.Length)
    $len = $stripped.Length
    $i = 0
    $inString = $false

    while ($i -lt $len) {
        $ch = $stripped[$i]
        if ($inString) {
            [void]$out.Append($ch)
            if ($ch -eq '\' -and $i + 1 -lt $len) {
                $i++
                [void]$out.Append($stripped[$i])
            } elseif ($ch -eq '"') {
                $inString = $false
            }
            $i++
            continue
        }

        if ($ch -eq '"') {
            $inString = $true
            [void]$out.Append($ch)
            $i++
            continue
        }

        if ($ch -eq ',') {
            $j = $i + 1
            while ($j -lt $len -and [char]::IsWhiteSpace($stripped[$j])) {
                $j++
            }
            if ($j -lt $len -and ($stripped[$j] -eq '}' -or $stripped[$j] -eq ']')) {
                $i++
                continue
            }
        }

        [void]$out.Append($ch)
        $i++
    }

    return $out.ToString()
}

function ConvertTo-OrderedMap {
    param($Value)

    if ($null -eq $Value) {
        return $null
    }

    if ($Value -is [System.Collections.IDictionary]) {
        $map = [ordered]@{}
        foreach ($key in $Value.Keys) {
            $map[$key] = ConvertTo-OrderedMap $Value[$key]
        }
        return $map
    }

    if ($Value -is [System.Management.Automation.PSCustomObject]) {
        $map = [ordered]@{}
        foreach ($prop in $Value.PSObject.Properties) {
            $map[$prop.Name] = ConvertTo-OrderedMap $prop.Value
        }
        return $map
    }

    if ($Value -is [System.Collections.IEnumerable] -and -not ($Value -is [string])) {
        $list = @()
        foreach ($item in $Value) {
            $list += ,(ConvertTo-OrderedMap $item)
        }
        return $list
    }

    return $Value
}

function Read-JsonFileAsMap {
    param([string]$Path)

    if (-not (Test-Path -LiteralPath $Path)) {
        return [ordered]@{}
    }

    $raw = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
    # Strip UTF-8 BOM if present
    if ($raw.Length -gt 0 -and $raw[0] -eq [char]0xFEFF) {
        $raw = $raw.Substring(1)
    }

    $clean = Remove-JsonComments $raw
    if ([string]::IsNullOrWhiteSpace($clean)) {
        return [ordered]@{}
    }

    $parsed = $clean | ConvertFrom-Json
    $map = ConvertTo-OrderedMap $parsed
    if (-not ($map -is [System.Collections.IDictionary])) {
        throw "File konfigurasi bukan objek JSON: $Path"
    }
    return $map
}

function Write-JsonFile {
    param(
        [string]$Path,
        [System.Collections.IDictionary]$Data
    )

    $dir = Split-Path -Parent $Path
    if (-not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }

    if (Test-Path -LiteralPath $Path) {
        Copy-Item -LiteralPath $Path -Destination "$Path.bak" -Force
    }

    $json = $Data | ConvertTo-Json -Depth 20
    $utf8NoBom = [System.Text.UTF8Encoding]::new($false)
    [System.IO.File]::WriteAllText($Path, $json + [Environment]::NewLine, $utf8NoBom)
}

function Normalize-ServerOrigin {
    param(
        [string]$RawInput,
        [string]$DefaultPort = "8000"
    )

    $text = if ($null -eq $RawInput) { "" } else { $RawInput.Trim() }
    if (-not $text) {
        $text = "127.0.0.1"
    }

    $text = $text.TrimEnd("/")
    if ($text -notmatch '^https?://') {
        $text = "http://$text"
    }

    $uri = $null
    if (-not [Uri]::TryCreate($text, [UriKind]::Absolute, [ref]$uri)) {
        throw "Alamat server tidak valid: $RawInput"
    }

    $port = if ($uri.Scheme -eq "http" -and $uri.IsDefaultPort -and ($text -notmatch ':\d+(/|$)')) {
        [int]$DefaultPort
    } else {
        $uri.Port
    }

    return [PSCustomObject]@{
        Origin = "$($uri.Scheme)://$($uri.Host):$port"
        Scheme = $uri.Scheme
        Host   = $uri.Host
        Port   = $port
    }
}

function Set-OpenCodeConfig {
    param(
        [string]$BaseUrl,
        [string[]]$Models
    )

    $xdgPath = Join-Path $env:USERPROFILE ".config\opencode\opencode.jsonc"
    $appDataPath = Join-Path $env:APPDATA "OpenCode\opencode.jsonc"

    $targetPath = if (Test-Path -LiteralPath $xdgPath) {
        $xdgPath
    } elseif (Test-Path -LiteralPath $appDataPath) {
        $appDataPath
    } else {
        $xdgPath
    }

    $config = Read-JsonFileAsMap -Path $targetPath

    if (-not $config.Contains('$schema')) {
        $config['$schema'] = "https://opencode.ai/config.json"
    }

    if (-not $config.Contains('providers') -or -not ($config['providers'] -is [System.Collections.IDictionary])) {
        $config['providers'] = [ordered]@{}
    }

    $modelsMap = [ordered]@{}
    foreach ($m in $Models) {
        if (-not [string]::IsNullOrWhiteSpace($m)) {
            $modelsMap[$m] = [ordered]@{
                name = $m
            }
        }
    }

    $config['providers']['opencode-ip-rotator'] = [ordered]@{
        name     = "OpenCode IP Rotator"
        package  = "@opencode/ai/providers/openai-compatible"
        settings = [ordered]@{
            baseURL = $BaseUrl
        }
        models   = $modelsMap
    }

    Write-JsonFile -Path $targetPath -Data $config
    return $targetPath
}

function Set-ContinueConfig {
    param(
        [string]$BaseUrl,
        [string]$ApiKey,
        [string[]]$Models
    )

    $targetPath = Join-Path $env:USERPROFILE ".continue\config.json"
    $config = Read-JsonFileAsMap -Path $targetPath

    $existingModels = @()
    if ($config.Contains('models') -and $null -ne $config['models']) {
        foreach ($item in $config['models']) {
            $itemMap = ConvertTo-OrderedMap $item
            if ($itemMap -is [System.Collections.IDictionary]) {
                $title = [string]$itemMap['title']
                if ($title -eq "OpenCode Free" -or $title.StartsWith("OpenCode Free - ")) {
                    continue
                }
            }
            $existingModels += ,$itemMap
        }
    }

    foreach ($m in $Models) {
        if ([string]::IsNullOrWhiteSpace($m)) { continue }
        $newEntry = [ordered]@{
            title    = if ($Models.Count -eq 1) { "OpenCode Free" } else { "OpenCode Free - $m" }
            provider = "openai"
            model    = $m
            apiBase  = $BaseUrl
            apiKey   = $ApiKey
        }
        $existingModels += ,$newEntry
    }
    $config['models'] = $existingModels

    Write-JsonFile -Path $targetPath -Data $config
    return $targetPath
}

function Show-ClineInstructions {
    param(
        [string]$BaseUrl,
        [string]$ApiKey,
        [string]$Model
    )

    Write-Host "[INFO] Panduan VS Code (Cline / Roo Code):"
    Write-Host "       API key disimpan di SecretStorage VS Code, jadi atur manual sekali:"
    Write-Host "         1. Buka Settings -> API Provider -> OpenAI Compatible"
    Write-Host "         2. Base URL : $BaseUrl"
    Write-Host "         3. API Key  : $ApiKey"
    Write-Host "         4. Model ID : $Model"
    Write-Host ""
}

# ---- Main -----------------------------------------------------------------
Write-Host "============================================================"
Write-Host "  OpenCode IP Rotator - Automatic Client Setup"
Write-Host "============================================================"
Write-Host ""
Write-Host "Script ini mengambil konfigurasi dari server proxy dan"
Write-Host "mengatur file konfigurasi klien secara otomatis."
Write-Host ""

$defaultPort = if ($env:OC_DEFAULT_PORT) { $env:OC_DEFAULT_PORT } else { "8000" }
if ($env:ROTATOR_SERVER) {
    $rawServer = $env:ROTATOR_SERVER
} else {
    $rawServer = Read-Host "Masukkan IP/host server proxy (boleh host:port) [127.0.0.1]"
}

try {
    $server = Normalize-ServerOrigin -RawInput $rawServer -DefaultPort $defaultPort
} catch {
    Write-Host ""
    Write-Host "[ERROR] $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}

$discoveryUrl = "$($server.Origin)/discovery"
Write-Host ""
Write-Host "[INFO] Menghubungi server di $discoveryUrl ..."

try {
    $info = Invoke-RestMethod -Uri $discoveryUrl -TimeoutSec 5
} catch {
    Write-Host ""
    Write-Host "[ERROR] Tidak dapat terhubung ke server di $($server.Origin)" -ForegroundColor Red
    Write-Host "        Detail: $($_.Exception.Message)"
    Write-Host "        Pastikan:"
    Write-Host "          1. Server proxy sudah dijalankan (start.bat / main.py / server.py)"
    Write-Host "          2. IP dan port yang Anda masukkan benar"
    Write-Host "          3. Firewall mengizinkan port $($server.Port)"
    exit 1
}

if (-not $info -or -not $info.base_url -or -not $info.api_key -or -not $info.default_model) {
    Write-Host ""
    Write-Host "[ERROR] Respons /discovery tidak lengkap atau tidak valid." -ForegroundColor Red
    exit 1
}

$apiKey = [string]$info.api_key
$defaultModel = [string]$info.default_model
$lanBaseUrl = [string]$info.base_url
$lanDashboardUrl = [string]$info.dashboard_url

$isLocal = $server.Host -in @("127.0.0.1", "localhost", "::1")
if ($isLocal) {
    $baseUrl = "$($server.Origin)/v1"
    $dashboardUrl = "$($server.Origin)/dashboard"
} else {
    $baseUrl = $lanBaseUrl
    $dashboardUrl = $lanDashboardUrl
}

# Fetch full model list from /v1/models; fall back to default_model
$allModels = @()
try {
    $modelsResp = Invoke-RestMethod -Uri "$($server.Origin)/v1/models" -Headers @{ Authorization = "Bearer $apiKey" } -TimeoutSec 5
    if ($modelsResp -and $modelsResp.data) {
        foreach ($item in $modelsResp.data) {
            if ($item.id -and ($allModels -notcontains [string]$item.id)) {
                $allModels += [string]$item.id
            }
        }
    }
} catch {
    Write-Host "[WARN] Gagal mengambil daftar model dari /v1/models, memakai default model." -ForegroundColor Yellow
}
if ($allModels.Count -eq 0) {
    $allModels = @($defaultModel)
}

Write-Host "[OK] Server ditemukan!" -ForegroundColor Green
Write-Host ""
Write-Host "Base URL      : $baseUrl"
if ($isLocal -and $lanBaseUrl -and $lanBaseUrl -ne $baseUrl) {
    Write-Host "Base URL LAN  : $lanBaseUrl"
}
Write-Host "API Key       : $apiKey"
Write-Host "Default Model : $defaultModel"
Write-Host "Total Model   : $($allModels.Count)"
Write-Host "Daftar Model  : $($allModels -join ', ')"
Write-Host "Dashboard     : $dashboardUrl"
Write-Host ""

Write-Host "Pilih aplikasi yang akan dikonfigurasi:"
Write-Host "  [1] OpenCode (opencode.jsonc)"
Write-Host "  [2] VS Code - Continue (config.json) + panduan Cline / Roo Code"
Write-Host "  [3] Semua di atas"
Write-Host "  [4] Tampilkan saja informasi (jangan menulis file)"
Write-Host ""

if ($env:ROTATOR_CHOICE) {
    $choice = $env:ROTATOR_CHOICE.Trim()
} else {
    $choice = (Read-Host "Pilihan [1-4]").Trim()
    if (-not $choice) { $choice = "4" }
}
Write-Host ""

$hadError = $false

if ($choice -in @("1", "3")) {
    Write-Host "[INFO] Mengonfigurasi OpenCode..."
    try {
        $path = Set-OpenCodeConfig -BaseUrl $baseUrl -Models $allModels
        Write-Host "[OK] OpenCode ditulis ke: $path ($($allModels.Count) model)" -ForegroundColor Green
    } catch {
        $hadError = $true
        Write-Host "[ERROR] Gagal menulis konfigurasi OpenCode: $($_.Exception.Message)" -ForegroundColor Red
        Write-Host "        Silakan atur manual Base URL: $baseUrl"
    }
    Write-Host ""
}

if ($choice -in @("2", "3")) {
    Write-Host "[INFO] Mengonfigurasi Continue (config.json)..."
    try {
        $path = Set-ContinueConfig -BaseUrl $baseUrl -ApiKey $apiKey -Models $allModels
        Write-Host "[OK] Continue ditulis ke: $path ($($allModels.Count) model)" -ForegroundColor Green
    } catch {
        $hadError = $true
        Write-Host "[ERROR] Gagal menulis konfigurasi Continue: $($_.Exception.Message)" -ForegroundColor Red
        Write-Host "        Silakan atur manual di config.json Continue."
    }
    Write-Host ""
    Show-ClineInstructions -BaseUrl $baseUrl -ApiKey $apiKey -Model $defaultModel
}

if ($choice -notin @("1", "2", "3")) {
    Write-Host "[INFO] Tidak ada file yang ditulis."
    Write-Host "       Silakan atur manual nilai di atas pada aplikasi klien Anda."
    Write-Host ""
}

Write-Host "============================================================"
if ($hadError) {
    Write-Host "  Selesai dengan beberapa peringatan/error." -ForegroundColor Yellow
} else {
    Write-Host "  Selesai!" -ForegroundColor Green
}
Write-Host "============================================================"
Write-Host ""
Write-Host "Buka dashboard di: $dashboardUrl"
if ($isLocal -and $lanDashboardUrl -and $lanDashboardUrl -ne $dashboardUrl) {
    Write-Host "Akses dari perangkat lain di LAN: $lanDashboardUrl"
}

if ($hadError) { exit 1 }
exit 0
