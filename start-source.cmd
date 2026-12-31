@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
if /i "%~1"=="--setup" goto setup
if not exist "backend\.venv\Scripts\python.exe" goto setup
if not exist "backend\.venv\Lib\site-packages\openpyxl" goto setup
if not exist "backend\.venv\Lib\site-packages\pypdf" goto setup
if not exist "backend\.venv\Lib\site-packages\websockets" goto setup
call :web_ready
if not errorlevel 1 goto run

:setup
where.exe uv.exe >nul 2>&1 || goto missing
where.exe node.exe >nul 2>&1 || goto missing
where.exe pnpm.cmd >nul 2>&1 || goto missing
uv.exe sync --locked --directory backend
if errorlevel 1 goto failed
call pnpm.cmd --dir frontend install --frozen-lockfile --ignore-scripts
if errorlevel 1 goto failed
call pnpm.cmd --dir frontend run build
if errorlevel 1 goto failed
call :web_ready
if errorlevel 1 goto failed

:run
set "LANGCHAIN_TRACING=false"
set "LANGCHAIN_TRACING_V2=false"
set "LANGSMITH_TRACING=false"
set "LANGSMITH_TRACING_V2=false"
echo InterviewGo   http://127.0.0.1:8000/   Ctrl+C to stop
cd backend || goto failed
".venv\Scripts\python.exe" -B -E -s -X utf8 -m app
set "result=%errorlevel%"
popd
exit /b %result%

:web_ready
if not exist "frontend\dist\index.html" exit /b 1
if not exist "frontend\dist\d6.txt" exit /b 1
fc.exe /b "frontend\public\workbench.txt" "frontend\dist\workbench.txt" >nul 2>&1 || exit /b 1
fc.exe /b "frontend\public\desktop-pet.txt" "frontend\dist\desktop-pet.txt" >nul 2>&1 || exit /b 1
exit /b 0

:missing
echo Setup requires uv, Node.js and pnpm on PATH. See README.md.
:failed
echo InterviewGo could not prepare the source checkout. Check the message above.
popd
exit /b 1
