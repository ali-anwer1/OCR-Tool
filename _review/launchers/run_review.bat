@echo off
setlocal
set PYTHONIOENCODING=utf-8
cd /d "%~dp0..\.."
set PY=.venv\Scripts\python.exe
set LOG=_review\logs\latest_run_review
if not exist %LOG% mkdir %LOG%
echo START %date% %time% > %LOG%\status.txt
echo --- ollama --- > %LOG%\0_env.txt
curl -s http://127.0.0.1:11434/api/tags >> %LOG%\0_env.txt 2>&1
echo. >> %LOG%\0_env.txt
%PY% --version >> %LOG%\0_env.txt 2>&1
echo quick-start %time% >> %LOG%\status.txt
%PY% _review\harnesses\review_checks.py quick > %LOG%\1_quick.txt 2>&1
echo pytest-start %time% >> %LOG%\status.txt
.venv\Scripts\pytest.exe -v -s -p no:cacheprovider > %LOG%\2_pytest.txt 2>&1
echo dense-start %time% >> %LOG%\status.txt
%PY% _review\harnesses\review_checks.py dense > %LOG%\3_dense.txt 2>&1
echo DONE %time% >> %LOG%\status.txt
