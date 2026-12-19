@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
if not exist "App\Runtime\SilenceCut.manual" goto missing
if not exist "App\Runtime\pythonw.exe" goto missing
start "" "App\Runtime\pythonw.exe" -I -B -X utf8 "App\main.py"
popd
exit /b 0
:missing
echo Setup required. Open Install.html and run setup.bat.
popd
pause
exit /b 1
