param(
    [switch]$RegisterAutoStart
)

$ErrorActionPreference = "Stop"

function New-RandomHex {
    param([int]$ByteLength = 32)
    $bytes = New-Object byte[] $ByteLength
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    return ([System.BitConverter]::ToString($bytes) -replace "-", "").ToLowerInvariant()
}

$repoRoot = Split-Path -Parent $PSScriptRoot
$envPath = Join-Path $repoRoot ".env"
$envMap = @{}

if (Test-Path $envPath) {
    Get-Content $envPath | ForEach-Object {
        $line = $_.Trim().TrimStart([char]0xFEFF)
        if ($line -and (-not $line.StartsWith("#")) -and $line.Contains("=")) {
            $idx = $line.IndexOf("=")
            $k = $line.Substring(0, $idx).Trim()
            $v = $line.Substring($idx + 1).Trim()
            if ($k) { $envMap[$k] = $v }
        }
    }
}

$envMap["NODE_ROLE"] = "master"
if (-not $envMap["RELAY_GPIO_PIN"]) { $envMap["RELAY_GPIO_PIN"] = "PA20" }
if (-not $envMap["PA_API_KEY"]) { $envMap["PA_API_KEY"] = New-RandomHex 24 }
if (-not $envMap["NODE_TOKEN"]) { $envMap["NODE_TOKEN"] = New-RandomHex 24 }
if (-not $envMap["SESSION_SECRET"]) { $envMap["SESSION_SECRET"] = New-RandomHex 32 }
if (-not $envMap["ADMIN_USERNAME"]) { $envMap["ADMIN_USERNAME"] = "admin" }
if (-not $envMap["ADMIN_PASSWORD"]) { $envMap["ADMIN_PASSWORD"] = "Ptc-" + (New-RandomHex 6) }

$orderedKeys = @(
    "NODE_ROLE",
    "RELAY_GPIO_PIN",
    "PA_API_KEY",
    "NODE_TOKEN",
    "SESSION_SECRET",
    "ADMIN_USERNAME",
    "ADMIN_PASSWORD"
)

$lines = New-Object System.Collections.Generic.List[string]
$lines.Add("NODE_ROLE=master")
foreach ($k in $orderedKeys) {
    if ($k -ne "NODE_ROLE") {
        $lines.Add("$k=$($envMap[$k])")
    }
}
foreach ($k in $envMap.Keys) {
    if ($orderedKeys -notcontains $k) {
        $lines.Add("$k=$($envMap[$k])")
    }
}
[System.IO.File]::WriteAllLines($envPath, $lines, (New-Object System.Text.UTF8Encoding($false)))

$funnelUrl = "https://<your-pc>.<your-tailnet>.ts.net"
if (Get-Command tailscale -ErrorAction SilentlyContinue) {
    tailscale funnel --bg 8000 | Out-Null
    try {
        $statusJson = tailscale status --json | ConvertFrom-Json
        if ($statusJson.Self -and $statusJson.Self.DNSName) {
            $dnsName = $statusJson.Self.DNSName.TrimEnd(".")
            $funnelUrl = "https://$dnsName"
        }
    } catch {
        Write-Output "Tailscale status unavailable; verify with: tailscale funnel status"
    }
} else {
    Write-Output "Tailscale CLI not found. Install Tailscale and run: tailscale funnel --bg 8000"
}

if ($RegisterAutoStart) {
    $startBat = Join-Path $repoRoot "setup\master-pc-windows\start_master.bat"
    if (Test-Path $startBat) {
        $action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$startBat`"" -WorkingDirectory $repoRoot
        $trigger = New-ScheduledTaskTrigger -AtStartup
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
        try {
            Register-ScheduledTask -TaskName "PTC-SmartVoice-Master" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
            Write-Output "Scheduled Task PTC-SmartVoice-Master registered for 24/7 auto-start on boot."
        } catch {
            Write-Output "Auto-start registration requires Administrator PowerShell: $($_.Exception.Message)"
        }
    }
}

Write-Output "=========================================="
Write-Output "PTC SmartVoice Auto-PA v3 Master Ready"
Write-Output "Env File       : $envPath"
Write-Output "PA_API_URL     : $funnelUrl"
Write-Output "PA_API_KEY     : $($envMap['PA_API_KEY'])"
Write-Output "NODE_TOKEN     : $($envMap['NODE_TOKEN'])"
Write-Output "ADMIN_USERNAME : $($envMap['ADMIN_USERNAME'])"
Write-Output "ADMIN_PASSWORD : $($envMap['ADMIN_PASSWORD'])"
Write-Output "=========================================="
