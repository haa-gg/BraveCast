<#
  BraveCast - Windows Installer (Supports GUI Double-Click & CLI)
  Double-click "Install BraveCast (Windows).bat", or run from Administrator PowerShell:
      powershell -ExecutionPolicy Bypass -File windows\install.ps1
#>
param(
    [switch]$Gui,
    [string]$Name = "",
    [switch]$KeepAwakeOnBattery
)

$ErrorActionPreference = "Stop"

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    $fwd = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"")
    if ($Gui) { $fwd += "-Gui" }
    if ($KeepAwakeOnBattery) { $fwd += "-KeepAwakeOnBattery" }
    Start-Process powershell.exe -Verb RunAs -ArgumentList ($fwd -join " ")
    exit 0
}

Add-Type -AssemblyName System.Windows.Forms -ErrorAction SilentlyContinue
Add-Type -AssemblyName Microsoft.VisualBasic -ErrorAction SilentlyContinue

function Show-Box($msg, $title = "BraveCast Installer", $icon = "Information") {
    if ($Gui) {
        [System.Windows.Forms.MessageBox]::Show($msg, $title, "OK", $icon) | Out-Null
    } else {
        Write-Host "$title : $msg"
    }
}

$repo = Split-Path -Parent $PSScriptRoot
$srcReceiver = Join-Path $repo "receiver"
$installDir = Join-Path $env:LocalAppData "BraveCast\receiver"

# 1. Ask for TV Name in GUI mode
if ($Gui -and [string]::IsNullOrWhiteSpace($Name)) {
    $Name = [Microsoft.VisualBasic.Interaction]::InputBox(
        "Welcome to BraveCast!`n`nDesigned for a spare TV computer (not your daily-driver PC). Installing configures:`n- Private network profile & firewall ports (8099-8114, UDP 1900)`n- Disables Windows SSDPSRV so YouTube DIAL discovery works`n- Prevents sleep/lid-suspend while plugged into AC power`n- Registers a logon Scheduled Task (reversible via windows\uninstall.ps1)`n`nWhat would you like to name this TV receiver?",
        "Install BraveCast",
        "BraveCast (PC)"
    )
    if ([string]::IsNullOrWhiteSpace($Name)) { exit 0 }
}
if ([string]::IsNullOrWhiteSpace($Name)) { $Name = "BraveCast (PC)" }

# 2. Check / Auto-install Python 3 (ignoring Microsoft Store WindowsApps stub)
function Find-RealPythonW {
    $cmds = Get-Command pythonw.exe, pyw.exe -All -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -and ($_.Source -notlike "*\Microsoft\WindowsApps\*") -and (Test-Path $_.Source) } |
        Select-Object -First 1
    if ($cmds) { return $cmds.Source }
    $candidates = @(
        "$env:LocalAppData\Programs\Python\Python3*\pythonw.exe",
        "$env:ProgramFiles\Python3*\pythonw.exe",
        "C:\Python3*\pythonw.exe"
    )
    foreach ($pat in $candidates) {
        $hit = Get-ChildItem $pat -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -First 1
        if ($hit) { return $hit.FullName }
    }
    return $null
}

$pyPath = Find-RealPythonW
if (-not $pyPath) {
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if ($winget) {
        Write-Host "==> Installing Python 3 via winget..."
        try {
            & winget install --id Python.Python.3.12 -e --accept-package-agreements --accept-source-agreements
        } catch {}
        $env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")
        $pyPath = Find-RealPythonW
    }
}
if (-not $pyPath) {
    Write-Host "==> Downloading Python 3.12 installer directly from python.org..."
    $tmpPy = Join-Path $env:TEMP "python-3.12.8-installer.exe"
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        $pyArch = if ([System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture -eq "Arm64") { "arm64" } else { "amd64" }
        Invoke-WebRequest -Uri "https://www.python.org/ftp/python/3.12.8/python-3.12.8-$pyArch.exe" -OutFile $tmpPy -UseBasicParsing
        Start-Process -FilePath $tmpPy -ArgumentList "/quiet", "InstallAllUsers=0", "PrependPath=1", "Include_test=0" -Wait
        $env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")
        $pyPath = Find-RealPythonW
    } catch {
        Write-Warning "Python auto-install failed: $_"
    } finally {
        Remove-Item $tmpPy -Force -ErrorAction SilentlyContinue
    }
}
if (-not $pyPath) {
    Show-Box "Python 3 could not be installed automatically. Please install Python 3 from https://www.python.org/downloads/ (tick 'Add python.exe to PATH') and re-run." "BraveCast Setup" "Warning"
    exit 1
}

