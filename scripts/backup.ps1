<#
.SYNOPSIS
    OfficeFlow PostgreSQL + configuration manifest backup script (Windows PowerShell).
.DESCRIPTION
    Dumps officeflow, officeflow_ai, and (when present) officeflow_n8n via pg_dump -Fc,
    archives non-secret configuration manifests (.env.example, docker-compose.yml,
    automation/n8n/workflows), and writes a SHA-256 manifest.json.
    Never copies .env or plaintext secrets into the backup archive.
.EXAMPLE
    .\scripts\backup.ps1 -BackupRoot .\backups -Container officeflow-test-pg -PgUser postgres
#>
[CmdletBinding()]
param(
    [string]$BackupRoot = "",
    [string]$Container = $env:PG_CONTAINER,
    [string]$PgUser = $(if ($env:PG_USER) { $env:PG_USER } elseif ($env:POSTGRES_USER) { $env:POSTGRES_USER } else { "officeflow" }),
    [string]$ComposeFile = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (-not $BackupRoot) { $BackupRoot = Join-Path $RepoRoot "backups" }
if (-not $ComposeFile) { $ComposeFile = Join-Path $RepoRoot "infrastructure\compose\docker-compose.yml" }

$Timestamp = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
$OutDir = Join-Path $BackupRoot "officeflow-backup-$Timestamp"
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

if (-not $Container -and -not $env:PGHOST) {
    $cid = (& docker compose -f $ComposeFile ps -q postgres 2>$null | Select-Object -First 1)
    if ($LASTEXITCODE -eq 0 -and $cid) { $Container = $cid.Trim() }
}

function Invoke-PsqlQuery {
    param([string]$Database, [string]$Sql)
    if ($Container) {
        $out = & docker exec $Container psql -U $PgUser -d $Database -At -c $Sql
    } else {
        $out = & psql -U $PgUser -d $Database -At -c $Sql
    }
    if ($LASTEXITCODE -ne 0) { throw "psql query failed on database '$Database'" }
    return $out
}

function Invoke-PgDump {
    param([string]$Database, [string]$DestPath)
    if ($Container) {
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = "docker"
        $psi.Arguments = "exec $Container pg_dump -U $PgUser -Fc -d $Database"
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.UseShellExecute = $false
        $proc = [System.Diagnostics.Process]::Start($psi)
        $fs = [System.IO.File]::Open($DestPath, [System.IO.FileMode]::Create)
        try {
            $proc.StandardOutput.BaseStream.CopyTo($fs)
        } finally {
            $fs.Close()
        }
        $stderr = $proc.StandardError.ReadToEnd()
        $proc.WaitForExit()
        if ($proc.ExitCode -ne 0) {
            throw "pg_dump failed for '$Database': $stderr"
        }
    } else {
        & pg_dump -U $PgUser -Fc -d $Database -f $DestPath
        if ($LASTEXITCODE -ne 0) { throw "pg_dump failed for '$Database'" }
    }
}

Write-Host "[backup] Target directory: $OutDir"
$PgVersion = (Invoke-PsqlQuery -Database "postgres" -Sql "SHOW server_version;" | Select-Object -First 1).Trim()
Write-Host "[backup] PostgreSQL server_version: $PgVersion"

$ExistingDbs = @(Invoke-PsqlQuery -Database "postgres" -Sql "SELECT datname FROM pg_database WHERE datistemplate = false;" | ForEach-Object { $_.Trim() } | Where-Object { $_ })
$DumpedDbs = [System.Collections.Generic.List[string]]::new()
$ArtifactFiles = [System.Collections.Generic.List[string]]::new()

foreach ($db in @("officeflow", "officeflow_ai", "officeflow_n8n")) {
    if ($ExistingDbs -contains $db) {
        $dumpName = "$db.dump"
        $dumpPath = Join-Path $OutDir $dumpName
        Write-Host "[backup] Dumping database '$db' -> $dumpName"
        Invoke-PgDump -Database $db -DestPath $dumpPath
        $DumpedDbs.Add($db)
        $ArtifactFiles.Add($dumpName)
    } elseif ($db -eq "officeflow_n8n") {
        Write-Host "[backup] Optional database '$db' not present; skipping."
    } else {
        Write-Warning "[backup] Expected database '$db' not found on server!"
    }
}

if ($DumpedDbs.Count -eq 0) {
    throw "No OfficeFlow databases were dumped."
}

$ConfigArchive = "config-manifests.tar.gz"
$ConfigPaths = [System.Collections.Generic.List[string]]::new()
foreach ($rel in @(".env.example", "infrastructure/compose/docker-compose.yml", "automation/n8n/workflows")) {
    if (Test-Path (Join-Path $RepoRoot $rel)) {
        $ConfigPaths.Add($rel)
    }
}

if ($ConfigPaths.Count -gt 0) {
    Write-Host "[backup] Archiving config manifests -> $ConfigArchive"
    $tarArgs = @("-czf", (Join-Path $OutDir $ConfigArchive), "-C", $RepoRoot) + $ConfigPaths.ToArray()
    & tar @tarArgs
    if ($LASTEXITCODE -ne 0) { throw "tar failed while archiving config manifests" }
    $ArtifactFiles.Add($ConfigArchive)
}

$ArtifactsMeta = @()
foreach ($fname in $ArtifactFiles) {
    $fpath = Join-Path $OutDir $fname
    $hash = (Get-FileHash -Algorithm SHA256 -Path $fpath).Hash.ToLowerInvariant()
    $size = (Get-Item $fpath).Length
    $ArtifactsMeta += [ordered]@{
        file       = $fname
        sha256     = $hash
        size_bytes = $size
    }
}

$ManifestObj = [ordered]@{
    format_version   = 1
    created_at_utc   = $Timestamp
    postgres_version = $PgVersion
    databases        = @($DumpedDbs)
    artifacts        = $ArtifactsMeta
}

$ManifestPath = Join-Path $OutDir "manifest.json"
$ManifestObj | ConvertTo-Json -Depth 5 | Set-Content -Path $ManifestPath -Encoding UTF8
Write-Host "[backup] Completed successfully. Manifest: $ManifestPath"
