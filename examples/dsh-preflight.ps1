[CmdletBinding()]
param(
    [switch]$DumpConfig
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$python = Get-Command python -ErrorAction SilentlyContinue
$dsh = Get-Command dsh -ErrorAction SilentlyContinue
$pluginPath = Join-Path $env:USERPROFILE '.dsh\profiles\web\node_modules\@deepseek-ai\dsh-mcp-client'
$pluginPackagePath = Join-Path $pluginPath 'package.json'
$pluginVersion = $null
# dsh and its MCP client plugin are a version pair: a plugin built for another
# dsh is refused at boot ("Plugin ... is incompatible with dsh ..."), which
# drops the whole mount instead of failing loudly. Pin the pair here - the
# runbook and the contract doc point at this line.
$expectedVersion = '0.2.2-rc.5'
if (Test-Path -LiteralPath $pluginPackagePath) {
    $pluginPackage = Get-Content -LiteralPath $pluginPackagePath -Raw | ConvertFrom-Json
    $pluginVersion = $pluginPackage.version
}

# The MCP mount starts the server from this directory, so a path that is not
# on this machine means the host loses every mcp__openeyes__* tool. The
# fragment in this repository says where it should be; the web profile says
# what was actually applied.
$mountCwd = $null
$fragmentPath = Join-Path $repoRoot 'examples\dsh-openeyes-mcp.yml'
if (Test-Path -LiteralPath $fragmentPath) {
    $fragment = Get-Content -LiteralPath $fragmentPath -Raw
    $mountMatch = [regex]::Match($fragment, 'cwd:\s*(\S+)')
    if ($mountMatch.Success) { $mountCwd = $mountMatch.Groups[1].Value }
}
$profilePatch = Join-Path $env:USERPROFILE '.dsh\profiles\web\cordis.patch.yml'
if (Test-Path -LiteralPath $profilePatch) {
    $patch = Get-Content -LiteralPath $profilePatch -Raw
    $mountMatch = [regex]::Match($patch, '(?s)id:\s*mcp-openeyes.*?cwd:\s*(\S+)')
    if ($mountMatch.Success) { $mountCwd = $mountMatch.Groups[1].Value }
}

$dshVersion = $null
if ($dsh) {
    $dshVersion = (& $dsh.Source --version 2> $null | Select-Object -First 1)
    if ($dshVersion) { $dshVersion = $dshVersion.Trim() }
}

$result = [ordered]@{
    repository = $repoRoot
    python = [bool]$python
    openeyes_mcp_import = $false
    dsh = [bool]$dsh
    dsh_version = $dshVersion
    dsh_version_matches = ($dshVersion -eq $expectedVersion)
    dsh_mcp_client = $pluginVersion -eq $expectedVersion
    dsh_mcp_client_version = $pluginVersion
    dump_config_requested = [bool]$DumpConfig
    mcp_mount_cwd = $mountCwd
    mcp_mount_cwd_exists = [bool]($mountCwd -and (Test-Path -LiteralPath $mountCwd))
    missing_prerequisites = @()
}

if ($python) {
    Push-Location $repoRoot
    try {
        & $python.Source -c 'import openeyes.mcp.server' 2> $null
        $result.openeyes_mcp_import = ($LASTEXITCODE -eq 0)
    }
    finally {
        Pop-Location
    }
}

if (-not $result.python) {
    $result.missing_prerequisites += 'python'
}
if (-not $result.openeyes_mcp_import) {
    $result.missing_prerequisites += 'openeyes_mcp_import'
}
if (-not $result.dsh) {
    $result.missing_prerequisites += 'dsh'
}
if (-not $result.dsh_version_matches) {
    $result.missing_prerequisites += "dsh@$expectedVersion"
}
if (-not $result.dsh_mcp_client) {
    $result.missing_prerequisites += "dsh_mcp_client@$expectedVersion"
}
if (-not $result.mcp_mount_cwd_exists) {
    $result.missing_prerequisites += 'mcp_mount_cwd'
}

$result.ready = $result.missing_prerequisites.Count -eq 0
if ($result.ready) {
    $result.next_action = 'Run: pwsh -NoProfile -File examples\dsh-preflight.ps1 -DumpConfig; then perform the two-tab browser_click url_contains acceptance.'
}
else {
    $actions = @()
    if (-not $result.python) {
        $actions += 'Install Python 3.11+.'
    }
    if (-not $result.openeyes_mcp_import) {
        $actions += 'From the repository, run: python -m pip install -e .'
    }
    if (-not $result.dsh) {
        $actions += "Run: npm install -g @deepseek-ai/dsh@$expectedVersion"
    }
    if (-not $result.dsh_version_matches) {
        $actions += "Run: npm install -g @deepseek-ai/dsh@$expectedVersion (installed: $($result.dsh_version))"
    }
    if (-not $result.dsh_mcp_client) {
        $actions += "Run: dsh plugin --profile web add @deepseek-ai/dsh-mcp-client@$expectedVersion"
    }
    if (-not $result.mcp_mount_cwd_exists) {
        $actions += "The dsh MCP mount starts the server from '$($result.mcp_mount_cwd)', which is not on this machine. Point it at the checkout that is ($repoRoot) and re-apply examples\dsh-openeyes-mcp.yml to the web profile."
    }
    $actions += 'Then rerun: pwsh -NoProfile -File examples\dsh-preflight.ps1'
      $result.next_action = $actions -join "`n"
}
$result | ConvertTo-Json -Compress

if (-not $result.ready) {
    exit 2
}

if ($DumpConfig) {
    Push-Location $repoRoot
    try {
        & $dsh.Source --profile web --dump-config
        if ($LASTEXITCODE -ne 0) {
            exit $LASTEXITCODE
        }
    }
    finally {
        Pop-Location
    }
}
