@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo OCR Plus isn't installed on this PC yet - see docs\getting-started.md ^(one-time setup^)
    pause
    exit /b 1
)

set "UI_CODE=000"
for /f %%c in ('curl.exe -s -o nul -w "%%{http_code}" http://127.0.0.1:8765/api/health 2^>nul') do set "UI_CODE=%%c"
if "%UI_CODE%"=="200" (
    start "" "http://127.0.0.1:8765"
    exit /b 0
)

set "OLLAMA_CODE=000"
for /f %%c in ('curl.exe -s -o nul -w "%%{http_code}" http://127.0.0.1:11434/api/tags 2^>nul') do set "OLLAMA_CODE=%%c"
if not "%OLLAMA_CODE%"=="200" (
    echo Ollama isn't running. You can still extract text, but templates ^(compliance matrix, invoice, etc.^) won't work.
    echo Start Ollama from the Start menu, then refresh the page.
    echo.
)

echo OCR Plus is running at http://127.0.0.1:8765 - keep this window open; close it to stop.
".venv\Scripts\python.exe" -m ocrtool ui --port 8765 --runs-dir runs
if errorlevel 1 (
    echo.
    echo OCR Plus stopped with an error. See docs\troubleshooting.md for help.
    pause
    exit /b 1
)
