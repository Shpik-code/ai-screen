@echo off
rem Launcher for cmd/PowerShell on Windows. Passes screenctl's exit code through:
rem 0 ok, 2 error, 3 denied/paused. Text with & | < > ^ " is safest as `type -` from stdin.
setlocal
set "PYEXE="
where py >nul 2>nul && set "PYEXE=py -3"
if not defined PYEXE where python >nul 2>nul && set "PYEXE=python"
if not defined PYEXE where python3 >nul 2>nul && set "PYEXE=python3"
if not defined PYEXE (
  echo screenctl: Python 3.8+ not found 1>&2
  exit /b 127
)
%PYEXE% "%~dp0screenctl.py" %*
exit /b %errorlevel%
