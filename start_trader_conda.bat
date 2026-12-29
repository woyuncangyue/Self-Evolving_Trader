@echo off
setlocal EnableExtensions EnableDelayedExpansion
rem ---------------------------------------------------------------
rem  Self-Evolving Trader - conda launcher (Windows)
rem  Locates the "trader" conda environment automatically.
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

rem --- Locate the "trader" conda environment --------------------
rem 1) optional override, 2) conda.exe lookup, 3) common install dirs
set "PY="
if defined TRADER_PY if exist "%TRADER_PY%" set "PY=%TRADER_PY%"

if not defined PY if defined CONDA_PREFIX (
  if exist "%CONDA_PREFIX%\python.exe" set "PY=%CONDA_PREFIX%\python.exe"
)
if not defined PY if defined CONDA_PREFIX (
  if exist "%CONDA_PREFIX%\..\trader\python.exe" set "PY=%CONDA_PREFIX%\..\trader\python.exe"
)
if not defined PY if defined CONDA_EXE (
  if exist "%CONDA_EXE%" (
    for /f "usebackq delims=" %%I in (`"%CONDA_EXE%" env list 2^>nul ^| findstr /b /c:"trader " 2^>nul`) do (
      for /f "tokens=2 delims= " %%J in ("%%I") do (
        if exist "%%J\python.exe" set "PY=%%J\python.exe"
      )
    )
  )
)
if not defined PY (
  for /f "usebackq delims=" %%I in (`conda.exe env list 2^>nul ^| findstr /b /c:"trader " 2^>nul`) do (
    for /f "tokens=2 delims= " %%J in ("%%I") do (
      if exist "%%J\python.exe" set "PY=%%J\python.exe"
    )
  )
)
if not defined PY (
  for /f "usebackq delims=" %%I in (`where conda.exe 2^>nul`) do (
    for %%J in ("%%~dpI..\envs\trader\python.exe") do (
      if exist "%%~fJ" set "PY=%%~fJ"
    )
  )
)
if not defined PY (
  for %%D in (
    "D:\soft\miniconda\envs\trader\python.exe"
    "D:\soft\miniconda3\envs\trader\python.exe"
    "D:\miniconda3\envs\trader\python.exe"
    "D:\miniconda\envs\trader\python.exe"
    "D:\anaconda3\envs\trader\python.exe"
    "C:\Users\%USERNAME%\miniconda3\envs\trader\python.exe"
    "C:\Users\%USERNAME%\miniconda\envs\trader\python.exe"
    "C:\Users\%USERNAME%\anaconda3\envs\trader\python.exe"
    "C:\ProgramData\miniconda3\envs\trader\python.exe"
    "C:\ProgramData\miniconda\envs\trader\python.exe"
    "C:\ProgramData\anaconda3\envs\trader\python.exe"
    "C:\miniconda3\envs\trader\python.exe"
    "C:\anaconda3\envs\trader\python.exe"
  ) do (
    if not defined PY if exist "%%~D" set "PY=%%~D"
  )
)

rem Broad scan of common conda roots on fixed drives as a last resort.
if not defined PY (
  for %%B in (C D E F) do (
    for %%R in (miniconda3 miniconda anaconda3 anaconda conda soft\miniconda3 soft\miniconda) do (
      if not defined PY if exist "%%B:\%%R\envs\trader\python.exe" set "PY=%%B:\%%R\envs\trader\python.exe"
    )
  )
)

rem Fallback to the base conda python if the "trader" env has not been created.
if not defined PY if defined CONDA_EXE (
  if exist "%CONDA_EXE%" (
    for %%J in ("%CONDA_EXE%") do (
      if exist "%%~dpJ..\python.exe" (
        set "PY=%%~dpJ..\python.exe"
        echo [WARN] conda env "trader" not found; falling back to base conda python.
        echo        Recommended: conda create -y -n trader python=3.11
      )
    )
  )
)
if not defined PY (
  echo [ERROR] conda python not found.
  echo         Diagnostics:
  echo           CONDA_EXE    = %CONDA_EXE%
  echo           CONDA_PREFIX = %CONDA_PREFIX%
  echo           TRADER_PY    = %TRADER_PY%
  echo         Run "conda env list" in an Anaconda Prompt, then either:
  echo           1^) set TRADER_PY="C:\path\to\envs\trader\python.exe"
  echo           2^) or run this bat from that conda environment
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