# 3. Check / Auto-install Brave Browser via winget if missing
$brave = @(
    "$env:ProgramFiles\BraveSoftware\Brave-Browser\Application\brave.exe",
    "${env:ProgramFiles(x86)}\BraveSoftware\Brave-Browser\Application\brave.exe",
    "$env:LocalAppData\BraveSoftware\Brave-Browser\Application\brave.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1

if (-not $brave) {
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if ($winget) {
        Write-Host "==> Installing Brave Browser via winget..."
        & winget install --id Brave.Brave -e --accept-package-agreements --accept-source-agreements
    } else {
        Write-Host "==> winget not found; downloading Brave Browser installer directly..."
        $tmpBrave = Join-Path $env:TEMP "BraveBrowserSetup.exe"
        try {
            $arch = if ([System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture -eq "Arm64") { "winarm64" } else { "winx64" }
            Invoke-WebRequest -Uri "https://laptop-updates.brave.com/latest/$arch" -OutFile $tmpBrave -UseBasicParsing
            Start-Process -FilePath $tmpBrave -ArgumentList "/silent", "/install" -Wait
        } catch {
            Write-Warning "Brave auto-install failed. Install it from https://brave.com/download/ before casting."
        } finally {
            Remove-Item $tmpBrave -Force -ErrorAction SilentlyContinue
        }
    }
}

# 4. Copy receiver to %LocalAppData%\BraveCast\receiver so deleting Downloads won't break it
New-Item -ItemType Directory -Force -Path $installDir | Out-Null
Copy-Item -Path "$srcReceiver\*" -Destination $installDir -Recurse -Force
$server = Join-Path $installDir "server.py"

# 5. Set network profile to Private (so phones can discover DIAL/HTTP on LAN) & open Firewall
Write-Host "==> Configuring Private network profile, firewall (8099-8114/TCP, 1900/UDP), and SSDPSRV..."
Get-NetConnectionProfile | Where-Object { $_.NetworkCategory -eq "Public" } | ForEach-Object {
    try {
        Write-Host "    Setting interface '$($_.Name)' from Public -> Private for LAN discovery"
        Set-NetConnectionProfile -InterfaceIndex $_.InterfaceIndex -NetworkCategory Private -ErrorAction SilentlyContinue
    } catch {}
}
Get-NetFirewallRule -DisplayName "BraveCast*" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName "BraveCast HTTP (TCP 8099-8114)" -Direction Inbound -Protocol TCP -LocalPort 8099-8114 -Action Allow -Profile Private,Domain | Out-Null
New-NetFirewallRule -DisplayName "BraveCast DIAL/SSDP (UDP 1900)" -Direction Inbound -Protocol UDP -LocalPort 1900 -Action Allow -Profile Private,Domain | Out-Null
# Prevent Windows SSDPSRV from hijacking UDP 1900 multicast packets on reboot (restored by uninstall.ps1)
Stop-Service SSDPSRV -Force -ErrorAction SilentlyContinue
Set-Service SSDPSRV -StartupType Disabled -ErrorAction SilentlyContinue

# 5b. Keep AC-plugged TV laptop awake to catch casts (no AC sleep/hibernate, lid-close stays on).
#     Battery (DC) keep-awake is off by default; opt in with -KeepAwakeOnBattery.
Write-Host "==> Disabling AC sleep/hibernate/lid-close suspend for TV appliance mode..."
try {
    powercfg /change standby-timeout-ac 0 | Out-Null
    powercfg /change hibernate-timeout-ac 0 | Out-Null
    powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0 | Out-Null
    if ($KeepAwakeOnBattery) {
        Write-Host "==> Enabling keep-awake & lid-close stay-on while on battery (-KeepAwakeOnBattery)..."
        powercfg /change standby-timeout-dc 0 | Out-Null
        powercfg /change hibernate-timeout-dc 0 | Out-Null
        powercfg /setdcvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0 | Out-Null
    }
    powercfg /setactive SCHEME_CURRENT | Out-Null
} catch {}

# 6. Persist BRAVECAST_NAME environment variable & register Scheduled Task
[System.Environment]::SetEnvironmentVariable("BRAVECAST_NAME", $Name, "User")
$env:BRAVECAST_NAME = $Name

Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" | Where-Object { $_.CommandLine -like '*BraveCast*server.py*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

$user      = "$env:USERDOMAIN\$env:USERNAME"
$action    = New-ScheduledTaskAction -Execute $pyPath -Argument "`"$server`"" -WorkingDirectory $installDir
$trigger   = New-ScheduledTaskTrigger -AtLogOn -User $user
$settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
               -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero)
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
Unregister-ScheduledTask -TaskName "BraveCast" -Confirm:$false -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName "BraveCast" -Action $action -Trigger $trigger -Settings $settings -Principal $principal | Out-Null
Start-ScheduledTask -TaskName "BraveCast"

Start-Sleep -Seconds 3
try {
    $r = Invoke-RestMethod "http://localhost:8099/api/ping"
    $remoteUrl = "http://$($r.localIp):8099/"
    Write-Host "`nBraveCast is running as '$Name' at $remoteUrl" -ForegroundColor Green
    if ($Gui) {
        Show-Box "BraveCast is now running in the background and will start automatically when you log in!`n`nCast Target Name: $Name`nOptional Web Remote: $remoteUrl`n`nOpen YouTube on your phone or browser and tap the Cast button to start watching." "BraveCast Installed"
    }
} catch {
    Show-Box "BraveCast task was registered, but port 8099 did not respond yet." "BraveCast Setup" "Warning"
}
