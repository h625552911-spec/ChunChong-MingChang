@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
if "%~1"=="" (
    ".venv-app\Scripts\python.exe" -X utf8 -B -m app start
) else (
    ".venv-app\Scripts\python.exe" -X utf8 -B -m app %*
)
set "rc=%errorlevel%"
popd
exit /b %rc%
