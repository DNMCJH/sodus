@echo off
set "PATH=%~dp0;%PATH%"
cd /d "%USERPROFILE%"
call "%~dp0sodus.cmd" --help
echo.
echo To connect Codex, run: sodus mcp install --host codex
echo To connect DSH, run:   sodus mcp install --host dsh
echo To start the service:  sodus up
