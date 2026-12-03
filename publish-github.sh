#!/usr/bin/env bash
# Totéž co publish-github.bat, pro Linux.
set -euo pipefail
cd "$(dirname "$0")"
OWNER=krovak1; REPO=netpanel; VER=$(tr -d '[:space:]' < VERSION); TAG="v$VER"
command -v git >/dev/null || { echo "Chybí git"; exit 1; }
command -v gh  >/dev/null || { echo "Chybí GitHub CLI (sudo dnf install gh)"; exit 1; }
gh auth status >/dev/null 2>&1 || gh auth login
[ -d .git ] || git init -b main
git add -A
git diff --cached --quiet || git commit -m "NetPanel $VER"
if gh repo view "$OWNER/$REPO" >/dev/null 2>&1; then
  git remote get-url origin >/dev/null 2>&1 || git remote add origin "https://github.com/$OWNER/$REPO.git"
  git push -u origin main
else
  gh repo create "$OWNER/$REPO" --public --source=. --remote=origin --push \
    --description "Ovládací panel pro Linux: síť, disky, Samba, DLNA, software"
fi
git rev-parse "$TAG" >/dev/null 2>&1 || git tag "$TAG"
git push origin "$TAG"
echo "Hotovo: https://github.com/$OWNER/$REPO  (balíčky za chvíli v Releases)"
