@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
chcp 65001 >nul
echo SilenceCut 0.9.0 - local setup / no downloads
if exist "App\Runtime\SilenceCut.manual" goto recheck
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -Command ^
 "$ErrorActionPreference='Stop'; trap { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }; $base=(Get-Location).Path; $name='python-3.13.17-embed-amd64.zip';" ^
 "$p=Join-Path $base ('downloads\'+$name); if (!(Test-Path -LiteralPath $p -PathType Leaf)) { $p=Join-Path $env:USERPROFILE ('Downloads\'+$name) };" ^
 "if (!(Test-Path -LiteralPath $p -PathType Leaf)) { throw ('Missing: '+$name+'  /  See Install.html - Step 1') };" ^
 "Add-Type -AssemblyName System.IO.Compression.FileSystem; $s=[IO.File]::OpenRead($p); $temp=Join-Path $base ('boot-'+[Guid]::NewGuid().ToString('N').Substring(0,12));" ^
 "try { if ([BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($s)).Replace('-','') -ne '9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38') { throw ('SHA-256 mismatch: '+$name) };" ^
 "[IO.Compression.ZipFile]::ExtractToDirectory($p,$temp); try { & (Join-Path $temp 'python.exe') -I -B -X utf8 .\setup_local.py; $rc=$LASTEXITCODE } finally { if ((Split-Path -Parent $temp) -eq $base -and (Split-Path -Leaf $temp) -match '^boot-[a-f0-9]{12}$') { Remove-Item -LiteralPath $temp -Recurse -Force } } } finally { $s.Dispose() }; exit $rc"
goto result
:recheck
"App\Runtime\python.exe" -I -B -X utf8 ".\setup_local.py" --check
:result
set "rc=%errorlevel%"
if not "%rc%"=="0" echo Setup stopped. Please open Install.html.
if "%rc%"=="0" echo OK - Start SilenceCut.bat
popd
if /i not "%~1"=="--quiet" pause
exit /b %rc%
