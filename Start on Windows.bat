@echo off
rem Installs everything the first time, then starts the agent. Safe to run again.
setlocal
cd /d "%~dp0"
title Internship agent
set "URL=http://127.0.0.1:8484"
set "PYTHONUTF8=1"
rem Kept outside this folder, so replacing the folder with a newer version loses nothing.
if not defined INTERNAGENT_DATA_DIR set "INTERNAGENT_DATA_DIR=%USERPROFILE%\InternshipAgentData"
if not defined INTERNAGENT_DEFAULT_AI_MODEL set "INTERNAGENT_DEFAULT_AI_MODEL=qwen3:4b"

rem Opened inside the ZIP, Windows copies out this file alone.
if exist pyproject.toml goto unzipped
set "WHY=Please unzip first: right-click the ZIP file, choose Extract All, then open this file in the new folder."
goto failed
:unzipped

curl.exe -fs -o NUL --max-time 2 "%URL%"
if not errorlevel 1 (
  echo The agent is already running.
  start "" "%URL%"
  exit /b 0
)

set "PYTHON="
py -3 -c "import sys; sys.exit(sys.version_info < (3, 11))" >NUL 2>&1
if not errorlevel 1 set "PYTHON=py -3"
if defined PYTHON goto python_ok
python -c "import sys; sys.exit(sys.version_info < (3, 11))" >NUL 2>&1
if not errorlevel 1 set "PYTHON=python"
if defined PYTHON goto python_ok
set "WHY=Please install Python from https://www.python.org/downloads/ (tick 'Add python.exe to PATH'), then open this file again."
goto failed
:python_ok

where ollama >NUL 2>&1
if errorlevel 1 (
  set "WHY=Please install Ollama from https://ollama.com/download, then open this file again."
  goto failed
)

fc /b pyproject.toml .venv\installed.toml >NUL 2>&1
if errorlevel 1 goto install
rem This fails after the folder was moved or renamed. Installing again repairs it.
.venv\Scripts\python.exe -c "import internagent, playwright" >NUL 2>&1
if not errorlevel 1 goto installed
:install
echo Installing. This happens once and takes a few minutes.
set "WHY=The installation failed. Check the internet connection and try again."
%PYTHON% -m venv .venv
if errorlevel 1 goto failed
.venv\Scripts\python.exe -m pip install --quiet --disable-pip-version-check -e ".[claude]"
if errorlevel 1 goto failed
.venv\Scripts\python.exe -m playwright install chromium
if errorlevel 1 goto failed
copy /y pyproject.toml .venv\installed.toml >NUL
:installed

ollama list >NUL 2>&1
if not errorlevel 1 goto ollama_ok
start "Ollama" /min ollama serve
ping -n 8 127.0.0.1 >NUL
ollama list >NUL 2>&1
if not errorlevel 1 goto ollama_ok
set "WHY=Ollama is not running. Open the Ollama app, then open this file again."
goto failed
:ollama_ok

ollama show %INTERNAGENT_DEFAULT_AI_MODEL% >NUL 2>&1
if not errorlevel 1 goto model_ok
echo Downloading the AI model (about 2.5 GB, once).
ollama pull %INTERNAGENT_DEFAULT_AI_MODEL%
if not errorlevel 1 goto model_ok
set "WHY=The AI model could not be downloaded. Try again."
goto failed
:model_ok

if not exist "%INTERNAGENT_DATA_DIR%" mkdir "%INTERNAGENT_DATA_DIR%"
echo.
echo   Address:      %URL%
echo   Login token:
.venv\Scripts\python.exe -m internagent.cli token
echo.
echo   Your data is in: %INTERNAGENT_DATA_DIR%
echo   Keep this window open. Close it to stop the agent.
echo.
start "" /min cmd /c "for /l %%i in (1,1,60) do (curl.exe -fs -o NUL --max-time 2 %URL% && (start %URL% & exit) || ping -n 2 127.0.0.1 >NUL)"
.venv\Scripts\python.exe -m internagent.cli serve
set "WHY=The agent has stopped."
:failed
echo.
echo %WHY%
echo.
pause
exit /b 1
