# Run in PowerShell on the Windows account holding the DPAPI-protected password.
param([string]$Suffix = '')
$ErrorActionPreference = 'Stop'
if ($Suffix -and $Suffix -notmatch '^-(?:[2-9]|[1-9][0-9]+)$') { throw 'Invalid release suffix' }
$dir = Join-Path $HOME '.solvetrail/signing'
$tools = Join-Path $env:ANDROID_HOME 'build-tools/36.0.0'
$inputApk = Join-Path $PSScriptRoot 'build/app/outputs/flutter-apk/app-release.apk'
if ((Get-Content -Raw "$PSScriptRoot/pubspec.yaml") -notmatch '(?m)^version: (\d+\.\d+\.\d+)\+(\d+)\s*$') { throw 'Invalid version' }
$version, $code = $Matches[1], $Matches[2]
$output = "$PSScriptRoot/artifacts/local/SolveTrail-$version$Suffix.apk"
if ((Test-Path $output) -or (Test-Path "$output.sha256")) { throw 'Local APK already archived' }
$metadata = & "$tools/aapt.exe" dump badging $inputApk
if ($LASTEXITCODE -or !($metadata[0].StartsWith("package: name='xyz.xingchen7749.solvetrail' versionCode='$code' versionName='$version'")) -or ($metadata -match '^application-debuggable')) { throw 'Invalid release manifest' }
& "$tools/zipalign.exe" -c 4 $inputApk
if ($LASTEXITCODE) { throw 'Invalid APK alignment' }
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("solvetrail-" + [guid]::NewGuid() + '.apk')
try {
    $secure = Get-Content -Raw "$dir/password.dpapi" | ConvertTo-SecureString
    $env:SOLVETRAIL_SIGN_PASS = [Net.NetworkCredential]::new('', $secure).Password
    & "$tools/apksigner.bat" sign --ks "$dir/solvetrail-release.p12" --ks-type PKCS12 --ks-key-alias solvetrail --ks-pass env:SOLVETRAIL_SIGN_PASS --key-pass env:SOLVETRAIL_SIGN_PASS --v4-signing-enabled false --out $tmp $inputApk
    if ($LASTEXITCODE) { throw 'Signing failed' }
    $env:SOLVETRAIL_SIGN_PASS = $null
    $result = & "$tools/apksigner.bat" verify --verbose --print-certs $tmp
    if ($LASTEXITCODE -or $result -notcontains 'Signer #1 certificate SHA-256 digest: aab1c0fe1b1343890f511a1f2ac3ebb42930f94d4caa7a5e8874e8f9b288034e') { throw 'Unexpected signing certificate' }
    New-Item -ItemType Directory -Force (Split-Path $output) | Out-Null
    [IO.File]::Copy($tmp, $output, $false)
    $hash = (Get-FileHash $output).Hash.ToLowerInvariant()
    "$hash  $(Split-Path -Leaf $output)" | Set-Content -Encoding ascii "$output.sha256"
    Write-Output $output
} finally {
    $env:SOLVETRAIL_SIGN_PASS = $null
    if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp }
}
