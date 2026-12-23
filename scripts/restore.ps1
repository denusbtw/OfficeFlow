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
        $out = & docker exec -e "PGOPTIONS=-c client_min_messages=warning" $Container psql -q -v ON_ERROR_STOP=1 -U $PgUser -d $Database -At -c $Sql
    } else {
        $out = & psql -q -v ON_ERROR_STOP=1 -U $PgUser -d $Database -At -c $Sql
    }
    if ($LASTEXITCODE -ne 0) { throw "psql failed on database '$Database': $Sql" }
    return $out
}

function Invoke-PgRestore {
    param([string]$Database, [string]$DumpPath)
    if ($Container) {
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = "docker"
        $psi.Arguments = "exec -i $Container pg_restore -U $PgUser -d $Database --exit-on-error --single-transaction"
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
        & pg_restore -U $PgUser -d $Database --exit-on-error --single-transaction $DumpPath
        if ($LASTEXITCODE -ne 0) { throw "pg_restore failed for '$Database'" }
    }
}

function Get-Owner {
    param([string]$Database)
    switch ($Database) {
        "officeflow" { return $PgUser }
        "officeflow_ai" { return "officeflow_ai" }
        "officeflow_n8n" { return "n8n" }
        default { throw "Unknown database in manifest: '$Database'" }
    }
}

function Get-Scalar {
    param([string]$Database, [string]$Sql)
    $value = Invoke-Psql -Database $Database -Sql $Sql | Select-Object -Last 1
    if ($null -eq $value) { return "" }
    return "$value".Trim()
}

if ("$DbSuffix" -cnotmatch '^[a-z0-9_]*$') { throw "DbSuffix may only contain lowercase letters, digits and _" }

# 1. Verify every artifact before touching anything.
Write-Host "[restore] Validating SHA-256 checksums from $ManifestPath..."
$Manifest = Get-Content -Raw -Path $ManifestPath | ConvertFrom-Json
$verified = @()
foreach ($art in $Manifest.artifacts) {
    if ($art.file -notmatch '^[A-Za-z0-9_][A-Za-z0-9._-]*$') { throw "Unsafe artifact name in manifest: '$($art.file)'" }
    $fpath = Join-Path $BackupDir $art.file
    if (-not (Test-Path $fpath)) {
        throw "Missing backup artifact: $($art.file)"
    }
    $actual = (Get-FileHash -Algorithm SHA256 -Path $fpath).Hash.ToLowerInvariant()
    if ($actual -ne "$($art.sha256)".ToLowerInvariant()) {
        throw "Checksum mismatch for $($art.file): expected $($art.sha256), got $actual"
    }
    Write-Host "[restore] OK checksum: $($art.file) ($($actual.Substring(0, 12))...)"
    $verified += $art.file
}

$databases = @($Manifest.databases)
if ($databases.Count -eq 0) { throw "No databases listed in manifest.json" }
foreach ($db in $databases) {
    $owner = Get-Owner $db
    if ($verified -notcontains "$db.dump") { throw "$db.dump has no verified checksum" }
    if ((Get-Scalar "postgres" "SELECT 1 FROM pg_roles WHERE rolname = '$owner';") -ne "1") {
        throw "Role '$owner' does not exist; create it first (infrastructure/compose/postgres-init)"
    }
    $target = "$db$DbSuffix"
    if ((Get-Scalar "postgres" "SELECT 1 FROM pg_database WHERE datname = '$target';") -eq "1") {
        $tables = Get-Scalar $target "SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema');"
        if ($tables -ne "0" -and -not $Clean) { throw "Database '$target' is not empty; pass -Clean to replace it" }
    }
}

try {
    # 2. Restore into temporary databases.
    foreach ($db in $databases) {
        $owner = Get-Owner $db
        $tmp = "$db${DbSuffix}__restoring"
        Write-Host "[restore] Restoring $db.dump into '$tmp' (owner $owner)..."
        Invoke-Psql -Database "postgres" -Sql "DROP DATABASE IF EXISTS $tmp WITH (FORCE);" | Out-Null
        Invoke-Psql -Database "postgres" -Sql "CREATE DATABASE $tmp OWNER $owner;" | Out-Null
        if ($db -eq "officeflow_ai") {
            Invoke-Psql -Database $tmp -Sql "CREATE EXTENSION IF NOT EXISTS vector;" | Out-Null
        }
        if ($db -eq "officeflow") {
            # Roles are not in the dump, but its row-level security policies name this one.
            if ((Get-Scalar "postgres" "SELECT 1 FROM pg_roles WHERE rolname = 'officeflow_tenant';") -ne "1") {
                Invoke-Psql -Database "postgres" -Sql "CREATE ROLE officeflow_tenant NOLOGIN;" | Out-Null
            }
            Invoke-Psql -Database "postgres" -Sql "GRANT officeflow_tenant TO $owner;" | Out-Null
        }
        Invoke-PgRestore -Database $tmp -DumpPath (Join-Path $BackupDir "$db.dump")
    }

    # 3. Verify as the service role.
    Write-Host "[restore] Verifying restored databases..."
    foreach ($db in $databases) {
        $owner = Get-Owner $db
        $tmp = "$db${DbSuffix}__restoring"
        $tables = @()
        if ($db -eq "officeflow") { $tables = @("core.organizations", "identity.users", "events.events", "booking.bookings", "finance.expense_requests") }
        if ($db -eq "officeflow_ai") { $tables = @("knowledge.documents", "knowledge.document_versions", "knowledge.chunks", "ai.conversations") }
        if ($tables.Count) { Write-Host "[verify] $db alembic_version: $(Get-Scalar $tmp 'SELECT version_num FROM alembic_version;')" }
        foreach ($tbl in $tables) {
            $cnt = Get-Scalar $tmp "SET ROLE $owner; SELECT count(*) FROM $tbl;"
            Write-Host "[verify] $db ${tbl}: $cnt row(s) (read as $owner)"
        }
        $foreign = Get-Scalar $tmp "SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema') AND tableowner <> '$owner';"
        if ($foreign -ne "0") { throw "${db}: $foreign table(s) are not owned by $owner" }
    }

    # 4. Swap in.
    foreach ($db in $databases) {
        $target = "$db$DbSuffix"
        Invoke-Psql -Database "postgres" -Sql "DROP DATABASE IF EXISTS $target WITH (FORCE);" | Out-Null
        Invoke-Psql -Database "postgres" -Sql "ALTER DATABASE ${target}__restoring RENAME TO $target;" | Out-Null
        if ($db -eq "officeflow") {
            Invoke-Psql -Database "postgres" -Sql "REVOKE ALL ON DATABASE $target FROM PUBLIC;" | Out-Null
        }
        Write-Host "[restore] '$target' is in place."
    }
} finally {
    foreach ($db in $databases) {
        try { Invoke-Psql -Database "postgres" -Sql "DROP DATABASE IF EXISTS $db${DbSuffix}__restoring WITH (FORCE);" | Out-Null } catch {}
    }
}

Write-Host "[restore] Restore and post-restore verification completed successfully."
