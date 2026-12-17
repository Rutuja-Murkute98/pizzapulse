param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('app', 'scheduler')]
    [string] $Service,
    [string] $EnvironmentFile = '.env'
)

$ErrorActionPreference = 'Stop'
$project = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $project '.venv\Scripts\python.exe'
$envFile = (Resolve-Path -LiteralPath (Join-Path $project $EnvironmentFile)).Path
if (-not $envFile.StartsWith($project, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Environment file must be inside the project directory.'
}

if (-not (Test-Path -LiteralPath $python)) { throw "Missing virtualenv Python: $python" }
if (-not (Test-Path -LiteralPath $envFile)) { throw "Missing environment file: $envFile" }

# Read .env into this process without printing secret values. Supports KEY=value and
# single- or double-quoted values; keep embedded newlines out of environment values.
foreach ($line in Get-Content -LiteralPath $envFile) {
    if ($line -match '^\s*(?:#|$)') { continue }
    if ($line -notmatch '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$') {
        throw 'Invalid .env line; expected KEY=value.'
    }
    $key = $Matches[1]
    $value = $Matches[2]
    if ($key -in @('POSTGRES_USER', 'POSTGRES_PASSWORD', 'PGUSER', 'PGPASSWORD', 'PGDATABASE') -or
        $key -match '^(TEST_|PHASE2_)') { continue }
    if ($value.Length -ge 2 -and (($value[0] -eq '"' -and $value[-1] -eq '"') -or
        ($value[0] -eq "'" -and $value[-1] -eq "'"))) {
        $value = $value.Substring(1, $value.Length - 2)
    }
    [Environment]::SetEnvironmentVariable($key, $value, 'Process')
}
Remove-Item Env:POSTGRES_USER,Env:POSTGRES_PASSWORD,Env:PGUSER,Env:PGPASSWORD,Env:PGDATABASE `
    -ErrorAction SilentlyContinue
$env:PYTHONPATH = (Join-Path $project 'src') + ';' + $project
Set-Location -LiteralPath $project

if ($Service -eq 'app') {
    $arguments = @('run.py')
} else {
    $arguments = @('-m', 'pizzapulse.scheduler')
}

while ($true) {
    & $python @arguments
    $exitCode = $LASTEXITCODE
    Write-Warning "PizzaPulse $Service exited with code $exitCode; restarting in 5 seconds."
    Start-Sleep -Seconds 5
}
