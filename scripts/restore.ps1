<#
.SYNOPSIS
    OfficeFlow PostgreSQL restore & post-restore verification script (Windows PowerShell).
.DESCRIPTION
    Validates SHA-256 checksums from manifest.json, ensures CREATE EXTENSION IF NOT EXISTS vector
    on officeflow_ai, restores databases via pg_restore, and verifies Alembic revisions
    and table row counts.
.EXAMPLE
    .\scripts\restore.ps1 -BackupDir .\backups\officeflow-backup-20261221T180000Z -Container officeflow-test-pg -PgUser postgres -Clean
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$BackupDir,
    [switch]$Clean,
    [string]$Container = $env:PG_CONTAINER,
    [string]$PgUser = $(if ($env:PG_USER) { $env:PG_USER } elseif ($env:POSTGRES_USER) { $env:POSTGRES_USER } else { "officeflow" }),
    [string]$DbSuffix = $env:DB_SUFFIX,
    [string]$ComposeFile = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (-not $ComposeFile) { $ComposeFile = Join-Path $RepoRoot "infrastructure\compose\docker-compose.yml" }

$ManifestPath = Join-Path $BackupDir "manifest.json"
if (-not (Test-Path $ManifestPath)) {
    throw "manifest.json not found in '$BackupDir'"
}

if (-not $Container -and -not $env:PGHOST) {
    $cid = (& docker compose -f $ComposeFile ps -q postgres 2>$null | Select-Object -First 1)
    if ($LASTEXITCODE -eq 0 -and $cid) { $Container = $cid.Trim() }
}

function Invoke-Psql {
    param([string]$Database, [string]$Sql)
    if ($Container) {
        $out = & docker exec $Container psql -v ON_ERROR_STOP=1 -U $PgUser -d $Database -At -c $Sql
    } else {
        $out = & psql -v ON_ERROR_STOP=1 -U $PgUser -d $Database -At -c $Sql
    }
    if ($LASTEXITCODE -ne 0) { throw "psql failed on database '$Database': $Sql" }
    return $out
}

function Invoke-PgRestore {
    param([string]$Database, [string]$DumpPath)
    if ($Container) {
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = "docker"
        $psi.Arguments = "exec -i $Container pg_restore -U $PgUser -d $Database --no-owner --no-acl --exit-on-error"
        $psi.RedirectStandardInput = $true
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.UseShellExecute = $false
        $proc = [System.Diagnostics.Process]::Start($psi)
        $fs = [System.IO.File]::OpenRead($DumpPath)
        try {
            $fs.CopyTo($proc.StandardInput.BaseStream)
        } finally {
            $fs.Close()
            $proc.StandardInput.Close()
        }
        $stderr = $proc.StandardError.ReadToEnd()
        $proc.WaitForExit()
        if ($proc.ExitCode -ne 0) {
            throw "pg_restore failed for '$Database': $stderr"
        }
    } else {
        & pg_restore -U $PgUser -d $Database --no-owner --no-acl --exit-on-error $DumpPath
        if ($LASTEXITCODE -ne 0) { throw "pg_restore failed for '$Database'" }
    }
}

Write-Host "[restore] Validating SHA-256 checksums from $ManifestPath..."
$Manifest = Get-Content -Raw -Path $ManifestPath | ConvertFrom-Json
foreach ($art in $Manifest.artifacts) {
    $fpath = Join-Path $BackupDir $art.file
    if (-not (Test-Path $fpath)) {
        throw "Missing backup artifact: $($art.file)"
    }
    $actual = (Get-FileHash -Algorithm SHA256 -Path $fpath).Hash.ToLowerInvariant()
    if ($actual -ne $art.sha256.ToLowerInvariant()) {
        throw "Checksum mismatch for $($art.file): expected $($art.sha256), got $actual"
    }
    Write-Host "[restore] OK checksum: $($art.file) ($($actual.Substring(0, 12))...)"
}

foreach ($srcDb in $Manifest.databases) {
    $targetDb = "$srcDb$DbSuffix"
    $dumpPath = Join-Path $BackupDir "$srcDb.dump"
    Write-Host "[restore] Preparing database '$targetDb' (from $srcDb.dump)..."

    $exists = (Invoke-Psql -Database "postgres" -Sql "SELECT 1 FROM pg_database WHERE datname = '$targetDb';" | Select-Object -First 1)
    if ($Clean -and $exists -and $exists.Trim() -eq "1") {
        Write-Host "[restore] Dropping existing database '$targetDb' (-Clean)..."
        Invoke-Psql -Database "postgres" -Sql "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$targetDb' AND pid <> pg_backend_pid();" | Out-Null
        Invoke-Psql -Database "postgres" -Sql "DROP DATABASE `"$targetDb`";" | Out-Null
        $exists = ""
    }
    if (-not ($exists -and $exists.Trim() -eq "1")) {
        Invoke-Psql -Database "postgres" -Sql "CREATE DATABASE `"$targetDb`";" | Out-Null
    }

    if ($srcDb -eq "officeflow_ai") {
        Write-Host "[restore] Ensuring pgvector extension on '$targetDb'..."
        Invoke-Psql -Database $targetDb -Sql "CREATE EXTENSION IF NOT EXISTS vector;" | Out-Null
    }

    Write-Host "[restore] Restoring '$targetDb'..."
    Invoke-PgRestore -Database $targetDb -DumpPath $dumpPath
}

Write-Host "[restore] Running post-restore verification..."
foreach ($srcDb in $Manifest.databases) {
    $targetDb = "$srcDb$DbSuffix"
    if ($srcDb -eq "officeflow") {
        $rev = (Invoke-Psql -Database $targetDb -Sql "SELECT version_num FROM alembic_version;" | Select-Object -First 1).Trim()
        Write-Host "[verify] $targetDb alembic_version: $rev"
        foreach ($tbl in @("core.organizations", "identity.users", "events.events", "booking.bookings", "finance.expense_requests")) {
            $cnt = (Invoke-Psql -Database $targetDb -Sql "SELECT count(*) FROM $tbl;" | Select-Object -First 1).Trim()
            Write-Host "[verify] $targetDb ${tbl}: $cnt row(s)"
        }
    } elseif ($srcDb -eq "officeflow_ai") {
        $rev = (Invoke-Psql -Database $targetDb -Sql "SELECT version_num FROM alembic_version;" | Select-Object -First 1).Trim()
        $ext = (Invoke-Psql -Database $targetDb -Sql "SELECT extversion FROM pg_extension WHERE extname = 'vector';" | Select-Object -First 1).Trim()
        Write-Host "[verify] $targetDb alembic_version: $rev (pgvector: $ext)"
        foreach ($tbl in @("knowledge.documents", "knowledge.document_versions", "knowledge.chunks", "ai.conversations")) {
            $cnt = (Invoke-Psql -Database $targetDb -Sql "SELECT count(*) FROM $tbl;" | Select-Object -First 1).Trim()
            Write-Host "[verify] $targetDb ${tbl}: $cnt row(s)"
        }
    } elseif ($srcDb -eq "officeflow_n8n") {
        $cnt = (Invoke-Psql -Database $targetDb -Sql "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public';" | Select-Object -First 1).Trim()
        Write-Host "[verify] $targetDb public tables: $cnt"
    }
}

Write-Host "[restore] Restore and post-restore verification completed successfully."
