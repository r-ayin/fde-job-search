@echo off
setlocal
set ROOT=%~dp0
set PYTHONPATH=%ROOT%src;%PYTHONPATH%

echo === JobPilot · 全国全行业通用求职工具一键启用 ===
python -m jobpilot.cli init --auto --non-interactive --verify %*
pause
