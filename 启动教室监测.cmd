@echo off
cd /d "%~dp0"
where py >nul 2>&1
if errorlevel 1 goto usepython
py -3 start_demo.py
goto finish
:usepython
python start_demo.py
:finish
if errorlevel 1 pause
