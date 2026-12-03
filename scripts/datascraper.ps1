param([ValidateSet('start', 'setup', 'test', 'frontend')][string]$Command = 'start')

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Push-Location $ProjectRoot
try {
    $UvPath = if (Test-Path .tools/uv.exe) { (Resolve-Path .tools/uv.exe).Path } else { 'uv' }
    if (Test-Path .tools/python) {
        $env:UV_PYTHON_INSTALL_DIR = Join-Path $ProjectRoot '.tools/python'
        $env:UV_CACHE_DIR = Join-Path $ProjectRoot '.tools/uv-cache'
        $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $ProjectRoot '.tools/playwright'
    }
    $LocalNode = Get-ChildItem -Path .tools -Directory -Filter 'node-v*-win-*' -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending | Select-Object -First 1
    if ($LocalNode) { $env:PATH = "$($LocalNode.FullName);$env:PATH" }
    $env:npm_config_cache = Join-Path $ProjectRoot '.tools/npm-cache'

    function Invoke-ProjectCommand($Program, [string[]]$Arguments) {
        & $Program @Arguments
        if ($LASTEXITCODE -ne 0) { throw "$Program exited with code $LASTEXITCODE" }
    }

    switch ($Command) {
        'setup' {
            Invoke-ProjectCommand $UvPath @('sync', '--locked')
            Invoke-ProjectCommand $UvPath @('run', '--locked', 'playwright', 'install', 'chromium')
            Invoke-ProjectCommand 'npm.cmd' @('--prefix', 'frontend', 'ci', '--no-fund')
            Invoke-ProjectCommand 'npm.cmd' @('--prefix', 'frontend', 'run', 'build')
        }
        'test' { Invoke-ProjectCommand $UvPath @('run', '--locked', 'pytest') }
        'frontend' { Invoke-ProjectCommand 'npm.cmd' @('--prefix', 'frontend', 'run', 'dev') }
        'start' {
            if (-not (Test-Path .venv/Scripts/python.exe) -or -not (Test-Path frontend/dist/index.html)) {
                throw 'Run this script with setup before starting DataScraper.'
            }
            Invoke-ProjectCommand './.venv/Scripts/python.exe' @('-m', 'datascraper')
        }
    }
} finally {
    Pop-Location
}
