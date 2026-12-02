@echo off
set PYTHONIOENCODING=utf-8
cd /d "%~dp0..\.."
set L=_review\logs\latest_run_vlm
if not exist %L% mkdir %L%
.venv\Scripts\python.exe _review\harnesses\vlm_probe.py > %L%\vlm.txt 2>&1
echo vlm-done >> %L%\status.txt
