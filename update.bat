@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
pushd "%~dp0" || exit /b 1
echo SilenceCut -^> 0.9.1
echo SilenceCut を終了し、現在お使いの SilenceCut.bat があるフォルダを選んでください。
set "SC_UPDATE_ROOT=%~1"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -STA -Command ^
 "$ErrorActionPreference='Stop'; $notice='更新を停止しました。表示された内容とインストール手順.txtを確認してください。'; trap { [Console]::Error.WriteLine($_.Exception.Message); [Console]::Error.WriteLine($notice); exit 1 }; $dir=$env:SC_UPDATE_ROOT;" ^
 "if (!$dir) { Add-Type -AssemblyName System.Windows.Forms; $dlg=New-Object System.Windows.Forms.FolderBrowserDialog; $dlg.Description='SilenceCut - SilenceCut.bat'; $dlg.ShowNewFolderButton=$false; if (Test-Path -LiteralPath 'C:\SilenceCut-Manual\SilenceCut.bat') { $dlg.SelectedPath='C:\SilenceCut-Manual' }; if ($dlg.ShowDialog() -ne 'OK') { Write-Host '更新をキャンセルしました。'; exit 2 }; $dir=$dlg.SelectedPath };" ^
 "$root=(Get-Item -LiteralPath $dir).FullName; $rt=Join-Path $root 'App\Runtime'; $exe=Join-Path $rt 'python.exe';" ^
 "foreach ($part in 'SilenceCut.bat','App\Runtime\SilenceCut.manual','App\Runtime\python.exe','App\silencecut\__init__.py') { if (!(Test-Path -LiteralPath (Join-Path $root $part) -PathType Leaf)) { throw '更新先には導入済みの SilenceCut-Manual フォルダを選んでください。' } };" ^
 "if (Get-Process -Name pythonw,python -ErrorAction SilentlyContinue | Where-Object { $_.Path -in @($exe,(Join-Path $rt 'pythonw.exe')) }) { throw 'Please close SilenceCut before updating.' };" ^
 "& $exe -I -B -X utf8 '.\update_local.py' $root; $result=$LASTEXITCODE; if ($result) { [Console]::Error.WriteLine($notice) }; exit $result"
set "rc=%errorlevel%"
popd
if /i not "%~2"=="--quiet" pause
exit /b %rc%
