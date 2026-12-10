@echo off
rem Night Watch: full local stack in Docker (api + ollama/Qwen) and the complete test matrix.
rem Results: local_run.log
setlocal
cd /d "%~dp0"
set "LOG=%~dp0local_run.log"
set "DC=docker compose -f compose.local.yaml"
echo === Night Watch local run %date% %time% > "%LOG%"
echo Waiting for the Docker engine...
for /l %%i in (1,1,90) do (
  docker info >nul 2>&1 && goto engine_up
  timeout /t 2 /nobreak >nul
)
echo ERROR: Docker engine not running >> "%LOG%"
echo Docker engine not running. Start Docker Desktop and run this again.
goto end
:engine_up
echo STEP engine ok >> "%LOG%"
if not exist secrets mkdir secrets
if not exist secrets\groq.env type nul > secrets\groq.env
docker rm -f nightwatch >nul 2>&1
echo Building and starting api + ollama (first time pulls images and the Qwen model)...
echo STEP compose up >> "%LOG%"
%DC% up -d --build >> "%LOG%" 2>&1 || goto fail
for /l %%i in (1,1,60) do (
  %DC% exec -T api python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)" >nul 2>&1 && goto up
  timeout /t 1 /nobreak >nul
)
echo ERROR: health never became ready >> "%LOG%"
%DC% logs api >> "%LOG%" 2>&1
goto fail
:up
echo STEP health ok - http://localhost:8000/health >> "%LOG%"
echo [1/7] Night 0 over HTTP in three orders...
for %%o in (grader reversed duplicates) do (
  echo STEP replay %%o >> "%LOG%"
  %DC% exec -T api python tools/http_replay.py http://127.0.0.1:8000 --order %%o >> "%LOG%" 2>&1
)
echo [2/7] Load test...
echo STEP load_test >> "%LOG%"
%DC% exec -T api python tools/load_test.py http://127.0.0.1:8000 >> "%LOG%" 2>&1
echo [3/7] Edge suite, 1000 cases, NO LLM (engine, ledger, ordering)...
echo STEP edge_no_llm >> "%LOG%"
%DC% exec -T api python tools/edge_runner.py fixtures/edge_suite_1000.json --compiler nokey --show 15 >> "%LOG%" 2>&1
echo [4/7] Edge suite, 1000 cases over HTTP, production path (Groq + checks + fallback)...
echo STEP edge_http_production >> "%LOG%"
%DC% exec -T api python tools/edge_runner.py fixtures/edge_suite_1000.json --url http://127.0.0.1:8000 --parallel 8 --show 15 >> "%LOG%" 2>&1
echo [5/7] Groq alone, then Qwen alone, vs reference on every suite rule text...
echo STEP groq_vs_reference >> "%LOG%"
%DC% exec -T api python tools/groq_vs_reference.py fixtures/edge_suite_1000.json --concurrency 4 --model groq >> "%LOG%" 2>&1
echo STEP qwen_vs_reference >> "%LOG%"
%DC% exec -T api python tools/groq_vs_reference.py fixtures/edge_suite_1000.json --concurrency 2 --model qwen >> "%LOG%" 2>&1
echo [6/7] Live Groq evaluation (14 desk-style rules + Night 0)...
echo STEP groq_eval >> "%LOG%"
%DC% exec -T api python tools/groq_eval.py >> "%LOG%" 2>&1
echo [7/7] Local Qwen auditor status...
echo STEP qwen >> "%LOG%"
%DC% ps -a >> "%LOG%" 2>&1
%DC% exec -T api python tools/qwen_status.py >> "%LOG%" 2>&1
echo STEP done >> "%LOG%"
echo.
echo Done. Night Watch is running at http://localhost:8000  (log: local_run.log)
goto end
:fail
echo STEP FAILED >> "%LOG%"
echo FAILED - see local_run.log
:end
echo.
pause
