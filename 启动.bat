@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "VENV_PY=.venv\Scripts\python.exe"
set "LOCAL_PY=%LocalAppData%\Programs\Python\Python312\python.exe"
set "PY_CHECK=import sys; sys.exit(sys.version_info[:2] < (3, 10))"

if exist "%VENV_PY%" (
    "%VENV_PY%" -c "%PY_CHECK%" >nul 2>&1
    if not errorlevel 1 goto dependencies
)

py -3 -c "%PY_CHECK%" >nul 2>&1
if not errorlevel 1 (
    py -3 -m venv .venv
    goto check_venv
)
if exist "%LOCAL_PY%" goto local_python
python -c "%PY_CHECK%" >nul 2>&1
if not errorlevel 1 (
    python -m venv .venv
    goto check_venv
)

where winget >nul 2>&1 || goto missing_python
echo 正在为当前用户安装 Python 3.12，首次安装需要联网……
winget install --id Python.Python.3.12 --exact --source winget --scope user --accept-package-agreements --accept-source-agreements
if not exist "%LOCAL_PY%" goto missing_python

:local_python
"%LOCAL_PY%" -m venv .venv
:check_venv
if errorlevel 1 goto failed

:dependencies
fc /b requirements.txt ".venv\installed-requirements.txt" >nul 2>&1
if errorlevel 1 goto install_deps
"%VENV_PY%" -c "from playwright.sync_api import sync_playwright; import requests" >nul 2>&1
if not errorlevel 1 goto browser

:install_deps
echo 正在准备下载器依赖，首次安装需要联网……
"%VENV_PY%" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto failed
copy /y requirements.txt ".venv\installed-requirements.txt" >nul
if errorlevel 1 goto failed

:browser
for %%D in ("%ProgramFiles%" "%ProgramFiles(x86)%" "%LocalAppData%") do (
    if exist "%%~D\Google\Chrome\Application\chrome.exe" goto launch
    if exist "%%~D\Microsoft\Edge\Application\msedge.exe" goto launch
)
echo 正在检查备用 Chromium 浏览器……
"%VENV_PY%" -m playwright install chromium
if errorlevel 1 goto failed

:launch
"%VENV_PY%" douyin_web.py
if errorlevel 1 goto failed
popd
exit /b 0

:missing_python
echo 请安装 Python 3.10 或更新版本，勾选 Add python.exe to PATH 后，再双击本文件。
echo https://www.python.org/downloads/windows/
:failed
echo 启动未完成，请查看上方错误信息。修复后可重新双击启动。
pause
popd
exit /b 1
