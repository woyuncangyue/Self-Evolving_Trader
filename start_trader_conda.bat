@echo off
setlocal EnableExtensions
rem ---------------------------------------------------------------
rem  Self-Evolving Trader - conda launcher (Windows)
rem  Uses the "trader" conda environment created for this project.
rem  Usage: start_trader_conda.bat [--no-browser]
rem ---------------------------------------------------------------

chcp 65001 >nul 2>&1
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PYTHONUNBUFFERED=1"
title Self-Evolving Trader (conda)

cd /d "%~dp0"
set "URL=http://127.0.0.1:8777/"
set "OPEN_BROWSER=1"

:parse_args
if "%~1"=="" goto :args_done
if /i "%~1"=="--no-browser" (
  set "OPEN_BROWSER="
  shift
  goto :parse_args
)
if /i "%~1"=="--help" goto :usage
echo [WARN] Unknown option: %~1
shift
goto :parse_args

:args_done
echo ============================================================
echo  Self-Evolving Trader  [conda env: trader]
echo  Project : %CD%
echo ============================================================
echo.

rem Locate conda python.exe inside the trader environment.
set "PY=D:\soft\miniconda3\envs\trader\python.exe"
if not exist "%PY%" (
  echo [ERROR] conda env python not found: %PY%
  echo         Edit this script's PY variable to point at your trader env python.exe
  echo         find it with: conda env list
  goto :fail
)
echo [OK] Using conda python: %PY%
"%PY%" -c "import sys;print('     version:',sys.version.split()[0])"

rem Verify key packages are present in this env.
"%PY%" -c "import fastapi,uvicorn,pandas,numpy,pyarrow,httpx,websocket" >nul 2>&1
if errorlevel 1 (
  echo [WARN] Missing packages. Installing into conda env trader...
  "%PY%" -m pip install --disable-pip-version-check fastapi "uvicorn[standard]" pandas numpy pyarrow httpx websocket-client
)

rem MT5 driver is optional; install it if missing so the MT5 data source works.
"%PY%" -c "import importlib.util as u;raise SystemExit(u.find_spec('MetaTrader5') is None)" >nul 2>&1
if errorlevel 1 (
  echo [WARN] MetaTrader5 package missing. Installing optional MT5 driver...
  "%PY%" -m pip install --disable-pip-version-check MetaTrader5
)

echo.
echo [OK] Starting server at %URL%
echo      Press Ctrl+C or close this window to stop.
echo.
if defined OPEN_BROWSER (
  start "" /b powershell -NoProfile -Command "Start-Sleep -Seconds 6; Start-Process '%URL%'"
)

"%PY%" -m web.server
set "CODE=%ERRORLEVEL%"
echo.
echo Server stopped, exit code %CODE%.
goto :finish

:usage
echo Usage: start_trader_conda.bat [--no-browser]
exit /b 0

:fail
set "CODE=1"
:finish
echo.
pause >nul
exit /b %CODE%
