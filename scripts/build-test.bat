@echo off
rem Test build of a pushed branch, for trying a change on the dev PC before
rem opening a PR (see AGENTS.md, "Testing before a PR").
rem
rem   scripts\build-test.bat <branch>      e.g. scripts\build-test.bat fix/foo
rem
rem Builds in a separate worktree, C:\ai\repos\home-media-test, so the main
rem checkout and its build are untouched. The worktree is kept and reused so
rem Rust doesn't recompile everything each time; the first build there takes
rem longer. Steps: fetch the branch, backend tests, browser tests, PyInstaller,
rem stage backend, frontend build + pinned mpv, Tauri build. Output is shown and saved to
rem %TEMP%\home-media-build-test.log.
rem
rem Result: C:\ai\repos\home-media-test\desktop\src-tauri\target\release\desktop.exe
rem Close Home Media (and any dev backend on port 8790) first.
rem
rem Unchanged parts are skipped (v0.4.0). When backend\ is the same as the
rem backend staged by an earlier build here, its tests, PyInstaller and
rem staging are skipped. When desktop\src and desktop\tests are the same as
rem at the last passing browser test run, the browser tests are skipped.
rem Each step prints the time it started, so the log shows where a build
rem spends it. FORCE=1 runs every step.
setlocal
set "REPO=C:\ai\repos\home-media"
set "WT=C:\ai\repos\home-media-test"
set "BRANCH=%~1"
if "%BRANCH%"=="" (
  echo Usage: build-test.bat ^<branch^>   e.g. build-test.bat fix/foo
  pause
  exit /b 1
)
rem This file must not run from inside %WT%: step 1 checks a new commit out
rem there, which replaces this file while cmd is still reading it (cmd reads a
rem batch file a piece at a time), so it carries on mid-line in the new
rem version - it once opened the log in Notepad and printed BUILD OK without
rem building anything.
for %%d in ("%~dp0..") do set "SELF_ROOT=%%~fd"
if /i "%SELF_ROOT%"=="%WT%" (
  echo ERROR: run this from the main checkout, not from the test worktree:
  echo   %REPO%\scripts\build-test.bat %BRANCH%
  pause
  exit /b 1
)
set "PY=%REPO%\backend\.venv\Scripts\python.exe"
set "LOG=%TEMP%\home-media-build-test.log"
set "LAST_BACKEND_FILE=%TEMP%\home-media-build-test.backend"
set "LAST_FRONTEND_FILE=%TEMP%\home-media-build-test.frontend"

echo Build of %BRANCH% started %DATE% %TIME% > "%LOG%"
call :main >> "%LOG%" 2>&1
set "RC=%ERRORLEVEL%"
type "%LOG%"
echo.
if "%RC%"=="0" (echo BUILD OK) else (echo BUILD FAILED - see %LOG%)
pause
exit /b %RC%

:main
rem desktop.exe reuses any backend already on port 8790, which would hide the
rem new backend. Stop here if one is running.
netstat -ano | findstr /r /c:"127.0.0.1:8790 .*LISTENING" > nul
if not errorlevel 1 (
  echo ERROR: something is listening on 127.0.0.1:8790. Close Home Media and any dev backend, then run this again.
  exit /b 1
)
if not exist "%PY%" (echo ERROR: no venv python at %PY% & exit /b 1)
"%PY%" -m PyInstaller --version > nul 2>&1 || (echo ERROR: PyInstaller is not installed in %REPO%\backend\.venv & exit /b 1)

echo === [1/7] Fetching %BRANCH%
cd /d "%REPO%" || exit /b 1
git fetch origin %BRANCH% || exit /b 1
if exist "%WT%\.git" (
  cd /d "%WT%" || exit /b 1
  git checkout --detach origin/%BRANCH% || exit /b 1
) else (
  git worktree add --detach "%WT%" origin/%BRANCH% || exit /b 1
)
cd /d "%WT%" || exit /b 1
git log -1 --oneline

rem What changed since the last successful build here (git tree hashes).
for /f %%h in ('git rev-parse HEAD:backend') do set "BACKEND_TREE=%%h"
for /f %%h in ('git rev-parse HEAD:desktop/src') do set "SRC_TREE=%%h"
for /f %%h in ('git rev-parse HEAD:desktop/tests') do set "TESTS_TREE=%%h"
set "FRONTEND_TREE=%SRC_TREE%-%TESTS_TREE%"
set "LAST_BACKEND="
set "LAST_FRONTEND="
if exist "%LAST_BACKEND_FILE%" set /p LAST_BACKEND=<"%LAST_BACKEND_FILE%"
if exist "%LAST_FRONTEND_FILE%" set /p LAST_FRONTEND=<"%LAST_FRONTEND_FILE%"
set "RES=%WT%\desktop\src-tauri\resources\home-media"
set "BACKEND_SAME=0"
if not "%FORCE%"=="1" if "%BACKEND_TREE%"=="%LAST_BACKEND%" if exist "%RES%\home-media.exe" set "BACKEND_SAME=1"
set "FRONTEND_SAME=0"
if not "%FORCE%"=="1" if "%FRONTEND_TREE%"=="%LAST_FRONTEND%" set "FRONTEND_SAME=1"

