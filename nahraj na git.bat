@echo off
setlocal EnableExtensions
rem NetPanel - nahrani na GitHub (krovak1/netpanel) a vytvoreni tagu s aktualni verzi
set OWNER=krovak1
set REPO=netpanel
set /p VER=<VERSION
set TAG=v%VER%
cd /d "%~dp0"

where git >nul 2>nul || (echo Chybi Git: https://git-scm.com/download/win & pause & exit /b 1)
where gh  >nul 2>nul || (echo Chybi GitHub CLI: winget install GitHub.cli & pause & exit /b 1)
gh auth status >nul 2>nul || (gh auth login || (pause & exit /b 1))

if not exist .git git init -b main

gh repo view %OWNER%/%REPO% >nul 2>nul
if errorlevel 1 goto novy

git remote get-url origin >nul 2>nul || git remote add origin https://github.com/%OWNER%/%REPO%.git
git fetch origin main || (pause & exit /b 1)
rem nova slozka bez spolecne historie: navazeme na historii na GitHubu
git merge-base HEAD origin/main >nul 2>nul || git reset --soft origin/main
git add -A
git diff --cached --quiet || git commit -m "NetPanel %VER%"
git push -u origin main || (pause & exit /b 1)
goto tag

:novy
git add -A
git diff --cached --quiet || git commit -m "NetPanel %VER%"
gh repo create %OWNER%/%REPO% --public --source=. --remote=origin --description "Ovladaci panel pro Linux" --push || (pause & exit /b 1)

:tag
git rev-parse %TAG% >nul 2>nul || git tag %TAG%
git push origin %TAG%
echo.
echo Hotovo: https://github.com/%OWNER%/%REPO%
pause
