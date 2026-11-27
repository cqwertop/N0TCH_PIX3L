<#
Builds dist\N0TCH_PIX3L_<version>_x64.msixbundle and dist\N0TCH_PIX3L.cer.

  powershell -ExecutionPolicy Bypass -File packaging\build_msix.ps1 [-Version 1.0.0.0]

Steps: PyInstaller freezes the app, makeappx packs it into an .msix and wraps that in an .msixbundle,
and signtool signs both with a self-signed certificate. The certificate (with its private key) stays in
your Windows certificate store (Current User > Personal), so later builds are signed with the same one.
Only the public .cer goes in dist\.
#>
param(
    [string]$Version = "1.0.0.0",
    [string]$Publisher = "CN=cqwertop"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { & cmd /c setup.bat }
$build = Join-Path $root "build"
$dist = Join-Path $root "dist"
$stage = Join-Path $build "msix"
New-Item -ItemType Directory -Force $build, $dist | Out-Null

# 1. makeappx and signtool: from an installed Windows SDK, or from Microsoft's NuGet package
$tools = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x64\makeappx.exe" -ErrorAction SilentlyContinue |
    Sort-Object FullName -Descending | Select-Object -First 1
if (-not $tools) {
    $sdk = Join-Path $build "sdk"
    if (-not (Test-Path "$sdk\bin")) {
        Write-Host "Downloading Microsoft.Windows.SDK.BuildTools from NuGet..."
        $ProgressPreference = "SilentlyContinue"
        Invoke-WebRequest "https://www.nuget.org/api/v2/package/Microsoft.Windows.SDK.BuildTools/10.0.26100.4654" -OutFile "$build\sdk.zip"
        Expand-Archive "$build\sdk.zip" $sdk -Force
    }
    $tools = Get-ChildItem "$sdk\bin\*\x64\makeappx.exe" | Select-Object -First 1
}
$bin = $tools.DirectoryName
$makeappx = Join-Path $bin "makeappx.exe"
$signtool = Join-Path $bin "signtool.exe"

# 2. Freeze the app
& $py -m pip install --quiet pyinstaller==6.16.0
& $py packaging\make_icons.py "$build\Assets"
& $py -m PyInstaller --noconfirm --clean --windowed --name N0TCH_PIX3L `
    --icon "$build\Assets\app.ico" `
    --add-data "$root\n0tch\jarvis_bridge.py;n0tch" `
    --collect-submodules winrt `
    --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.QtWebEngineWidgets `
    --exclude-module PySide6.QtPdf --exclude-module tkinter `
    --distpath "$build\pyinstaller" --workpath "$build\pyinstaller-work" --specpath $build `
    n0tch_pix3l.py
if ($LASTEXITCODE) { throw "PyInstaller failed" }

# 3. Lay out the package
if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
New-Item -ItemType Directory -Force "$stage\Assets" | Out-Null
Copy-Item -Recurse "$build\pyinstaller\N0TCH_PIX3L" "$stage\N0TCH_PIX3L"
Copy-Item "$build\Assets\*.png" "$stage\Assets"
(Get-Content packaging\AppxManifest.xml -Raw).Replace("{VERSION}", $Version).Replace("{PUBLISHER}", $Publisher) |
    Set-Content "$stage\AppxManifest.xml" -Encoding utf8

# 4. Pack: .msix, then the .msixbundle around it
$msixDir = Join-Path $build "msix-out"
if (Test-Path $msixDir) { Remove-Item -Recurse -Force $msixDir }
New-Item -ItemType Directory -Force $msixDir | Out-Null
$msix = Join-Path $msixDir "N0TCH_PIX3L_${Version}_x64.msix"
$bundle = Join-Path $dist "N0TCH_PIX3L_${Version}_x64.msixbundle"
& $makeappx pack /o /d $stage /p $msix
if ($LASTEXITCODE) { throw "makeappx pack failed" }

# 5. Signing certificate (created once, then reused)
$cert = Get-ChildItem Cert:\CurrentUser\My | Where-Object { $_.Subject -eq $Publisher -and $_.HasPrivateKey -and $_.NotAfter -gt (Get-Date) } |
    Sort-Object NotAfter -Descending | Select-Object -First 1
if (-not $cert) {
    Write-Host "Creating a self-signed code-signing certificate for $Publisher..."
    $cert = New-SelfSignedCertificate -Type Custom -Subject $Publisher -KeyUsage DigitalSignature `
        -FriendlyName "N0TCH_PIX3L signing" -CertStoreLocation Cert:\CurrentUser\My `
        -TextExtension @("2.5.29.37={text}1.3.6.1.5.5.7.3.3", "2.5.29.19={text}") -NotAfter (Get-Date).AddYears(5)
}
Export-Certificate -Cert $cert -FilePath (Join-Path $dist "N0TCH_PIX3L.cer") -Type CERT | Out-Null

& $signtool sign /fd SHA256 /sha1 $cert.Thumbprint /s My $msix
if ($LASTEXITCODE) { throw "signing the .msix failed" }
& $makeappx bundle /o /d $msixDir /p $bundle /bv $Version
if ($LASTEXITCODE) { throw "makeappx bundle failed" }
& $signtool sign /fd SHA256 /sha1 $cert.Thumbprint /s My $bundle
if ($LASTEXITCODE) { throw "signing the .msixbundle failed" }

Write-Host ""
Write-Host "Done:"
Get-ChildItem $dist | ForEach-Object { "  {0}  ({1:N1} MB)" -f $_.FullName, ($_.Length / 1MB) }
