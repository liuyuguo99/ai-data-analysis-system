@echo off
setlocal EnableExtensions
chcp 936 >nul
cd /d "%~dp0"
title AI 数据分析系统 - 一键启动

set "PORT=8790"
set "URL=http://127.0.0.1:%PORT%"
set "PYEXE=.venv\Scripts\python.exe"
set "NO_BROWSER=0"
if /i "%~1"=="--no-browser" set "NO_BROWSER=1"
if /i "%AI_NO_BROWSER%"=="1" set "NO_BROWSER=1"

echo ============================================================
echo                   AI 数据分析系统 - 一键启动
echo ============================================================
echo.

rem ---------- 1. 已在运行则直接打开页面（避免双开） ----------
powershell -NoProfile -Command "try { $r = Invoke-RestMethod -Uri '%URL%/api/healthz' -TimeoutSec 2; if ($r.status -eq 'ok') { exit 0 } else { exit 1 } } catch { exit 1 }" >nul 2>nul
if not errorlevel 1 (
    echo [提示] 检测到服务已在运行（%URL%），无需重复启动。
    if "%NO_BROWSER%"=="0" (
        echo [打开] 正在打开浏览器：%URL%
        start "" "%URL%"
    ) else (
        echo [提示] 已按 --no-browser 跳过自动打开浏览器。
    )
    exit /b 0
)

rem ---------- 2. 端口占用检查 ----------
if not exist "data\reports" mkdir "data\reports"
powershell -NoProfile -Command "if (Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue) { Write-Output 1 } else { Write-Output 0 }" > "data\reports\port_busy.txt"
set /p PORT_BUSY=<"data\reports\port_busy.txt"
del /q "data\reports\port_busy.txt" >nul 2>nul
if "%PORT_BUSY%"=="1" (
    echo [错误] 端口 %PORT% 已被其他程序占用，无法启动。
    echo        请先关闭占用 %PORT% 端口的程序（可运行 stop.bat 尝试停止本系统旧进程），然后重新运行 start.bat。
    exit /b 1
)

rem ---------- 3. 检查 Python 虚拟环境与依赖 ----------
if not exist "%PYEXE%" (
    echo [错误] 未找到 Python 虚拟环境：%PYEXE%
    echo        请先在项目根目录依次执行：
    echo          python -m venv .venv
    echo          .venv\Scripts\python.exe -m pip install -r backend\requirements.txt
    exit /b 1
)
"%PYEXE%" -c "import fastapi, uvicorn, duckdb, sqlglot, openpyxl" >nul 2>nul
if errorlevel 1 (
    echo [错误] 后端依赖不完整，请执行：
    echo          .venv\Scripts\python.exe -m pip install -r backend\requirements.txt
    exit /b 1
)

rem ---------- 4. 检查演示库 ----------
if not exist "data\demo.duckdb" (
    echo [初始化] 未找到演示库 data\demo.duckdb，正在生成政务合成演示数据...
    "%PYEXE%" scripts\gen_demo_data.py
    if errorlevel 1 (
        echo [错误] 演示库生成失败，请检查上方报错信息。
        exit /b 1
    )
)

rem ---------- 5. 检查 / 构建前端 ----------
powershell -NoProfile -Command "$d = 'frontend\dist\index.html'; if (-not (Test-Path $d)) { exit 0 }; $t = (Get-Item $d).LastWriteTimeUtc; $src = @('frontend\src','frontend\index.html','frontend\package.json','frontend\vite.config.ts'); $newest = Get-ChildItem $src -Recurse -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1; if ($newest -and $newest.LastWriteTimeUtc -gt $t) { exit 0 } else { exit 1 }"
if %errorlevel%==0 (
    echo [构建] 前端构建产物缺失或源码有更新，正在构建前端（约需 10~30 秒）...
    where npm >nul 2>nul
    if errorlevel 1 (
        echo [错误] 未找到 npm，请安装 Node.js 18+ 后重试；或先手动在 frontend 目录执行 npm run build。
        exit /b 1
    )
    pushd "frontend"
    if not exist "node_modules" (
        echo [安装] 未找到 frontend\node_modules，正在安装前端依赖...
        call npm install --no-audit --no-fund
        if errorlevel 1 (
            popd
            echo [错误] 前端依赖安装失败，请检查网络或改用镜像源（npm config set registry https://registry.npmmirror.com）。
            exit /b 1
        )
    )
    call npm run build
    if errorlevel 1 (
        popd
        echo [错误] 前端构建失败，请查看上方报错信息。
        exit /b 1
    )
    popd
    echo [构建] 前端构建完成。
) else (
    echo [检查] 前端构建产物是最新的，跳过构建。
)

