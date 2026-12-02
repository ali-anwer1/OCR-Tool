@echo off
set PYTHONIOENCODING=utf-8
cd /d "%~dp0..\.."
set LOG=_review\logs\latest_run_dense
if not exist %LOG% mkdir %LOG%
echo dense2-start %time% >> %LOG%\status.txt
.venv\Scripts\python.exe _review\harnesses\review_checks.py dense > %LOG%\4_dense_pre.txt 2>&1
echo DONE2 %time% >> %LOG%\status.txt
