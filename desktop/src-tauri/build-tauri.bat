@echo off
rem Local release build: runs npx tauri build inside a proper MSVC environment
rem (fixes linker PATH shadowing in git-bash).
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

npx tauri build %*
