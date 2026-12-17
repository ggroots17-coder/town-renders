@echo off
rem Double-click this to start the town renders watcher. Keep the window open overnight.
cd /d "%~dp0"
title Town renders watcher - leave this window open
python town_renders_watcher.py %*
if errorlevel 9009 py town_renders_watcher.py %*
echo.
pause
