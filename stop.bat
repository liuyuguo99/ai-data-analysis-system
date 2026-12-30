@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 936 >nul
cd /d "%~dp0"
title AI 数据分析系统 - 停止服务

set "PORT=8790"
set "FOUND=0"

echo ============================================================
echo                   AI 数据分析系统 - 停止服务
echo ============================================================

rem ---------- 1. 按 PID 文件停止 ----------
if exist "data\app.pid" (
    set "PID_FROM_FILE="
    for /f "usebackq tokens=1" %%P in ("data\app.pid") do set "PID_FROM_FILE=%%P"
    if defined PID_FROM_FILE call :STOP_ONE !PID_FROM_FILE! "data\app.pid"
)

rem ---------- 2. 按端口 8790 查找占用进程并停止 ----------
for /f "tokens=5" %%P in ('netstat -ano -p tcp ^| findstr /R /C:":%PORT% .*LISTENING"') do (
    call :STOP_ONE %%P "端口 %PORT%"
)

del /q "data\app.pid" >nul 2>nul

rem ---------- 3. 等待端口释放（最多约 5 秒） ----------
set /a WAIT=0
:WAIT_FREE
netstat -ano -p tcp | findstr /R /C:":%PORT% .*LISTENING" >nul 2>nul
if errorlevel 1 goto DONE
set /a WAIT+=1
if %WAIT% GEQ 5 goto STILL_BUSY
ping -n 2 127.0.0.1 >nul
goto WAIT_FREE

:DONE
echo.
if "!FOUND!"=="1" (
    echo [完成] AI 数据分析系统服务已停止，端口 %PORT% 已释放。
) else (
    echo [提示] 未发现运行中的 AI 数据分析系统服务（端口 %PORT% 空闲，无需停止）。
)
exit /b 0

:STILL_BUSY
echo.
echo [警告] 端口 %PORT% 仍被占用（可能不是本系统进程，未强制结束）。
echo        请手动检查：netstat -ano ^| findstr :%PORT%
exit /b 1

rem ---------- 子过程：仅结束命令行匹配 uvicorn/app.main 的进程，避免误杀 ----------
:STOP_ONE
set "TARGET=%~1"
set "SRC=%~2"
if "%TARGET%"=="" goto :eof
if "%TARGET%"=="0" goto :eof
powershell -NoProfile -Command "$p = Get-CimInstance Win32_Process -Filter ('ProcessId=' + %TARGET%) -ErrorAction SilentlyContinue; if ($p -and ($p.CommandLine -match 'uvicorn|app\.main')) { exit 0 } else { exit 1 }" >nul 2>nul
if errorlevel 1 (
    echo [跳过] %SRC% 对应进程 PID %TARGET% 不存在或不是本系统服务，未结束。
    goto :eof
)
echo [停止] 正在结束服务进程（来源：%SRC%，PID：%TARGET%）...
taskkill /PID %TARGET% /T /F >nul 2>nul
if not errorlevel 1 set "FOUND=1"
goto :eof
