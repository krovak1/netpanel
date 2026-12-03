@echo off
setlocal EnableExtensions
rem ===========================================================
rem  NetPanel - publikace na GitHub jednim souborem
rem  Vytvori repozitar krovak1/netpanel, nahraje kod a vytvori
rem  tag, podle ktereho GitHub Actions sestavi DEB/RPM/Arch
rem  balicky a prilozi je k Release.
rem  Potrebuje: Git a GitHub CLI (gh).
rem ===========================================================
set OWNER=krovak1
set REPO=netpanel
set /p VER=<VERSION
set TAG=v%VER%
cd /d "%~dp0"

where git >nul 2>nul || (echo Chybi Git: https://git-scm.com/download/win & pause & exit /b 1)
where gh  >nul 2>nul || (echo Chybi GitHub CLI: https://cli.github.com  - nebo: winget install GitHub.cli & pause & exit /b 1)

gh auth status >nul 2>nul || (echo Prihlas se na GitHub... & gh auth login || (pause & exit /b 1))

if not exist .git (
  git init -b main || (pause & exit /b 1)
)
git add -A
git diff --cached --quiet || git commit -m "NetPanel %VER%"

gh repo view %OWNER%/%REPO% >nul 2>nul
if errorlevel 1 (
  echo Vytvarim repozitar %OWNER%/%REPO% ...
  gh repo create %OWNER%/%REPO% --public --source=. --remote=origin --description "Ovladaci panel pro Linux: sit, disky, Samba, DLNA, software" --push || (pause & exit /b 1)
) else (
  git remote get-url origin >nul 2>nul || git remote add origin https://github.com/%OWNER%/%REPO%.git
  git push -u origin main || (pause & exit /b 1)
)

git rev-parse %TAG% >nul 2>nul || git tag %TAG%
git push origin %TAG%

echo.
echo Hotovo: https://github.com/%OWNER%/%REPO%
echo Balicky se za par minut objevi v: https://github.com/%OWNER%/%REPO%/releases
pause