echo === [2/7] Backend tests (%TIME%)
if "%BACKEND_SAME%"=="1" (
  echo SKIPPED: backend\ is the same as the staged one; its tests passed then.
) else (
  cd /d "%WT%\backend" || exit /b 1
  rem The branch's own package versions, the same as in a release. A second and
  rem no internet when they are installed already.
  "%PY%" -m pip install -q --disable-pip-version-check --no-warn-conflicts --only-binary :all: -r requirements.txt -r requirements-dev.txt || (
    echo ERROR: could not install the Python packages of backend\requirements.txt and requirements-dev.txt, see above.
    echo New versions need internet. If a file is in use, close every program that runs from %REPO%\backend\.venv and try again.
    exit /b 1
  )
  "%PY%" -m pytest tests -q -p no:cacheprovider || exit /b 1
)

echo === [3/7] Browser tests, desktop\tests\run_all.py (%TIME%)
if "%SKIP_BROWSER_TESTS%"=="1" (
  echo SKIPPED: SKIP_BROWSER_TESTS=1 is set.
) else if "%FRONTEND_SAME%"=="1" (
  echo SKIPPED: desktop\src and desktop\tests unchanged since they last passed.
) else (
  "%PY%" -c "import playwright" > nul 2>&1 || (
    echo ERROR: Playwright is not installed in %REPO%\backend\.venv. Install it once:
    echo   "%PY%" -m pip install -r "%WT%\backend\requirements-dev.txt"
    echo Or set SKIP_BROWSER_TESTS=1 to build without the browser tests.
    exit /b 1
  )
  rem Each Playwright version wants its own Chromium. Does nothing, offline too,
  rem when it is there.
  "%PY%" -m playwright install --only-shell chromium || (
    echo ERROR: could not download the browser for the browser tests, see above. It needs internet once per Playwright version.
    echo Or set SKIP_BROWSER_TESTS=1 to build without the browser tests.
    exit /b 1
  )
  "%PY%" "%WT%\desktop\tests\run_all.py" || exit /b 1
  > "%LAST_FRONTEND_FILE%" echo %FRONTEND_TREE%
)

echo === [4/7] PyInstaller backend (%TIME%)
if "%BACKEND_SAME%"=="1" (
  echo SKIPPED: backend\ unchanged; the staged backend is reused.
) else (
  rem Forget the staged backend until the new one is staged.
  if exist "%LAST_BACKEND_FILE%" del "%LAST_BACKEND_FILE%"
  cd /d "%WT%\backend" || exit /b 1
  if exist dist\home-media rmdir /s /q dist\home-media
  "%PY%" -m PyInstaller backend.spec --noconfirm --distpath dist || exit /b 1
)

echo === [5/7] Staging backend into resources\home-media (%TIME%)
if "%BACKEND_SAME%"=="1" (
  echo SKIPPED: already staged.
) else (
  if exist "%RES%" rmdir /s /q "%RES%"
  xcopy /e /i /q /y "%WT%\backend\dist\home-media" "%RES%" > nul || exit /b 1
  rem The backend in resources\ is now this tree's, and its tests passed.
  > "%LAST_BACKEND_FILE%" echo %BACKEND_TREE%
)

echo === [6/7] Frontend, src -^> dist, and the pinned mpv (%TIME%)
cd /d "%WT%\desktop" || exit /b 1
call npm run build || exit /b 1

echo === [7/7] Tauri build, the first in a new worktree compiles all Rust crates (%TIME%)
call "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat" > nul || exit /b 1
cd /d "%WT%\desktop\src-tauri" || exit /b 1
rem The Tauri CLI from package-lock.json, the crates from Cargo.lock, as in a
rem release. npm runs only when the lock file changed: it needs internet.
fc /b "%WT%\desktop\package-lock.json" "%WT%\desktop\node_modules\installed-lock.json" > nul 2>&1 || (
  call npm ci --prefix "%WT%\desktop" --ignore-scripts --no-audit --no-fund || exit /b 1
  copy /y "%WT%\desktop\package-lock.json" "%WT%\desktop\node_modules\installed-lock.json" > nul
)
call "%WT%\desktop\node_modules\.bin\tauri.cmd" build -- --locked || exit /b 1
if not exist "%WT%\desktop\src-tauri\target\release\desktop.exe" exit /b 1
echo.
echo Built: %WT%\desktop\src-tauri\target\release\desktop.exe (%TIME%)
exit /b 0
