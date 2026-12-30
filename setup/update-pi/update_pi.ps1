# Update the Pi master from this computer. Type the Pi's root password once when asked.
#   powershell -ExecutionPolicy Bypass -File setup\update-pi\update_pi.ps1 -Address 192.168.102.98
param([Parameter(Mandatory = $true)][string]$Address, [string]$User = 'root')
$ErrorActionPreference = 'Stop'
if ("$User@$Address" -notmatch '^[A-Za-z0-9_-]+@[A-Za-z0-9.-]+$') { throw 'Bad address' }
$root = (Resolve-Path "$PSScriptRoot\..\..").Path
$package = Join-Path $env:TEMP 'ptc_update_pi.tar.gz'
& "$env:SystemRoot\System32\tar.exe" -czf $package --exclude __pycache__ --exclude '*.pyc' -C $root app static -C $PSScriptRoot install.sh
if ($LASTEXITCODE -ne 0) { throw 'Could not make the package' }
$remote = 'd=$(mktemp -d) && tar -xzf - -C $d && bash $d/install.sh; r=$?; rm -rf $d; exit $r'
# ssh ends with 255 when the password is wrong or was not typed in time, so ask again
foreach ($try in 1..20) {
  cmd /c "ssh -o StrictHostKeyChecking=ask $User@$Address ""$remote"" < ""$package"""
  if ($LASTEXITCODE -ne 255) { break }
  Write-Host 'Not connected. Type the Pi password again below.'
}
Write-Host "PI_UPDATE_EXIT $LASTEXITCODE"
