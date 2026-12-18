<#
.SYNOPSIS
  Run the OpenEyes quality gate locally: lint, tests, encoding sweep, MCP contract.

.DESCRIPTION
  Mirrors .github/workflows/ci.yml step for step. A push is "ready" when this
  script exits 0. Pass -SkipTests to run only the fast checks.

  Pass -Bench to add the browser task bench: the capability gate. It opens one
  visible Edge, runs the task suite through every route, and turns red when a
  capability the suite says must hold does not hold. The bench drives a real
  window on purpose (a headless browser does not behave like the desktop), so
  it is opt-in and needs a desktop session.

  Every bench verdict counts: SKIP is not a pass. A bench that could not run
  has not proved anything, and a gate that says "green" without having run is
  the one failure mode this gate exists to prevent.

.EXAMPLE
  pwsh -NoProfile -File examples\quality-gate.ps1

.EXAMPLE
  pwsh -NoProfile -File examples\quality-gate.ps1 -Bench

.EXAMPLE
  pwsh -NoProfile -File examples\quality-gate.ps1 -Bench -BenchOut D:\bench-out
#>
[CmdletBinding()]
param(
    [switch]$SkipTests,
    [switch]$Bench,
    [string]$BenchOut,
    [string]$BenchSuites = "core,extra",
    [int]$BenchPort = 9333
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $repoRoot

$failures = @()

function Invoke-Step {
    param(
        [string]$Name,
        [scriptblock]$Action
    )
    Write-Host ""
    Write-Host "==> $Name" -ForegroundColor Cyan
    & $Action
    if ($LASTEXITCODE -ne 0) {
        $script:failures += $Name
        Write-Host "    FAILED (exit $LASTEXITCODE)" -ForegroundColor Red
    }
    else {
        Write-Host "    ok" -ForegroundColor Green
    }
}

function Show-BenchReceipt {
    <#
    .SYNOPSIS
      Print what the bench found: the verdict, every row, every violation.
    .DESCRIPTION
      The bench writes its receipt even when it fails, and a receipt nobody
      reads is the same as no receipt. Every row is printed with its verdict,
      and a row the suite says must hold but did not is named as a violation.
    #>
    param(
        [string]$OutDir
    )
    $receipt = Join-Path $OutDir "browser-task-bench-receipt.json"
    if (-not (Test-Path -LiteralPath $receipt)) {
        Write-Host "    no receipt was written - the bench did not reach a verdict" -ForegroundColor Yellow
        return
    }
    try {
        $data = Get-Content -Raw -LiteralPath $receipt | ConvertFrom-Json
    }
    catch {
        Write-Host ("    receipt unreadable: {0}" -f $_.Exception.Message) -ForegroundColor Yellow
        return
    }
    Write-Host ("    bench verdict: {0}" -f $data.bench_verdict)
    if ($data.bench_reason) {
        Write-Host ("    reason: {0}" -f $data.bench_reason) -ForegroundColor Yellow
    }
    foreach ($row in $data.tasks) {
        $colour = switch ($row.verdict) {
            "PASS" { "Green" }
            "FAIL" { "Red" }
            default { "Yellow" }
        }
        Write-Host ("      {0,-16} {1,-8} {2,-6} {3} call(s)" -f $row.task, $row.strategy, $row.verdict, $row.calls) -ForegroundColor $colour
    }
    foreach ($violation in $data.expectation_violations) {
        Write-Host ("      violation: {0}" -f $violation) -ForegroundColor Red
    }
    Write-Host ("    receipt: {0}" -f $receipt)
}

try {
    Invoke-Step "lint (ruff)" { python -m ruff check . }
    Invoke-Step "encoding sweep (no BOM)" { python examples\bom-sweep.py }
    Invoke-Step "MCP stdio contract" { python examples\mcp-stdio-probe.py }
    if (-not $SkipTests) {
        Invoke-Step "tests (pytest)" { python -m pytest tests/ -q }
    }
    if ($Bench) {
        $benchDir = $BenchOut
        if (-not $benchDir) {
            $benchDir = Join-Path $env:TEMP ("openeyes-bench-" + (Get-Date -Format "yyyyMMdd-HHmmssfff"))
        }
        Invoke-Step "bench (browser task)" { python benchmarks\bench_browser_task.py --port $BenchPort --suite $BenchSuites --out $benchDir }
        Show-BenchReceipt -OutDir $benchDir
    }
}
finally {
    Pop-Location
}

Write-Host ""
if ($failures.Count -gt 0) {
    Write-Host "quality gate FAILED: $($failures -join ', ')" -ForegroundColor Red
    exit 1
}
Write-Host "quality gate passed" -ForegroundColor Green
exit 0
