@echo off
rem Sets PY for the caller. The caller must already be in the repository root.
rem No setlocal: PY has to survive this call.
rem CUBERA_PYTHON, when set, is an absolute path to an interpreter.
if defined CUBERA_PYTHON (
  set "PY=%CUBERA_PYTHON%"
  goto :eof
)
if exist ".venv\Scripts\python.exe" (
  set "PY=%CD%\.venv\Scripts\python.exe"
  goto :eof
)
set "PY=python"
