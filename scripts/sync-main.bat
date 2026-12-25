@echo off
rem After a release: puts the dev PC back to "main, and nothing else".
rem
rem   scripts\sync-main.bat            sync, clean up, rebuild main
rem   scripts\sync-main.bat nobuild    sync and clean up only
rem
rem   1. Main checkout (C:\ai\repos\home-media) on main, fast-forwarded to and
rem      equal to origin/main; remote-tracking branches GitHub no longer has
rem      are pruned. Stops if the checkout has uncommitted changes.
rem   2. Local branches whose GitHub branch was deleted are removed, but only
rem      if merged (git branch -d); anything else is listed, not deleted.
rem   3. Stale worktree records are pruned. The reusable test worktree
rem      (C:\ai\repos\home-media-test, see build-test.bat) is kept.
rem   4. Old build logs are cleared.
rem   5. main is rebuilt (tests, PyInstaller, staging, frontend, Tauri) into
rem      desktop\src-tauri\target\release\desktop.exe.
rem
rem Output is shown and saved to %TEMP%\home-media-sync-main.log. It runs from
rem a copy in %TEMP%, because `git pull` can rewrite this file while cmd.exe
rem is still reading it. Close Home Media first if it's going to build.
if not "%~1"=="--from-temp" (
  copy /y "%~f0" "%TEMP%\home-media-sync-main.bat" > nul || (echo ERROR: could not copy this script to %TEMP% & pause & exit /b 1)
  call "%TEMP%\home-media-sync-main.bat" --from-temp %1
  exit /b
)
setlocal
set "MODE=%~2"
set "REPO=C:\ai\repos\home-media"
set "WT=C:\ai\repos\home-media-test"
set "PY=%REPO%\backend\.venv\Scripts\python.exe"
set "LOG=%TEMP%\home-media-sync-main.log"

echo Sync of main started %DATE% %TIME% > "%LOG%"
call :main >> "%LOG%" 2>&1
set "RC=%ERRORLEVEL%"
type "%LOG%"
echo.
if "%RC%"=="0" (echo SYNC OK) else (echo SYNC FAILED - see %LOG%)
pause
exit /b %RC%

:main
if /i not "%MODE%"=="nobuild" (
  rem A running app locks target\release\desktop.exe and holds port 8790.
  netstat -ano | findstr /r /c:"127.0.0.1:8790 .*LISTENING" > nul
  if not errorlevel 1 (
    echo ERROR: something is listening on 127.0.0.1:8790. Close Home Media and any dev backend, then run this again.
    exit /b 1
  )
)

echo === [1/5] Main checkout = origin/main
cd /d "%REPO%" || exit /b 1
set "DIRTY="
for /f "delims=" %%l in ('git status --porcelain --untracked-files=no') do set "DIRTY=1"
if defined DIRTY (
  echo ERROR: %REPO% has uncommitted changes. Commit, stash or discard them first:
  git status --short --untracked-files=no
  exit /b 1
)
git fetch --prune --tags origin || exit /b 1
git checkout main || exit /b 1
git pull --ff-only origin main || exit /b 1
for /f %%h in ('git rev-parse HEAD') do set "HEAD_SHA=%%h"
for /f %%h in ('git rev-parse origin/main') do set "ORIGIN_SHA=%%h"
if not "%HEAD_SHA%"=="%ORIGIN_SHA%" (
  echo ERROR: main is %HEAD_SHA% but origin/main is %ORIGIN_SHA%.
  exit /b 1
)
git log -1 --oneline

echo === [2/5] Local branches whose GitHub branch is gone
for /f "tokens=1,2" %%a in ('git for-each-ref "--format=%%(refname:short) %%(upstream:track)" refs/heads') do (
  if "%%b"=="[gone]" (
    git branch -d %%a || echo   kept %%a: not merged into main. Delete it yourself if you're sure: git branch -D %%a
  )
)
echo Local branches now:
git branch --format="  %%(refname:short)"

echo === [3/5] Worktrees
git worktree prune
git worktree list

echo === [4/5] Old build logs
if exist "%TEMP%\home-media-build-test.log" del /q "%TEMP%\home-media-build-test.log"
echo cleared

if /i "%MODE%"=="nobuild" (
  echo === [5/5] Build skipped ^(nobuild^)
  exit /b 0
)

echo === [5/5] Building main
if not exist "%PY%" (echo ERROR: no venv python at %PY% & exit /b 1)
"%PY%" -m PyInstaller --version > nul 2>&1 || (echo ERROR: PyInstaller is not installed in %REPO%\backend\.venv & exit /b 1)
echo --- backend tests
cd /d "%REPO%\backend" || exit /b 1
rem main's own package versions, the same as in a release. A second and no
rem internet when they are installed already.
"%PY%" -m pip install -q --disable-pip-version-check --no-warn-conflicts --only-binary :all: -r requirements.txt -r requirements-dev.txt || (
  echo ERROR: could not install the Python packages of backend\requirements.txt and requirements-dev.txt, see above.
  echo New versions need internet. If a file is in use, close every program that runs from %REPO%\backend\.venv and try again.
  exit /b 1
)
"%PY%" -m pytest tests -q -p no:cacheprovider || exit /b 1
echo --- PyInstaller backend
if exist dist\home-media rmdir /s /q dist\home-media
"%PY%" -m PyInstaller backend.spec --noconfirm --distpath dist || exit /b 1
echo --- staging backend into resources\home-media
set "RES=%REPO%\desktop\src-tauri\resources\home-media"
if exist "%RES%" rmdir /s /q "%RES%"
xcopy /e /i /q /y "%REPO%\backend\dist\home-media" "%RES%" > nul || exit /b 1
echo --- frontend and the pinned mpv
cd /d "%REPO%\desktop" || exit /b 1
call npm run build || exit /b 1
echo --- Tauri build
call "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat" > nul || exit /b 1
cd /d "%REPO%\desktop\src-tauri" || exit /b 1
rem The Tauri CLI from package-lock.json, the crates from Cargo.lock, as in a
rem release. npm runs only when the lock file changed: it needs internet.
fc /b "%REPO%\desktop\package-lock.json" "%REPO%\desktop\node_modules\installed-lock.json" > nul 2>&1 || (
  call npm ci --prefix "%REPO%\desktop" --ignore-scripts --no-audit --no-fund || exit /b 1
  copy /y "%REPO%\desktop\package-lock.json" "%REPO%\desktop\node_modules\installed-lock.json" > nul
)
call "%REPO%\desktop\node_modules\.bin\tauri.cmd" build -- --locked || exit /b 1
if not exist "%REPO%\desktop\src-tauri\target\release\desktop.exe" exit /b 1
echo.
findstr /c:"\"version\"" "%REPO%\desktop\src-tauri\tauri.conf.json"
echo Built: %REPO%\desktop\src-tauri\target\release\desktop.exe
exit /b 0
