@echo off
rem Moves the Python packages to newer versions, all at once: writes
rem backend\requirements.txt and requirements-dev.txt anew from the two .in
rem files, with exact versions and checksums. About once per release.
rem
rem   scripts\update-python-packages.bat
rem
rem Run it in a worktree on a branch (it changes the files next to it), commit
rem the two .txt files, and build the branch with build-test.bat, which
rem installs them. It changes nothing in backend\.venv itself.
rem
rem Versions younger than 7 days are left for next time: a hijacked package is
rem usually found and pulled within days.
setlocal
set "PY=C:\ai\repos\home-media\backend\.venv\Scripts\python.exe"
if not exist "%PY%" (echo ERROR: no venv python at %PY% & pause & exit /b 1)
"%PY%" -m uv --version > nul 2>&1 || (
  echo ERROR: uv is not in backend\.venv yet. Build once with build-test.bat, or run in the repo folder:
  echo   "%PY%" -m pip install -r backend\requirements-dev.txt
  pause
  exit /b 1
)
cd /d "%~dp0..\backend" || exit /b 1
set "OPTS=--quiet --universal --python-version 3.14 --generate-hashes --only-binary :all: --exclude-newer P7D --upgrade --custom-compile-command scripts\update-python-packages.bat"
"%PY%" -m uv pip compile %OPTS% requirements.in -o requirements.txt || goto failed
"%PY%" -m uv pip compile %OPTS% -c requirements.txt requirements-dev.in -o requirements-dev.txt || goto failed
echo What changed (nothing below: all up to date):
git --no-pager diff -U0 -- requirements.txt requirements-dev.txt | findstr /r "^[-+][a-z].*=="
echo.
echo Done. Commit both files on a branch and build it.
pause
exit /b 0

:failed
echo ERROR: could not work out the new versions, see above. Undo with: git checkout -- backend/requirements.txt backend/requirements-dev.txt
pause
exit /b 1
