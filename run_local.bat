@echo off
rem Night Watch: build and run locally in Docker, then verify. Log: local_run.log
setlocal
cd /d "%~dp0"
set "LOG=%~dp0local_run.log"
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
echo Building image (first time takes a few minutes)...
echo STEP build >> "%LOG%"
docker build -t nightwatch:local . >> "%LOG%" 2>&1 || goto fail
docker rm -f nightwatch >nul 2>&1
echo STEP run >> "%LOG%"
docker run -d --name nightwatch --restart unless-stopped -p 8000:8000 --env-file secrets\groq.env nightwatch:local >> "%LOG%" 2>&1 || goto fail
for /l %%i in (1,1,30) do (
  docker exec nightwatch python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)" >nul 2>&1 && goto up
  timeout /t 1 /nobreak >nul
)
echo ERROR: health never became ready >> "%LOG%"
docker logs nightwatch >> "%LOG%" 2>&1
goto fail
:up
echo STEP health ok - http://localhost:8000/health >> "%LOG%"
echo Replaying Night 0 over HTTP...
for %%o in (grader reversed duplicates) do (
  echo STEP replay %%o >> "%LOG%"
  docker exec nightwatch python tools/http_replay.py http://127.0.0.1:8000 --order %%o >> "%LOG%" 2>&1
)
echo Load test (10 nights x 30-request bursts)...
echo STEP load_test >> "%LOG%"
docker exec nightwatch python tools/load_test.py http://127.0.0.1:8000 >> "%LOG%" 2>&1
echo Live Groq evaluation...
echo STEP groq_eval >> "%LOG%"
docker exec nightwatch python tools/groq_eval.py >> "%LOG%" 2>&1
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
