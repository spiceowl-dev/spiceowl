@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>&1
cd /d "%~dp0" || exit /b 1

set "SRC_DIR=%~dp0"
if "%SRC_DIR:~-1%"=="\" set "SRC_DIR=%SRC_DIR:~0,-1%"
set "APP_HOME=%LOCALAPPDATA%\SpiceOwl"
set "VENV_DIR=%APP_HOME%\venv"
set "UV_DIR=%APP_HOME%\bin"
set "UV_EXE=%UV_DIR%\uv.exe"

echo ============================================================
echo   SpiceOwl Connector 全自动一键安装（Windows · 零环境配置）
echo ============================================================
echo 无需提前安装 Python，无需管理员权限。
echo 安装完成后，所有操作全部在网页端完成（安装包也可随时删除）。
echo.

echo [1/4] 准备独立 Python 3.11+ 运行环境…
if not exist "%APP_HOME%" mkdir "%APP_HOME%"

rem Stop any running Connector first so Windows releases file locks in site-packages before upgrading.
if exist "%VENV_DIR%\Scripts\python.exe" (
  "%VENV_DIR%\Scripts\python.exe" -X utf8 -m spiceowl connector stop >nul 2>&1
)

set "PY_CMD="
set "PY_ARG="
set "USE_UV="
set "REUSE_VENV="

if exist "%VENV_DIR%\Scripts\python.exe" (
  "%VENV_DIR%\Scripts\python.exe" -X utf8 -c "import ssl, sqlite3, sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
  if not errorlevel 1 (
    set "PY_CMD=%VENV_DIR%\Scripts\python.exe"
    set "REUSE_VENV=1"
    goto :setup_venv
  )
)
if exist "%SRC_DIR%\.venv\Scripts\python.exe" (
  "%SRC_DIR%\.venv\Scripts\python.exe" -X utf8 -c "import ssl, sqlite3, sys, venv; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
  if not errorlevel 1 (
    set "PY_CMD=%SRC_DIR%\.venv\Scripts\python.exe"
    goto :setup_venv
  )
)
where py >nul 2>&1
if %ERRORLEVEL%==0 (
  for %%V in (3.14 3.13 3.12 3.11 3) do (
    py -%%V -X utf8 -c "import ssl, sqlite3, sys, venv; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
    if not errorlevel 1 (
      set "PY_CMD=py"
      set "PY_ARG=-%%V"
      goto :setup_venv
    )
  )
)
for %%C in (python3.exe python.exe) do (
  where %%C >nul 2>&1
  if not errorlevel 1 (
    %%C -X utf8 -c "import ssl, sqlite3, sys, venv; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
    if not errorlevel 1 (
      set "PY_CMD=%%C"
      goto :setup_venv
    )
  )
)
for %%P in (
  "%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
  "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
  "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
  "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
  "%ProgramFiles%\Python314\python.exe"
  "%ProgramFiles%\Python313\python.exe"
  "%ProgramFiles%\Python312\python.exe"
  "%ProgramFiles%\Python311\python.exe"
) do (
  if exist %%P (
    %%P -X utf8 -c "import ssl, sqlite3, sys, venv; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
    if not errorlevel 1 (
      set "PY_CMD=%%~P"
      goto :setup_venv
    )
  )
)

echo       本机未检测到标准 Python 3.11+，正在准备独立 Python 3.12 运行时（免管理员）…
if not exist "%UV_DIR%" mkdir "%UV_DIR%"
if exist "%UV_EXE%" (
  set "USE_UV=%UV_EXE%"
  goto :bootstrap_uv
)
where uv >nul 2>&1
if %ERRORLEVEL%==0 (
  set "USE_UV=uv"
  goto :bootstrap_uv
)
echo       正在下载轻量运行时工具 uv（如网络较慢请耐心等待，或改用 winget / 官网安装 Python 3.12）…
set "UV_UNMANAGED_INSTALL=%UV_DIR%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; irm https://astral.sh/uv/install.ps1 | iex"
if exist "%UV_EXE%" (
  set "USE_UV=%UV_EXE%"
  goto :bootstrap_uv
)
where winget >nul 2>&1
if %ERRORLEVEL%==0 (
  echo       尝试通过 winget 自动安装 Python 3.12（用户级）…
  winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
  if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
    set "PY_CMD=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    goto :setup_venv
  )
)
for %%P in (
  "%USERPROFILE%\miniconda3\python.exe"
  "%USERPROFILE%\anaconda3\python.exe"
) do (
  if exist %%P (
    %%P -X utf8 -c "import ssl, sqlite3, sys, venv; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
    if not errorlevel 1 (
      set "PY_CMD=%%~P"
      goto :setup_venv
    )
  )
)

echo ❌ [安装未完成] 自动下载 Python 3.12 失败（可能处于离线或受限网络环境）。
echo    请联网后重新双击，或从官网安装 Python 3.12：https://www.python.org/downloads/windows/
if not defined SPICEOWL_NO_PAUSE pause
exit /b 1

:bootstrap_uv
echo [2/4] 使用独立运行时创建永久虚拟环境并安装 SpiceOwl（%VENV_DIR%）…
"%USE_UV%" python install 3.12
if errorlevel 1 (
  echo ❌ 自动下载独立 Python 3.12 失败，请检查网络连接后重试。
  if not defined SPICEOWL_NO_PAUSE pause
  exit /b 1
)
"%USE_UV%" venv --python 3.12 --seed --clear "%VENV_DIR%" >nul 2>&1
if errorlevel 1 (
  "%USE_UV%" venv --python 3.12 --clear "%VENV_DIR%"
  if errorlevel 1 (
    echo ❌ 创建独立虚拟环境失败，请检查网络后重试。
    if not defined SPICEOWL_NO_PAUSE pause
    exit /b 1
  )
)
"%USE_UV%" pip install --python "%VENV_DIR%\Scripts\python.exe" --force-reinstall --no-deps "%SRC_DIR%" >nul 2>&1
if not errorlevel 1 goto :ensure_pkg
"%USE_UV%" pip install --python "%VENV_DIR%\Scripts\python.exe" --force-reinstall --no-build-isolation --no-deps "%SRC_DIR%" >nul 2>&1
if not errorlevel 1 goto :ensure_pkg
goto :copy_pkg

