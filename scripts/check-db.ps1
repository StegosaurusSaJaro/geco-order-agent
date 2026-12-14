$ErrorActionPreference = 'Stop'

$pgBin = if ($env:PG_BIN) { $env:PG_BIN } else { 'C:\Program Files\PostgreSQL\18\bin' }
$initdb = Join-Path $pgBin 'initdb.exe'
$pgCtl = Join-Path $pgBin 'pg_ctl.exe'
$psql = Join-Path $pgBin 'psql.exe'

function Get-SqlFiles($folder, $pattern) {
  [string[]]$names = @(Get-ChildItem -LiteralPath $folder -File -Force | ForEach-Object { $_.Name } | Where-Object { $_ -clike $pattern })
  [System.Array]::Sort($names, [System.StringComparer]::Ordinal)
  $names | ForEach-Object { Join-Path $folder $_ }
}

$repoRoot = Split-Path -Parent $PSScriptRoot
$supabase = Join-Path $repoRoot 'supabase'

$jsonTypeofHits = @()
$jsonTypeofCallPattern = '(?is)\bjsonb?_typeof\s*\('
$jsonTypeofOpPattern = '(?is)^\s*(?:<>|!=|not\s+in\b)'
foreach ($sqlFile in @(Get-SqlFiles (Join-Path $supabase 'migrations') '*.sql')) {
  $content = [System.IO.File]::ReadAllText($sqlFile)
  foreach ($match in [regex]::Matches($content, $jsonTypeofCallPattern)) {
    $start = $match.Index + $match.Length
    $depth = 1
    $inSingleQuote = $false
    $i = $start
    while ($i -lt $content.Length -and $depth -gt 0) {
      $ch = $content[$i]
      if ($inSingleQuote) {
        if ($ch -eq "'") {
          if ($i + 1 -lt $content.Length -and $content[$i + 1] -eq "'") {
            $i++
          } else {
            $inSingleQuote = $false
          }
        }
      } else {
        if ($ch -eq "'") {
          $inSingleQuote = $true
        } elseif ($ch -eq '(') {
          $depth++
        } elseif ($ch -eq ')') {
          $depth--
        }
      }
      $i++
    }
    if ($depth -eq 0) {
      $arg = $content.Substring($start, $i - 1 - $start)
      $after = $content.Substring($i, [Math]::Min(256, $content.Length - $i))
      if (($arg.Contains('->') -or $arg.Contains('#>')) -and [regex]::IsMatch($after, $jsonTypeofOpPattern)) {
        $line = ($content.Substring(0, $match.Index).Split([char]"`n")).Length
        $relPath = $sqlFile.Substring($repoRoot.Length + 1).Replace('\', '/')
        $jsonTypeofHits += "${relPath}:$line"
      }
    }
  }
}
if ($jsonTypeofHits.Count -gt 0) {
  throw "Unsafe json_typeof/jsonb_typeof comparison with <> or != or not in on a JSON key (use is distinct from): $($jsonTypeofHits -join ', ')"
}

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

  $tests = Join-Path $supabase 'tests'
  $sqlFiles = @(Join-Path $tests 'stubs.sql') +
    @(Get-SqlFiles (Join-Path $supabase 'migrations') '*.sql') +
    @((Join-Path $supabase 'seed.sql'), (Join-Path $supabase 'stock.sql'), (Join-Path $tests 'check.sql')) +
    @(Get-SqlFiles $tests 'check_*.sql')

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
