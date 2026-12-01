param(
    [Parameter(Mandatory = $true)][string]$ApplicationHex,
    [Parameter(Mandatory = $true)][uint32]$Version,
    [Parameter(Mandatory = $true)][string]$Output,
    [string]$NrfUtil = 'nrfutil',
    [string]$SignerDirectory = (Join-Path $env:LOCALAPPDATA 'QicycleF2Neo\dfu-owner')
)

$ErrorActionPreference = 'Stop'
$application = (Resolve-Path -LiteralPath $ApplicationHex).Path
$signer = (Resolve-Path -LiteralPath $SignerDirectory).Path
$package = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
if ($Version -lt 256) { throw 'Use an owner firmware version of 256 or higher.' }
if (Test-Path -LiteralPath $package) { throw 'The package path already exists.' }
$encryptedKey = Join-Path $signer 'owner-private.dpapi'
$workingKey = Join-Path $signer ('working-' + [Guid]::NewGuid().ToString('N') + '.pem')

try {
    $secret = ConvertTo-SecureString (Get-Content -Raw -LiteralPath $encryptedKey).Trim()
    $keyBuffer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secret)
    try {
        [IO.File]::WriteAllText($workingKey, [Runtime.InteropServices.Marshal]::PtrToStringBSTR($keyBuffer))
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($keyBuffer)
        $secret.Dispose()
    }
    & $NrfUtil nrf5sdk-tools pkg generate --application $application --hw-version 52 --sd-req 0x00AE `
        --application-version $Version --key-file $workingKey $package
    if ($LASTEXITCODE -ne 0) { throw 'Nordic nRF Util failed to sign the package.' }
} finally {
    if (Test-Path -LiteralPath $workingKey) { Remove-Item -LiteralPath $workingKey }
}
