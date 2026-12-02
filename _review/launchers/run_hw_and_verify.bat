@echo off
set PYTHONIOENCODING=utf-8
cd /d "%~dp0..\.."
set L=_review\logs\latest_run_hw_and_verify
if not exist %L% mkdir %L%
echo start %time% > %L%\status.txt
.venv\Scripts\python.exe _review\harnesses\hw_probe.py > %L%\hw.txt 2>&1
echo hw-done %time% >> %L%\status.txt
(echo === --help === & .venv\Scripts\python.exe -m ocrtool --help & for %%c in (extract batch requirements template ui) do (echo === %%c --help === & .venv\Scripts\python.exe -m ocrtool %%c --help)) > %L%\help_after.txt 2>&1
.venv\Scripts\python.exe -m ocrtool extract samples\synthetic_spec_digital.pdf --out _review\scratch\extract_digital_after > %L%\extract_after.txt 2>&1
echo extract-done %time% >> %L%\status.txt
.venv\Scripts\pytest.exe -q -p no:cacheprovider > %L%\pytest.txt 2>&1
echo pytest-done %time% >> %L%\status.txt
