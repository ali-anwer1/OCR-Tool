@echo off
set PYTHONIOENCODING=utf-8
cd /d "%~dp0..\.."
set L=_review\logs\latest_run_followup
if not exist %L% mkdir %L%
echo start %time% > %L%\status.txt
.venv\Scripts\python.exe _review\harnesses\followup_probe.py > %L%\probe.txt 2>&1
echo probe-done %time% >> %L%\status.txt
.venv\Scripts\python.exe _review\harnesses\api_checks.py > %L%\api.txt 2>&1
echo api-done %time% >> %L%\status.txt
.venv\Scripts\pytest.exe -q -p no:cacheprovider > %L%\pytest.txt 2>&1
echo pytest-done %time% >> %L%\status.txt
