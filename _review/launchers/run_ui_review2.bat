@echo off
set PYTHONIOENCODING=utf-8
cd /d "%~dp0..\.."
set L=_review\logs\latest_run_ui_review2
if not exist %L% mkdir %L%
echo start %time% > %L%\status.txt
.venv\Scripts\python.exe _review\harnesses\api_checks.py > %L%\api.txt 2>&1
echo api-done %time% >> %L%\status.txt
start "ocrtool-ui-retest" /min cmd /c ".venv\Scripts\python.exe -m ocrtool ui --no-browser --port 8766 --runs-dir _review\scratch\api_checks > %L%\server.txt 2>&1"
echo server-started %time% >> %L%\status.txt
.venv\Scripts\pytest.exe -q -p no:cacheprovider > %L%\pytest.txt 2>&1
echo pytest-done %time% >> %L%\status.txt
