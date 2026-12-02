@echo off
rem Local release build: refreshes desktop\dist from src, then runs npx tauri build
rem inside a proper MSVC environment (fixes linker PATH shadowing in git-bash).
rem
rem Before building, makes sure mpv.exe is bundled next to the backend in
rem resources\home-media (the packaged backend looks for it there). Source:
rem %MPV_SOURCE% if set, else C:\ai\mpv\mpv.exe. CI bundles a pinned mpv
rem build instead (see .github/workflows/release.yml).
rem
rem Local builds are for testing on this PC; release installers come from CI.
call "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"
cd /d C:\ai\repos\home-media\desktop\src-tauri

if "%MPV_SOURCE%"=="" set "MPV_SOURCE=C:\ai\mpv\mpv.exe"
if not exist resources\home-media\home-media.exe (
  echo WARNING: resources\home-media has no backend - stage the PyInstaller build first.
)
if exist "%MPV_SOURCE%" (
  copy /y "%MPV_SOURCE%" resources\home-media\mpv.exe > nul
  echo Bundled mpv from %MPV_SOURCE%
) else (
  echo WARNING: %MPV_SOURCE% not found - this build will have no bundled mpv.
)

rem tauri.conf.json has no beforeBuildCommand, so without this step a local
rem build silently bundles whatever stale frontend is in desktop\dist.
rem (CI runs the same npm script in its own step.)
pushd ..
call npm run build
popd

npx tauri build %*
