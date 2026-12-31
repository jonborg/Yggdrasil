$ErrorActionPreference = "Stop"

Set-Location (Split-Path -Parent $PSScriptRoot)
python -m PyInstaller --noconfirm --clean --onedir --windowed `
  --name Yggdrasil `
  --add-data "yggdrasil/templates;yggdrasil/templates" `
  --add-data "yggdrasil/static;yggdrasil/static" `
  launcher.py
if ($LASTEXITCODE -ne 0) {
  throw "PyInstaller failed to bundle Yggdrasil."
}

$programFilesX86 = [Environment]::GetEnvironmentVariable("ProgramFiles(x86)")
$compiler = Join-Path $programFilesX86 "Inno Setup 6\ISCC.exe"
if (-not (Test-Path $compiler)) {
  throw "Install Inno Setup 6 before building the Windows installer."
}
& $compiler "packaging\Yggdrasil.iss"
if ($LASTEXITCODE -ne 0) {
  throw "Inno Setup failed to create the installer."
}
