#requires -Version 7.0
$ErrorActionPreference = 'Stop'

if (-not $IsWindows) {
    throw 'The Panzhi service launcher requires Windows DPAPI.'
}

$database = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot 'data/app.sqlite3')).Path
$python = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '.venv/Scripts/python.exe')).Path
$stateDirectory = [System.IO.Directory]::CreateDirectory((Join-Path $PSScriptRoot 'state')).FullName
$tokenPath = Join-Path $stateDirectory 'panzhi-extension-ingest.dpapi'

if ([System.IO.File]::Exists($tokenPath)) {
    $protectedToken = [System.IO.File]::ReadAllText($tokenPath)
    $secureToken = ConvertTo-SecureString -String $protectedToken
} else {
    $random = [System.Security.Cryptography.RandomNumberGenerator]::GetBytes(32)
    try {
        $secureToken = ConvertTo-SecureString -String ([Convert]::ToHexString($random)) -AsPlainText -Force
    } finally {
        [Array]::Clear($random)
    }
    $protectedToken = ConvertFrom-SecureString -SecureString $secureToken
    $stream = [System.IO.File]::Open($tokenPath, [System.IO.FileMode]::CreateNew)
    try {
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($protectedToken)
        $stream.Write($bytes, 0, $bytes.Length)
    } finally {
        $stream.Dispose()
    }
}

$originalLocation = Get-Location
try {
    $tokenAddress = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureToken)
    try {
        $env:PANZHI_EXTENSION_INGEST_TOKEN = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($tokenAddress)
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($tokenAddress)
        $secureToken.Dispose()
    }
    if ($env:PANZHI_EXTENSION_INGEST_TOKEN -notmatch '^[!-~]{32,256}$') {
        throw 'The protected local intake token has an invalid format.'
    }
    Set-Location -LiteralPath $PSScriptRoot
    $env:APP_RUNTIME_MODE = 'normal'
    $env:APP_DATABASE_FILE = $database
    $env:APP_EXPECTED_DATABASE_FILE = $database
    $env:APP_BARK_START_PAUSED = '1'
    $env:APP_SCHEDULER_START_PAUSED = '1'
    & $python -B -u -m uvicorn src.app:app --host 127.0.0.1 --port 8003 --no-proxy-headers --no-access-log
    exit $LASTEXITCODE
} finally {
    Remove-Item -LiteralPath Env:PANZHI_EXTENSION_INGEST_TOKEN -ErrorAction SilentlyContinue
    Set-Location -LiteralPath $originalLocation.Path
}
