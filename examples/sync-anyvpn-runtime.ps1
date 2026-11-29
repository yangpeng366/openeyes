# Publish the Any VPN keepalive to a drive-independent runtime copy.
#
# Why: the desktop shortcut pointed into the openeyes repo, and that repo
# lives on an external drive (the D: path is a junction to it). With that
# drive gone the shortcut could not even start, and the openeyes package
# itself is an editable install resolving through the same junction.
#
# This copies the package plus the three keepalive files into a runtime
# folder on the internal drive. The shortcut points at the published
# launcher; this script refreshes it after every change to the sources.
#
# Usage:
#   powershell -File .\examples\sync-anyvpn-runtime.ps1
#   powershell -File .\examples\sync-anyvpn-runtime.ps1 -RuntimeDir D:\somewhere
param(
    # Empty means: derive it from the repo root, so the runtime copy follows
    # the checkout instead of being pinned to one machine's path.
    [string]$RuntimeDir = ""
)

$ErrorActionPreference = "Stop"

# examples/ -> repo root
$Repo = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
if (-not $RuntimeDir) {
    $RuntimeDir = Join-Path (Split-Path -Parent $Repo) "openeyes-runtime"
}
$Keepalive = @(
    "examples\anyvpn_keepalive.py",
    "examples\anyvpn_disconnect.py",
    "examples\launch-anyvpn-keepalive.ps1"
)

if (-not (Test-Path -LiteralPath (Join-Path $Repo "openeyes"))) {
    throw "openeyes package not found under $Repo"
}
foreach ($rel in $Keepalive) {
    if (-not (Test-Path -LiteralPath (Join-Path $Repo $rel))) {
        throw "missing source file: $rel"
    }
}

$pkgTarget = Join-Path $RuntimeDir "openeyes"
$exTarget = Join-Path $RuntimeDir "examples"

Write-Host "[sync] repo    : $Repo"
Write-Host "[sync] runtime : $RuntimeDir"

New-Item -ItemType Directory -Force -Path $exTarget | Out-Null

if (Test-Path -LiteralPath $pkgTarget) {
    Remove-Item -LiteralPath $pkgTarget -Recurse -Force
}
Copy-Item -LiteralPath (Join-Path $Repo "openeyes") -Destination $pkgTarget -Recurse -Force

foreach ($rel in $Keepalive) {
    Copy-Item -LiteralPath (Join-Path $Repo $rel) -Destination (Join-Path $exTarget (Split-Path $rel -Leaf)) -Force
}

$files = (Get-ChildItem -LiteralPath $RuntimeDir -Recurse -File | Measure-Object).Count
$size = [math]::Round((Get-ChildItem -LiteralPath $RuntimeDir -Recurse -File | Measure-Object -Property Length -Sum).Sum / 1MB, 1)
Write-Host "[sync] published $files files ($size MB) to $RuntimeDir"

# The published launcher must not reach back to E:.
$published = Join-Path $exTarget "launch-anyvpn-keepalive.ps1"
$hits = Select-String -LiteralPath $published -Pattern "E:\\|F:\\" -ErrorAction SilentlyContinue
if ($hits) {
    Write-Host "[sync] WARNING: the published launcher still mentions E:/F::" -ForegroundColor Yellow
    $hits | ForEach-Object { Write-Host ("        {0}: {1}" -f $_.LineNumber, $_.Line.Trim()) }
} else {
    Write-Host "[sync] published launcher has no E:/F: references"
}
