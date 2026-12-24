@echo off
rem Local release build: refreshes desktop\dist from src, then runs npx tauri build
rem inside a proper MSVC environment (fixes linker PATH shadowing in git-bash).
rem
rem `npm run build` also puts the pinned mpv next to the backend in
rem resources\home-media, the same one a release gets (desktop\scripts\mpv.cjs).
rem
rem Local builds are for testing on this PC; release installers come from CI.
call "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"
cd /d C:\ai\repos\home-media\desktop\src-tauri

if not exist resources\home-media\home-media.exe (
  echo WARNING: resources\home-media has no backend - stage the PyInstaller build first.
)

rem tauri.conf.json has no beforeBuildCommand, so without this step a local
rem build silently bundles whatever stale frontend is in desktop\dist.
rem (CI runs the same npm script in its own step.)
pushd ..
call npm run build || (popd & exit /b 1)
popd

npx tauri build %*
