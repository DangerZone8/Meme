$ErrorActionPreference = "Stop"
$version = "33.0.3"
$name = "OBS-Studio-$version-Windows-x64-Installer.exe"
$expected = "700be33c01468c2a1e43820bbcc49ba914f570f0f82250022bb680fba43b2a67"
$directory = Join-Path $PSScriptRoot "../desktop/resources/obs"
New-Item -ItemType Directory -Force $directory | Out-Null
$installer = Join-Path $directory $name
$url = "https://github.com/obsproject/obs-studio/releases/download/$version/$name"
if (!(Test-Path $installer) -or (Get-FileHash $installer -Algorithm SHA256).Hash.ToLowerInvariant() -ne $expected) {
    Invoke-WebRequest -Uri $url -OutFile $installer
}
if ((Get-FileHash $installer -Algorithm SHA256).Hash.ToLowerInvariant() -ne $expected) {
    throw "Official OBS installer checksum did not match the pinned release."
}
Invoke-WebRequest -Uri "https://raw.githubusercontent.com/obsproject/obs-studio/$version/COPYING" -OutFile (Join-Path $directory "OBS-COPYING.txt")
Copy-Item (Join-Path $PSScriptRoot "../desktop/OBS-NOTICE.txt") (Join-Path $directory "OBS-NOTICE.txt") -Force
