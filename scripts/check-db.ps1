$ErrorActionPreference = 'Stop'

$pgBin = if ($env:PG_BIN) { $env:PG_BIN } else { 'C:\Program Files\PostgreSQL\18\bin' }
$initdb = Join-Path $pgBin 'initdb.exe'
$pgCtl = Join-Path $pgBin 'pg_ctl.exe'
$psql = Join-Path $pgBin 'psql.exe'

$repoRoot = Split-Path -Parent $PSScriptRoot
$tempDir = Join-Path ([System.IO.Path]::GetTempPath()) ([System.Guid]::NewGuid().ToString())
$dataDir = Join-Path $tempDir 'data'
$logFile = Join-Path $tempDir 'postgres.log'

New-Item -ItemType Directory -Path $tempDir | Out-Null

$listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
$listener.Start()
$port = $listener.LocalEndpoint.Port
$listener.Stop()

$started = $false

try {
  & $initdb -D $dataDir -U postgres -A trust --encoding=UTF8 --locale=C
  if ($LASTEXITCODE -ne 0) {
    throw "initdb failed with exit code $LASTEXITCODE"
  }

  & $pgCtl -D $dataDir -l $logFile -o "-p $port -h 127.0.0.1" -w start
  if ($LASTEXITCODE -ne 0) {
    throw "pg_ctl start failed with exit code $LASTEXITCODE"
  }
  $started = $true

  $supabase = Join-Path $repoRoot 'supabase'
  $tests = Join-Path $supabase 'tests'
  $migrations = Get-ChildItem -Path (Join-Path $supabase 'migrations') -Filter '*.sql' | Sort-Object Name
  $extraChecks = Get-ChildItem -Path $tests -Filter 'check_*.sql' | Sort-Object Name
  $sqlFiles = @(Join-Path $tests 'stubs.sql') +
    @($migrations.FullName) +
    @((Join-Path $supabase 'seed.sql'), (Join-Path $supabase 'stock.sql'), (Join-Path $tests 'check.sql')) +
    @($extraChecks | ForEach-Object { $_.FullName })

  foreach ($sqlFile in $sqlFiles) {
    & $psql -h 127.0.0.1 -p $port -U postgres -d postgres -v ON_ERROR_STOP=1 -f $sqlFile
    if ($LASTEXITCODE -ne 0) {
      throw "psql failed on $sqlFile with exit code $LASTEXITCODE"
    }
  }

  Write-Output 'CHECK-DB PASS'
}
finally {
  if ($started) {
    & $pgCtl -D $dataDir -m immediate -w stop | Out-Null
  }
  if (Test-Path $tempDir) {
    Remove-Item -Path $tempDir -Recurse -Force
  }
}
