@echo off
rem Night Watch: 500 complex + 1000 edge cases over HTTP with the LLMs deciding every rule (Groq).
rem Runs the api on port 8001 so it can run beside the full stack. Log: local_llm_edge.log
setlocal
cd /d "%~dp0"
set "LOG=%~dp0local_run_llm_edge.log"
echo === Night Watch LLM edge run %date% %time% > "%LOG%"
docker info >nul 2>&1 || (echo Docker engine not running >> "%LOG%" & goto end)
if not exist secrets\groq.env (echo ERROR: secrets\groq.env missing >> "%LOG%" & goto end)
echo Building the api image...
echo STEP build >> "%LOG%"
docker build -t nightwatch:llm . >> "%LOG%" 2>&1 || goto fail
docker rm -f nightwatch-llm >nul 2>&1
echo STEP run >> "%LOG%"
docker run -d --name nightwatch-llm -p 8001:8000 --env-file secrets\groq.env -e NW_FALLBACK=0 nightwatch:llm >> "%LOG%" 2>&1 || goto fail
for /l %%i in (1,1,30) do (
  docker exec nightwatch-llm python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)" >nul 2>&1 && goto up
  timeout /t 1 /nobreak >nul
)
goto fail
:up
echo Running 500 complex edge cases with Groq translating every rule...
echo STEP edge_http_llm_complex >> "%LOG%"
docker exec nightwatch-llm python tools/edge_runner.py fixtures/edge_suite_complex_500.json --url http://127.0.0.1:8000 --parallel 6 --show 40 --report /tmp/complex.json >> "%LOG%" 2>&1
docker cp nightwatch-llm:/tmp/complex.json local_run_complex_report.json >nul 2>&1
echo Running 1000 edge cases with Groq translating every rule...
echo STEP edge_http_llm >> "%LOG%"
docker exec nightwatch-llm python tools/edge_runner.py fixtures/edge_suite_1000.json --url http://127.0.0.1:8000 --parallel 6 --show 30 --report /tmp/edge.json >> "%LOG%" 2>&1
docker cp nightwatch-llm:/tmp/edge.json local_run_edge_report.json >nul 2>&1
docker cp nightwatch-llm:/data/audit/translations.jsonl local_run_translations.jsonl >nul 2>&1
echo STEP sources >> "%LOG%"
docker exec nightwatch-llm python tools/qwen_status.py >> "%LOG%" 2>&1
echo STEP done >> "%LOG%"
echo Done - see local_run_llm_edge.log
goto end
:fail
echo STEP FAILED >> "%LOG%"
docker logs nightwatch-llm >> "%LOG%" 2>&1
echo FAILED - see local_run_llm_edge.log
:end
echo.
pause
