param(
    [string]$Output = (Join-Path (Get-Location) ("fenestra-selfcheck-{0}" -f (Get-Date -Format "yyyyMMdd-HHmmss"))),
    [string]$Serial,
    [int]$DeviceIndex = -1,
    [string]$Python,
    [switch]$WriteRoundtrip
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $Python) {
    $Python = if ($env:PYTHON) { $env:PYTHON } else { "python" }
}

$common = @()
if ($Serial) { $common += @('--serial', $Serial) }
if ($DeviceIndex -ge 0) { $common += @('--device-index', [string]$DeviceIndex) }

New-Item -ItemType Directory -Force -Path $Output | Out-Null
$commands = @(
    @('doctor'),
    @('list'),
    @('read-all', '--output', $Output)
)
$failed = $false
foreach ($command in $commands) {
    Write-Host ("fenestra_devtools {0}" -f ($command -join ' '))
    & $Python -B (Join-Path $root 'host\fenestra_devtools.py') @common @command
    if ($LASTEXITCODE -ne 0) { $failed = $true }
}

if ($failed) {
    Write-Error "Fenestra DevTool self-check failed. Check the JSON above and confirm the camera is powered on, connected, and not owned by another application."
    exit 1
}

if ($WriteRoundtrip) {
    $doctor = & $Python -B (Join-Path $root 'host\fenestra_devtools.py') @common doctor --require-write
    $doctor | Write-Output
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Write roundtrip refused because doctor --require-write did not pass."
        exit 1
    }
    $name = "SELFCHECK_{0}.TXT" -f ([Guid]::NewGuid().ToString('N').Substring(0, 12))
    $local = Join-Path $Output ($name + '.local')
    $payload = [Text.Encoding]::UTF8.GetBytes("FENESTRA self-check $name`n")
    [IO.File]::WriteAllBytes($local, $payload)
    try {
        Write-Host ("safe write roundtrip A:\FENESTRA\{0}" -f $name)
        & $Python -B (Join-Path $root 'host\fenestra_devtools.py') @common put --name $name --file $local
        if ($LASTEXITCODE -ne 0) { throw "put failed" }
        $readback = Join-Path $Output ($name + '.readback')
        & $Python -B (Join-Path $root 'host\fenestra_devtools.py') @common read-all --path ("FENESTRA/{0}" -f $name) --output $readback
        if ($LASTEXITCODE -ne 0) { throw "read-all readback failed" }
        $actual = Join-Path $readback (Join-Path 'FENESTRA' $name)
        if (-not (Test-Path -LiteralPath $actual) -or -not ((Get-FileHash -Algorithm SHA256 -LiteralPath $actual).Hash -eq (Get-FileHash -Algorithm SHA256 -LiteralPath $local).Hash)) {
            throw "readback hash mismatch"
        }
    } finally {
        & $Python -B (Join-Path $root 'host\fenestra_devtools.py') @common delete --name $name
        if ($LASTEXITCODE -ne 0) { Write-Warning ("cleanup delete failed for {0}" -f $name) }
    }
}
Write-Host ("Fenestra DevTool self-check passed. Read-only output: {0}" -f (Resolve-Path $Output))
exit 0