:setup_venv
echo [2/4] 创建永久独立虚拟环境并安装 SpiceOwl（%VENV_DIR%）…
if not defined REUSE_VENV (
  if defined PY_ARG (
    "%PY_CMD%" %PY_ARG% -m venv --clear "%VENV_DIR%"
  ) else (
    "%PY_CMD%" -m venv --clear "%VENV_DIR%"
  )
  if errorlevel 1 (
    echo ❌ 创建独立虚拟环境失败，请检查 Python 安装或关闭杀毒软件拦截后重试。
    if not defined SPICEOWL_NO_PAUSE pause
    exit /b 1
  )
)
"%VENV_DIR%\Scripts\python.exe" -m pip install --force-reinstall --no-deps --no-build-isolation --quiet "%SRC_DIR%" >nul 2>&1
if not errorlevel 1 goto :ensure_pkg
"%VENV_DIR%\Scripts\python.exe" -m pip install --force-reinstall --no-deps --quiet "%SRC_DIR%" >nul 2>&1
if not errorlevel 1 goto :ensure_pkg

:copy_pkg
"%VENV_DIR%\Scripts\python.exe" -X utf8 -c "import os, pathlib, shutil, sysconfig; src = pathlib.Path(os.environ['SRC_DIR']) / 'src' / 'spiceowl'; dst = pathlib.Path(sysconfig.get_path('purelib')) / 'spiceowl'; shutil.rmtree(dst, ignore_errors=True); shutil.copytree(src, dst, dirs_exist_ok=True); assert (dst / '__init__.py').is_file()"
if errorlevel 1 (
  echo ❌ 复制 SpiceOwl 程序文件到 %VENV_DIR% 失败，请关闭正在运行的 SpiceOwl 进程后重试。
  if not defined SPICEOWL_NO_PAUSE pause
  exit /b 1
)

:ensure_pkg
set "PERM_PY=%VENV_DIR%\Scripts\python.exe"
"%PERM_PY%" -X utf8 -c "import spiceowl, spiceowl.connector, spiceowl.web.server" >nul 2>&1
if errorlevel 1 (
  echo ❌ 虚拟环境安装校验失败（无法导入 spiceowl 模块）。
  if not defined SPICEOWL_NO_PAUSE pause
  exit /b 1
)

echo [3/4] 注册 spiceowl:// 协议并启动后台无界面连接器…
"%PERM_PY%" -X utf8 -m spiceowl connector install --restart
if errorlevel 1 (
  echo.
  echo ❌ [安装失败] 请查看上方错误信息。
  if not defined SPICEOWL_NO_PAUSE pause
  exit /b 1
)

echo [4/4] 核验本机连接器健康状态…
set "CONN_URL="
set "STATUS_TMP=%APP_HOME%\.install-status.tmp"
if exist "%STATUS_TMP%" del /f /q "%STATUS_TMP%" >nul 2>&1
"%PERM_PY%" -X utf8 -c "import json, pathlib, subprocess, sys; r = subprocess.run([sys.executable, '-X', 'utf8', '-m', 'spiceowl', 'connector', 'status'], capture_output=True, text=True); d = json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else {}; u = str(d.get('url') or '').strip() if d.get('running') else ''; pathlib.Path(sys.argv[1]).write_text(u, encoding='utf-8')" "%STATUS_TMP%" >nul 2>&1
if exist "%STATUS_TMP%" (
  set /p CONN_URL=<"%STATUS_TMP%"
  del /f /q "%STATUS_TMP%" >nul 2>&1
)
if not defined CONN_URL goto :install_not_ready
echo.
echo ============================================================
echo ✅ 安装并启动全部完成！（安装目录：%APP_HOME%）
echo    • 后台连接器已就绪：%CONN_URL%/health
echo    • spiceowl:// 唤醒协议与无黑框开机静默自启已自动配置
echo    • 本次下载的压缩包和解压目录现在可以安全删除
echo ============================================================
if not defined SPICEOWL_NO_BROWSER (
  start "" "https://spiceowl-dev.github.io/spiceowl/?connect=1#quickstart"
)
goto :install_done

:install_not_ready
echo.
echo ⚠️  协议已注册，但后台服务尚未就绪，请查看日志：%LOCALAPPDATA%\spiceowl\connector.log
if exist "%LOCALAPPDATA%\spiceowl\connector.log" (
  echo ---- 最近日志（connector.log）----
  "%PERM_PY%" -X utf8 -c "import os, pathlib; p = pathlib.Path(os.environ['LOCALAPPDATA']) / 'spiceowl' / 'connector.log'; lines = [l for l in p.read_text(encoding='utf-8', errors='replace').splitlines() if l.strip()]; print('\n'.join(lines[-10:]))"
  echo ----------------------------------
)
echo 💡 Windows 常见排查：
echo    1. 如报错包含 WinError 10013，通常是 Hyper-V / WSL2 / Docker 保留了端口段，可运行：
echo       netsh interface ipv4 show excludedportrange protocol=tcp
echo    2. 如报错包含 WinError 10048，说明端口已被占用，可运行：
echo       netstat -ano ^| findstr 8765

:install_done
echo.
if not defined SPICEOWL_NO_PAUSE pause