rem ---------- 6. 后台启动后端服务（127.0.0.1:8790） ----------
if exist "data\reports\server.out.log" del /q "data\reports\server.out.log" >nul 2>nul
if exist "data\reports\server.err.log" del /q "data\reports\server.err.log" >nul 2>nul
echo [启动] 正在后台启动后端服务（127.0.0.1:%PORT%，日志：data\reports\server.*.log）...
powershell -NoProfile -Command "$p = Start-Process -FilePath '%PYEXE%' -ArgumentList '-m','uvicorn','app.main:app','--host','127.0.0.1','--port','%PORT%','--app-dir','backend' -WorkingDirectory (Get-Location).Path -WindowStyle Hidden -RedirectStandardOutput 'data\reports\server.out.log' -RedirectStandardError 'data\reports\server.err.log' -PassThru; Write-Output $p.Id" > "data\reports\launch_pid.txt"
set /p LAUNCH_PID=<"data\reports\launch_pid.txt"
del /q "data\reports\launch_pid.txt" >nul 2>nul

rem ---------- 7. 等待 /api/healthz 就绪 ----------
set /a RETRIES=0
:WAIT_LOOP
powershell -NoProfile -Command "try { $r = Invoke-RestMethod -Uri '%URL%/api/healthz' -TimeoutSec 2; if ($r.status -eq 'ok') { exit 0 } else { exit 1 } } catch { exit 1 }" >nul 2>nul
if not errorlevel 1 goto READY
set /a RETRIES+=1
if %RETRIES% GEQ 40 goto START_FAILED
ping -n 2 127.0.0.1 >nul
goto WAIT_LOOP

:START_FAILED
echo [错误] 服务在约 40 秒内未能就绪（%URL%/api/healthz 未返回 ok）。
if not "%LAUNCH_PID%"=="" taskkill /PID %LAUNCH_PID% /T /F >nul 2>nul
if exist "data\reports\server.err.log" (
    echo ---------- 最近错误日志 ----------
    powershell -NoProfile -Command "Get-Content 'data\reports\server.err.log' -Tail 20 -ErrorAction SilentlyContinue"
)
exit /b 1

:READY
rem 记录 8790 监听进程 PID（取不到则退回启动器 PID）
powershell -NoProfile -Command "$c = Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1; if ($c) { Write-Output $c.OwningProcess }" > "data\reports\listen_pid.txt"
set /p LISTEN_PID=<"data\reports\listen_pid.txt"
del /q "data\reports\listen_pid.txt" >nul 2>nul
if "%LISTEN_PID%"=="" set "LISTEN_PID=%LAUNCH_PID%"
> "data\app.pid" echo %LISTEN_PID%
echo.
echo ============================================================
echo  启动成功！
echo  访问地址：%URL%
echo  服务 PID：%LISTEN_PID%（记录在 data\app.pid）
echo  演示数据：内置政务合成演示库（data\demo.duckdb），设置页默认不接模型（provider=none）
echo  停止服务：双击 stop.bat 或运行 stop.bat
echo ============================================================
if "%NO_BROWSER%"=="0" (
    echo [打开] 正在打开浏览器：%URL%
    start "" "%URL%"
) else (
    echo [提示] 已按 --no-browser 跳过自动打开浏览器。
)
exit /b 0
