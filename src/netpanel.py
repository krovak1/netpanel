#!/usr/bin/env python3
"""NetPanel – ovládací panel pro Linux: Fedora, Debian/Ubuntu/Mint, Arch, openSUSE (PyQt6): síť, statistiky, Samba, disky/fstab, DLNA,
software (RPM Fusion, Steam repo, Flathub, Insync, Mesa + VA-API, ffmpeg, WineHQ) a Paint.NET.

Spuštění:           python3 netpanel.py
Zástupce v nabídce: python3 netpanel.py --install-launcher
Jen root skript:    python3 netpanel.py --print

Instalace se provádí přes pkexec (jedno zadání hesla); každý krok je samostatný a na konci je souhrn.
"""
import glob
import os
import re
import shlex
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

# ===================================================== PAINT.NET (uživatelská část) ====
DATA = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
ROOT = DATA / "paintdotnet"
APP = ROOT / "app"
PREFIX = ROOT / "wineprefix"          # musí sedět s paintdotnet.sh od autora
LAUNCHER = ROOT / "pdn-launch.sh"
DESKTOP = DATA / "applications" / "paintdotnet.desktop"
ICON = DATA / "icons/hicolor/256x256/apps/paintdotnet.png"
MIN_WINE = (11, 19)


class InstallError(Exception):
    pass


# ---------------------------------------------------------------- pomocné ----
def run(cmd, log, env=None, check=True, stdin_text=None):
    log("$ " + " ".join(str(c) for c in cmd))
    try:
        p = subprocess.Popen([str(c) for c in cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             stdin=subprocess.PIPE if stdin_text is not None else None,
                             text=True, errors="replace", env=env)
    except FileNotFoundError:
        raise InstallError(f"Příkaz nenalezen: {cmd[0]}")
    if stdin_text is not None:
        p.stdin.write(stdin_text)
        p.stdin.close()
    for line in p.stdout:
        line = line.rstrip()
        if line:
            log(line)
    rc = p.wait()
    if check and rc != 0:
        raise InstallError(f"{Path(str(cmd[0])).name} skončil s kódem {rc}")
    return rc


def find_wine():
    w = shutil.which("wine")
    if w:
        return Path(w)
    for c in sorted(glob.glob("/opt/wine-*/bin/wine")):
        if os.access(c, os.X_OK):
            return Path(c)
    return None


def wine_version(wine):
    out = subprocess.run([str(wine), "--version"], capture_output=True, text=True).stdout
    m = re.search(r"wine-(\d+)\.(\d+)", out)
    if not m:
        raise InstallError(f"Nelze zjistit verzi Wine z: {out.strip()!r}")
    return (int(m.group(1)), int(m.group(2))), out.strip()


def wine_tool(wine, name):
    p = wine.parent / name
    return p if p.exists() else (shutil.which(name) or name)


def find_app_root(base: Path):
    if (base / "paintdotnet.exe").exists():
        return base
    for sub in base.iterdir():
        if sub.is_dir() and (sub / "paintdotnet.exe").exists():
            return sub
    return None


def extract_icon(ico: Path, dest: Path):
    """Z .ico vytáhne největší PNG záznam (Paint.NET má 256x256 PNG)."""
    d = ico.read_bytes()
    _, _, n = struct.unpack("<HHH", d[:6])
    best = None
    for i in range(n):
        w, h, _, _, _, _, size, off = struct.unpack("<BBBBHHII", d[6 + 16 * i:22 + 16 * i])
        blob = d[off:off + size]
        if blob[:8] == b"\x89PNG\r\n\x1a\n" and (best is None or size > len(best)):
            best = blob
    if not best:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(best)
    return True


LAUNCHER_TMPL = """#!/usr/bin/env bash
# Spouštěč Paint.NET: převede cesty k souborům na windowsové a zavolá paintdotnet.sh
export WINEPREFIX="@PREFIX@"
args=()
for a in "$@"; do
  if [ -e "$a" ] && command -v winepath >/dev/null 2>&1; then
    args+=("$(WINEDEBUG=-all winepath -w "$a" 2>/dev/null || echo "$a")")
  else
    args+=("$a")
  fi
done
exec "@APP@/paintdotnet.sh" "${args[@]}"
"""

DESKTOP_TMPL = """[Desktop Entry]
Type=Application
Name=Paint.NET
GenericName=Image Editor
GenericName[cs]=Editor obrázků
Comment=Paint.NET přes Wine
Exec="@LAUNCHER@" %F
Icon=@ICON@
Terminal=false
Categories=Graphics;2DGraphics;RasterGraphics;
MimeType=image/png;image/jpeg;image/bmp;image/gif;image/tiff;image/webp;
StartupWMClass=paintdotnet.exe
"""


# ---------------------------------------------------------------- instalace ----
def install(src: Path, log, recreate_prefix=False, use_dxvk=True):
    src = Path(src).expanduser()
    if not src.exists():
        raise InstallError(f"Zdroj neexistuje: {src}")

    log("== Kontrola Wine ==")
    wine = find_wine()
    if not wine:
        raise InstallError("Wine není nainstalované. Nainstaluj ho na záložce Software (nebo: " + install_hint("wintools").replace(" winetricks cabextract wget", " wine") + ").")
    ver, ver_str = wine_version(wine)
    log(f"{ver_str} ({wine})")
    if ver < MIN_WINE:
        raise InstallError(f"Wine {ver[0]}.{ver[1]} nestačí, Paint.NET potřebuje {MIN_WINE[0]}.{MIN_WINE[1]}+. "
                           "Na záložce Software vyber „WineHQ staging“.")

    ROOT.mkdir(parents=True, exist_ok=True)

    log("== Příprava aplikace ==")
    tmp = Path(tempfile.mkdtemp(prefix="pdn-", dir=ROOT))
    try:
        if src.is_file():
            if not zipfile.is_zipfile(src):
                raise InstallError("Zdrojový soubor není ZIP.")
            log(f"Rozbaluji {src.name} …")
            with zipfile.ZipFile(src) as z:
                z.extractall(tmp)
            base = find_app_root(tmp)
        else:
            base = src if (src / "paintdotnet.exe").exists() else find_app_root(src)
        if base is None:
            raise InstallError("Ve zdroji nebyl nalezen paintdotnet.exe.")

        if APP.exists():
            log("Odstraňuji předchozí verzi aplikace (prefix zůstává).")
            shutil.rmtree(APP)
        log(f"Kopíruji do {APP}")
        shutil.copytree(base, APP) if base == src else shutil.move(str(base), str(APP))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    for f in APP.glob("*.sh"):
        f.chmod(f.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    if not (APP / "paintdotnet.sh").exists():
        raise InstallError("Chybí paintdotnet.sh (autorův spouštěč).")

    log("== Wine prefix ==")
    env = dict(os.environ, WINEPREFIX=str(PREFIX), WINEDEBUG="-all", WINEDLLOVERRIDES="mshtml=")
    if recreate_prefix and PREFIX.exists():
        log("Mažu starý prefix.")
        shutil.rmtree(PREFIX)
    if (PREFIX / "system.reg").exists():
        log("Prefix už existuje, přeskakuji vytváření.")
    else:
        run([wine_tool(wine, "wineboot"), "--init"], log, env)
        run([wine_tool(wine, "wineserver"), "-w"], log, env)
        run([wine_tool(wine, "winecfg"), "-v", "win11"], log, env)
        run([wine, "reg", "add", r"HKCU\Control Panel\Desktop", "/v", "FontSmoothingType",
             "/t", "REG_DWORD", "/d", "2", "/f"], log, env)
        if use_dxvk:
            if shutil.which("winetricks") and shutil.which("cabextract"):
                rc = run(["winetricks", "-q", "dxvk"], log, env, check=False)
                if rc != 0:
                    log("VAROVÁNÍ: instalace DXVK selhala, Paint.NET poběží přes WineD3D (pomalejší).")
            else:
                log("VAROVÁNÍ: chybí winetricks nebo cabextract, DXVK přeskočeno "
                    "(" + install_hint("wintools") + ").")

    log("== Ikona a nabídka ==")
    if not extract_icon(APP / "paintdotnet.ico", ICON):
        log("VAROVÁNÍ: ikonu se nepodařilo vytáhnout.")
    LAUNCHER.write_text(LAUNCHER_TMPL.replace("@PREFIX@", str(PREFIX)).replace("@APP@", str(APP)))
    LAUNCHER.chmod(0o755)
    DESKTOP.parent.mkdir(parents=True, exist_ok=True)
    DESKTOP.write_text(DESKTOP_TMPL.replace("@LAUNCHER@", str(LAUNCHER)).replace("@ICON@", str(ICON)))
    DESKTOP.chmod(0o755)
    if shutil.which("update-desktop-database"):
        run(["update-desktop-database", DESKTOP.parent], log, check=False)
    if shutil.which("gtk-update-icon-cache"):
        run(["gtk-update-icon-cache", "-f", "-t", DATA / "icons/hicolor"], log, check=False)

    log("\n== Hotovo ==\nPaint.NET najdeš v nabídce v kategorii Grafika (případně vyhledej „Paint.NET“).")
    log("Pozor: tento build po 12 týdnech od vydání vyprší, pak nainstaluj nový stejným instalátorem.")


# ========================================================= DISTRIBUCE ====
OS_RELEASE = Path(os.environ.get("NETPANEL_OS_RELEASE", "/etc/os-release"))
FAMILY_NAMES = {"fedora": "Fedora / RHEL", "debian": "Debian / Ubuntu / Mint", "arch": "Arch / Manjaro",
                "suse": "openSUSE"}


def detect_distro(path=None):
    """Zjistí distribuci z os-release: family = fedora | debian | arch | suse | unknown."""
    d = {}
    try:
        for line in Path(path or OS_RELEASE).read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    ids = [d.get("ID", "").lower()] + d.get("ID_LIKE", "").lower().split()
    fam = "unknown"
    for f, keys in (("fedora", ("fedora", "rhel", "centos")), ("debian", ("debian", "ubuntu")),
                    ("arch", ("arch", "manjaro")), ("suse", ("suse", "opensuse", "sles"))):
        if any(i in keys for i in ids):
            fam = f
            break
    ver = d.get("VERSION_ID", "")
    return dict(family=fam, id=d.get("ID", ""), ids=ids, name=d.get("PRETTY_NAME", d.get("NAME", "Linux")),
                version=ver, codename=d.get("UBUNTU_CODENAME") or d.get("VERSION_CODENAME", ""),
                ubuntu="ubuntu" in ids)


DISTRO = detect_distro()

PKG = {  # logický název -> balíček pro danou rodinu
    "cifs": dict(fedora="cifs-utils", debian="cifs-utils", arch="cifs-utils", suse="cifs-utils"),
    "ntfs": dict(fedora="ntfs-3g", debian="ntfs-3g", arch="ntfs-3g", suse="ntfs-3g"),
    "smbclient": dict(fedora="samba-client", debian="smbclient", arch="smbclient", suse="samba-client"),
    "samba": dict(fedora="samba", debian="samba", arch="samba", suse="samba"),
    "minidlna": dict(fedora="minidlna", debian="minidlna", arch="minidlna", suse="minidlna"),
    "pyqt6": dict(fedora="python3-pyqt6", debian="python3-pyqt6", arch="python-pyqt6", suse="python3-qt6"),
    "wintools": dict(fedora="winetricks cabextract wget", debian="winetricks cabextract wget",
                     arch="winetricks cabextract wget", suse="winetricks cabextract wget"),
}
INSTALL_CMD = {
    "fedora": "dnf install -y",
    "debian": "(apt-get update -qq || true); DEBIAN_FRONTEND=noninteractive apt-get install -y",
    "arch": "pacman -S --needed --noconfirm",
    "suse": "zypper --non-interactive install",
}
HINT_CMD = {"fedora": "sudo dnf install", "debian": "sudo apt install", "arch": "sudo pacman -S",
            "suse": "sudo zypper install"}
SAMBA_SVCS = {"fedora": "smb nmb", "debian": "smbd nmbd", "arch": "smb nmb", "suse": "smb nmb", "unknown": "smb nmb"}


def fam(d=None):
    return (d or DISTRO)["family"]


def pkg(logical, d=None):
    return PKG[logical].get(fam(d), PKG[logical]["fedora"])


def install_cmd(*logical, d=None):
    f = fam(d) if fam(d) in INSTALL_CMD else "fedora"
    return INSTALL_CMD[f] + " " + " ".join(pkg(x, d) for x in logical)


def install_hint(*logical, d=None):
    f = fam(d) if fam(d) in HINT_CMD else "fedora"
    return HINT_CMD[f] + " " + " ".join(pkg(x, d) for x in logical)


def pm_prelude(d=None):
    """Shell funkce pm_install / pm_installed / pm_upgrade / pm_remove pro danou rodinu."""
    f = fam(d)
    if f == "debian":
        return r"""export DEBIAN_FRONTEND=noninteractive
pm_install() { apt-get install -y "$@"; }
pm_installed() { dpkg -s "$@" >/dev/null 2>&1; }
pm_upgrade() { apt-get update && apt-get -y full-upgrade; }
pm_remove() { apt-get remove -y "$@"; }
"""
    if f == "arch":
        return r"""pm_install() { pacman -S --needed --noconfirm "$@"; }
pm_installed() { pacman -Q "$@" >/dev/null 2>&1; }
pm_upgrade() { pacman -Syu --noconfirm; }
pm_remove() { pacman -Rns --noconfirm "$@"; }
"""
    if f == "suse":
        return r"""pm_install() { zypper --non-interactive install "$@"; }
pm_installed() { rpm -q "$@" >/dev/null 2>&1; }
pm_upgrade() {
  zypper --non-interactive refresh || return 1
  if grep -qiE 'tumbleweed|slowroll' /etc/os-release; then zypper --non-interactive dup --allow-vendor-change
  else zypper --non-interactive update; fi
}
pm_remove() { zypper --non-interactive remove "$@"; }
"""
    return r"""pm_install() { dnf install -y "$@"; }
pm_installed() { rpm -q "$@" >/dev/null 2>&1; }
pm_upgrade() { dnf upgrade -y --refresh; }
pm_remove() { dnf remove -y "$@"; }
"""


def pkg_installed_py(*names, d=None):
    """Zjistí z Pythonu, jestli jsou balíčky nainstalované (podle rodiny)."""
    f = fam(d)
    cmd = {"debian": ["dpkg", "-s"], "arch": ["pacman", "-Q"]}.get(f, ["rpm", "-q"])
    return bool(shutil.which(cmd[0])) and all(sh(cmd + [n])[0] == 0 for n in names)


def distro_label(d=None):
    return (d or DISTRO)["name"]


def is_fedora(d=None):
    return fam(d) == "fedora"


def distro_version_int(d=None):
    try:
        return int(re.match(r"\d+", (d or DISTRO)["version"]).group(0))
    except (AttributeError, ValueError):
        return 0


# ============================================================ ROOT SKRIPT ====
ROOT_HEAD = r"""#!/usr/bin/env bash
set -uo pipefail
FEDORA=$(rpm -E %fedora)
FAILED=()
step() {
  local name="$1"; shift
  echo; echo "=== $name ==="
  if "$@"; then echo "[OK] $name"; else echo "[SELHALO] $name"; FAILED+=("$name"); fi
}
"""

FN_RPMFUSION = r"""
s_rpmfusion() {
  if rpm -q rpmfusion-free-release rpmfusion-nonfree-release >/dev/null 2>&1; then
    echo "RPM Fusion už je nainstalováno."; return 0
  fi
  dnf install -y \
    "https://mirrors.rpmfusion.org/free/fedora/rpmfusion-free-release-$FEDORA.noarch.rpm" \
    "https://mirrors.rpmfusion.org/nonfree/fedora/rpmfusion-nonfree-release-$FEDORA.noarch.rpm"
}
"""

FN_STEAMREPO = r"""
s_steamrepo() {
  if ! dnf repolist --all 2>/dev/null | grep -q rpmfusion-nonfree-steam; then
    echo "Repo rpmfusion-nonfree-steam nenalezeno (je potřeba RPM Fusion nonfree)."; return 1
  fi
  dnf config-manager setopt rpmfusion-nonfree-steam.enabled=1
}
"""

FN_STEAM = r"""
s_steam() { dnf install -y steam; }
"""

FN_UPGRADE = r"""
s_upgrade() { dnf upgrade -y --refresh; }
"""

FN_MESA = r"""
s_mesa() {
  local extra=(@@EXTRA@@)
  dnf upgrade -y --refresh "${extra[@]}" 'mesa*' || return 1
  # Fedora mesa-va-drivers nemá H.264/H.265 (patenty) -> freeworld verze z RPM Fusion
  dnf install -y --allowerasing "${extra[@]}" mesa-va-drivers-freeworld libva-utils || return 1
  dnf install -y --allowerasing "${extra[@]}" mesa-vdpau-drivers-freeworld \
    || echo "(vdpau freeworld není k dispozici, přeskočeno – nevadí)"
  dnf install -y --allowerasing "${extra[@]}" mesa-va-drivers-freeworld.i686 \
    || echo "(32bit freeworld přeskočeno – nevadí)"
  return 0
}
"""

FN_FFMPEG = r"""
s_ffmpeg() {
  dnf install -y --allowerasing ffmpeg || return 1
  @@GST@@
  return 0
}
"""
GST_CMD = ('dnf group install -y multimedia --setopt="install_weak_deps=False" '
           '--exclude=PackageKit-gstreamer-plugin || return 1')

FN_WINE = r"""
s_wine() {
  local BRANCH=@@BRANCH@@ V=@@FEDVER@@ PKGS
  PKGS=$(rpm -qa --qf '%{NAME}\n' | grep -E '^(winehq|wine-stable|wine-staging|wine-devel)' | sort -u || true)
  if [ "$BRANCH" = "fedora" ]; then
    # Wine z Fedory (staging patche, nově i 11.2x) – na Fedoře 45 zatím jediná funkční cesta
    if [ -n "$PKGS" ]; then echo "Odstraňuji WineHQ: $PKGS"; dnf remove -y $PKGS || return 1; fi
    rm -f /etc/yum.repos.d/winehq.repo
    dnf config-manager unsetopt fedora.excludepkgs updates.excludepkgs 2>/dev/null || true
    dnf install -y --refresh wine winetricks cabextract wget || return 1
    wine --version
    return 0
  fi
  echo "Zkouším repo WineHQ pro Fedoru $V"
  rm -f /etc/yum.repos.d/winehq.repo
  if ! curl -fsSL @@BASE@@/$V/winehq.repo | sed 's/\$releasever/'"$V"'/g' > /etc/yum.repos.d/winehq.repo \
     || [ ! -s /etc/yum.repos.d/winehq.repo ]; then
    rm -f /etc/yum.repos.d/winehq.repo
    echo "WineHQ zatím nemá repozitář pro Fedoru $V. Nic nebylo změněno – vyber „Wine z Fedory“."; return 1
  fi
  dnf config-manager setopt WineHQ.enabled=1 || true
  # zkušební instalace PŘED odstraněním čehokoli (závislosti musí jít splnit)
  if ! dnf install --assumeno --allowerasing --refresh "winehq-$BRANCH" >/tmp/winehq-dry.log 2>&1; then
    if ! grep -q "Operation aborted\|Operace přerušena\|Přerušeno" /tmp/winehq-dry.log; then
      tail -n 8 /tmp/winehq-dry.log
      rm -f /etc/yum.repos.d/winehq.repo
      echo "WineHQ balíčky pro Fedoru $V nejdou nainstalovat (chybí závislosti). Nic nebylo odinstalováno – vyber „Wine z Fedory“."; return 1
    fi
  fi
  PKGS=$(rpm -qa --qf '%{NAME}\n' | grep -E '^(wine|winehq)' | sort -u || true)
  if [ -n "$PKGS" ]; then echo "Odstraňuji: $PKGS"; dnf remove -y $PKGS || return 1; fi
  dnf config-manager setopt 'fedora.excludepkgs=wine,wine-*' 'updates.excludepkgs=wine,wine-*' \
    || echo "VAROVÁNÍ: excludepkgs se nepodařilo nastavit"
  dnf install -y --refresh "winehq-$BRANCH" || return 1
  dnf install -y winetricks cabextract wget || return 1
  wine --version
}
"""


FN_FLATHUB = r"""
s_flathub() {
  dnf install -y flatpak || return 1
  flatpak remote-add --system --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo || return 1
  # Fedora dodává filtrovaný flathub; --no-filter ho změní na plný
  flatpak remote-modify --system --no-filter --enable flathub || echo "(odstranění filtru přeskočeno)"
  dnf install -y plasma-discover-flatpak || echo "(plasma-discover-flatpak přeskočeno)"
  flatpak remote-list --system
}
"""

FN_INSYNC = r"""
s_insync() {
  curl -fsSL https://d2t3ff60b2tol4.cloudfront.net/repomd.xml.key -o /etc/pki/rpm-gpg/RPM-GPG-KEY-insync || return 1
  rpm --import /etc/pki/rpm-gpg/RPM-GPG-KEY-insync || return 1
  local V OUT OK=""
  for V in '$releasever' @@VERSIONS@@; do
    echo "Zkouším repo Insync: $V"
    cat > /etc/yum.repos.d/insync.repo <<EOF
[insync]
name=insync repo
baseurl=http://yum.insync.io/fedora/$V/
gpgcheck=1
gpgkey=file:///etc/pki/rpm-gpg/RPM-GPG-KEY-insync
enabled=1
metadata_expire=120m
EOF
    OUT=$(dnf repoquery --refresh insync 2>&1 || true)
    if echo "$OUT" | grep -q '^insync-'; then OK=$V; break; fi
    echo "Repo Insync pro $V nevrátilo balíček insync."
  done
  if [ -z "$OK" ]; then
    rm -f /etc/yum.repos.d/insync.repo
    echo "CHYBA: žádné použitelné repo Insync."; return 1
  fi
  echo "Použito repo Insync: $OK"
  dnf install -y insync || return 1
  dnf install -y insync-dolphin || echo "(insync-dolphin přeskočeno)"
  return 0
}
"""

FN_FSSUPPORT = r"""
s_fssupport() {
  dnf install -y ntfs-3g cifs-utils samba-client
}
"""

# --------------------------------------------- kroky pro ostatní distribuce ----
FN_DEBIAN = {
"repos": r"""
s_repos() {
  . /etc/os-release
  dpkg --add-architecture i386 || true
  if [ "${ID}" = debian ]; then
    local f
    for f in /etc/apt/sources.list /etc/apt/sources.list.d/*.list; do
      [ -f "$f" ] || continue
      cp -a "$f" "$f.netpanel-bak"
      sed -i -E '/^deb /{/ contrib/! s/ main[^#]*/ main contrib non-free non-free-firmware /}' "$f"
    done
    for f in /etc/apt/sources.list.d/*.sources; do
      [ -f "$f" ] || continue
      grep -q 'debian.org' "$f" || continue
      cp -a "$f" "$f.netpanel-bak"
      sed -i -E '/^Components:/ s/.*/Components: main contrib non-free non-free-firmware/' "$f"
    done
  else
    apt-get install -y software-properties-common || return 1
    add-apt-repository -y universe || true
    add-apt-repository -y multiverse || true
    add-apt-repository -y restricted || true
  fi
  apt-get update
}
""",
"steam": r"""
s_steam() {
  if apt-cache show steam-installer >/dev/null 2>&1; then pm_install steam-installer
  else echo "Balíček Steamu není v repozitářích, zkouším Flathub"; flatpak install -y --system flathub com.valvesoftware.Steam; fi
}
""",
"mesa": r"""
s_mesa() {
  pm_install mesa-va-drivers mesa-vdpau-drivers vainfo || return 1
  pm_install mesa-va-drivers:i386 mesa-vdpau-drivers:i386 || echo "(32bit přeskočeno – nevadí)"
  return 0
}
""",
"ffmpeg": r"""
s_ffmpeg() {
  pm_install ffmpeg || return 1
  @@GST@@
  return 0
}
""",
"gst": 'pm_install gstreamer1.0-plugins-good gstreamer1.0-plugins-bad gstreamer1.0-plugins-ugly '
       'gstreamer1.0-libav gstreamer1.0-vaapi || return 1',
"wine": r"""
s_wine() {
  local BRANCH=@@BRANCH@@
  . /etc/os-release
  dpkg --add-architecture i386 || true
  if [ "$BRANCH" = "fedora" ]; then
    pm_install wine wine64 wine32 winetricks cabextract wget || pm_install wine winetricks cabextract wget || return 1
    return 0
  fi
  local CN="${UBUNTU_CODENAME:-${VERSION_CODENAME:-}}" BASE=debian
  [ "$ID" = debian ] || BASE=ubuntu
  [ -n "$CN" ] || { echo "Nelze zjistit kódové jméno distribuce."; return 1; }
  mkdir -pm755 /etc/apt/keyrings
  curl -fsSL https://dl.winehq.org/wine-builds/winehq.key -o /etc/apt/keyrings/winehq-archive.key || return 1
  curl -fsSL "https://dl.winehq.org/wine-builds/$BASE/dists/$CN/winehq-$CN.sources" -o /etc/apt/sources.list.d/winehq.sources \
    || { echo "WineHQ zatím nemá repozitář pro $CN. Nic nebylo změněno – vyber „Wine z distribuce“."; rm -f /etc/apt/sources.list.d/winehq.sources; return 1; }
  apt-get update || return 1
  if ! apt-get -s install --install-recommends "winehq-$BRANCH" >/tmp/winehq-dry.log 2>&1; then
    tail -n 8 /tmp/winehq-dry.log
    echo "WineHQ balíčky pro $CN nejdou nainstalovat. Nic nebylo změněno."
    rm -f /etc/apt/sources.list.d/winehq.sources; apt-get update || true
    return 1
  fi
  apt-get install -y --install-recommends "winehq-$BRANCH" || return 1
  pm_install winetricks cabextract wget || true
}
""",
"insync": r"""
s_insync() {
  . /etc/os-release
  local CN="${UBUNTU_CODENAME:-${VERSION_CODENAME:-}}" BASE=debian
  [ "$ID" = debian ] || BASE=ubuntu
  pm_install gnupg curl ca-certificates || return 1
  mkdir -pm755 /etc/apt/keyrings
  gpg --batch --keyserver hkps://keyserver.ubuntu.com --recv-keys ACCAF35C || return 1
  gpg --batch --export ACCAF35C > /etc/apt/keyrings/insync.gpg || return 1
  echo "deb [signed-by=/etc/apt/keyrings/insync.gpg] http://apt.insync.io/$BASE $CN non-free contrib" > /etc/apt/sources.list.d/insync.list
  apt-get update || true
  if ! pm_install insync; then
    rm -f /etc/apt/sources.list.d/insync.list; apt-get update || true
    echo "Insync nemá repozitář pro $CN. Stáhni balíček .deb z https://www.insynchq.com/downloads"
    return 1
  fi
  pm_install insync-dolphin || echo "(insync-dolphin přeskočeno)"
}
""",
}

FN_ARCH = {
"repos": r"""
s_repos() {
  if ! grep -Eq '^\[multilib\]' /etc/pacman.conf; then
    cp -a /etc/pacman.conf /etc/pacman.conf.netpanel-bak
    sed -i -E '/^#\[multilib\]/,/^#Include/ s/^#//' /etc/pacman.conf
    grep -Eq '^\[multilib\]' /etc/pacman.conf || printf '\n[multilib]\nInclude = /etc/pacman.d/mirrorlist\n' >> /etc/pacman.conf
  fi
  pacman -Sy --noconfirm
}
""",
"steam": "s_steam() { pm_install steam; }\n",
"mesa": r"""
s_mesa() {
  pm_install mesa libva-mesa-driver mesa-vdpau libva-utils || return 1
  pm_install lib32-mesa lib32-libva-mesa-driver lib32-mesa-vdpau || echo "(32bit přeskočeno – nevadí)"
  return 0
}
""",
"ffmpeg": r"""
s_ffmpeg() {
  pm_install ffmpeg || return 1
  @@GST@@
  return 0
}
""",
"gst": 'pm_install gst-plugins-good gst-plugins-bad gst-plugins-ugly gst-libav gstreamer-vaapi || return 1',
"wine": r"""
s_wine() {
  local BRANCH=@@BRANCH@@
  if [ "$BRANCH" != "fedora" ]; then
    echo "Pro Arch Linux existuje jen Wine z distribuce (je vždy nejnovější) – instaluji ho."
  fi
  pm_install wine wine-mono wine-gecko winetricks cabextract wget || return 1
}
""",
"insync": r"""
s_insync() {
  echo "Insync je pro Arch jen v AUR. Nainstaluj ho ručně (yay -S insync) – přeskočeno."
  return 0
}
""",
}

FN_SUSE = {
"repos": r"""
s_repos() {
  . /etc/os-release
  case "$ID" in
    opensuse-tumbleweed) P=openSUSE_Tumbleweed;;
    opensuse-slowroll) P=openSUSE_Slowroll;;
    opensuse-leap) P="openSUSE_Leap_$VERSION_ID";;
    *) echo "Packman: tato verze openSUSE není podporována."; return 1;;
  esac
  zypper lr | grep -qi packman || zypper --non-interactive ar -cfp 90 "https://ftp.gwdg.de/pub/linux/misc/packman/suse/$P/" packman || return 1
  zypper --non-interactive --gpg-auto-import-keys refresh || return 1
  zypper --non-interactive dup --from packman --allow-vendor-change
}
""",
"steam": "s_steam() { pm_install steam; }\n",
"mesa": r"""
s_mesa() {
  pm_install libva-utils Mesa-libva || return 1
  pm_install Mesa-vdpau || echo "(vdpau přeskočeno – nevadí)"
  return 0
}
""",
"ffmpeg": r"""
s_ffmpeg() {
  pm_install opi || return 1
  opi -n codecs || return 1
  @@GST@@
  return 0
}
""",
"gst": 'true',
"wine": r"""
s_wine() {
  local BRANCH=@@BRANCH@@
  if [ "$BRANCH" != "fedora" ]; then
    echo "Pro openSUSE se používá Wine z distribuce – instaluji ho."
  fi
  pm_install wine winetricks cabextract wget || return 1
}
""",
"insync": r"""
s_insync() {
  echo "Insync nemá balíček pro openSUSE v repozitáři – stáhni ho z https://www.insynchq.com/downloads (přeskočeno)."
  return 0
}
""",
}
FN_OTHER = {"debian": FN_DEBIAN, "arch": FN_ARCH, "suse": FN_SUSE}

FN_FLATHUB_GENERIC = r"""
s_flathub() {
  pm_install flatpak || return 1
  flatpak remote-add --system --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo || return 1
  flatpak remote-modify --system --no-filter --enable flathub || echo "(odstranění filtru přeskočeno)"
  @@DISCOVER@@
  flatpak remote-list --system
}
"""
DISCOVER_PKG = {
    "fedora": 'pm_install plasma-discover-flatpak || echo "(plasma-discover-flatpak přeskočeno)"',
    "debian": 'if pm_installed plasma-discover; then pm_install plasma-discover-backend-flatpak || true; fi',
    "arch": 'if pm_installed discover; then pm_install flatpak-kcm || true; fi',
    "suse": 'if pm_installed discover6 || pm_installed discover; then pm_install discover-backend-flatpak || true; fi',
}

FN_FSSUPPORT_GENERIC = r"""
s_fssupport() {
  pm_install @@PKGS@@
}
"""
FN_UPGRADE_GENERIC = "\ns_upgrade() { pm_upgrade; }\n"

REPOS_LABEL = {"fedora": "RPM Fusion free + nonfree", "debian": "Další zdroje softwaru (non-free / multiverse)",
               "arch": "Repozitář multilib (32bit)", "suse": "Repozitář Packman (kodeky)"}


def root_head(d=None):
    f = fam(d)
    return ("#!/usr/bin/env bash\nset -uo pipefail\n"
            + pm_prelude(d)
            + 'FEDORA=$(. /etc/os-release; echo "${VERSION_ID:-0}")\nFAILED=()\n'
            + 'step() {\n  local name="$1"; shift\n  echo; echo "=== $name ==="\n'
              '  if "$@"; then echo "[OK] $name"; else echo "[SELHALO] $name"; FAILED+=("$name"); fi\n}\n')


FSTAB_LINES = [
    "UUID=b0abed1a-335a-4a2e-bbf6-fd86d9d9b90a / btrfs subvol=root,compress=zstd:1 0 0",
    "UUID=e0c9ad69-29ad-4739-b513-7f92a957e55a /boot ext4 defaults 1 2",
    "UUID=1148-C78A /boot/efi vfat umask=0077,shortname=winnt 0 2",
    "UUID=b0abed1a-335a-4a2e-bbf6-fd86d9d9b90a /home btrfs subvol=home,compress=zstd:1 0 0",
    "UUID=718A831748321129 /run/media/marek/Data/ ntfs uid=1000,gid=1000,rw,user,exec,umask=000 0 0",
    "UUID=B050992D5098FB74 /run/media/marek/SSD512/ ntfs uid=1000,gid=1000,rw,user,exec,umask=000 0 0",
    "UUID=730FAC776A55D115 /run/media/marek/SSD240/ ntfs uid=1000,gid=1000,rw,user,exec,umask=000 0 0",
] + [
    f"//10.0.1.133/{n} /mnt/{n} cifs credentials=/etc/samba/credentials,iocharset=utf8,uid=1000,gid=1000,nounix,noserverino 0 0"
    for n in ("Dokumenty", "Filmy", "Serialy", "SerialyENG", "Pohádky", "Animáky", "Sitcomy", "Instalace")
]


def prep_fstab_lines(lines, nofail):
    """Očistí řádky; volitelně přidá nofail k ntfs/cifs (bez něj se systém při chybějícím disku nenabootuje)."""
    out = []
    for l in lines:
        l = l.strip()
        if not l or l.startswith("#"):
            continue
        f = l.split()
        if nofail and len(f) >= 4 and f[2] in ("ntfs", "ntfs3", "cifs") and "nofail" not in f[3]:
            f[3] += ",nofail"
        out.append(" ".join(f))
    return out


WINEHQ_BASE = "https://dl.winehq.org/wine-builds/fedora"


def fedora_version() -> int:
    with open("/etc/os-release") as f:
        for line in f:
            if line.startswith("VERSION_ID="):
                return int(line.split("=")[1].strip().strip('"'))
    raise RuntimeError("Nelze zjistit verzi Fedory")


DEFAULTS = dict(rpmfusion=True, steamrepo=True, steam=False, upgrade=True, mesa=True, testing=False,
                ffmpeg=True, gst=True, wine=True, branch="fedora", flathub=True, insync=True, fssupport=True)


def build_root_script(o: dict, d=None):
    """Vrátí bash skript pro vybrané kroky, nebo None, když není vybrán žádný root krok."""
    d = d or DISTRO
    f = fam(d)
    if f == "unknown":
        raise InstallError("Tuto distribuci zatím neumím: podporuji Fedoru, Debian/Ubuntu/Mint, Arch a openSUSE.")
    parts, calls = [root_head(d)], []
    fns = FN_OTHER.get(f)

    def add(fn, label, name, **repl):
        for k, v in repl.items():
            fn = fn.replace(f"@@{k}@@", v)
        parts.append(fn)
        calls.append(f'step "{label}" {name}')

    if o.get("rpmfusion"):
        if f == "fedora":
            add(FN_RPMFUSION, REPOS_LABEL[f], "s_rpmfusion")
        else:
            add(fns["repos"], REPOS_LABEL[f], "s_repos")
    if o.get("steamrepo") and f == "fedora":
        add(FN_STEAMREPO, "Steam repo (rpmfusion-nonfree-steam)", "s_steamrepo")
    if o.get("flathub"):
        add(FN_FLATHUB_GENERIC, "Flatpak + Flathub", "s_flathub", DISCOVER=DISCOVER_PKG[f])
    if o.get("upgrade"):
        add(FN_UPGRADE_GENERIC, "Aktualizace systému", "s_upgrade")
    if o.get("mesa"):
        if f == "fedora":
            extra = "--enable-repo=updates-testing" if o.get("testing") else ""
            add(FN_MESA, "Mesa + VA-API/VDPAU freeworld", "s_mesa", EXTRA=extra)
        else:
            add(fns["mesa"], "Mesa + VA-API/VDPAU", "s_mesa")
    if o.get("ffmpeg"):
        if f == "fedora":
            add(FN_FFMPEG, "ffmpeg (RPM Fusion)", "s_ffmpeg", GST=GST_CMD if o.get("gst") else "")
        else:
            add(fns["ffmpeg"], "ffmpeg a kodeky", "s_ffmpeg", GST=fns["gst"] if o.get("gst") else "")
    if o.get("wine"):
        if f == "fedora":
            add(FN_WINE, f"Wine ({o.get('branch', 'fedora')})", "s_wine", BRANCH=o.get("branch", "fedora"),
                FEDVER=str(distro_version_int(d)), BASE=WINEHQ_BASE)
        else:
            add(fns["wine"], f"Wine ({o.get('branch', 'fedora')})", "s_wine", BRANCH=o.get("branch", "fedora"))
    if o.get("steam"):
        add(FN_STEAM if f == "fedora" else fns["steam"], "Steam", "s_steam")
    if o.get("insync"):
        if f == "fedora":
            fed = distro_version_int(d)
            add(FN_INSYNC, "Insync", "s_insync", VERSIONS=" ".join(str(v) for v in range(fed, fed - 4, -1)))
        else:
            add(fns["insync"], "Insync", "s_insync")
    if o.get("fssupport"):
        add(FN_FSSUPPORT_GENERIC, "Podpora NTFS a síťových složek", "s_fssupport",
            PKGS=" ".join(pkg(x, d) for x in ("ntfs", "cifs", "smbclient")))
    if not calls:
        return None
    tail = r"""
echo
if [ ${#FAILED[@]} -eq 0 ]; then echo "=== VŠE V POŘÁDKU ==="; exit 0
else echo "=== SELHALO: ${FAILED[*]} ==="; exit 1; fi
"""
    return "\n".join(parts) + "\n" + "\n".join(calls) + "\n" + tail


def verify(log):
    log("\n== Kontrola ==")
    if shutil.which("vainfo"):
        r = subprocess.run(["vainfo"], capture_output=True, text=True)
        lines = [l.strip() for l in (r.stdout + r.stderr).splitlines()
                 if re.search(r"Driver version|VAProfile(H264|HEVC|AV1)", l)]
        log("\n".join(lines[:14]) or "vainfo nevypsal žádné profily (zkus po novém přihlášení).")
    else:
        log("vainfo není nainstalováno.")
    if shutil.which("ffmpeg"):
        r = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True)
        enc = [l.strip() for l in r.stdout.splitlines() if re.search(r"h264_vaapi|hevc_vaapi|libx264 |libx265", l)]
        log("ffmpeg kodéry:\n" + ("\n".join(enc) or "žádné vaapi/x264 kodéry nenalezeny"))
    w = find_wine()
    if w:
        log(subprocess.run([str(w), "--version"], capture_output=True, text=True).stdout.strip())


def run_all(opts, pdn_src, log):
    script = build_root_script(opts)
    ok = True
    if script:
        if not shutil.which("pkexec"):
            raise InstallError("Chybí pkexec (polkit).")
        fd, path = tempfile.mkstemp(suffix=".sh", prefix="fedora-setup-")
        with os.fdopen(fd, "w") as fh:
            fh.write(script)
        log("--- root skript ---\n" + script + "-------------------\n")
        try:
            ok = run(["pkexec", "bash", path], log, check=False) == 0
        finally:
            os.remove(path)
        verify(log)
        if not ok:
            log("\nNěkteré kroky selhaly (viz [SELHALO] výše).")
    if pdn_src:
        log("\n######## Paint.NET ########")
        pdn_run(pdn_src, log)
    log("\nHotovo. Pro načtení nových ovladačů Mesa se odhlas a znovu přihlas (nebo restartuj).")


# ======================================================= FSTAB / SAMBA – logika ====
FSTAB_PATH = Path(os.environ.get("FEDORA_SETUP_FSTAB", "/etc/fstab"))
CRED_FILE = Path(os.environ.get("FEDORA_SETUP_CRED", "/etc/samba/credentials"))
SHARES_CONF = Path(os.environ.get("FEDORA_SETUP_SHARES", "/etc/samba/fedora-setup-shares.conf"))
SYSTEM_MPS = ("/", "/boot", "/boot/efi", "/home", "/var", "/usr", "/tmp")
NO_PARTITION_FS = ("swap", "crypto_LUKS", "LVM2_member", "linux_raid_member", "zfs_member", "iso9660", "squashfs")


def current_user():
    try:
        import getpass
        return getpass.getuser()
    except Exception:  # noqa: BLE001
        return os.environ.get("USER", "user")


def fstab_escape(s: str) -> str:
    return s.strip().replace(" ", "\\040")


def parse_fstab(text: str):
    """Rozdělí fstab na komentáře/prázdné řádky ('text') a záznamy ('entry'); nic se neztrácí."""
    items = []
    for raw in text.splitlines():
        s = raw.strip()
        f = s.split()
        if not s or s.startswith("#") or len(f) < 4:
            items.append({"type": "text", "text": raw})
            continue
        f = (f + ["0", "0"])[:6] if len(f) < 6 else f[:6]
        items.append({"type": "entry", "fields": f, "orig": list(f), "raw": raw})
    return items


def render_fstab(items) -> str:
    out = []
    for it in items:
        if it["type"] == "text":
            out.append(it["text"])
        elif it.get("raw") is not None and it["fields"] == it.get("orig"):
            out.append(it["raw"])          # nezměněný řádek zůstane přesně jak byl
        else:
            out.append(" ".join(it["fields"]))
    return "\n".join(out).rstrip("\n") + "\n"


def is_system_entry(f) -> bool:
    return f[1].rstrip("/") in SYSTEM_MPS or f[1] == "/" or f[2] in ("swap", "tmpfs", "proc", "sysfs", "devpts")


def describe_entry(f) -> str:
    t = f[2]
    if is_system_entry(f):
        return "Systém (nemazat)" if t != "swap" else "Odkládací prostor"
    if t in ("ntfs", "ntfs3", "ntfs-3g"):
        return "Disk Windows (NTFS)"
    if t in ("cifs", "smb3"):
        return "Síťová složka (NAS/Windows)"
    if t.startswith("nfs"):
        return "Síťová složka (NFS)"
    if t in ("ext4", "ext3", "btrfs", "xfs", "f2fs"):
        return "Linuxový disk"
    if t in ("exfat", "vfat"):
        return "Přenosný disk (exFAT/FAT)"
    return "Jiné"


def norm_mp(mp: str) -> str:
    mp = mp.strip().rstrip("/")
    return mp or "/"


def mount_points(items):
    return {norm_mp(it["fields"][1]) for it in items if it["type"] == "entry"}


def dirs_to_create(items):
    return [it["fields"][1].replace("\\040", " ") for it in items
            if it["type"] == "entry" and it.get("new") and it["fields"][1].startswith(("/mnt/", "/media/", "/run/media/"))]


def verify_fstab(text: str):
    """findmnt --verify nad dočasným souborem. Vrací (počet chyb syntaxe, seznam problémů).
    Hlášení „target: No such file or directory“ se ignoruje (složky se při uložení / startu vytvoří)."""
    if not shutil.which("findmnt"):
        return 0, []
    fd, path = tempfile.mkstemp(suffix=".fstab")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        r = subprocess.run(["findmnt", "--verify", "--tab-file", path], capture_output=True, text=True)
    finally:
        os.remove(path)
    m = re.search(r"(\d+)\s+parse\s+errors?", r.stdout + r.stderr)
    parse_errors = int(m.group(1)) if m else 0
    problems, cur = [], ""
    for line in r.stdout.splitlines():
        if line and not line[0].isspace():
            cur = line.strip()
        elif "[E]" in line and "target: No such file" not in line:
            problems.append(f"{cur}: {line.strip()}")
    return parse_errors, problems


def list_partitions():
    """Oddíly vhodné k připojení: [{'uuid','fstype','label','name','size','mp','text'}]."""
    import json
    r = subprocess.run(["lsblk", "-J", "-o", "NAME,UUID,FSTYPE,SIZE,LABEL,MOUNTPOINTS,TYPE"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return []
    out = []

    def walk(nodes):
        for n in nodes:
            if n.get("type") != "loop" and n.get("uuid") and n.get("fstype") \
                    and n["fstype"] not in NO_PARTITION_FS:
                mps = [m for m in (n.get("mountpoints") or []) if m]
                label = n.get("label") or ""
                out.append(dict(uuid=n["uuid"], fstype=n["fstype"], label=label, name=n["name"],
                                size=n.get("size") or "", mp=mps[0] if mps else "",
                                text=f"{n['name']} – {label or 'bez názvu'} ({n['fstype']}, {n.get('size') or '?'})"
                                     + (f", teď připojen v {mps[0]}" if mps else "")))
            walk(n.get("children") or [])
    walk(json.loads(r.stdout).get("blockdevices", []))
    return out


def default_disk_options(fstype, nofail=True):
    uid, gid = os.getuid(), os.getgid()
    if fstype in ("ntfs", "ntfs3", "ntfs-3g"):
        o = f"uid={uid},gid={gid},rw,user,exec,umask=000"
    elif fstype in ("exfat", "vfat"):
        o = f"uid={uid},gid={gid},umask=022,rw,user"
    else:
        o = "defaults"
    return o + (",nofail" if nofail else "")


def cifs_options(creds, nofail=True, automount=False):
    o = f"credentials={creds},iocharset=utf8,uid={os.getuid()},gid={os.getgid()},nounix,noserverino"
    if automount:
        o += ",_netdev,x-systemd.automount,x-systemd.idle-timeout=60"
    return o + (",nofail" if nofail else "")


def fstab_save_script(newfile: str, mkdirs, need_ntfs: bool, need_cifs: bool) -> str:
    s = ["set -e"]
    if need_cifs:
        s.append("command -v mount.cifs >/dev/null 2>&1 || { " + install_cmd("cifs") + "; }")
    if need_ntfs:
        s.append("command -v ntfs-3g >/dev/null 2>&1 || { " + install_cmd("ntfs") + "; }")
    s += ['B=/etc/fstab.bak-$(date +%Y%m%d-%H%M%S)',
          'cp -a /etc/fstab "$B"; echo "Záloha: $B"',
          f"install -m 644 -o root -g root {shlex.quote(newfile)} /etc/fstab"]
    s += [f"mkdir -p {shlex.quote(d)}" for d in mkdirs]
    s += ["systemctl daemon-reload", 'echo "fstab uložen."']
    return "\n".join(s) + "\n"


def fstab_restore_script(backup: str) -> str:
    return "\n".join([
        "set -e",
        'B=/etc/fstab.bak-before-restore-$(date +%Y%m%d-%H%M%S)',
        'cp -a /etc/fstab "$B"; echo "Současný fstab uložen do $B"',
        f"cp -a {shlex.quote(backup)} /etc/fstab",
        "systemctl daemon-reload", 'echo "fstab obnoven."']) + "\n"


MOUNT_ALL_SCRIPT = 'timeout 90 mount -a; echo "mount -a skončil s kódem $?"\n'

CRED_SCRIPT = r"""set -e
IFS= read -r U
IFS= read -r P
IFS= read -r D || true
umask 077
mkdir -p "$(dirname @@FILE@@)"
{
  echo "username=$U"
  echo "password=$P"
  if [ -n "$D" ]; then echo "domain=$D"; fi
} > @@FILE@@
chown root:root @@FILE@@
chmod 600 @@FILE@@
echo "Přihlašovací údaje uloženy do "@@FILE@@
"""


def cred_script():
    return CRED_SCRIPT.replace("@@FILE@@", shlex.quote(str(CRED_FILE)))


def parse_smbclient_g(out: str):
    shares = []
    for line in out.splitlines():
        p = line.split("|")
        if len(p) >= 2 and p[0] == "Disk" and not p[1].endswith("$"):
            shares.append((p[1], p[2] if len(p) > 2 else ""))
    return shares


def discover_shares(server, user, password, domain, log):
    if not shutil.which("smbclient"):
        raise InstallError("Chybí smbclient. Na záložce Instalace zaškrtni „Podpora NTFS a síťových složek“ "
                           "(nebo: " + install_hint("smbclient") + ").")
    cmd = ["smbclient", "-g", "-L", f"//{server}"]
    auth = None
    try:
        if user:
            fd, auth = tempfile.mkstemp(prefix="smbauth-")
            with os.fdopen(fd, "w") as fh:
                fh.write(f"username={user}\npassword={password}\n" + (f"domain={domain}\n" if domain else ""))
            cmd += ["-A", auth]
        else:
            cmd += ["-N"]
        log(f"Hledám sdílené složky na {server} …")
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        raise InstallError("Server neodpověděl do 30 s.")
    finally:
        if auth and os.path.exists(auth):
            os.remove(auth)
    shares = parse_smbclient_g(r.stdout)
    if not shares:
        tail = (r.stderr or r.stdout).strip().splitlines()[-3:]
        raise InstallError("Nic se nenašlo. " + " | ".join(tail) + "  (zkontroluj IP/jméno, uživatele a heslo)")
    return shares


SHARE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,30}$")


def build_shares_conf(shares, user):
    lines = ["# Spravováno aplikací fedora-setup – ruční úpravy budou přepsány", ""]
    for s in shares:
        guest, rw = s["who"] == "guest", s["mode"] == "rw"
        lines += [f"[{s['name']}]", f"   path = {s['path']}", "   browseable = yes",
                  f"   read only = {'no' if rw else 'yes'}", f"   guest ok = {'yes' if guest else 'no'}"]
        if guest:
            if rw:
                lines.append(f"   force user = {user}")
        else:
            lines.append(f"   valid users = {user}")
        if rw:
            lines += ["   create mask = 0664", "   directory mask = 0775"]
        lines.append("")
    return "\n".join(lines)


def parse_shares_conf(text):
    shares, cur = [], None
    for raw in text.splitlines():
        l = raw.strip()
        m = re.match(r"^\[(.+)\]$", l)
        if m:
            cur = {"name": m.group(1), "path": "", "mode": "ro", "who": "users"}
            shares.append(cur)
        elif cur is not None and "=" in l and not l.startswith("#"):
            k, v = [x.strip() for x in l.split("=", 1)]
            if k == "path":
                cur["path"] = v
            elif k == "read only":
                cur["mode"] = "ro" if v.lower() in ("yes", "true", "1") else "rw"
            elif k == "guest ok":
                cur["who"] = "guest" if v.lower() in ("yes", "true", "1") else "users"
    return shares


SERVER_SCRIPT = r"""set -e
IFS= read -r SMBPW || true
U=@@USER@@
SHARES=@@SHARES@@
@@INSTALL@@
[ -f /etc/samba/smb.conf ] || printf '[global]\n   workgroup = WORKGROUP\n' > /etc/samba/smb.conf
PREV=""
if [ -f "$SHARES" ]; then PREV=$(mktemp); cp "$SHARES" "$PREV"; fi
install -m 644 -o root -g root @@SRC@@ "$SHARES"
if ! grep -q "$SHARES" /etc/samba/smb.conf; then
  cp -a /etc/samba/smb.conf "/etc/samba/smb.conf.bak-$(date +%Y%m%d-%H%M%S)"
  printf '\n# Přidáno aplikací fedora-setup\ninclude = %s\n' "$SHARES" >> /etc/samba/smb.conf
fi
@@GUEST@@
if ! testparm -s >/dev/null 2>&1; then
  echo "CHYBA: konfigurace Samby je neplatná:"; testparm -s 2>&1 | tail -n 15
  if [ -n "$PREV" ]; then cp "$PREV" "$SHARES"; else rm -f "$SHARES"; fi
  exit 1
fi
if command -v getenforce >/dev/null 2>&1 && [ "$(getenforce)" != "Disabled" ]; then
  setsebool -P samba_export_all_rw on || echo "VAROVÁNÍ: setsebool selhalo"
fi
if command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
  firewall-cmd --permanent --add-service=samba && firewall-cmd --reload || echo "VAROVÁNÍ: firewall se nepodařilo upravit"
elif command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow proto tcp from any to any port 139,445 && ufw allow proto udp from any to any port 137,138 \
    || echo "VAROVÁNÍ: firewall (ufw) se nepodařilo upravit"
fi
if [ -n "${SMBPW:-}" ]; then
  printf '%s\n%s\n' "$SMBPW" "$SMBPW" | smbpasswd -s -a "$U"
fi
systemctl enable --now @@SVCS@@
systemctl restart @@SVCS@@
echo "Samba je zapnutá a sdílení nastaveno."
"""

GUEST_FIX = r"""if ! grep -qE '^[[:space:]]*map to guest' /etc/samba/smb.conf; then
  sed -i '/^\[global\]/a\        map to guest = Bad User' /etc/samba/smb.conf
fi"""


def server_script(user, src_conf, use_guest, d=None):
    f = fam(d)
    return (pm_prelude(d) + SERVER_SCRIPT.replace("@@USER@@", shlex.quote(user))
            .replace("@@INSTALL@@", install_cmd("samba", "smbclient", d=d))
            .replace("@@SVCS@@", SAMBA_SVCS.get(f, "smb nmb"))
            .replace("@@SHARES@@", shlex.quote(str(SHARES_CONF)))
            .replace("@@SRC@@", shlex.quote(src_conf))
            .replace("@@GUEST@@", GUEST_FIX if use_guest else ""))


def run_root_script(script, log, stdin_text=None):
    """Spustí bash skript přes pkexec (zadání hesla). Heslo se předává přes stdin, ne v souboru."""
    if not shutil.which("pkexec"):
        raise InstallError("Chybí pkexec (polkit).")
    fd, path = tempfile.mkstemp(suffix=".sh", prefix="fedora-setup-")
    with os.fdopen(fd, "w") as fh:
        fh.write(script)
    try:
        rc = run(["pkexec", "bash", path], log, check=False, stdin_text=stdin_text)
    finally:
        os.remove(path)
    if rc in (126, 127):
        raise InstallError("Operace byla zrušena (nebo chybí oprávnění).")
    if rc != 0:
        raise InstallError(f"Operace selhala (kód {rc}), viz výpis výše.")

# ============================================================ STAV SYSTÉMU / SÍŤ ====
import json
import platform
import socket
import time
import urllib.request

APP_NAME = "NetPanel"
PDN_REPO = "paintdotnet/Paint.NET-on-Wine"
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "netpanel"
DLNA_CONF = Path(os.environ.get("NETPANEL_DLNA_CONF", "/etc/minidlna.conf"))


def sh(cmd, timeout=8, stdin=None):
    """Tichý příkaz: vrací (návratový kód, stdout)."""
    try:
        r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout, input=stdin)
        return r.returncode, (r.stdout or "").strip()
    except Exception:  # noqa: BLE001
        return 127, ""


def rpm_has(*names):
    return bool(shutil.which("rpm")) and all(sh(["rpm", "-q", n])[0] == 0 for n in names)


def svc_active(name):
    return sh(["systemctl", "is-active", name])[1] == "active"


def fmt_bytes(n):
    n = float(n)
    for u in ("B", "kB", "MB", "GB", "TB"):
        if n < 1000 or u == "TB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1000


def fmt_rate(n):
    return fmt_bytes(n) + "/s"


def nm_split(line):
    """Rozdělí řádek terse výstupu nmcli (dvojtečka v hodnotě je escapovaná zpětným lomítkem)."""
    parts = re.split(r"(?<!\\):", line)
    return [p.replace("\\:", ":").replace("\\\\", "\\") for p in parts]


def net_overview():
    info = dict(devices=[], ips={}, gateway="", connectivity="", wifi_enabled=None)
    rc, out = sh(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device"])
    if rc == 0:
        for line in out.splitlines():
            p = nm_split(line)
            if len(p) >= 4 and p[1] not in ("loopback", "bridge", "tun", "wifi-p2p") and not p[0].startswith(("lo", "virbr", "docker")):
                info["devices"].append(dict(dev=p[0], type=p[1], state=p[2], conn=p[3]))
    rc, out = sh(["ip", "-j", "-4", "addr"])
    if rc == 0 and out:
        try:
            for it in json.loads(out):
                info["ips"][it.get("ifname")] = [a["local"] for a in it.get("addr_info", []) if a.get("family") == "inet"]
        except ValueError:
            pass
    rc, out = sh(["ip", "-j", "route", "show", "default"])
    if rc == 0 and out:
        try:
            r = json.loads(out)
            if r:
                info["gateway"] = r[0].get("gateway", "")
        except ValueError:
            pass
    info["connectivity"] = sh(["nmcli", "networking", "connectivity", "check"])[1]
    rc, out = sh(["nmcli", "radio", "wifi"])
    info["wifi_enabled"] = (out == "enabled") if rc == 0 else None
    return info


def active_connections():
    rc, out = sh(["nmcli", "-t", "-f", "NAME,TYPE,DEVICE", "connection", "show", "--active"])
    res = []
    if rc == 0:
        for line in out.splitlines():
            p = nm_split(line)
            if len(p) >= 3 and p[1] not in ("loopback", "bridge") and p[2] and not p[2].startswith(("lo", "virbr", "docker")):
                res.append(dict(name=p[0], type=p[1], dev=p[2]))
    return res


def wifi_list(rescan=True):
    rc, out = sh(["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "dev", "wifi", "list",
                  "--rescan", "yes" if rescan else "no"], timeout=30)
    best = {}
    if rc == 0:
        for line in out.splitlines():
            p = nm_split(line)
            if len(p) < 4 or not p[1]:
                continue
            ent = dict(inuse=p[0].strip() == "*", ssid=p[1], signal=int(p[2] or 0), sec=p[3] or "otevřená")
            if p[1] not in best or ent["inuse"] or ent["signal"] > best[p[1]]["signal"]:
                best[p[1]] = ent
    return sorted(best.values(), key=lambda e: (not e["inuse"], -e["signal"]))


def signal_bars(sig):
    n = 1 + min(3, sig // 26)
    return "▂▄▆█"[:n].ljust(4, "·")


def wifi_connect(ssid, password, log):
    cmd = ["nmcli", "dev", "wifi", "connect", ssid]
    if password:
        cmd += ["password", password]
    log(f"$ nmcli dev wifi connect {ssid} " + ("password ****" if password else ""))
    rc, out = sh(cmd, timeout=60)
    log(out)
    if rc != 0:
        raise InstallError("Připojení k Wi-Fi se nepodařilo (špatné heslo nebo slabý signál).")


CUSTOM_DNS = "Vlastní server…"
DNS_PRESETS = {
    "Automaticky (od routeru)": "",
    "Cloudflare (1.1.1.1)": "1.1.1.1 1.0.0.1",
    "Google (8.8.8.8)": "8.8.8.8 8.8.4.4",
    "Quad9 (9.9.9.9)": "9.9.9.9 149.112.112.112",
    CUSTOM_DNS: "__custom__",
}
DNS_CFG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "netpanel" / "dns.json"


def parse_dns(text):
    """Vrátí seznam platných IP adres (IPv4/IPv6) z textu; při chybě ValueError."""
    import ipaddress
    parts = [x for x in re.split(r"[\s,;]+", text.strip()) if x]
    if not parts:
        raise ValueError("Zadej alespoň jednu adresu DNS serveru, např. 192.168.1.10.")
    out = []
    for x in parts:
        try:
            out.append(str(ipaddress.ip_address(x)))
        except ValueError:
            raise ValueError(f"„{x}“ není platná IP adresa.") from None
    return out


def load_custom_dns():
    try:
        return json.loads(DNS_CFG.read_text()).get("custom", "")
    except Exception:  # noqa: BLE001
        return ""


def save_custom_dns(text):
    try:
        DNS_CFG.parent.mkdir(parents=True, exist_ok=True)
        DNS_CFG.write_text(json.dumps({"custom": text}))
    except OSError:
        pass


def set_dns(conn, servers, log):
    ips = servers.split() if isinstance(servers, str) else list(servers)
    v4 = [i for i in ips if ":" not in i]
    v6 = [i for i in ips if ":" in i]
    if ips:
        run(["nmcli", "connection", "modify", conn,
             "ipv4.dns", " ".join(v4), "ipv4.ignore-auto-dns", "yes" if v4 else "no",
             "ipv6.dns", " ".join(v6), "ipv6.ignore-auto-dns", "yes" if v6 else "no"], log)
    else:
        run(["nmcli", "connection", "modify", conn, "ipv4.dns", "", "ipv4.ignore-auto-dns", "no",
             "ipv6.dns", "", "ipv6.ignore-auto-dns", "no"], log)
    run(["nmcli", "connection", "up", conn], log, check=False)


# ------------------------------------------------- zařízení v síti (sken) ----
def _local_subnet():
    """(iface, ip, síť, brána) první aktivní IPv4 sítě."""
    import ipaddress
    gw, gdev = "", ""
    rc, out = sh(["ip", "-4", "route", "show", "default"])
    m = re.search(r"default via (\S+) dev (\S+)", out or "")
    if m:
        gw, gdev = m.group(1), m.group(2)
    rc, out = sh(["ip", "-4", "-o", "addr", "show", "scope", "global"])
    for line in (out or "").splitlines():
        m = re.search(r"^\d+:\s+(\S+)\s+inet\s+(\S+)", line)
        if not m or (gdev and m.group(1) != gdev):
            continue
        ifc = ipaddress.ip_interface(m.group(2))
        net = ifc.network
        if net.prefixlen < 24:      # velké sítě omezíme na /24 kolem naší adresy
            net = ipaddress.ip_network(f"{ifc.ip}/24", strict=False)
        return m.group(1), str(ifc.ip), net, gw
    return "", "", None, gw


def _oui_vendor(mac):
    key = mac.upper().replace(":", "")[:6]
    for f in ("/usr/share/hwdata/oui.txt", "/usr/share/ieee-data/oui.txt", "/var/lib/ieee-data/oui.txt"):
        try:
            with open(f, encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if line.startswith(key) and "(base 16)" in line:
                        return line.split("(base 16)")[1].strip()
        except OSError:
            continue
    return ""


def _ssdp_scan(timeout=3.0):
    """UPnP/SSDP: {ip: {'location':..., 'server':..., 'st': set()}}"""
    res = {}
    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
           "MX: 2\r\nST: ssdp:all\r\n\r\n").encode()
    try:
        so = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        so.settimeout(0.6)
        so.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        for _ in range(2):
            so.sendto(msg, ("239.255.255.250", 1900))
        end = time.time() + timeout
        while time.time() < end:
            try:
                data, addr = so.recvfrom(4096)
            except socket.timeout:
                continue
            d = res.setdefault(addr[0], {"location": "", "server": "", "st": set()})
            for ln in data.decode("utf-8", "ignore").splitlines():
                k, _, v = ln.partition(":")
                k = k.strip().lower()
                if k == "location" and not d["location"]:
                    d["location"] = v.strip()
                elif k == "server":
                    d["server"] = v.strip()
                elif k in ("st", "nt"):
                    d["st"].add(v.strip())
        so.close()
    except OSError:
        pass
    return res


def _upnp_info(location):
    try:
        if not location.startswith("http"):
            return {}
        with urllib.request.urlopen(location, timeout=2) as r:
            x = r.read(60000).decode("utf-8", "ignore")
        g = lambda t: (re.search(rf"<{t}>([^<]*)</{t}>", x) or [None, ""])[1].strip()  # noqa: E731
        return {"name": g("friendlyName"), "model": g("modelName"), "maker": g("manufacturer"),
                "url": g("presentationURL")}
    except Exception:  # noqa: BLE001
        return {}


def _mdns_scan():
    """{ip: {'name':..., 'services': set()}} přes avahi-browse (pokud je k dispozici)."""
    res = {}
    if not shutil.which("avahi-browse"):
        return res
    rc, out = sh(["avahi-browse", "-a", "-t", "-r", "-p", "-k"], timeout=12)
    for line in (out or "").splitlines():
        f = line.split(";")
        if f[0] != "=" or len(f) < 9 or f[2] != "IPv4":
            continue
        d = res.setdefault(f[7], {"name": "", "services": set()})
        d["name"] = d["name"] or f[6].removesuffix(".local")
        d["services"].add(f[4])
    return res


def _port_open(ip, port, to=0.6):
    try:
        with socket.create_connection((ip, port), timeout=to):
            return True
    except OSError:
        return False


PORTS = {80: "web", 443: "webs", 8080: "web8080", 445: "smb", 139: "smb", 631: "ipp", 9100: "raw",
         515: "lpd", 22: "ssh", 3389: "rdp", 5900: "vnc", 32400: "plex", 8200: "dlna"}


def scan_network(progress=None):
    """Najde zařízení v lokální síti. Vrací seznam slovníků (bez root práv)."""
    from concurrent.futures import ThreadPoolExecutor
    import ipaddress
    say = progress or (lambda t: None)
    ifc, myip, net, gw = _local_subnet()
    if net is None:
        return []
    say("Zjišťuji, kdo je v síti…")
    hosts = [str(h) for h in net.hosts()]
    with ThreadPoolExecutor(64) as ex:
        list(ex.map(lambda h: sh(["ping", "-c", "1", "-W", "1", h], timeout=3), hosts))
    macs = {}
    rc, out = sh(["ip", "-4", "neigh", "show", "dev", ifc] if ifc else ["ip", "-4", "neigh"])
    for line in (out or "").splitlines():
        m = re.match(r"(\S+) .*lladdr (\S+)", line)
        if m and "FAILED" not in line:
            macs[m.group(1)] = m.group(2)
    macs.setdefault(myip, "")
    say("Ptám se na jména a služby (UPnP, mDNS, NetBIOS)…")
    with ThreadPoolExecutor(4) as ex:
        f_ssdp, f_mdns = ex.submit(_ssdp_scan), ex.submit(_mdns_scan)
        ssdp, mdns = f_ssdp.result(), f_mdns.result()
    ips = sorted(macs, key=lambda x: ipaddress.ip_address(x))

    def probe(ip):
        d = {"ip": ip, "mac": macs.get(ip, ""), "me": ip == myip, "ports": set(), "name": "", "vendor": "",
             "kind": "", "urls": []}
        for pt in PORTS:
            if _port_open(ip, pt):
                d["ports"].add(PORTS[pt])
        try:
            d["name"] = socket.gethostbyaddr(ip)[0].split(".")[0]
        except OSError:
            pass
        if not d["name"] and shutil.which("nmblookup") and ("smb" in d["ports"]):
            rc, o = sh(["nmblookup", "-A", ip], timeout=4)
            m = re.search(r"^\s*(\S+)\s+<00>\s+-\s+(?!<GROUP>)", o or "", re.M)
            if m:
                d["name"] = m.group(1)
        mm = mdns.get(ip)
        if mm:
            d["name"] = d["name"] or mm["name"]
        d["mdns"] = mm["services"] if mm else set()
        sd = ssdp.get(ip)
        up = _upnp_info(sd["location"]) if sd else {}
        d["upnp"] = bool(sd)
        if up.get("name") and not d["name"]:
            d["name"] = up["name"]
        d["model"] = " ".join(x for x in (up.get("maker"), up.get("model")) if x)
        if d["mac"]:
            d["vendor"] = _oui_vendor(d["mac"])
        sts = " ".join(sd["st"]) if sd else ""
        svc = " ".join(d["mdns"])
        if ip == gw or "InternetGatewayDevice" in sts:
            d["kind"] = "Router"
        elif "ipp" in d["ports"] or "raw" in d["ports"] or "lpd" in d["ports"] or "_ipp" in svc or "_printer" in svc:
            d["kind"] = "Tiskárna"
        elif "MediaRenderer" in sts or "_airplay" in svc or "_googlecast" in svc:
            d["kind"] = "TV / přehrávač"
        elif "rdp" in d["ports"] or ("smb" in d["ports"] and not d["upnp"] and "dlna" not in d["ports"]):
            d["kind"] = "Počítač (Windows / Samba)"
        elif "smb" in d["ports"] and ("ssh" in d["ports"] or "dlna" in d["ports"]):
            d["kind"] = "NAS / server"
        elif d["ports"] & {"web", "webs", "web8080"}:
            d["kind"] = "Přístupový bod / zařízení s webem"
        elif "ssh" in d["ports"]:
            d["kind"] = "Počítač / server (SSH)"
        else:
            d["kind"] = "Jiné zařízení"
        if d["ports"] & {"web", "web8080"}:
            d["urls"].append(f"http://{ip}" + (":8080" if "web" not in d["ports"] else ""))
        elif "webs" in d["ports"]:
            d["urls"].append(f"https://{ip}")
        if "ipp" in d["ports"]:
            d["urls"].append(f"http://{ip}:631")
        if "smb" in d["ports"]:
            d["urls"].append(f"smb://{ip}/")
        if "ssh" in d["ports"]:
            d["urls"].append(f"ssh://{ip}")
        if "rdp" in d["ports"]:
            d["urls"].append(f"rdp://{ip}")
        return d

    with ThreadPoolExecutor(32) as ex:
        res = list(ex.map(probe, ips))
    order = {"Router": 0, "Přístupový bod / zařízení s webem": 1, "Tiskárna": 2}
    res.sort(key=lambda d: (order.get(d["kind"], 5), ipaddress.ip_address(d["ip"])))
    return res


def internet_test(log, gateway=""):
    ok = True
    if gateway:
        rc, _ = sh(["ping", "-c", "2", "-W", "2", gateway], timeout=10)
        log(("✓ Router odpovídá" if rc == 0 else "✗ Router (brána) neodpovídá") + f" ({gateway})")
        ok &= rc == 0
    rc, _ = sh(["ping", "-c", "2", "-W", "2", "1.1.1.1"], timeout=10)
    log("✓ Internet (1.1.1.1) funguje" if rc == 0 else "✗ Internet (1.1.1.1) nedostupný")
    ok &= rc == 0
    try:
        socket.setdefaulttimeout(4)
        socket.getaddrinfo("fedoraproject.org", 443)
        log("✓ DNS funguje (fedoraproject.org)")
    except OSError:
        log("✗ DNS nefunguje – zkus v kartě DNS jinou službu")
        ok = False
    log("Výsledek: vše v pořádku." if ok else "Výsledek: byl nalezen problém (viz ✗ výše).")


def read_net_counters():
    d = {}
    try:
        for line in Path("/proc/net/dev").read_text().splitlines()[2:]:
            name, rest = line.split(":", 1)
            f = rest.split()
            d[name.strip()] = (int(f[0]), int(f[8]))
    except (OSError, ValueError, IndexError):
        pass
    return d


def disk_usage_list():
    out, seen = [], set()
    try:
        lines = Path("/proc/mounts").read_text().splitlines()
    except OSError:
        return out
    for line in lines:
        p = line.split()
        if len(p) < 3:
            continue
        mp, fs = p[1].replace("\\040", " "), p[2]
        if mp in seen or fs in ("tmpfs", "devtmpfs", "proc", "sysfs", "overlay", "squashfs", "efivarfs"):
            continue
        if mp in ("/", "/home") or mp.startswith(("/run/media/", "/mnt/", "/media/")):
            try:
                u = shutil.disk_usage(mp)
            except OSError:
                continue
            seen.add(mp)
            out.append(dict(mp=mp, fs=fs, used=u.used, total=u.total))
    return out[:8]


def repos_ready():
    """Jsou zapnuté doplňkové zdroje (RPM Fusion / non-free / multilib / Packman)?"""
    f = fam()
    try:
        if f == "fedora":
            return rpm_has("rpmfusion-free-release", "rpmfusion-nonfree-release")
        if f == "debian":
            txt = "".join(Path(x).read_text(errors="ignore") for x in
                          glob.glob("/etc/apt/sources.list") + glob.glob("/etc/apt/sources.list.d/*"))
            return bool(re.search(r"non-free|multiverse", txt))
        if f == "arch":
            return bool(re.search(r"^\[multilib\]", Path("/etc/pacman.conf").read_text(), re.M))
        if f == "suse":
            return "packman" in sh(["zypper", "-n", "lr"])[1].lower()
    except OSError:
        pass
    return False


def gather_status():
    st = {}
    st["rpmfusion"] = repos_ready()
    st["flathub"] = bool(shutil.which("flatpak")) and "flathub" in sh(["flatpak", "remotes", "--columns=name"])[1]
    f = fam()
    st["mesa_va"] = pkg_installed_py({"fedora": "mesa-va-drivers-freeworld", "debian": "mesa-va-drivers",
                                      "arch": "libva-mesa-driver", "suse": "Mesa-libva"}.get(f, "mesa-va-drivers"))
    st["ffmpeg"] = pkg_installed_py("ffmpeg")
    st["steam"] = pkg_installed_py({"debian": "steam-installer"}.get(f, "steam")) or \
        (f == "debian" and pkg_installed_py("steam-launcher"))
    st["insync"] = pkg_installed_py("insync")
    w = find_wine()
    st["wine"] = ""
    if w:
        try:
            st["wine"] = wine_version(w)[1]
        except InstallError:
            st["wine"] = "nainstalováno"
    st["pdn"] = APP.exists() and DESKTOP.exists()
    st["samba"] = svc_active("smb") or svc_active("smbd")
    st["dlna"] = svc_active("minidlna")
    st["net"] = net_overview()
    st["disks"] = disk_usage_list()
    try:
        st["cifs"] = sum(1 for l in Path("/proc/mounts").read_text().splitlines() if l.split()[2:3] in (["cifs"], ["smb3"]))
    except OSError:
        st["cifs"] = 0
    try:
        st["os"] = next((l.split("=", 1)[1].strip().strip('"') for l in OS_RELEASE.read_text().splitlines()
                         if l.startswith("PRETTY_NAME=")), "Linux")
    except OSError:
        st["os"] = "Linux"
    return st


# ------------------------------------------------------------------ DLNA ----
DLNA_TYPES = {"Vše": "", "Video": "V", "Hudba": "A", "Obrázky": "P"}


def build_dlna_conf(name, port, dirs):
    lines = ["# Spravováno aplikací NetPanel – ruční úpravy budou přepsány", f"port={int(port)}",
             f"friendly_name={name}", "inotify=yes", "db_dir=/var/cache/minidlna", "log_dir=/var/log/minidlna",
             "album_art_names=Cover.jpg/cover.jpg/Folder.jpg/folder.jpg/AlbumArtSmall.jpg/Thumb.jpg"]
    for t, path in dirs:
        lines.append(f"media_dir={t + ',' if t else ''}{path}")
    return "\n".join(lines) + "\n"


def parse_dlna_conf(text):
    name, port, dirs = "", 8200, []
    for raw in text.splitlines():
        l = raw.strip()
        if not l or l.startswith("#") or "=" not in l:
            continue
        k, v = l.split("=", 1)
        if k == "friendly_name":
            name = v.strip()
        elif k == "port" and v.strip().isdigit():
            port = int(v.strip())
        elif k == "media_dir":
            m = re.match(r"^([VAP]),(/.*)$", v.strip())
            dirs.append((m.group(1), m.group(2)) if m else ("", v.strip()))
    return name, port, dirs


DLNA_SCRIPT = r"""set -e
@@INSTALL@@
if [ -f /etc/minidlna.conf ] && [ ! -f /etc/minidlna.conf.netpanel-orig ]; then cp -a /etc/minidlna.conf /etc/minidlna.conf.netpanel-orig; fi
install -m 644 -o root -g root @@SRC@@ /etc/minidlna.conf
mkdir -p /var/cache/minidlna /var/log/minidlna
chown -R minidlna:minidlna /var/cache/minidlna /var/log/minidlna 2>/dev/null || true
if command -v getsebool >/dev/null 2>&1 && [ "$(getenforce 2>/dev/null)" != "Disabled" ]; then
  for b in $(getsebool -a 2>/dev/null | awk '/^(minidlna|dlna)_(read|use)/ {print $1}'); do
    echo "SELinux: zapínám $b"; setsebool -P "$b" on || true
  done
fi
if command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
  firewall-cmd --permanent --add-port=@@PORT@@/tcp --add-port=1900/udp && firewall-cmd --reload \
    || echo "VAROVÁNÍ: firewall se nepodařilo upravit"
elif command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow @@PORT@@/tcp && ufw allow 1900/udp || echo "VAROVÁNÍ: firewall (ufw) se nepodařilo upravit"
fi
systemctl enable minidlna
systemctl restart minidlna
echo "DLNA server běží (název v síti: viz nastavení)."
"""
DLNA_STOP_SCRIPT = "systemctl disable --now minidlna\necho \"DLNA vypnuto.\"\n"
DLNA_RESCAN_SCRIPT = ("systemctl stop minidlna\nrm -f /var/cache/minidlna/files.db\nsystemctl start minidlna\n"
                      "echo \"Knihovna se přeskenuje (může to chvíli trvat).\"\n")


def dlna_script(src, port, d=None):
    return (pm_prelude(d) + DLNA_SCRIPT.replace("@@INSTALL@@", install_cmd("minidlna", d=d))
            .replace("@@SRC@@", shlex.quote(src)).replace("@@PORT@@", str(int(port))))


# ------------------------------------------------------- Paint.NET stažení ----
def pdn_find_release():
    """Najde nejnovější Paint.NET-on-Wine na GitHubu (bez API, tedy bez limitů). Vrací (tag, url, název)."""
    hdr = {"User-Agent": APP_NAME}
    try:
        with urllib.request.urlopen(urllib.request.Request(f"https://github.com/{PDN_REPO}/releases/latest", headers=hdr),
                                    timeout=25) as r:
            tag = r.geturl().rstrip("/").rsplit("/", 1)[-1]
        with urllib.request.urlopen(urllib.request.Request(
                f"https://github.com/{PDN_REPO}/releases/expanded_assets/{tag}", headers=hdr), timeout=25) as r:
            html = r.read().decode("utf-8", "replace")
    except OSError as e:
        raise InstallError(f"Nelze zjistit nejnovější verzi Paint.NET (zkontroluj internet): {e}")
    links = re.findall(r'href="(/%s/releases/download/[^"]+\.zip)"' % re.escape(PDN_REPO), html)
    arch = "arm64" if platform.machine().lower() in ("aarch64", "arm64") else "x64"
    pick = [l for l in links if f".portable.{arch}." in l]
    if not pick:
        raise InstallError(f"Ve vydání {tag} jsem nenašel balíček pro {arch}. "
                           f"Stáhni ho ručně: https://github.com/{PDN_REPO}/releases")
    return tag, "https://github.com" + pick[0], pick[0].rsplit("/", 1)[-1]


def pdn_download(log):
    """Stáhne nejnovější portable build do ~/.cache/netpanel/ (když už tam je, použije ho)."""
    log("Hledám nejnovější Paint.NET pro Wine na GitHubu …")
    tag, url, name = pdn_find_release()
    log(f"Nejnovější verze: {tag}")
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    dest = CACHE_DIR / name
    if dest.exists() and zipfile.is_zipfile(dest):
        log(f"Už stažené: {dest}")
        return dest
    part = dest.with_suffix(".part")
    log(f"Stahuji {name} …")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": APP_NAME}), timeout=60) as r, \
                open(part, "wb") as out:
            total = int(r.headers.get("Content-Length") or 0)
            got, last = 0, -10
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
                got += len(chunk)
                if total and got * 100 // total >= last + 10:
                    last = got * 100 // total
                    log(f"  {last} % ({fmt_bytes(got)} / {fmt_bytes(total)})")
    except OSError as e:
        part.unlink(missing_ok=True)
        raise InstallError(f"Stažení selhalo: {e}")
    if not zipfile.is_zipfile(part):
        part.unlink(missing_ok=True)
        raise InstallError("Stažený soubor není platný ZIP.")
    part.rename(dest)
    log("Staženo.")
    return dest


def uninstall_pdn(log, purge_prefix=False):
    for p in (DESKTOP, ICON, LAUNCHER):
        if p.exists():
            p.unlink()
            log(f"Smazáno {p}")
    if APP.exists():
        shutil.rmtree(APP)
        log(f"Smazáno {APP}")
    if purge_prefix and PREFIX.exists():
        shutil.rmtree(PREFIX)
        log(f"Smazáno {PREFIX}")
    try:
        ROOT.rmdir()
    except OSError:
        pass
    if shutil.which("update-desktop-database"):
        run(["update-desktop-database", DESKTOP.parent], log, check=False)
    log("Paint.NET odinstalován.")


# ============================================================ PRŮVODCI – logika ====
def fstab_add_entries_text(entries):
    """Přidá záznamy do fstab (jen s novým mount pointem). Vrací (text, složky k vytvoření, přidané, přeskočené)."""
    try:
        txt = FSTAB_PATH.read_text()
    except OSError:
        txt = ""
    items = parse_fstab(txt)
    taken = mount_points(items)
    added, skipped = [], 0
    for f in entries:
        if norm_mp(f[1]) in taken:
            skipped += 1
            continue
        items.append({"type": "entry", "fields": f, "orig": None, "raw": None, "new": True})
        taken.add(norm_mp(f[1]))
        added.append(f)
    return render_fstab(items), dirs_to_create(items), added, skipped


def wizard_apply_script(entries, with_creds=False):
    """Jeden root skript (jedno heslo): případně uložení hesla k NAS, zápis do fstab a připojení.
    Vrací (skript, dočasný soubor, přidané, počet přeskočených); skript None, když není co přidat."""
    text, mkdirs, added, skipped = fstab_add_entries_text(entries)
    if not added:
        return None, None, added, skipped
    fd, path = tempfile.mkstemp(suffix=".fstab")
    with os.fdopen(fd, "w") as fh:
        fh.write(text)
    script = (cred_script() if with_creds else "") + fstab_save_script(
        path, mkdirs, any(f[2].startswith("ntfs") for f in added), any(f[2] == "cifs" for f in added))
    for f in added:
        mp = f[1].replace("\\040", " ")
        script += f'mount {shlex.quote(mp)} && echo "Připojeno: "{shlex.quote(mp)} || echo "Nepodařilo se připojit hned: "{shlex.quote(mp)}" (zkontroluj po restartu)"\n'
    return script, path, added, skipped


def free_partitions():
    """Disky, které ještě nejsou ve fstab ani připojené jako systémové."""
    try:
        fs_text = FSTAB_PATH.read_text()
    except OSError:
        fs_text = ""
    out = []
    for p in list_partitions():
        if p["mp"] in ("/", "/boot", "/boot/efi", "/home") or p["uuid"] in fs_text:
            continue
        out.append(p)
    return out


def safe_name(text, default="Disk"):
    n = re.sub(r"[^\w.-]", "_", text.strip())
    return n or default

# ================================================================== GUI ====
THEMES = {
    "dark": dict(bg="#0d1014", side="#11151a", surface="#161b21", surface2="#1c222a", hover="#232a33",
                 border="#262d36", text="#e8ebf0", muted="#8a94a3", accent="#14b8a6", accent2="#0ea5e9",
                 ok="#22c55e", warn="#f59e0b", danger="#ef4444"),
    "light": dict(bg="#f3f5f8", side="#ffffff", surface="#ffffff", surface2="#f0f3f6", hover="#e8edf2",
                  border="#dde3ea", text="#141a22", muted="#5f6b7a", accent="#0d9488", accent2="#0284c7",
                  ok="#16a34a", warn="#d97706", danger="#dc2626"),
    "mussel": dict(bg="#f4f2f8", side="#ece9f4", surface="#ffffff", surface2="#f4f1f9", hover="#e8e3f2",
                   border="#ddd7e8", text="#1c1e35", muted="#6a6782", accent="#3d4a8f", accent2="#7b5aa6",
                   ok="#17876a", warn="#c07812", danger="#c0334f"),
}
NAV_COLORS = {"dash": "#14b8a6", "sw": "#f59e0b", "net": "#3b82f6", "devices": "#a855f7", "stats": "#22c55e",
              "wiz": "#ec4899", "samba": "#eab308", "fstab": "#06b6d4", "dlna": "#ef4444"}
THEME_NAMES = {"dark": "Tmavý", "light": "Světlý", "mussel": "Mušle"}
THEME_CFG = DNS_CFG.parent / "theme.json"


def theme_colors(name):
    t = dict(THEMES.get(name, THEMES["dark"]))
    t.update(card=t["surface"], sb=t["side"], sbtext=t["muted"], sbsel=t["hover"], good=t["ok"], bad=t["danger"],
             tx=t["accent2"])
    return t


T = theme_colors("dark")   # sdílený slovník barev (mění se na místě při přepnutí vzhledu)


def load_theme_name():
    try:
        n = json.loads(THEME_CFG.read_text()).get("theme", "dark")
        return n if n in THEMES else "dark"
    except Exception:  # noqa: BLE001
        return "dark"


def save_theme_name(n):
    try:
        THEME_CFG.parent.mkdir(parents=True, exist_ok=True)
        THEME_CFG.write_text(json.dumps({"theme": n}))
    except OSError:
        pass


ICONS = {
    "home": '<path d="M3.5 11 12 4l8.5 7"/><path d="M5.5 10v9.5h13V10"/><path d="M10 19.5v-5h4v5"/>',
    "box": '<path d="M12 3 4 7v10l8 4 8-4V7z"/><path d="m4 7 8 4 8-4M12 11v10"/>',
    "globe": '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3 3.2 3 14.8 0 18M12 3c-3 3.2-3 14.8 0 18"/>',
    "net": '<rect x="9" y="3" width="6" height="5" rx="1"/><rect x="3" y="16" width="6" height="5" rx="1"/><rect x="15" y="16" width="6" height="5" rx="1"/><path d="M12 8v4M6 16v-4h12v4"/>',
    "chart": '<path d="M4 20V10M10 20V4M16 20v-7M21 20H3"/>',
    "wand": '<path d="m4 20 11-11"/><path d="m14 6 4 4"/><path d="M18 3v3M16.5 4.5h3M6 3.5v2M5 4.5h2M20 14v2M19 15h2"/>',
    "folder": '<path d="M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2h8.5A1.5 1.5 0 0 1 21 8.5v9a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5z"/>',
    "disk": '<rect x="3" y="14" width="18" height="6" rx="2"/><path d="m5 14 2-8a2 2 0 0 1 2-1.5h6a2 2 0 0 1 2 1.5l2 8"/><path d="M7.5 17h.01M11 17h4"/>',
    "tv": '<rect x="3" y="5" width="18" height="12" rx="2"/><path d="M8 21h8M12 17v4"/>',
    "search": '<circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.5"/>',
    "refresh": '<path d="M20 11a8 8 0 0 0-14.5-4.5L4 8"/><path d="M4 4v4h4"/><path d="M4 13a8 8 0 0 0 14.5 4.5L20 16"/><path d="M20 20v-4h-4"/>',
    "trash": '<path d="M4 6.5h16M9.5 6.5V4h5v2.5M6 6.5l1 14h10l1-14"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "save": '<path d="M5 4h11l3 3v13H5z"/><path d="M8 4v5h7V4M8 20v-6h8v6"/>',
    "play": '<path d="M7 4.5v15l12-7.5z"/>',
    "film": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M8 4v16M16 4v16M3 9h5M3 15h5M16 9h5M16 15h5"/>',
    "cup": '<path d="M7 3h10l-1 8a4 4 0 0 1-8 0z"/><path d="M12 15v6M8.5 21h7"/>',
    "wifi": '<path d="M2.5 9a15 15 0 0 1 19 0M5.5 12.5a10.5 10.5 0 0 1 13 0M8.5 16a6 6 0 0 1 7 0"/><circle cx="12" cy="19.2" r=".9"/>',
    "zap": '<path d="M13 2.5 5 13.5h6l-1 8 8-11h-6z"/>',
    "plug": '<path d="M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0z"/><path d="M12 17v4"/>',
    "compass": '<circle cx="12" cy="12" r="9"/><path d="m15.5 8.5-2 5-5 2 2-5z"/>',
    "printer": '<path d="M7 9V4h10v5"/><rect x="4" y="9" width="16" height="8" rx="2"/><path d="M7 14h10v6H7z"/>',
    "copy": '<rect x="8.5" y="8.5" width="12" height="12" rx="2"/><path d="M15.5 8.5V5.5a2 2 0 0 0-2-2h-8a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h3"/>',
    "x": '<path d="m6 6 12 12M18 6 6 18"/>',
    "sparkle": '<path d="M12 3c.8 5 2 6.2 7 7-5 .8-6.2 2-7 7-.8-5-2-6.2-7-7 5-.8 6.2-2 7-7z"/>',
}
EMOJI_ICON = {"🌐": "globe", "🔍": "search", "🔎": "search", "💾": "save", "💽": "disk", "📦": "box", "🗂": "folder",
              "🔄": "refresh", "🗑": "trash", "📂": "folder", "📊": "chart", "📺": "tv", "➕": "plus", "✨": "sparkle",
              "▶": "play", "🎞": "film", "🍷": "cup", "📡": "wifi", "🧪": "zap", "🔌": "plug", "📶": "wifi",
              "🧭": "compass", "🖨": "printer", "📋": "copy", "🧮": "chart", "📁": "folder", "❌": "x", "🏠": "home",
              "🖧": "net", "🧙": "wand"}
APP_ICON_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128"><defs><linearGradient id="bg" x1="0" y1="0" '
                'x2="1" y2="1"><stop offset="0" stop-color="#14b8a6"/><stop offset="1" stop-color="#0ea5e9"/></linearGradient>'
                '<linearGradient id="gl" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#fff" stop-opacity=".30"/>'
                '<stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient></defs>'
                '<rect width="128" height="128" rx="30" fill="url(#bg)"/>'
                '<path d="M0 30A30 30 0 0 1 30 0H98A30 30 0 0 1 128 30V66H0Z" fill="url(#gl)"/>'
                '<g stroke="#fff" stroke-width="7" stroke-linecap="round" stroke-linejoin="round" fill="none">'
                '<path d="M64 40v22M64 62 34 84M64 62l30 22"/></g>'
                '<g fill="#fff"><rect x="48" y="20" width="32" height="24" rx="6"/><rect x="18" y="78" width="32" height="24" rx="6"/>'
                '<rect x="78" y="78" width="32" height="24" rx="6"/></g></svg>')

QSS = """
* { font-family: "Inter", "Noto Sans", "Cantarell", "DejaVu Sans", sans-serif; }
QWidget { color: @text@; font-size: 13px; }
#root, #page, #pagewrap, QStackedWidget, QScrollArea, QScrollArea > QWidget { background: @bg@; }
QScrollArea { border: none; }
QLabel { color: @text@; background: transparent; }
QLabel[role="h1"] { font-size: 26px; font-weight: 700; }
QLabel[role="sub"] { color: @muted@; font-size: 13px; padding-bottom: 6px; }
QLabel[role="big"] { font-size: 22px; font-weight: 700; }
QLabel[role="muted"] { color: @muted@; }
QLabel[role="cardtitle"] { color: @text@; font-size: 15px; font-weight: 600; }
QGroupBox { background: @surface@; border: 1px solid @border@; border-radius: 14px; margin-top: 0; padding: 14px; }
QPushButton { background: @surface2@; border: 1px solid @border@; border-radius: 9px; padding: 8px 16px;
              font-weight: 600; outline: 0; color: @text@; }
QPushButton:hover { background: @hover@; }
QPushButton:pressed { background: @border@; }
QPushButton:disabled { color: @muted@; }
QPushButton[primary="true"] { background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 @accent@, stop:1 @accent2@);
                              color: white; border: none; padding: 9px 18px; }
QPushButton[primary="true"]:hover { background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 @accent_l@, stop:1 @accent2_l@); }
QPushButton[primary="true"]:disabled { background: @border@; color: @muted@; }
QPushButton[danger="true"]:hover { background: @danger@; color: white; border-color: @danger@; }
QLineEdit, QComboBox, QSpinBox { background: @surface2@; border: 1px solid @border@; border-radius: 8px; padding: 6px 9px;
                                 selection-background-color: @accent@; selection-color: white; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus { border: 1px solid @accent@; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox::down-arrow { image: url(@arrow_d@); width: 12px; height: 12px; }
QComboBox QAbstractItemView { background: @surface@; border: 1px solid @border@; selection-background-color: @hover@;
                              selection-color: @text@; outline: 0; }
QPlainTextEdit, QListWidget, QTableWidget { background: @surface@; border: 1px solid @border@; border-radius: 10px;
    padding: 4px; alternate-background-color: @surface2@; selection-background-color: @hover@;
    selection-color: @text@; outline: 0; }
QPlainTextEdit { background: @surface2@; }
QTableWidget { gridline-color: @border@; }
QTableWidget::item { padding: 5px 2px; }
QHeaderView::section { background: @surface@; border: none; border-bottom: 1px solid @border@; padding: 8px 6px;
                       color: @muted@; font-weight: 600; font-size: 12px; }
QHeaderView { background: @surface@; border: none; }
QTableCornerButton::section { background: @surface@; border: none; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: @border@; border-radius: 4px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: @muted@; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: @border@; border-radius: 4px; min-width: 30px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QCheckBox, QRadioButton { spacing: 9px; padding: 2px 0; }
QCheckBox::indicator { width: 16px; height: 16px; border: 2px solid @muted@; border-radius: 5px; background: @surface2@; }
QCheckBox::indicator:hover { border-color: @accent@; }
QCheckBox::indicator:checked { background: @accent@; border-color: @accent@; image: url(@check@); }
QListView::indicator, QTableView::indicator { width: 16px; height: 16px; border: 2px solid @muted@; border-radius: 5px; background: @surface2@; }
QListView::indicator:checked, QTableView::indicator:checked { background: @accent@; border-color: @accent@; image: url(@check@); }
QCheckBox::indicator:disabled { border-color: @border@; background: @bg@; }
QRadioButton::indicator { width: 12px; height: 12px; border: 2px solid @muted@; border-radius: 8px; background: @surface2@; }
QRadioButton::indicator:hover { border-color: @accent@; }
QRadioButton::indicator:checked { border: 2px solid @accent@; background: qradialgradient(cx:.5, cy:.5, radius:.5, fx:.5, fy:.5,
    stop:0 @accent@, stop:.5 @accent@, stop:.58 @surface2@, stop:1 @surface2@); }
QProgressBar { border: none; background: @border@; border-radius: 4px; max-height: 8px; text-align: center; color: transparent; }
QProgressBar::chunk { border-radius: 4px; background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 @accent@, stop:1 @accent2@); }
QMessageBox, QDialog, QWizard, QWizardPage { background: @bg@; }
QToolTip { background: @surface2@; color: @text@; border: 1px solid @border@; padding: 6px; border-radius: 6px; }
QMenu { background: @surface@; border: 1px solid @border@; border-radius: 10px; padding: 6px; }
QMenu::item { padding: 7px 22px 7px 12px; border-radius: 6px; }
QMenu::item:selected { background: @hover@; }
#sidebar { background: @side@; border-right: 1px solid @border@; }
#sidebar QLabel { color: @text@; }
#sidebar QLabel[role="muted"] { color: @muted@; }
#sidebar QPushButton { background: transparent; color: @muted@; text-align: left; border: none;
                       border-left: 3px solid transparent; border-radius: 10px; padding: 10px 14px; font-weight: 600; }
#sidebar QPushButton:hover { background: @hover@; color: @text@; }
#sidebar QPushButton:checked { background: @hover@; color: @accent@; border-left: 3px solid @accent@; }
#footer { background: @surface@; border-top: 1px solid @border@; }
"""


def build_qss(t):
    import tempfile
    import zlib

    def lighten(c, amt=0.14):
        h = c.lstrip("#")
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        return "#%02x%02x%02x" % (int(r + (255 - r) * amt), int(g + (255 - g) * amt), int(b + (255 - b) * amt))

    def asset(name, svg):
        d = Path(tempfile.gettempdir()) / f"netpanel-assets-{os.getuid() if hasattr(os, 'getuid') else 'x'}"
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{Path(name).stem}-{zlib.crc32(svg.encode()):08x}.svg"
        if not f.exists():
            f.write_text(svg)
        return str(f).replace("\\", "/")

    chk = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><path d="M3.5 8.5l3 3 6-7" fill="none" '
           'stroke="#ffffff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>')
    arr = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><path d="M3.5 6l4.5 4.5L12.5 6" fill="none" '
           f'stroke="{t["muted"]}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>')
    s = QSS
    extra = dict(accent_l=lighten(t["accent"]), accent2_l=lighten(t["accent2"]), check=asset("check", chk),
                 arrow_d=asset("arrow", arr))
    for k, v in {**t, **extra}.items():
        s = s.replace(f"@{k}@", v)
    return s


def pdn_run(src_text, log):
    """Paint.NET: bez zadané cesty se nejnovější build stáhne z GitHubu."""
    src = Path(src_text) if src_text and src_text != "auto" else pdn_download(log)
    install(src, log, recreate_prefix=False, use_dxvk=True)


def run_gui():
    from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, QThread, QTimer, pyqtSignal
    from PyQt6.QtGui import (QBrush, QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPalette, QPen,
                             QPixmap)
    from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog,
                                 QDialogButtonBox, QFileDialog, QFormLayout, QFrame, QGridLayout, QGroupBox,
                                 QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget,
                                 QLayout, QListWidgetItem, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
                                 QRadioButton, QScrollArea, QSizePolicy, QStyle, QSpinBox, QStackedWidget, QTableWidget,
                                 QTableWidgetItem, QVBoxLayout, QWidget)

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName("netpanel")
    T.clear()
    T.update(theme_colors(load_theme_name()))
    app.setStyleSheet(build_qss(T))
    try:
        from PyQt6.QtCore import QByteArray, QEvent, QObject
        from PyQt6.QtSvg import QSvgRenderer
    except ImportError:          # bez QtSvg jen nebudou ikony
        QSvgRenderer = None
        from PyQt6.QtCore import QByteArray, QEvent, QObject

    def svg_pixmap(svg, size):
        pm = QPixmap(size * 2, size * 2)
        pm.fill(Qt.GlobalColor.transparent)
        if QSvgRenderer is not None:
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            QSvgRenderer(QByteArray(svg.encode())).render(p)
            p.end()
        pm.setDevicePixelRatio(2)
        return pm

    def ic_pixmap(name, color, size=20, stroke=1.8):
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="%s" stroke-width="%s" '
               'stroke-linecap="round" stroke-linejoin="round">%s</svg>' % (color, stroke, ICONS.get(name, ICONS["globe"])))
        return svg_pixmap(svg, size)

    def ic_icon(name, color, size=20):
        i = QIcon()
        i.addPixmap(ic_pixmap(name, color, size))
        return i

    EMOJI_RE = re.compile("^(" + "|".join(re.escape(k) for k in EMOJI_ICON) + r")\ufe0f?\s*")

    def split_emoji(text):
        m = EMOJI_RE.match(text)
        return (EMOJI_ICON[m.group(1)], text[m.end():]) if m else (None, text)

    def paint_btn_icon(b):
        n = b.property("icname")
        if n and b.property("navicon") is None:
            col = "#ffffff" if b.property("primary") else (T["accent"] if b.property("navicon") is None else
                                                          (T["accent"] if b.isChecked() else T["muted"]))
            b.setIcon(ic_icon(n, col))
            b.setIconSize(QSize(18, 18))

    class Polisher(QObject):
        """Při prvním zobrazení nahradí emoji na začátku popisku tlačítka ikonou ve stylu aplikace."""

        def eventFilter(self, obj, ev):
            if ev.type() == QEvent.Type.Polish and isinstance(obj, QPushButton) and obj.property("icname") is None:
                n, rest = split_emoji(obj.text())
                if n:
                    obj.setProperty("icname", n)
                    obj.setText(rest)
                    paint_btn_icon(obj)
            return False

    polisher = Polisher()
    app.installEventFilter(polisher)
    f0 = app.font()
    f0.setPointSizeF(max(f0.pointSizeF(), 10))
    app.setFont(f0)

    # ---------------------------------------------------------- pomocné funkce ----
    def _wrapify(Base):
        class Wrap(Base):
            """Zaškrtávátko / přepínač, jehož text se zalamuje podle šířky okna."""

            def __init__(self, text=""):
                super().__init__()
                self._lb = QLabel(text, self)
                self._lb.setWordWrap(True)
                self._lb.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                sp = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
                sp.setHeightForWidth(True)
                self.setSizePolicy(sp)

            def _ind(self):
                return self.style().pixelMetric(QStyle.PixelMetric.PM_IndicatorWidth) + 12

            def setText(self, t):
                self._lb.setText(t)
                self.updateGeometry()

            def text(self):
                return self._lb.text()

            def hasHeightForWidth(self):
                return True

            def heightForWidth(self, w):
                return max(24, self._lb.heightForWidth(max(w - self._ind(), 40)) + 4)

            def minimumSizeHint(self):
                w = self._ind() + 140
                return QSize(w, self.heightForWidth(w))

            def sizeHint(self):
                return QSize(self._ind() + self._lb.sizeHint().width(), self._lb.sizeHint().height() + 4)

            def resizeEvent(self, e):
                super().resizeEvent(e)
                self._lb.setGeometry(self._ind(), 0, self.width() - self._ind(), self.height())
        return Wrap

    WrapCheck, WrapRadio = _wrapify(QCheckBox), _wrapify(QRadioButton)

    def cb(text, checked=True):
        c = WrapCheck(text)
        c.setChecked(checked)
        return c

    def hint(text):
        l = QLabel(text)
        l.setWordWrap(True)
        l.setProperty("role", "muted")
        return l

    def label(text, role=None, wrap=False):
        l = QLabel(text)
        if role:
            l.setProperty("role", role)
        l.setWordWrap(wrap)
        return l

    def primary(btn):
        btn.setProperty("primary", True)
        return btn

    def ask(parent, title, text, default_no=True):
        b = QMessageBox.StandardButton
        r = QMessageBox.question(parent, title, text, b.Yes | b.No, b.No if default_no else b.Yes)
        return r == b.Yes

    def clear_layout(lay, keep=0):
        while lay.count() > keep:
            it = lay.takeAt(keep)
            w_ = it.widget()
            if w_ is not None:
                w_.setParent(None)
                w_.deleteLater()
            elif it.layout():
                clear_layout(it.layout())

    class FlowLayout(QLayout):
        """Řádek, který se při nedostatku místa zalomí. Prvky se stretch>0 vyplní zbytek řádku."""

        def __init__(self, parent=None):
            super().__init__(parent) if parent is not None else super().__init__()
            self._items, self._stretch = [], []
            self._sp = 8
            self.setContentsMargins(0, 0, 0, 0)

        def addItem(self, it):
            self._items.append(it)
            self._stretch.append(0)

        def addWidget(self, w, stretch=0, *a):
            super().addWidget(w)
            if self._items:
                self._stretch[-1] = stretch

        def addLayout(self, lay, stretch=0):
            self.addChildLayout(lay)
            self.addItem(lay)
            self._stretch[-1] = stretch

        def addStretch(self, *a):
            pass

        def setSpacing(self, v):
            self._sp = v

        def spacing(self):
            return self._sp

        def count(self):
            return len(self._items)

        def itemAt(self, i):
            return self._items[i] if 0 <= i < len(self._items) else None

        def takeAt(self, i):
            if 0 <= i < len(self._items):
                self._stretch.pop(i)
                return self._items.pop(i)
            return None

        def expandingDirections(self):
            return Qt.Orientation(0)

        def hasHeightForWidth(self):
            return True

        def heightForWidth(self, w):
            return self._do(QRect(0, 0, w, 0), True)

        def setGeometry(self, r):
            super().setGeometry(r)
            self._do(r, False)

        def _w(self, it, st):
            if st:
                return max(60, min(it.minimumSize().width(), 220)) if it.minimumSize().width() else 140
            return it.sizeHint().width()

        def _do(self, rect, test):
            m = self.contentsMargins()
            r = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
            lines, cur, cw = [], [], 0
            for it, st in zip(self._items, self._stretch):
                if it.isEmpty():
                    continue
                w = min(self._w(it, st), max(r.width(), 1))
                if cur and cw + self._sp + w > r.width():
                    lines.append(cur)
                    cur, cw = [], 0
                cur.append((it, st, w))
                cw += w + (self._sp if len(cur) > 1 else 0)
            if cur:
                lines.append(cur)
            y = r.y()
            for ln in lines:
                extra = r.width() - sum(w for _, _, w in ln) - self._sp * (len(ln) - 1)
                tot = sum(st for _, st, _ in ln)
                ln = [(it, st, w + (int(extra * st / tot) if st and tot and extra > 0 else 0)) for it, st, w in ln]
                h = max((it.heightForWidth(w) if it.hasHeightForWidth() else it.sizeHint().height())
                        for it, _, w in ln)
                x = r.x()
                for it, st, w in ln:
                    if not test:
                        it.setGeometry(QRect(QPoint(x, y), QSize(w, h)))
                    x += w + self._sp
                y += h + self._sp
            return (y - self._sp if lines else y) - rect.y() + m.top() + m.bottom()

        def sizeHint(self):
            return self.minimumSize()

        def minimumSize(self):
            w = max([min(it.minimumSize().width(), 260) if not st else 60
                     for it, st in zip(self._items, self._stretch)] or [0])
            h = max([it.minimumSize().height() for it in self._items] or [0])
            m = self.contentsMargins()
            return QSize(w + m.left() + m.right(), h + m.top() + m.bottom())

    def card(title):
        box = QGroupBox()
        lay = QVBoxLayout(box)
        lay.setSpacing(8)
        lay.addWidget(label(split_emoji(title)[1], "cardtitle", True))
        return box, lay

    def mk_btn(text, fn, main=False, danger=False):
        b = QPushButton(text)
        b.clicked.connect(fn)
        if main:
            primary(b)
        if danger:
            b.setProperty("danger", True)
        return b

    def make_pixmap(size=256):
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if QSvgRenderer is not None:
            QSvgRenderer(QByteArray(APP_ICON_SVG.encode())).render(p)
        p.end()
        return pm

    class Worker(QThread):
        line = pyqtSignal(str)
        done = pyqtSignal(bool)

        def __init__(self, fn):
            super().__init__()
            self.fn = fn

        def run(self):
            try:
                self.fn(self.line.emit)
                self.done.emit(True)
            except InstallError as e:
                self.line.emit(f"\nCHYBA: {e}")
                self.done.emit(False)
            except Exception as e:  # noqa: BLE001
                self.line.emit(f"\nNEOČEKÁVANÁ CHYBA: {type(e).__name__}: {e}")
                self.done.emit(False)

    class BgWorker(QThread):
        result = pyqtSignal(object)

        def __init__(self, fn):
            super().__init__()
            self.fn = fn

        def run(self):
            try:
                self.result.emit(self.fn())
            except Exception:  # noqa: BLE001
                self.result.emit(None)

    # ------------------------------------------------------------ dialogy ----
    class DiskDialog(QDialog):
        def __init__(self, parent, taken):
            super().__init__(parent)
            self.setWindowTitle("Přidat disk")
            self.resize(640, 320)
            self.taken = taken
            self.parts = list_partitions()
            lay = QVBoxLayout(self)
            lay.addWidget(hint("Vyber disk (oddíl) a kam se má při startu připojit. Zobrazují se jen oddíly, "
                               "které mají UUID a souborový systém."))
            form = QFormLayout()
            self.combo = QComboBox()
            for p in self.parts:
                self.combo.addItem(p["text"])
            self.where = QComboBox()
            self.where.addItems(["Jako vyměnitelný disk (/run/media/<uživatel>/…) – zobrazí se v Dolphinu",
                                 "Do složky /mnt/…"])
            self.mp = QLineEdit()
            self.opts = QLineEdit()
            self.nofail = cb("Nezastavovat start systému, když disk chybí (nofail – doporučeno)")
            form.addRow("Disk:", self.combo)
            form.addRow("Kam připojit:", self.where)
            form.addRow("Složka:", self.mp)
            form.addRow("Možnosti:", self.opts)
            lay.addLayout(form)
            lay.addWidget(self.nofail)
            bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
            bb.accepted.connect(self.check)
            bb.rejected.connect(self.reject)
            lay.addWidget(bb)
            if not self.parts:
                lay.insertWidget(1, QLabel("Žádný vhodný oddíl nebyl nalezen."))
                bb.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            self.combo.currentIndexChanged.connect(self.refresh)
            self.where.currentIndexChanged.connect(self.refresh)
            self.nofail.toggled.connect(self.refresh_opts)
            self.refresh()

        def cur(self):
            return self.parts[self.combo.currentIndex()] if self.parts else None

        def refresh(self):
            p = self.cur()
            if not p:
                return
            name = re.sub(r"[^\w.-]", "_", p["label"] or p["name"])
            base = f"/run/media/{current_user()}/" if self.where.currentIndex() == 0 else "/mnt/"
            self.mp.setText(base + name)
            self.refresh_opts()

        def refresh_opts(self):
            p = self.cur()
            if p:
                self.opts.setText(default_disk_options(p["fstype"], self.nofail.isChecked()))

        def check(self):
            mp = norm_mp(self.mp.text())
            if not mp.startswith("/") or mp == "/":
                QMessageBox.warning(self, "Složka", "Zadej absolutní cestu, např. /mnt/Data.")
                return
            if mp in self.taken:
                QMessageBox.warning(self, "Složka", f"{mp} už ve fstab je použita.")
                return
            if not self.opts.text().strip():
                QMessageBox.warning(self, "Možnosti", "Možnosti nesmí být prázdné (stačí „defaults“).")
                return
            self.accept()

        def fields(self):
            p = self.cur()
            return [f"UUID={p['uuid']}", fstab_escape(norm_mp(self.mp.text())), p["fstype"],
                    self.opts.text().strip().replace(" ", ""), "0", "0"]

    class SmbDialog(QDialog):
        def __init__(self, parent, taken, server=""):
            super().__init__(parent)
            self.setWindowTitle("Přidat síťovou složku")
            self.resize(620, 300)
            self.taken = taken
            lay = QVBoxLayout(self)
            lay.addWidget(hint("Složka ze sítě (NAS, Windows, jiný počítač se Sambou). Přihlašovací údaje se "
                               "nastavují na záložce SAMBA editor."))
            form = QFormLayout()
            self.server = QLineEdit(server)
            self.server.setPlaceholderText("IP adresa nebo jméno, např. 192.168.1.10")
            self.share = QLineEdit()
            self.share.setPlaceholderText("Název sdílené složky, např. Filmy")
            self.mp = QLineEdit()
            self.creds = QLineEdit(str(CRED_FILE))
            self.nofail = cb("Nezastavovat start systému, když server není dostupný (nofail – doporučeno)")
            self.auto = cb("Připojit až při prvním použití (rychlejší start)", False)
            form.addRow("Server:", self.server)
            form.addRow("Sdílená složka:", self.share)
            form.addRow("Připojit do:", self.mp)
            form.addRow("Soubor s heslem:", self.creds)
            lay.addLayout(form)
            lay.addWidget(self.nofail)
            lay.addWidget(self.auto)
            bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
            bb.accepted.connect(self.check)
            bb.rejected.connect(self.reject)
            lay.addWidget(bb)
            self.share.textEdited.connect(lambda t: self.mp.setText("/mnt/" + t.strip().replace(" ", "_")))

        def check(self):
            if not self.server.text().strip() or not self.share.text().strip():
                QMessageBox.warning(self, "Chybí údaje", "Vyplň server i název sdílené složky.")
                return
            mp = norm_mp(self.mp.text())
            if not mp.startswith("/") or mp == "/":
                QMessageBox.warning(self, "Složka", "Zadej absolutní cestu, např. /mnt/Filmy.")
                return
            if mp in self.taken:
                QMessageBox.warning(self, "Složka", f"{mp} už ve fstab je použita.")
                return
            self.accept()

        def fields(self):
            src = f"//{self.server.text().strip()}/{self.share.text().strip()}"
            return [fstab_escape(src), fstab_escape(norm_mp(self.mp.text())), "cifs",
                    cifs_options(self.creds.text().strip(), self.nofail.isChecked(), self.auto.isChecked()),
                    "0", "0"]

    class ShareDialog(QDialog):
        def __init__(self, parent, names):
            super().__init__(parent)
            self.setWindowTitle("Sdílet složku")
            self.resize(600, 260)
            self.names = names
            lay = QVBoxLayout(self)
            form = QFormLayout()
            self.name = QLineEdit()
            self.name.setPlaceholderText("Název, pod kterým se složka objeví v síti")
            row = FlowLayout()
            self.path = QLineEdit()
            b = QPushButton("Procházet…")
            b.clicked.connect(self.browse)
            row.addWidget(self.path, 1)
            row.addWidget(b)
            self.mode = QComboBox()
            self.mode.addItems(["Čtení i zápis", "Jen čtení"])
            self.who = QComboBox()
            self.who.addItems(["Jen já (po zadání hesla)", "Kdokoli v síti bez hesla"])
            form.addRow("Název sdílení:", self.name)
            form.addRow("Složka:", row)
            form.addRow("Přístup:", self.mode)
            form.addRow("Kdo se může připojit:", self.who)
            lay.addLayout(form)
            bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
            bb.accepted.connect(self.check)
            bb.rejected.connect(self.reject)
            lay.addWidget(bb)

        def browse(self):
            p = QFileDialog.getExistingDirectory(self, "Vyber složku ke sdílení", str(Path.home()))
            if p:
                self.path.setText(p)
                if not self.name.text().strip():
                    self.name.setText(re.sub(r"[^A-Za-z0-9 _.-]", "_", Path(p).name)[:31])

        def check(self):
            n = self.name.text().strip()
            if not SHARE_NAME_RE.match(n):
                QMessageBox.warning(self, "Název", "Název smí mít písmena bez diakritiky, číslice, mezeru, _ . - "
                                                   "(max. 31 znaků).")
                return
            if n.lower() in {x.lower() for x in self.names}:
                QMessageBox.warning(self, "Název", "Sdílení s tímto názvem už existuje.")
                return
            if not Path(self.path.text().strip()).is_dir():
                QMessageBox.warning(self, "Složka", "Vybraná složka neexistuje.")
                return
            self.accept()

        def share(self):
            return dict(name=self.name.text().strip(), path=self.path.text().strip(),
                        mode="rw" if self.mode.currentIndex() == 0 else "ro",
                        who="users" if self.who.currentIndex() == 0 else "guest")

    # ------------------------------------------------------------- Přehled ----
    class DashboardPage(QWidget):
        def reflow(self, narrow):
            if narrow == self.narrow:
                return
            self.narrow = narrow
            for c in self.cards:
                self.grid.removeWidget(c)
            for i, c in enumerate(self.cards):
                self.grid.addWidget(c, i, 0) if narrow else self.grid.addWidget(c, i // 2, i % 2)
            self.grid.setColumnStretch(0, 1)
            self.grid.setColumnStretch(1, 0 if narrow else 1)

        def __init__(self, main):
            super().__init__()
            self.main = main
            lay = QVBoxLayout(self)
            lay.setSpacing(16)
            grid = QGridLayout()
            grid.setSpacing(16)

            self.c_net, l = card("🌐  Internet")
            self.net_big = label("…", "big")
            self.net_sub = label("", "muted", True)
            l.addWidget(self.net_big)
            l.addWidget(self.net_sub)
            l.addStretch()
            l.addWidget(mk_btn("Otevřít nastavení sítě", lambda: main.show_key("net")))

            self.c_disk, self.disk_lay = card("💽  Disky")

            self.c_sw, self.sw_lay = card("📦  Software")

            self.c_share, self.share_lay = card("🗂  Sdílení a média")

            self.grid = grid
            self.cards = [self.c_net, self.c_disk, self.c_sw, self.c_share]
            self.narrow = None
            self.reflow(False)
            lay.addLayout(grid)

            row = FlowLayout()
            row.addWidget(mk_btn("✨  Nastavit systém (doporučené)", lambda: main.show_key("sw"), main=True))
            row.addWidget(mk_btn("🔄  Obnovit", self.refresh))
            row.addStretch()
            lay.addLayout(row)
            lay.addStretch()

        def refresh(self):
            self.main.bg(gather_status, self.fill)

        @staticmethod
        def chip(ok, text, sub=""):
            col = T["good"] if ok else T["bad"]
            mark = "✓" if ok else "✗"
            s = f'<span style="color:{col}; font-weight:700;">{mark}</span>&nbsp; {text}'
            if sub:
                s += f' <span style="color:{T["muted"]};">{sub}</span>'
            l = QLabel(s)
            l.setTextFormat(Qt.TextFormat.RichText)
            return l

        def fill(self, st):
            if not st:
                return
            info = st["net"]
            conn = info.get("connectivity", "")
            if conn == "full":
                self.net_big.setText("Připojeno k internetu ✓")
                self.net_big.setStyleSheet(f"color:{T['good']};")
            elif conn in ("limited", "portal"):
                self.net_big.setText("Omezené připojení")
                self.net_big.setStyleSheet(f"color:{T['warn']};")
            else:
                self.net_big.setText("Bez internetu ✗")
                self.net_big.setStyleSheet(f"color:{T['bad']};")
            parts = []
            for d in info["devices"]:
                if d["state"].startswith("connected"):
                    kind = {"wifi": "Wi-Fi", "ethernet": "Kabel"}.get(d["type"], d["type"])
                    ip = (info["ips"].get(d["dev"]) or [""])[0]
                    parts.append(f"{kind} „{d['conn']}“" + (f" · {ip}" if ip else ""))
            if info.get("gateway"):
                parts.append(f"router {info['gateway']}")
            self.net_sub.setText("\n".join(parts) or "Žádné aktivní připojení.")

            clear_layout(self.disk_lay, 1)
            if not st["disks"]:
                self.disk_lay.addWidget(label("Nic k zobrazení.", "muted"))
            for d in st["disks"]:
                pct = int(d["used"] * 100 / d["total"]) if d["total"] else 0
                self.disk_lay.addWidget(QLabel(f"{d['mp']}  ·  {fmt_bytes(d['used'])} z {fmt_bytes(d['total'])}"))
                pb = QProgressBar()
                pb.setValue(pct)
                pb.setTextVisible(False)
                self.disk_lay.addWidget(pb)

            clear_layout(self.sw_lay, 1)
            for ok, txt, sub in ((st["rpmfusion"], {"fedora": "RPM Fusion (kodeky, ovladače)", "debian": "Zdroje non-free / multiverse",
                                                  "arch": "Repozitář multilib", "suse": "Repozitář Packman"}.get(fam(), "Doplňkové zdroje"), ""),
                                 (st["flathub"], "Flathub (aplikace)", ""),
                                 (st["mesa_va"], "Grafika AMD – video přes GPU", ""),
                                 (st["ffmpeg"], "Plný ffmpeg", ""),
                                 (bool(st["wine"]) and "wine" in st["wine"], "Wine", st["wine"]),
                                 (st["pdn"], "Paint.NET", ""),
                                 (st["steam"], "Steam", ""),
                                 (st["insync"], "Insync", "")):
                self.sw_lay.addWidget(self.chip(ok, txt, sub))

            clear_layout(self.share_lay, 1)
            self.share_lay.addWidget(self.chip(st["samba"], "Sdílení složek z tohoto PC (Samba)"))
            self.share_lay.addWidget(self.chip(st["dlna"], "DLNA server (TV, přehrávače)"))
            self.share_lay.addWidget(self.chip(st["cifs"] > 0, "Připojené síťové složky", f"({st['cifs']})"))
            self.share_lay.addStretch()

    # ------------------------------------------------------------- Software ----
    class SoftwarePage(QWidget):
        def __init__(self, main):
            super().__init__()
            self.main = main
            lay = QVBoxLayout(self)
            lay.setSpacing(16)
            top = FlowLayout()
            top.addWidget(mk_btn("▶  Nainstalovat vybrané", self.start, main=True))
            top.addWidget(hint("Vyber níže, co chceš (výchozí volba je doporučená)."), 1)
            lay.addLayout(top)

            g, gl = card("📦  Zdroje softwaru a systém")
            F = fam()
            self.c_rpmf = cb({"fedora": "RPM Fusion – kodeky a ovladače, které Fedora z licenčních důvodů neobsahuje",
                              "debian": "Další zdroje softwaru (non-free / multiverse) a 32bitová podpora",
                              "arch": "Repozitář multilib (32bitové knihovny pro Wine a Steam)",
                              "suse": "Repozitář Packman (multimediální kodeky)"}.get(F, "Doplňkové zdroje softwaru"))
            self.c_steamrepo = cb("Zdroj pro Steam (rpmfusion-nonfree-steam)")
            self.c_steam = cb("Nainstalovat Steam", False)
            self.c_flathub = cb("Flatpak + Flathub – obchod s aplikacemi")
            self.c_insync = cb("Insync – Google Drive / OneDrive (včetně Dolphinu)")
            self.c_fs = cb("Podpora disků Windows a síťových složek (ntfs-3g, cifs-utils, samba-client)")
            self.c_upgrade = cb("Aktualizovat celý systém")
            self.c_fs.setText(f"Podpora disků Windows a síťových složek ({pkg('ntfs')}, {pkg('cifs')}, {pkg('smbclient')})")
            for w in (self.c_rpmf, self.c_steamrepo, self.c_steam, self.c_flathub, self.c_insync, self.c_fs,
                      self.c_upgrade):
                gl.addWidget(w)
            if F != "fedora":
                self.c_steamrepo.setChecked(False)
                self.c_steamrepo.hide()
            if F in ("arch", "suse"):
                self.c_insync.setChecked(False)
                self.c_insync.setText("Insync – pro tuto distribuci jen ruční instalace (zatím přeskočeno)")
                self.c_insync.setEnabled(False)
            lay.addWidget(g)

            g, gl = card("🎞  Grafika a video (AMD)")
            self.c_mesa = cb("Aktuální Mesa + hardwarové video (VA-API/VDPAU) pro H.264 a H.265")
            self.c_test = cb("Mesa i z testovacích aktualizací (nejnovější, o něco riskantnější)", False)
            self.c_ff = cb("Plný ffmpeg (konverze videa přes GPU) místo omezeného ffmpeg-free")
            self.c_gst = cb("Kodeky pro přehrávače a prohlížeče (gstreamer)")
            for w in (self.c_mesa, self.c_test, self.c_ff, self.c_gst):
                gl.addWidget(w)
            if F != "fedora":
                self.c_test.setChecked(False)
                self.c_test.hide()
                self.c_ff.setText("Plný ffmpeg s hardwarovým kódováním videa (GPU)")
            lay.addWidget(g)

            g, gl = card("🍷  Wine a Paint.NET")
            self.c_wine = cb("Wine (výchozí: z distribuce; WineHQ jen pokud pro tvoji verzi existuje)")
            gl.addWidget(self.c_wine)
            row = FlowLayout()
            self.group = QButtonGroup(self)
            self.radios = {}
            for n, tip in (("fedora", "z distribuce – doporučeno"), ("staging", "WineHQ staging"),
                           ("devel", "WineHQ devel"), ("stable", "WineHQ stable")):
                if F in ("arch", "suse") and n != "fedora":
                    continue
                r = WrapRadio(tip)
                r.setChecked(n == "fedora")
                self.group.addButton(r)
                self.radios[n] = r
                row.addWidget(r)
            row.addStretch()
            gl.addLayout(row)
            self.c_pdn = cb("Paint.NET – stáhne se automaticky z oficiálního GitHubu (potřebuje Wine 11.19 a novější)")
            gl.addWidget(self.c_pdn)
            row = FlowLayout()
            self.src = QLineEdit(guess_source())
            self.src.setPlaceholderText("Nechat prázdné = stáhnout nejnovější automaticky (nebo vyber vlastní ZIP)")
            row.addWidget(self.src, 1)
            row.addWidget(mk_btn("ZIP…", self.pick_zip))
            row.addWidget(mk_btn("Složka…", self.pick_dir))
            gl.addLayout(row)
            row = FlowLayout()
            row.addWidget(mk_btn("⬇  Jen Paint.NET (stáhnout a nainstalovat)", self.only_pdn))
            row.addWidget(mk_btn("Odinstalovat Paint.NET", self.remove_pdn, danger=True))
            row.addStretch()
            gl.addLayout(row)
            lay.addWidget(g)

            lay.addStretch()

        def pick_zip(self):
            p, _ = QFileDialog.getOpenFileName(self, "Vyber ZIP", str(Path.home()), "ZIP (*.zip)")
            if p:
                self.src.setText(p)

        def pick_dir(self):
            p = QFileDialog.getExistingDirectory(self, "Vyber složku", str(Path.home()))
            if p:
                self.src.setText(p)

        def pdn_source(self):
            return self.src.text().strip() or "auto"

        def start(self):
            branch = next(n for n, r in self.radios.items() if r.isChecked())
            opts = dict(rpmfusion=self.c_rpmf.isChecked(), steamrepo=self.c_steamrepo.isChecked(),
                        steam=self.c_steam.isChecked(), upgrade=self.c_upgrade.isChecked(),
                        mesa=self.c_mesa.isChecked(), testing=self.c_test.isChecked(),
                        ffmpeg=self.c_ff.isChecked(), gst=self.c_gst.isChecked(),
                        wine=self.c_wine.isChecked(), branch=branch, flathub=self.c_flathub.isChecked(),
                        insync=self.c_insync.isChecked(), fssupport=self.c_fs.isChecked())
            pdn = self.pdn_source() if self.c_pdn.isChecked() else ""
            if pdn and opts["wine"] and branch == "stable":
                QMessageBox.warning(self, "Wine stable nestačí",
                                    "Paint.NET potřebuje Wine ≥ 11.19. Vyber staging nebo devel.")
                return
            self.main.log.clear()
            self.main.run_async(lambda log: run_all(opts, pdn, log), show_log=True)

        def only_pdn(self):
            src = self.pdn_source()
            self.main.log.clear()
            self.main.run_async(lambda log: pdn_run(src, log), show_log=True)

        def remove_pdn(self):
            if ask(self, "Odinstalovat Paint.NET", "Odinstalovat Paint.NET? (Wine prefix se zachová.)"):
                self.main.run_async(lambda log: uninstall_pdn(log, False))

    # ----------------------------------------------------------------- Síť ----
    class NetworkPage(QWidget):
        def __init__(self, main):
            super().__init__()
            self.main = main
            self.gateway = ""
            self.wifi = []
            lay = QVBoxLayout(self)
            lay.setSpacing(16)

            g, gl = card("📡  Stav sítě")
            self.st_big = label("…", "big")
            self.st_sub = label("", "muted", True)
            gl.addWidget(self.st_big)
            gl.addWidget(self.st_sub)
            row = FlowLayout()
            row.addWidget(mk_btn("🔄  Obnovit", self.refresh))
            row.addWidget(mk_btn("🧪  Otestovat internet", self.test))
            self.wifi_btn = mk_btn("Wi-Fi: …", self.toggle_wifi)
            row.addWidget(self.wifi_btn)
            row.addStretch()
            gl.addLayout(row)
            lay.addWidget(g)

            g, gl = card("🔌  Připojení")
            self.dev_table = QTableWidget(0, 5)
            self.dev_table.setHorizontalHeaderLabels(["Zařízení", "Typ", "Stav", "Připojení", "IP adresa"])
            self.dev_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.dev_table.horizontalHeader().setStretchLastSection(True)
            self.dev_table.setMaximumHeight(170)
            gl.addWidget(self.dev_table)
            lay.addWidget(g)

            g, gl = card("📶  Wi-Fi sítě")
            self.wifi_table = QTableWidget(0, 4)
            self.wifi_table.setHorizontalHeaderLabels(["Signál", "Název sítě", "Zabezpečení", ""])
            self.wifi_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.wifi_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.wifi_table.horizontalHeader().setStretchLastSection(True)
            self.wifi_table.setMinimumHeight(190)
            gl.addWidget(self.wifi_table)
            row = FlowLayout()
            row.addWidget(mk_btn("🔍  Hledat sítě", self.scan))
            row.addWidget(mk_btn("Připojit k vybrané", self.connect, main=True))
            row.addStretch()
            gl.addLayout(row)
            lay.addWidget(g)

            g, gl = card("🧭  DNS (překlad jmen – někdy pomůže, když nejdou některé weby)")
            row = FlowLayout()
            self.conn_combo = QComboBox()
            self.dns_combo = QComboBox()
            self.dns_combo.addItems(list(DNS_PRESETS))
            row.addWidget(QLabel("Připojení:"))
            row.addWidget(self.conn_combo, 1)
            row.addWidget(QLabel("DNS:"))
            row.addWidget(self.dns_combo, 1)
            row.addWidget(mk_btn("Použít", self.apply_dns, main=True))
            gl.addLayout(row)
            row2 = FlowLayout()
            self.dns_custom = QLineEdit(load_custom_dns())
            self.dns_custom.setPlaceholderText("Vlastní DNS server, např. 192.168.1.10 (můžeš zadat víc adres, oddělených mezerou)")
            row2.addWidget(self.dns_custom, 1)
            gl.addLayout(row2)
            self.dns_combo.currentTextChanged.connect(lambda t: self.dns_custom.setVisible(t == CUSTOM_DNS))
            self.dns_custom.setVisible(False)
            if load_custom_dns():
                self.dns_combo.setCurrentText(CUSTOM_DNS)
            lay.addWidget(g)
            lay.addStretch()

        def refresh(self):
            self.main.bg(lambda: (net_overview(), active_connections()), self.fill)

        def fill(self, res):
            if not res:
                return
            info, conns = res
            self.gateway = info.get("gateway", "")
            c = info.get("connectivity", "")
            self.st_big.setText({"full": "Online ✓", "limited": "Omezené připojení", "portal": "Vyžaduje přihlášení",
                                 "none": "Offline ✗"}.get(c, "Neznámý stav"))
            self.st_big.setStyleSheet(f"color:{T['good'] if c == 'full' else T['warn'] if c in ('limited', 'portal') else T['bad']};")
            self.st_sub.setText(f"Router: {self.gateway}" if self.gateway else "Router nenalezen.")
            we = info.get("wifi_enabled")
            self.wifi_btn.setText("Wi-Fi: zapnuto (vypnout)" if we else "Wi-Fi: vypnuto (zapnout)" if we is False
                                  else "Wi-Fi: nedostupné")
            self.wifi_btn.setEnabled(we is not None)
            self.dev_table.setRowCount(len(info["devices"]))
            for r, d in enumerate(info["devices"]):
                vals = [d["dev"], {"wifi": "Wi-Fi", "ethernet": "Kabel"}.get(d["type"], d["type"]),
                        "připojeno" if d["state"].startswith("connected") else d["state"], d["conn"] if d["conn"] != "--" else "",
                        ", ".join(info["ips"].get(d["dev"]) or [])]
                for ci, v in enumerate(vals):
                    self.dev_table.setItem(r, ci, QTableWidgetItem(v))
            self.dev_table.resizeColumnsToContents()
            self.conn_combo.clear()
            for cn in conns:
                self.conn_combo.addItem(f"{cn['name']} ({cn['dev']})", cn["name"])

        def toggle_wifi(self):
            on = "vypnuto" in self.wifi_btn.text()
            self.main.run_async(lambda log: run(["nmcli", "radio", "wifi", "on" if on else "off"], log),
                                lambda ok: self.refresh())

        def test(self):
            self.main.log.clear()
            gw = self.gateway
            self.main.run_async(lambda log: internet_test(log, gw), show_log=True)

        def scan(self):
            self.main.status.setText("Hledám Wi-Fi sítě …")
            self.main.bg(lambda: wifi_list(True), self.fill_wifi)

        def fill_wifi(self, nets):
            self.main.status.setText("")
            self.wifi = nets or []
            self.wifi_table.setRowCount(len(self.wifi))
            for r, n in enumerate(self.wifi):
                vals = [f"{signal_bars(n['signal'])}  {n['signal']} %", n["ssid"], n["sec"], "● připojeno" if n["inuse"] else ""]
                for ci, v in enumerate(vals):
                    self.wifi_table.setItem(r, ci, QTableWidgetItem(v))
            self.wifi_table.resizeColumnsToContents()
            if not self.wifi:
                self.main.status.setText("Žádné Wi-Fi sítě nenalezeny (je Wi-Fi zapnutá?).")

        def connect(self):
            rows = {i.row() for i in self.wifi_table.selectedIndexes()}
            if not rows:
                QMessageBox.information(self, "Wi-Fi", "Nejdřív vyber síť v seznamu.")
                return
            n = self.wifi[min(rows)]
            known = n["ssid"] in {x for x in sh(["nmcli", "-t", "-f", "NAME", "connection", "show"])[1].splitlines()}
            pw = ""
            if n["sec"] != "otevřená" and not known:
                pw, ok = QInputDialog.getText(self, "Heslo k Wi-Fi", f"Heslo k síti „{n['ssid']}“:",
                                              QLineEdit.EchoMode.Password)
                if not ok:
                    return
            self.main.run_async(lambda log: wifi_connect(n["ssid"], pw, log), lambda ok: self.refresh())

        def apply_dns(self):
            if self.conn_combo.currentIndex() < 0:
                QMessageBox.information(self, "DNS", "Není aktivní žádné připojení.")
                return
            conn = self.conn_combo.currentData()
            servers = DNS_PRESETS[self.dns_combo.currentText()]
            if servers == "__custom__":
                try:
                    servers = " ".join(parse_dns(self.dns_custom.text()))
                except ValueError as e:
                    QMessageBox.warning(self, "DNS", str(e))
                    return
                save_custom_dns(servers)
                self.dns_custom.setText(servers)
            self.main.run_async(lambda log: set_dns(conn, servers, log), lambda ok: self.refresh())

    # ------------------------------------------------------ Zařízení v síti ----
    class DevicesPage(QWidget):
        def __init__(self, main):
            super().__init__()
            self.main = main
            self.devs = []
            self.busy = False
            lay = QVBoxLayout(self)
            lay.setSpacing(16)
            g, gl = card("🔎  Zařízení v domácí síti")
            gl.addWidget(label("Routery, přístupové body, tiskárny, počítače, NASy a televize. "
                               "Dvojklikem otevřeš zařízení (web, sdílené složky, tiskárna).", "muted", True))
            row = FlowLayout()
            self.scan_btn = mk_btn("🔍  Prohledat síť", self.scan, main=True)
            row.addWidget(self.scan_btn)
            self.info = QLabel("")
            self.info.setProperty("role", "muted")
            row.addWidget(self.info, 1)
            gl.addLayout(row)
            self.table = QTableWidget(0, 5)
            self.table.setHorizontalHeaderLabels(["Typ", "Název", "IP adresa", "MAC / výrobce", "Dostupné služby"])
            self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            self.table.horizontalHeader().setStretchLastSection(True)
            self.table.setMinimumHeight(340)
            self.table.verticalHeader().hide()
            self.table.cellDoubleClicked.connect(lambda *_: self.open_best())
            gl.addWidget(self.table)
            row = FlowLayout()
            row.addWidget(mk_btn("🌐  Otevřít webové rozhraní", lambda: self.open_kind("http"), main=True))
            row.addWidget(mk_btn("📂  Sdílené složky", lambda: self.open_kind("smb")))
            row.addWidget(mk_btn("🖨  Tiskárna", lambda: self.open_kind("631")))
            row.addWidget(mk_btn("📋  Kopírovat IP", self.copy_ip))
            row.addStretch()
            gl.addLayout(row)
            lay.addWidget(g)
            lay.addStretch()

        def scan(self):
            if self.busy:
                return
            self.busy = True
            self.scan_btn.setEnabled(False)
            self.info.setText("Hledám… (trvá asi 20–40 s)")
            self.main.bg(lambda: scan_network(), self.done)

        def done(self, res):
            self.busy = False
            self.scan_btn.setEnabled(True)
            if res is None:
                self.info.setText("Prohledání se nepovedlo (jsi připojený k síti?).")
                return
            self.devs = res
            self.info.setText(f"Nalezeno zařízení: {len(res)}")
            self.table.setRowCount(len(res))
            for r, d in enumerate(res):
                name = d["name"] or "(bez názvu)"
                if d["me"]:
                    name += "  – tento počítač"
                mac = d["mac"] + (f"  {d['vendor']}" if d["vendor"] else "")
                svc = ", ".join(x for x in (d["model"], ", ".join(sorted(set(
                    {"web": "web", "webs": "web", "web8080": "web", "smb": "sdílené složky", "ipp": "tisk",
                     "raw": "tisk", "lpd": "tisk", "ssh": "SSH", "rdp": "vzdálená plocha",
                     "vnc": "VNC", "plex": "Plex", "dlna": "DLNA"}[p] for p in d["ports"])))) if x)
                for c, v in enumerate((d["kind"], name, d["ip"], mac, svc)):
                    self.table.setItem(r, c, QTableWidgetItem(v))
            self.table.resizeColumnsToContents()

        def cur(self):
            r = self.table.currentRow()
            return self.devs[r] if 0 <= r < len(self.devs) else None

        def pick(self, d, kind):
            for u in d["urls"]:
                if (kind == "http" and u.startswith("http") and ":631" not in u) or \
                        (kind == "631" and ":631" in u) or u.startswith(kind + ":"):
                    return u
            return None

        def open_url(self, u):
            try:
                subprocess.Popen(["xdg-open", u], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                QMessageBox.warning(self, "Otevření", f"Nepodařilo se otevřít {u}")

        def open_kind(self, kind):
            d = self.cur()
            if not d:
                QMessageBox.information(self, "Zařízení", "Nejdřív v seznamu vyber zařízení.")
                return
            u = self.pick(d, kind)
            if not u:
                QMessageBox.information(self, "Zařízení", "Toto zařízení tuto službu nenabízí.")
                return
            self.open_url(u)

        def open_best(self):
            d = self.cur()
            if not d:
                return
            for k in ("http", "smb", "631"):
                u = self.pick(d, k)
                if u:
                    self.open_url(u)
                    return

        def copy_ip(self):
            d = self.cur()
            if d:
                QApplication.clipboard().setText(d["ip"])
                self.info.setText(f"Zkopírováno: {d['ip']}")

    # ----------------------------------------------------------- Statistiky ----
    class Graph(QWidget):
        def __init__(self):
            super().__init__()
            self.rx, self.tx = [0.0] * 60, [0.0] * 60
            self.setMinimumHeight(240)

        def set_data(self, rx, tx):
            self.rx, self.tx = rx[-60:], tx[-60:]
            self.update()

        def paintEvent(self, _e):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
            p.setPen(QPen(QColor(T["border"]), 1))
            p.setBrush(QColor(T["card"]))
            p.drawRoundedRect(r, 12, 12)
            pad = 14
            area = r.adjusted(pad, pad + 14, -pad, -pad)
            peak = max([20000.0] + self.rx + self.tx) * 1.15
            p.setPen(QPen(QColor(T["border"]), 1, Qt.PenStyle.DashLine))
            for i in range(1, 4):
                y = area.bottom() - area.height() * i / 4
                p.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
            p.setPen(QColor(T["muted"]))
            p.drawText(QPointF(area.left(), r.top() + pad + 4), f"max {fmt_rate(peak)}")

            def draw(series, color):
                n = len(series)
                if n < 2:
                    return
                pts = [QPointF(area.left() + area.width() * i / (n - 1), area.bottom() - area.height() * v / peak)
                       for i, v in enumerate(series)]
                path = QPainterPath(pts[0])
                for pt in pts[1:]:
                    path.lineTo(pt)
                fill = QPainterPath(path)
                fill.lineTo(QPointF(area.right(), area.bottom()))
                fill.lineTo(QPointF(area.left(), area.bottom()))
                fill.closeSubpath()
                c = QColor(color)
                c.setAlpha(90)
                p.setPen(Qt.PenStyle.NoPen)
                p.fillPath(fill, c)
                p.setPen(QPen(QColor(color), 2))
                p.drawPath(path)
            draw(self.rx, T["accent"])
            draw(self.tx, T["tx"])
            p.end()

    class StatsPage(QWidget):
        def __init__(self, main):
            super().__init__()
            self.main = main
            self.prev, self.start, self.hist, self.peak = {}, {}, {}, {}
            self.prev_t = 0.0
            lay = QVBoxLayout(self)
            lay.setSpacing(16)
            g, gl = card("📊  Rychlost sítě (posledních 60 s)")
            row = FlowLayout()
            row.addWidget(QLabel("Síťová karta:"))
            self.combo = QComboBox()
            self.combo.currentTextChanged.connect(self.redraw)
            row.addWidget(self.combo, 1)
            gl.addLayout(row)
            self.graph = Graph()
            gl.addWidget(self.graph)
            leg = FlowLayout()
            self.l_rx = QLabel("")
            self.l_tx = QLabel("")
            self.l_rx.setStyleSheet(f"color:{T['accent']}; font-weight:700; font-size:13pt;")
            self.l_tx.setStyleSheet(f"color:{T['tx']}; font-weight:700; font-size:13pt;")
            leg.addWidget(self.l_rx)
            leg.addWidget(self.l_tx)
            leg.addStretch()
            gl.addLayout(leg)
            lay.addWidget(g)

            g, gl = card("🧮  Přeneseno")
            self.l_tot = QLabel("")
            self.l_sess = QLabel("")
            self.l_peak = QLabel("")
            for w in (self.l_tot, self.l_sess, self.l_peak):
                gl.addWidget(w)
            lay.addWidget(g)
            lay.addStretch()
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.tick)
            self.timer.start(1000)
            self.tick()

        def tick(self):
            cur, now = read_net_counters(), time.time()
            names = [n for n in cur if n != "lo" and not n.startswith(("virbr", "docker", "veth", "br-"))]
            dt = now - self.prev_t if self.prev_t else 0
            for n in names:
                self.start.setdefault(n, cur[n])
                rx_h, tx_h = self.hist.setdefault(n, ([0.0] * 60, [0.0] * 60))
                if dt > 0 and n in self.prev:
                    rate_rx = max(0.0, (cur[n][0] - self.prev[n][0]) / dt)
                    rate_tx = max(0.0, (cur[n][1] - self.prev[n][1]) / dt)
                else:
                    rate_rx = rate_tx = 0.0
                rx_h.append(rate_rx)
                tx_h.append(rate_tx)
                del rx_h[:-60], tx_h[:-60]
                pk = self.peak.get(n, (0.0, 0.0))
                self.peak[n] = (max(pk[0], rate_rx), max(pk[1], rate_tx))
            self.prev, self.prev_t = cur, now
            if sorted(names) != [self.combo.itemText(i) for i in range(self.combo.count())]:
                sel = self.combo.currentText()
                self.combo.blockSignals(True)
                self.combo.clear()
                self.combo.addItems(sorted(names))
                busiest = max(names, key=lambda n: sum(cur[n]), default="")
                self.combo.setCurrentText(sel if sel in names else busiest)
                self.combo.blockSignals(False)
            if self.isVisible():
                self.redraw()

        def redraw(self, *_):
            n = self.combo.currentText()
            if n not in self.hist:
                return
            rx_h, tx_h = self.hist[n]
            self.graph.set_data(rx_h, tx_h)
            self.l_rx.setText(f"⬇  {fmt_rate(rx_h[-1])}")
            self.l_tx.setText(f"⬆  {fmt_rate(tx_h[-1])}")
            cur = self.prev.get(n, (0, 0))
            st = self.start.get(n, cur)
            self.l_tot.setText(f"Od startu systému:  ⬇ {fmt_bytes(cur[0])}   ⬆ {fmt_bytes(cur[1])}")
            self.l_sess.setText(f"Od spuštění aplikace:  ⬇ {fmt_bytes(cur[0] - st[0])}   ⬆ {fmt_bytes(cur[1] - st[1])}")
            pk = self.peak.get(n, (0, 0))
            self.l_peak.setText(f"Nejvyšší rychlost:  ⬇ {fmt_rate(pk[0])}   ⬆ {fmt_rate(pk[1])}")

        def refresh(self):
            self.redraw()

    # ------------------------------------------------------------------ DLNA ----
    class DlnaPage(QWidget):
        def __init__(self, main):
            super().__init__()
            self.main = main
            self.dirs = []
            lay = QVBoxLayout(self)
            lay.setSpacing(16)
            g, gl = card("📺  DLNA server (ReadyMedia)")
            gl.addWidget(hint("Zpřístupní filmy, hudbu a fotky televizi, přehrávačům a telefonům v domácí síti. "
                              "Přidej složky, ulož – o instalaci, firewall i spuštění se postará aplikace."))
            self.status = label("", "big")
            gl.addWidget(self.status)
            form = QFormLayout()
            self.name = QLineEdit(socket.gethostname().split(".")[0] + " – média")
            self.port = QSpinBox()
            self.port.setRange(1024, 65535)
            self.port.setValue(8200)
            form.addRow("Název v síti:", self.name)
            form.addRow("Port:", self.port)
            gl.addLayout(form)
            lay.addWidget(g)

            g, gl = card("📁  Sdílené mediální složky")
            self.table = QTableWidget(0, 2)
            self.table.setHorizontalHeaderLabels(["Složka", "Obsah"])
            self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.table.horizontalHeader().setStretchLastSection(True)
            self.table.setMinimumHeight(180)
            gl.addWidget(self.table)
            row = FlowLayout()
            row.addWidget(mk_btn("➕  Přidat složku…", self.add_dir))
            row.addWidget(mk_btn("➕  Z připojených síťových složek…", self.add_net))
            row.addWidget(mk_btn("🗑  Odebrat vybrané", self.del_dir))
            row.addStretch()
            gl.addLayout(row)
            lay.addWidget(g)

            row = FlowLayout()
            row.addWidget(mk_btn("💾  Uložit a zapnout DLNA", self.apply, main=True))
            row.addWidget(mk_btn("🔄  Znovu prohledat knihovnu", self.rescan))
            row.addWidget(mk_btn("⏹  Vypnout", self.stop, danger=True))
            row.addStretch()
            lay.addLayout(row)
            lay.addStretch()
            self.load()

        def load(self):
            try:
                name, port, dirs = parse_dlna_conf(DLNA_CONF.read_text())
                if "NetPanel" in DLNA_CONF.read_text():
                    if name:
                        self.name.setText(name)
                    self.port.setValue(port)
                    self.dirs = dirs
            except OSError:
                pass
            self.refill()

        def refresh(self):
            self.main.bg(lambda: svc_active("minidlna"), self.show_status)

        def show_status(self, active):
            self.status.setText("Server běží ✓" if active else "Server je vypnutý")
            self.status.setStyleSheet(f"color:{T['good'] if active else T['muted']};")

        def refill(self):
            inv = {v: k for k, v in DLNA_TYPES.items()}
            self.table.setRowCount(len(self.dirs))
            for r, (t, p) in enumerate(self.dirs):
                self.table.setItem(r, 0, QTableWidgetItem(p))
                self.table.setItem(r, 1, QTableWidgetItem(inv.get(t, "Vše")))
            self.table.resizeColumnsToContents()

        def pick_type(self):
            item, ok = QInputDialog.getItem(self, "Obsah složky", "Co ve složce je?", list(DLNA_TYPES), 0, False)
            return (DLNA_TYPES[item], True) if ok else ("", False)

        def add_dir(self):
            p = QFileDialog.getExistingDirectory(self, "Vyber mediální složku", str(Path.home()))
            if not p:
                return
            t, ok = self.pick_type()
            if ok and all(p != d[1] for d in self.dirs):
                self.dirs.append((t, p))
                self.refill()

        def add_net(self):
            try:
                mps = [it["fields"][1].replace("\\040", " ") for it in parse_fstab(FSTAB_PATH.read_text())
                       if it["type"] == "entry" and it["fields"][2] in ("cifs", "smb3")]
            except OSError:
                mps = []
            if not mps:
                QMessageBox.information(self, "Síťové složky", "Ve fstab nejsou žádné síťové složky (karta Disky).")
                return
            item, ok = QInputDialog.getItem(self, "Síťová složka", "Vyber složku:", mps, 0, False)
            if not ok:
                return
            t, ok = self.pick_type()
            if ok and all(item != d[1] for d in self.dirs):
                self.dirs.append((t, item))
                self.refill()

        def del_dir(self):
            for r in sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True):
                del self.dirs[r]
            self.refill()

        def apply(self):
            if not self.dirs:
                QMessageBox.information(self, "DLNA", "Přidej aspoň jednu složku.")
                return
            name = re.sub(r"[\r\n=]", " ", self.name.text().strip()) or "Média"
            fd, path = tempfile.mkstemp(suffix=".conf")
            with os.fdopen(fd, "w") as fh:
                fh.write(build_dlna_conf(name, self.port.value(), self.dirs))
            script = dlna_script(path, self.port.value())

            def job(log):
                try:
                    run_root_script(script, log)
                finally:
                    os.remove(path)
            self.main.run_async(job, lambda ok: self.refresh(), show_log=True)

        def rescan(self):
            self.main.run_async(lambda log: run_root_script(DLNA_RESCAN_SCRIPT, log), lambda ok: self.refresh())

        def stop(self):
            self.main.run_async(lambda log: run_root_script(DLNA_STOP_SCRIPT, log), lambda ok: self.refresh())

    # ----------------------------------------------------- záložka FSTAB editor ----
    class FstabTab(QWidget):
        HEAD = ["Co to je", "Zařízení / zdroj", "Kam se připojí", "Typ", "Možnosti", "Dump", "Pass"]

        def __init__(self, main):
            super().__init__()
            self.main = main
            self.items, self.rows, self.original, self._loading = [], [], "", False
            lay = QVBoxLayout(self)
            lay.addWidget(hint("Tady určíš, které disky a síťové složky se připojí při startu systému. Změny se zapíšou "
                               "až tlačítkem Uložit, před zápisem se vždy vytvoří záloha (/etc/fstab.bak-…). "
                               "Nové a změněné řádky jsou podbarvené žlutě. Buňky jde upravit dvojklikem."))
            row = FlowLayout()
            for text, fn in (("Načíst znovu", self.load), ("➕ Disk…", self.add_disk),
                             ("➕ Síťová složka…", self.add_smb), ("Předvolba", self.use_preset),
                             ("Vložit…", self.paste_lines), ("🗑 Odebrat", self.delete_selected)):
                b = QPushButton(text)
                b.clicked.connect(fn)
                row.addWidget(b)
            lay.addLayout(row)

            self.table = QTableWidget(0, len(self.HEAD))
            self.table.setHorizontalHeaderLabels(self.HEAD)
            self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
            self.table.horizontalHeader().setStretchLastSection(True)
            self.table.cellChanged.connect(self.cell_changed)
            self.table.setMinimumHeight(320)
            lay.addWidget(self.table, 1)

            row = FlowLayout()
            self.unlock = cb("Odemknout systémové řádky (pro pokročilé)", False)
            self.unlock.toggled.connect(self.refill)
            row.addWidget(self.unlock)
            row.addStretch()
            for text, fn in (("Náhled…", self.preview), ("Ze zálohy…", self.restore),
                             ("Připojit teď", self.mount_now)):
                b = QPushButton(text)
                b.clicked.connect(fn)
                row.addWidget(b)
            self.save_btn = QPushButton("💾 Uložit")
            self.save_btn.clicked.connect(self.save)
            row.addWidget(self.save_btn)
            lay.addLayout(row)
            self.status = QLabel("")
            lay.addWidget(self.status)
            self.load()

        # --- model
        def current_text(self):
            return render_fstab(self.items)

        def update_status(self):
            if self._loading:
                return
            dirty = self.current_text() != self.original
            self.status.setText("● Neuložené změny" if dirty else f"Načteno z {FSTAB_PATH}")
            self.status.setStyleSheet("color: #b36b00; font-weight: bold;" if dirty else "")

        def load(self):
            try:
                text = FSTAB_PATH.read_text()
            except OSError as e:
                QMessageBox.critical(self, "Chyba", f"Nelze číst {FSTAB_PATH}: {e}")
                return
            self.original = text
            self.items = parse_fstab(text)
            self.refill()

        def refill(self):
            self._loading = True
            entries = [(i, it) for i, it in enumerate(self.items) if it["type"] == "entry"]
            self.rows = [i for i, _ in entries]
            self.table.setRowCount(len(entries))
            unlocked = self.unlock.isChecked()
            for r, (_, it) in enumerate(entries):
                f = it["fields"]
                locked = is_system_entry(f) and not unlocked
                changed = it.get("new") or f != it.get("orig")
                for c, val in enumerate([describe_entry(f)] + f):
                    item = QTableWidgetItem(val)
                    if c == 0 or locked:
                        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    if locked:
                        item.setBackground(QBrush(QColor(225, 225, 225)))
                        item.setForeground(QBrush(QColor(60, 60, 60)))
                    elif changed:
                        item.setBackground(QBrush(QColor(255, 244, 190)))
                        item.setForeground(QBrush(QColor(0, 0, 0)))
                    self.table.setItem(r, c, item)
            self.table.resizeColumnsToContents()
            self._loading = False
            self.update_status()

        def cell_changed(self, r, c):
            if self._loading or c == 0 or r >= len(self.rows):
                return
            it = self.items[self.rows[r]]
            val = self.table.item(r, c).text().strip()
            if not val:
                self.refill()
                return
            if c in (1, 2):
                val = fstab_escape(val)
            it["fields"][c - 1] = val
            self.refill()

        def add_entries(self, list_of_fields):
            taken, added, skipped = mount_points(self.items), 0, 0
            for f in list_of_fields:
                if norm_mp(f[1]) in taken:
                    skipped += 1
                    continue
                self.items.append({"type": "entry", "fields": f, "orig": None, "raw": None, "new": True})
                taken.add(norm_mp(f[1]))
                added += 1
            self.refill()
            return added, skipped

        # --- akce
        def add_disk(self):
            d = DiskDialog(self, mount_points(self.items))
            if d.exec():
                self.add_entries([d.fields()])

        def add_smb(self, server=""):
            if not server:
                for it in self.items:
                    m = re.match(r"^//([^/]+)/", it["fields"][0]) if it["type"] == "entry" else None
                    if m:
                        server = m.group(1)
                        break
            d = SmbDialog(self, mount_points(self.items), server)
            if d.exec():
                self.add_entries([d.fields()])

        def report(self, added, skipped):
            QMessageBox.information(self, "Hotovo", f"Přidáno řádků: {added}\nPřeskočeno (mount point už existuje): "
                                                    f"{skipped}\n\nZměny se zapíšou až po kliknutí na Uložit.")

        def use_preset(self):
            lines = prep_fstab_lines(FSTAB_LINES, True)
            self.report(*self.add_entries([l.split() for l in lines]))

        def paste_lines(self):
            text, ok = QInputDialog.getMultiLineText(self, "Vložit řádky fstab", "Vlož řádky ve formátu fstab:")
            if not ok:
                return
            good, bad = [], 0
            for l in prep_fstab_lines(text.splitlines(), False):
                f = l.split()
                if len(f) >= 4:
                    good.append((f + ["0", "0"])[:6])
                else:
                    bad += 1
            added, skipped = self.add_entries(good)
            QMessageBox.information(self, "Hotovo", f"Přidáno: {added}, přeskočeno (už existuje): {skipped}, "
                                                    f"neplatných řádků: {bad}.\nUlož tlačítkem Uložit.")

        def delete_selected(self):
            idx = sorted({i.row() for i in self.table.selectedIndexes()})
            if not idx:
                QMessageBox.information(self, "Odebrat", "Nejdřív vyber řádek (kliknutím na řádek).")
                return
            unlocked = self.unlock.isChecked()
            victims = [self.rows[r] for r in idx if unlocked or not is_system_entry(self.items[self.rows[r]]["fields"])]
            if len(victims) < len(idx):
                QMessageBox.information(self, "Systémové řádky", "Systémové řádky se bez odemknutí neodebírají.")
            if not victims or not ask(self, "Odebrat", f"Odebrat {len(victims)} řádků z fstab?"):
                return
            for i in sorted(victims, reverse=True):
                del self.items[i]
            self.refill()

        def preview(self):
            d = QDialog(self)
            d.setWindowTitle("Náhled výsledného /etc/fstab")
            d.resize(900, 460)
            l = QVBoxLayout(d)
            t = QPlainTextEdit(self.current_text(), readOnly=True)
            t.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            f = QFont("monospace")
            f.setStyleHint(QFont.StyleHint.Monospace)
            t.setFont(f)
            l.addWidget(t)
            d.exec()

        def save(self):
            text = self.current_text()
            if text == self.original:
                QMessageBox.information(self, "Uložit", "Žádné změny k uložení.")
                return
            perr, problems = verify_fstab(text)
            if perr:
                if not ask(self, "Chyba ve fstab", f"Kontrola našla {perr} syntaktických chyb. Uložení by mohlo "
                                                   "znemožnit start systému.\n\nPřesto uložit?"):
                    return
            elif problems:
                if not ask(self, "Kontrola upozorňuje",
                           "Kontrola (findmnt --verify) hlásí:\n\n" + "\n".join(problems[:8])
                           + "\n\nJe-li zdroj (disk) jen dočasně odpojený a řádek má nofail, je to v pořádku.\n"
                             "Přesto uložit?"):
                    return
            elif not ask(self, "Uložit", "Zapsat změny do /etc/fstab? Vytvoří se záloha.", default_no=False):
                return
            entries = [it["fields"] for it in self.items if it["type"] == "entry"]
            fd, path = tempfile.mkstemp(suffix=".fstab")
            with os.fdopen(fd, "w") as fh:
                fh.write(text)
            script = fstab_save_script(path, dirs_to_create(self.items),
                                       any(f[2].startswith("ntfs") for f in entries),
                                       any(f[2] == "cifs" for f in entries))

            def job(log):
                try:
                    run_root_script(script, log)
                finally:
                    os.remove(path)
            self.main.run_async(job, lambda ok: self.load())

        def restore(self):
            backups = sorted(glob.glob(str(FSTAB_PATH) + ".bak-*"), reverse=True)
            if not backups:
                QMessageBox.information(self, "Zálohy", "Žádné zálohy nenalezeny.")
                return
            item, ok = QInputDialog.getItem(self, "Obnovit ze zálohy", "Vyber zálohu:", backups, 0, False)
            if ok and ask(self, "Obnovit", f"Nahradit /etc/fstab zálohou\n{item}?"):
                script = fstab_restore_script(item)
                self.main.run_async(lambda log: run_root_script(script, log), lambda ok: self.load())

        def mount_now(self):
            if ask(self, "Připojit", "Pokusit se připojit vše z fstab (nejdéle 90 s)?", default_no=False):
                self.main.run_async(lambda log: run_root_script(MOUNT_ALL_SCRIPT, log))

    # ----------------------------------------------------- záložka SAMBA editor ----
    class SambaTab(QWidget):
        def __init__(self, main, fstab):
            super().__init__()
            self.main, self.fstab = main, fstab
            self.shares, self.found = [], []
            lay = QVBoxLayout(self)

            # --- klient
            g, gl = card("1) Připojení k síťovému úložišti (NAS, Windows, jiný počítač)")
            gl.addWidget(hint("Zadej server a přihlašovací údaje, ulož je, najdi sdílené složky a přidej je do FSTAB "
                              "editoru (tam je pak uložíš, aby se připojovaly při startu)."))
            form = QFormLayout()
            self.server = QLineEdit(self.guess_server())
            self.server.setPlaceholderText("IP adresa nebo jméno serveru")
            self.user = QLineEdit()
            self.pw = QLineEdit()
            self.pw.setEchoMode(QLineEdit.EchoMode.Password)
            self.domain = QLineEdit()
            self.domain.setPlaceholderText("nepovinné")
            form.addRow("Server:", self.server)
            form.addRow("Uživatel:", self.user)
            form.addRow("Heslo:", self.pw)
            form.addRow("Doména/skupina:", self.domain)
            gl.addLayout(form)
            self.cred_status = QLabel()
            gl.addWidget(self.cred_status)
            row = FlowLayout()
            b = QPushButton("💾 Uložit přihlašovací údaje")
            b.clicked.connect(self.save_creds)
            b2 = QPushButton("🔍 Najít sdílené složky")
            b2.clicked.connect(self.find_shares)
            row.addWidget(b)
            row.addWidget(b2)
            row.addStretch()
            gl.addLayout(row)
            self.list = QListWidget()
            self.list.setMaximumHeight(120)
            gl.addWidget(self.list)
            row = FlowLayout()
            row.addWidget(QLabel("Připojit pod:"))
            self.base = QLineEdit("/mnt")
            self.base.setMaximumWidth(160)
            row.addWidget(self.base)
            self.nofail = cb("nofail")
            self.auto = cb("až při prvním použití", False)
            row.addWidget(self.nofail)
            row.addWidget(self.auto)
            row.addStretch()
            b3 = QPushButton("➕ Přidat vybrané do FSTAB editoru")
            b3.clicked.connect(self.add_to_fstab)
            row.addWidget(b3)
            gl.addLayout(row)
            lay.addWidget(g)

            # --- server
            g, gl = card("2) Sdílení složek z tohoto počítače (Samba server)")
            gl.addWidget(hint("Složky, které tady přidáš, uvidí ostatní počítače v síti. Po kliknutí na „Uložit a zapnout“ "
                              "se nainstaluje a nastaví Samba, firewall i SELinux."))
            self.table = QTableWidget(0, 4)
            self.table.setHorizontalHeaderLabels(["Název", "Složka", "Přístup", "Kdo se může připojit"])
            self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.table.horizontalHeader().setStretchLastSection(True)
            self.table.setMaximumHeight(150)
            gl.addWidget(self.table)
            row = FlowLayout()
            for text, fn in (("➕ Přidat sdílení…", self.add_share), ("🗑 Odebrat vybrané", self.del_share),
                             ("Načíst z počítače", self.load_shares)):
                bb = QPushButton(text)
                bb.clicked.connect(fn)
                row.addWidget(bb)
            row.addStretch()
            gl.addLayout(row)
            row = FlowLayout()
            row.addWidget(QLabel(f"Samba heslo pro uživatele „{current_user()}“:"))
            self.smbpw = QLineEdit()
            self.smbpw.setEchoMode(QLineEdit.EchoMode.Password)
            self.smbpw.setPlaceholderText("nech prázdné, pokud už je nastavené")
            row.addWidget(self.smbpw, 1)
            gl.addLayout(row)
            self.apply_btn = QPushButton("💾 Uložit a zapnout sdílení")
            self.apply_btn.clicked.connect(self.apply_server)
            gl.addWidget(self.apply_btn)
            lay.addWidget(g)
            lay.addStretch()
            self.refresh_cred_status()
            self.load_shares()

        def guess_server(self):
            try:
                for it in parse_fstab(FSTAB_PATH.read_text()):
                    if it["type"] == "entry":
                        m = re.match(r"^//([^/]+)/", it["fields"][0])
                        if m:
                            return m.group(1)
            except OSError:
                pass
            return ""

        def refresh_cred_status(self):
            ok = CRED_FILE.exists()
            self.cred_status.setText(f"{CRED_FILE}: " + ("existuje (uložením se přepíše)" if ok else "neexistuje"))

        # --- klient
        def save_creds(self):
            u, p, d = self.user.text().strip(), self.pw.text(), self.domain.text().strip()
            if not u or not p:
                QMessageBox.warning(self, "Chybí údaje", "Vyplň uživatele a heslo.")
                return
            if any("\n" in x for x in (u, p, d)):
                QMessageBox.warning(self, "Neplatné znaky", "Údaje nesmí obsahovat nový řádek.")
                return
            script, stdin = cred_script(), f"{u}\n{p}\n{d}\n"
            self.main.run_async(lambda log: run_root_script(script, log, stdin),
                                lambda ok: self.refresh_cred_status())

        def find_shares(self):
            server = self.server.text().strip()
            if not server:
                QMessageBox.warning(self, "Server", "Zadej IP adresu nebo jméno serveru.")
                return
            u, p, d = self.user.text().strip(), self.pw.text(), self.domain.text().strip()
            self.found = []

            def job(log):
                self.found = discover_shares(server, u, p, d, log)
                log("Nalezeno: " + ", ".join(n for n, _ in self.found))
            self.main.run_async(job, lambda ok: self.fill_list() if ok else None)

        def fill_list(self):
            self.list.clear()
            for name, comment in self.found:
                it = QListWidgetItem(name + (f" – {comment}" if comment else ""))
                it.setData(Qt.ItemDataRole.UserRole, name)
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(Qt.CheckState.Checked)
                self.list.addItem(it)

        def add_to_fstab(self):
            server, base = self.server.text().strip(), norm_mp(self.base.text())
            names = [self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())
                     if self.list.item(i).checkState() == Qt.CheckState.Checked]
            if not names or not server:
                QMessageBox.information(self, "Přidat", "Nejdřív najdi a zaškrtni sdílené složky.")
                return
            opts = cifs_options(str(CRED_FILE), self.nofail.isChecked(), self.auto.isChecked())
            fields = [[fstab_escape(f"//{server}/{n}"), fstab_escape(f"{base}/{n.replace(' ', '_')}"), "cifs", opts,
                       "0", "0"] for n in names]
            added, skipped = self.fstab.add_entries(fields)
            self.main.show_page(self.fstab)
            QMessageBox.information(self, "Přidáno do FSTAB editoru",
                                    f"Přidáno: {added}, přeskočeno (už existuje): {skipped}.\n\n"
                                    "Změny se zapíšou až tlačítkem „Uložit do /etc/fstab“.")

        # --- server
        def load_shares(self):
            try:
                self.shares = parse_shares_conf(SHARES_CONF.read_text())
            except OSError:
                self.shares = []
            self.refill()

        def refill(self):
            self.table.setRowCount(len(self.shares))
            for r, s in enumerate(self.shares):
                vals = [s["name"], s["path"], "Čtení i zápis" if s["mode"] == "rw" else "Jen čtení",
                        "Kdokoli bez hesla" if s["who"] == "guest" else "Jen já (heslo)"]
                for c, v in enumerate(vals):
                    self.table.setItem(r, c, QTableWidgetItem(v))
            self.table.resizeColumnsToContents()

        def add_share(self):
            d = ShareDialog(self, [s["name"] for s in self.shares])
            if d.exec():
                self.shares.append(d.share())
                self.refill()

        def del_share(self):
            rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
            for r in rows:
                del self.shares[r]
            self.refill()

        def apply_server(self):
            user = current_user()
            missing = [s["path"] for s in self.shares if not Path(s["path"]).is_dir()]
            if missing:
                QMessageBox.warning(self, "Složka neexistuje", "Tyto složky neexistují:\n" + "\n".join(missing))
                return
            if any(s["who"] == "guest" for s in self.shares) and not ask(
                    self, "Sdílení bez hesla", "Některé složky budou přístupné komukoli v síti bez hesla. Pokračovat?"):
                return
            fd, path = tempfile.mkstemp(suffix=".conf")
            with os.fdopen(fd, "w") as fh:
                fh.write(build_shares_conf(self.shares, user))
            script = server_script(user, path, any(s["who"] == "guest" for s in self.shares))
            stdin = self.smbpw.text().replace("\n", "") + "\n"

            def job(log):
                try:
                    run_root_script(script, log, stdin)
                finally:
                    os.remove(path)
            self.main.run_async(job, lambda ok: (self.smbpw.clear(), self.load_shares()) if ok else None)

    # ------------------------------------------------------------- PRŮVODCI ----
    from PyQt6.QtWidgets import QWizard, QWizardPage

    def style_wizard(wz, title, w=640, h=460):
        wz.setWindowTitle(title)
        wz.resize(w, h)
        wz.setWizardStyle(QWizard.WizardStyle.ClassicStyle)
        wz.setOption(QWizard.WizardOption.NoCancelButtonOnLastPage, False)
        for b, t in ((QWizard.WizardButton.NextButton, "Další ›"), (QWizard.WizardButton.BackButton, "‹ Zpět"),
                     (QWizard.WizardButton.CancelButton, "Zrušit"), (QWizard.WizardButton.FinishButton, "Dokončit")):
            wz.setButtonText(b, t)

    def wpage(title, sub=""):
        pg = QWizardPage()
        pg.setTitle(title)
        pg.setSubTitle(sub)
        lay = QVBoxLayout(pg)
        lay.setSpacing(10)
        return pg, lay

    def run_wizard_job(main, script, path, stdin, done_msg):
        def job(log):
            try:
                run_root_script(script, log, stdin)
            finally:
                if path and os.path.exists(path):
                    os.remove(path)

        def fin(ok):
            main.fstab.load()
            main.dash.refresh()
            if ok:
                QMessageBox.information(main, "Hotovo ✓", done_msg)
        main.run_async(job, fin, show_log=False)

    class NetWizard(QWizard):
        """Složky z NASu / jiného počítače v síti → trvale připojené."""

        def __init__(self, main):
            super().__init__(main)
            self.main = main
            style_wizard(self, "Připojit složky z domácí sítě")
            # 1) server
            pg, l = wpage("Kde jsou složky?", "Zadej adresu počítače nebo NASu, na kterém složky leží.")
            self.server = QLineEdit(self.guess_server())
            self.server.setPlaceholderText("např. 192.168.1.10")
            pg.registerField("server*", self.server)
            l.addWidget(self.server)
            l.addWidget(hint("Adresu najdeš v nastavení routeru nebo přímo na NASu. Pokud už nějaké síťové složky "
                             "máš, je předvyplněná."))
            l.addStretch()
            self.addPage(pg)
            # 2) přihlášení
            pg, l = wpage("Přihlášení", "Chrání server složky heslem?")
            self.r_guest = WrapRadio("Ne, je přístupný bez hesla")
            self.r_login = WrapRadio("Ano, mám jméno a heslo")
            self.r_login.setChecked(True)
            self.user, self.pw = QLineEdit(), QLineEdit()
            self.pw.setEchoMode(QLineEdit.EchoMode.Password)
            self.user.setPlaceholderText("Uživatelské jméno")
            self.pw.setPlaceholderText("Heslo")
            for w in (self.r_login, self.user, self.pw, self.r_guest):
                l.addWidget(w)
            self.r_guest.toggled.connect(lambda g: (self.user.setEnabled(not g), self.pw.setEnabled(not g)))
            l.addWidget(hint("Heslo se uloží jen v systému (soubor viditelný pouze správci)."))
            l.addStretch()
            pg.validatePage = self.check_login
            self.addPage(pg)
            # 3) složky
            self.find = self.FindPage(self)
            self.addPage(self.find)
            # 4) kam
            pg, l = wpage("Připraveno", "Složky se budou připojovat samy při každém spuštění počítače.")
            row = FlowLayout()
            row.addWidget(QLabel("Zobrazit je ve složce:"))
            self.base = QLineEdit("/mnt")
            row.addWidget(self.base, 1)
            l.addLayout(row)
            self.summary = label("", None, True)
            l.addWidget(self.summary)
            l.addStretch()
            pg.initializePage = self.fill_summary
            self.addPage(pg)

        def guess_server(self):
            try:
                for it in parse_fstab(FSTAB_PATH.read_text()):
                    if it["type"] == "entry":
                        m = re.match(r"^//([^/]+)/", it["fields"][0])
                        if m:
                            return m.group(1)
            except OSError:
                pass
            return ""

        def guest(self):
            return self.r_guest.isChecked()

        def creds(self):
            return ("", "") if self.guest() else (self.user.text().strip(), self.pw.text())

        def check_login(self):
            if self.guest():
                return True
            u, p = self.creds()
            if not u or not p or "\n" in u + p:
                QMessageBox.warning(self, "Přihlášení", "Vyplň jméno i heslo (nebo vyber „bez hesla“).")
                return False
            return True

        def chosen(self):
            return self.find.chosen()

        def fill_summary(self):
            names = self.chosen()
            base = norm_mp(self.base.text())
            self.summary.setText("Připojí se: " + ", ".join(names) + f"\nKam: {base}/…\n\nKlikni na Dokončit, "
                                 "zadej heslo k počítači a hotovo.")

        class FindPage(QWizardPage):
            def __init__(self, wz):
                super().__init__()
                self.wz = wz
                self.setTitle("Které složky chceš?")
                self.setSubTitle("Zaškrtni složky, které se mají připojit.")
                lay = QVBoxLayout(self)
                self.status = label("", None, True)
                self.list = QListWidget()
                self.list.itemChanged.connect(lambda *_: self.completeChanged.emit())
                lay.addWidget(self.status)
                lay.addWidget(self.list, 1)
                self.ok = False

            def initializePage(self):
                self.list.clear()
                self.ok = False
                self.status.setText("Hledám složky na serveru …")
                server, (u, p) = self.wz.server.text().strip(), self.wz.creds()

                def job():
                    try:
                        return discover_shares(server, u, p, "", lambda *_: None), ""
                    except Exception as e:  # noqa: BLE001
                        return [], str(e)
                self.wz.main.bg(job, self.fill)
                self.completeChanged.emit()

            def fill(self, res):
                shares, err = res if res else ([], "Neznámá chyba")
                if err:
                    self.status.setText("❌ " + err + "\n\nVrať se zpět a zkontroluj adresu, jméno a heslo.")
                    return
                self.status.setText(f"Nalezeno složek: {len(shares)}")
                for name, comment in shares:
                    it = QListWidgetItem(name + (f" – {comment}" if comment else ""))
                    it.setData(Qt.ItemDataRole.UserRole, name)
                    it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    it.setCheckState(Qt.CheckState.Checked)
                    self.list.addItem(it)
                self.ok = True
                self.completeChanged.emit()

            def chosen(self):
                return [self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())
                        if self.list.item(i).checkState() == Qt.CheckState.Checked]

            def isComplete(self):
                return self.ok and bool(self.chosen())

        def accept(self):
            server, base = self.server.text().strip(), norm_mp(self.base.text())
            if not base.startswith("/") or base == "/":
                QMessageBox.warning(self, "Složka", "Zadej cestu jako /mnt.")
                return
            guest = self.guest()
            opts = cifs_options(str(CRED_FILE), True, False)
            if guest:
                opts = opts.replace(f"credentials={CRED_FILE}", "guest")
            entries = [[fstab_escape(f"//{server}/{n}"), fstab_escape(f"{base}/{n.replace(' ', '_')}"), "cifs", opts,
                        "0", "0"] for n in self.chosen()]
            u, p = self.creds()
            script, path, added, skipped = wizard_apply_script(entries, with_creds=not guest)
            super().accept()
            if not script:
                QMessageBox.information(self.main, "Už připojeno", "Všechny vybrané složky už v systému jsou.")
                return
            names = ", ".join(f[1] for f in added)
            run_wizard_job(self.main, script, path, None if guest else f"{u}\n{p}\n\n",
                           f"Složky jsou připojené: {names}\nNajdeš je ve správci souborů a připojí se i po restartu.")

    class DiskWizard(QWizard):
        """Disk (např. z Windows) → připojí se při každém startu."""

        def __init__(self, main):
            super().__init__(main)
            self.main = main
            style_wizard(self, "Připojit disk", 640, 440)
            self.parts = free_partitions()
            pg, l = wpage("Který disk?", "Vyber disk, který se má připojovat při každém spuštění.")
            self.list = QListWidget()
            for p in self.parts:
                self.list.addItem(p["text"])
            l.addWidget(self.list, 1)
            if not self.parts:
                l.addWidget(label("Žádný nový disk jsem nenašel. Je disk zapojený? (Už přidané disky se nenabízejí.)",
                                  "muted", True))
            self.list.currentRowChanged.connect(self.on_pick)
            def v1():
                if self.list.currentRow() < 0:
                    QMessageBox.warning(self, "Disk", "Nejdřív vyber disk v seznamu.")
                    return False
                return True
            pg.validatePage = v1
            self.pg1 = pg
            self.addPage(pg)
            pg, l = wpage("Jak se disk bude jmenovat?", "Pod tímto názvem ho uvidíš ve správci souborů.")
            self.name = QLineEdit()
            pg.registerField("dname*", self.name)
            self.r_media = WrapRadio(f"Jako vyměnitelný disk (/run/media/{current_user()}/…) – doporučeno")
            self.r_mnt = WrapRadio("Ve složce /mnt/…")
            self.r_media.setChecked(True)
            for w in (self.name, self.r_media, self.r_mnt):
                l.addWidget(w)
            l.addWidget(hint("Disk se připojí hned a pak i při každém startu. Když disk chybí, systém to přežije."))
            l.addStretch()
            self.addPage(pg)

        def on_pick(self, row):
            if row >= 0:
                self.name.setText(safe_name(self.parts[row]["label"] or self.parts[row]["name"]))
            self.pg1.completeChanged.emit()

        def accept(self):
            row = self.list.currentRow()
            if row < 0:
                return
            p = self.parts[row]
            n = safe_name(self.name.text())
            mp = (f"/run/media/{current_user()}/" if self.r_media.isChecked() else "/mnt/") + n
            entry = [f"UUID={p['uuid']}", fstab_escape(mp), p["fstype"], default_disk_options(p["fstype"], True), "0", "0"]
            script, path, added, skipped = wizard_apply_script([entry])
            super().accept()
            if not script:
                QMessageBox.information(self.main, "Už připojeno", f"Složka {mp} už je ve fstab použitá.")
                return
            run_wizard_job(self.main, script, path, None, f"Disk je připojený v {mp} a připojí se i po restartu.")

    class ShareWizard(QWizard):
        """Složka z tohoto počítače → viditelná v síti."""

        def __init__(self, main):
            super().__init__(main)
            self.main = main
            style_wizard(self, "Sdílet složku v síti", 640, 460)
            pg, l = wpage("Co chceš sdílet?", "Vyber složku a název, pod kterým ji uvidí ostatní.")
            row = FlowLayout()
            self.path = QLineEdit()
            self.path.setPlaceholderText("Složka…")
            b = QPushButton("Vybrat…")
            b.clicked.connect(self.browse)
            row.addWidget(self.path, 1)
            row.addWidget(b)
            l.addLayout(row)
            self.name = QLineEdit()
            self.name.setPlaceholderText("Název v síti (bez diakritiky), např. Foto")
            l.addWidget(self.name)
            l.addStretch()
            pg.validatePage = self.check1
            self.addPage(pg)
            pg, l = wpage("Kdo se může připojit?")
            self.r_me = WrapRadio("Jen já (po zadání hesla)")
            self.r_all = WrapRadio("Kdokoli v domácí síti, bez hesla")
            self.r_me.setChecked(True)
            self.rw = WrapCheck("Povolit i měnit a mazat soubory")
            self.rw.setChecked(True)
            self.pw = QLineEdit()
            self.pw.setEchoMode(QLineEdit.EchoMode.Password)
            self.pw.setPlaceholderText("Heslo pro přístup z ostatních počítačů")
            self.r_all.toggled.connect(lambda a: self.pw.setEnabled(not a))
            for w in (self.r_me, self.pw, self.r_all, self.rw):
                l.addWidget(w)
            l.addWidget(hint("Nainstaluje se a zapne Samba, upraví se firewall – vše samo."))
            l.addStretch()
            pg.validatePage = self.check2
            self.addPage(pg)

        def browse(self):
            d = QFileDialog.getExistingDirectory(self, "Vyber složku", str(Path.home()))
            if d:
                self.path.setText(d)
                if not self.name.text().strip():
                    self.name.setText(re.sub(r"[^A-Za-z0-9 _.-]", "_", Path(d).name)[:31])

        def check1(self):
            n = self.name.text().strip()
            if not Path(self.path.text().strip()).is_dir():
                QMessageBox.warning(self, "Složka", "Vyber existující složku.")
                return False
            if not SHARE_NAME_RE.match(n):
                QMessageBox.warning(self, "Název", "Název smí obsahovat písmena bez diakritiky, číslice, mezeru, _ . -")
                return False
            return True

        def check2(self):
            if self.r_me.isChecked() and not self.pw.text():
                QMessageBox.warning(self, "Heslo", "Zadej heslo (může být stejné jako k přihlášení do počítače).")
                return False
            return True

        def accept(self):
            sm = self.main.samba
            sm.load_shares()
            name = self.name.text().strip()
            if name.lower() in {x["name"].lower() for x in sm.shares}:
                QMessageBox.warning(self, "Název", "Sdílení s tímto názvem už existuje.")
                return
            sm.shares.append(dict(name=name, path=self.path.text().strip(),
                                  mode="rw" if self.rw.isChecked() else "ro",
                                  who="guest" if self.r_all.isChecked() else "users"))
            sm.refill()
            sm.smbpw.setText("" if self.r_all.isChecked() else self.pw.text())
            super().accept()
            sm.apply_server()

    class WizardPage(QWidget):
        def __init__(self, main):
            super().__init__()
            self.main = main
            lay = QVBoxLayout(self)
            lay.setSpacing(16)
            for icon, title, desc, cls in (
                    ("📂", "Připojit složky z NASu nebo jiného počítače",
                     "Filmy, dokumenty a další složky z domácí sítě se objeví přímo ve správci souborů a zůstanou tam "
                     "i po restartu.", NetWizard),
                    ("💽", "Připojit disk",
                     "Další disk v počítači (třeba z Windows) bude po každém startu hned k dispozici.", DiskWizard),
                    ("🗂", "Sdílet složku z tohoto počítače",
                     "Ostatní počítače, telefony a TV uvidí zvolenou složku v domácí síti.", ShareWizard)):
                g, gl = card(f"{icon}  {title}")
                gl.addWidget(label(desc, "muted", True))
                row = FlowLayout()
                row.addWidget(mk_btn("Spustit průvodce", lambda _=False, c=cls: c(main).exec(), main=True))
                row.addStretch()
                gl.addLayout(row)
                lay.addWidget(g)
            lay.addWidget(hint("Potřebuješ něco složitějšího (úprava řádků, více sdílení)? Použij stránky "
                               "„Sdílení – pokročilé“ a „Disky – pokročilé“."))
            lay.addStretch()

    # ------------------------------------------------------------ hlavní okno ----
    class Main(QWidget):
        def __init__(self):
            super().__init__()
            self.setObjectName("root")
            self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            self.setWindowTitle(f"{APP_NAME} – {fedora_version_str()}")
            self.setWindowIcon(QIcon.fromTheme("netpanel", QIcon(make_pixmap(128))))
            scr = QApplication.primaryScreen().availableGeometry() if QApplication.primaryScreen() else None
            self.setMinimumSize(520, 440)
            self.resize(min(1220, int(scr.width() * 0.92)) if scr else 1220,
                        min(860, int(scr.height() * 0.92)) if scr else 860)
            self.compact = None
            self.workers, self.keys, self.index = [], {}, {}
            root = QHBoxLayout(self)
            root.setContentsMargins(0, 0, 0, 0)
            root.setSpacing(0)

            # --- boční panel
            sb = QFrame()
            sb.setObjectName("sidebar")
            self.sb = sb
            sb.setFixedWidth(240)
            sl = QVBoxLayout(sb)
            sl.setContentsMargins(14, 22, 14, 14)
            sl.setSpacing(4)
            brand = QHBoxLayout()
            self.logo_icon = QLabel()
            self.logo_icon.setPixmap(svg_pixmap(APP_ICON_SVG, 38))
            self.logo_icon.setFixedSize(40, 40)
            brand.addWidget(self.logo_icon)
            bw = QWidget()
            self.brand_txt = bw
            bcol = QVBoxLayout(bw)
            bcol.setContentsMargins(0, 0, 0, 0)
            bcol.setSpacing(0)
            logo = QLabel("NetPanel")
            self.logo = logo
            logo.setStyleSheet("font-size: 18px; font-weight: 700; letter-spacing: .3px;")
            bcol.addWidget(logo)
            sub = QLabel(fedora_version_str())
            self.sub = sub
            sub.setProperty("role", "muted")
            sub.setStyleSheet("font-size: 11px;")
            bcol.addWidget(sub)
            brand.addSpacing(6)
            brand.addWidget(bw)
            brand.addStretch()
            sl.addLayout(brand)
            sl.addSpacing(14)
            self.nav = QButtonGroup(self)
            self.nav.setExclusive(True)
            self.stack = QStackedWidget()

            # --- stránky
            self.log = QPlainTextEdit(readOnly=True)
            self.dash = DashboardPage(self)
            self.sw = SoftwarePage(self)
            self.net = NetworkPage(self)
            self.stats = StatsPage(self)
            self.devices = DevicesPage(self)
            self.fstab = FstabTab(self)
            self.samba = SambaTab(self, self.fstab)
            self.dlna = DlnaPage(self)
            self.wiz = WizardPage(self)
            primary(self.fstab.save_btn)
            primary(self.samba.apply_btn)
            for key, icon, name, title, subtitle, w in (
                    ("dash", "home", "Přehled", "Přehled", "Stav sítě, disků, softwaru a sdílení na jednom místě.", self.dash),
                    ("sw", "box", "Software", "Software a ovladače",
                     "Zaškrtni, co chceš, a klikni na Nainstalovat. Aplikace udělá zbytek (jednou zadáš heslo).", self.sw),
                    ("net", "globe", "Síť", "Síť a internet", "Wi-Fi, kabel, DNS a test připojení.", self.net),
                    ("devices", "net", "Zařízení v síti", "Zařízení v síti",
                     "Routery, přístupové body, tiskárny a další počítače – včetně přístupu k nim.", self.devices),
                    ("stats", "chart", "Statistiky", "Statistiky sítě", "Aktuální rychlost a objem přenesených dat.", self.stats),
                    ("wiz", "wand", "Průvodce", "Průvodce: složky a disky",
                     "Jednoduše, krok za krokem. Stačí odpovídat na otázky.", self.wiz),
                    ("samba", "folder", "Sdílení – pokročilé", "Sdílené složky (Samba) – pokročilé",
                     "Připoj složky z NASu a sdílej složky z tohoto počítače.", self.samba),
                    ("fstab", "disk", "Disky – pokročilé", "Disky a připojení při startu (fstab) – pokročilé",
                     "Které disky a síťové složky se připojí při startu systému.", self.fstab),
                    ("dlna", "tv", "DLNA / TV", "DLNA – média pro televizi a přehrávače",
                     "Pusť si filmy a hudbu z počítače na TV a telefonu.", self.dlna)):
                self.add_page(sl, key, (icon, name), title, subtitle, w)
            sl.addStretch()
            self.theme_lbl = QLabel("Vzhled")
            self.theme_lbl.setProperty("role", "muted")
            self.theme_lbl.setStyleSheet("font-size: 11px;")
            sl.addWidget(self.theme_lbl)
            self.theme_cb = QComboBox()
            for k_, n_ in THEME_NAMES.items():
                self.theme_cb.addItem(n_, k_)
            self.theme_cb.setCurrentIndex(max(0, self.theme_cb.findData(load_theme_name())))
            self.theme_cb.currentIndexChanged.connect(self.change_theme)
            sl.addWidget(self.theme_cb)
            ver = QLabel("v2.0.0")
            self.ver = ver
            ver.setProperty("role", "muted")
            ver.setStyleSheet("font-size: 11px;")
            sl.addWidget(ver)
            root.addWidget(sb)

            # --- pravá strana
            right = QVBoxLayout()
            right.setSpacing(0)
            right.addWidget(self.stack, 1)
            self.log.setMaximumHeight(210)
            self.log.hide()
            f = QFont("monospace")
            f.setStyleHint(QFont.StyleHint.Monospace)
            self.log.setFont(f)
            right.addWidget(self.log)
            foot = QFrame()
            foot.setObjectName("footer")
            fl = QHBoxLayout(foot)
            fl.setContentsMargins(20, 8, 20, 8)
            self.status = QLabel("")
            self.status.setProperty("role", "muted")
            self.progress = QProgressBar()
            self.progress.setRange(0, 0)
            self.progress.setFixedWidth(160)
            self.progress.hide()
            self.details = QPushButton("▾ Podrobnosti")
            self.details.clicked.connect(lambda: self.set_log_visible(not self.log.isVisible()))
            fl.addWidget(self.status, 1)
            fl.addWidget(self.progress)
            fl.addWidget(self.details)
            right.addWidget(foot)
            root.addLayout(right, 1)
            for t in self.findChildren((QTableWidget, QListWidget, QPlainTextEdit)):
                t.setSizePolicy(QSizePolicy.Policy.Ignored, t.sizePolicy().verticalPolicy())
            self.show_key("dash")
            self.refresh_icons()

        def resizeEvent(self, e):
            super().resizeEvent(e)
            w = self.width()
            compact = w < 900
            if compact != self.compact:
                self.compact = compact
                self.sb.setFixedWidth(64 if compact else 240)
                for wd in (self.brand_txt, self.ver, self.theme_lbl, self.theme_cb):
                    wd.setVisible(not compact)
                for key, (idx, btn, widget) in self.keys.items():
                    btn.setText("" if compact else btn.property("full"))
                    btn.setStyleSheet("padding-left:0; padding-right:0; text-align:center;" if compact else "")
                    btn.setToolTip(btn.property("full"))
            m = 12 if w < 700 else 30
            for v in getattr(self, "wraps", []):
                v.setContentsMargins(m, 18 if w < 700 else 26, m, 10)
            self.dash.reflow(w < 1050)

        def change_theme(self):
            k = self.theme_cb.currentData()
            save_theme_name(k)
            T.clear()
            T.update(theme_colors(k))
            QApplication.instance().setStyleSheet(build_qss(T))
            self.refresh_icons()
            if hasattr(self, "dash"):
                self.dash.refresh()
            self.update()

        def refresh_icons(self):
            for b in self.findChildren(QPushButton):
                paint_btn_icon(b)
            for key, (idx, btn, widget) in self.keys.items():
                btn.setIcon(ic_icon(btn.property("icname"), btn.property("iccolor"), 20))

        def add_page(self, sl, key, text, title, subtitle, widget):
            widget.setObjectName("page")
            widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            wrap = QWidget()
            wrap.setObjectName("pagewrap")
            wrap.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            v = QVBoxLayout(wrap)
            v.setContentsMargins(30, 26, 30, 10)
            self.wraps = getattr(self, 'wraps', []) + [v]
            v.addWidget(label(title, "h1", True))
            v.addWidget(label(subtitle, "sub", True))
            sc = QScrollArea()
            sc.setWidgetResizable(True)
            sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            sc.setWidget(widget)
            v.addWidget(sc, 1)
            idx = self.stack.addWidget(wrap)
            ic_name, name = text
            btn = QPushButton("  " + name)
            btn.setProperty("full", "  " + name)
            btn.setProperty("icname", ic_name)
            btn.setProperty("navicon", True)
            btn.setCheckable(True)
            btn.setIconSize(QSize(20, 20))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setProperty("iccolor", NAV_COLORS.get(key, "#14b8a6"))
            btn.setIcon(ic_icon(ic_name, btn.property("iccolor"), 20))
            btn.clicked.connect(lambda _=False, k=key: self.show_key(k))
            self.nav.addButton(btn)
            sl.addWidget(btn)
            btn.setToolTip(name)
            self.keys[key] = (idx, btn, widget)
            self.index[widget] = key

        def show_key(self, key):
            idx, btn, widget = self.keys[key]
            self.stack.setCurrentIndex(idx)
            btn.setChecked(True)
            if hasattr(widget, "refresh"):
                widget.refresh()

        def show_page(self, widget):
            self.show_key(self.index[widget])

        def set_log_visible(self, vis):
            self.log.setVisible(vis)
            self.details.setText("▴ Podrobnosti" if vis else "▾ Podrobnosti")

        def on_line(self, text):
            self.log.appendPlainText(text)
            last = text.strip().splitlines()[-1] if text.strip() else ""
            if last:
                self.status.setText(last[:120])

        def run_async(self, fn, on_done=None, show_log=False):
            self.stack.setEnabled(False)
            self.progress.show()
            self.status.setText("Pracuji …")
            if show_log:
                self.set_log_visible(True)
            w = Worker(fn)
            w.line.connect(self.on_line)

            def fin(ok):
                self.stack.setEnabled(True)
                self.progress.hide()
                self.status.setText("Hotovo ✓" if ok else "Něco se nepovedlo – podrobnosti jsou ve výpisu.")
                if not ok:
                    self.set_log_visible(True)
                if w in self.workers:
                    self.workers.remove(w)
                if on_done:
                    on_done(ok)
            w.done.connect(fin)
            self.workers.append(w)
            w.start()

        def bg(self, fn, cb_):
            w = BgWorker(fn)

            def fin(res):
                if w in self.workers:
                    self.workers.remove(w)
                cb_(res)
            w.result.connect(fin)
            self.workers.append(w)
            w.start()

    if "--install-launcher" in sys.argv:
        icon = DATA / "icons/hicolor/256x256/apps/netpanel.png"
        icon.parent.mkdir(parents=True, exist_ok=True)
        make_pixmap(256).save(str(icon))
        desk = DATA / "applications" / "netpanel.desktop"
        desk.parent.mkdir(parents=True, exist_ok=True)
        desk.write_text("[Desktop Entry]\nType=Application\nName=NetPanel\nGenericName=Ovládací panel pro Linux\n"
                        "Comment=Síť, disky, sdílení, DLNA, software a Paint.NET\n"
                        f"Exec=python3 \"{Path(__file__).resolve()}\"\nIcon={icon}\nTerminal=false\n"
                        "Categories=System;Settings;Network;\n")
        print(f"Zástupce nainstalován: {desk}")
        return

    w = Main()
    w.show()
    sys.exit(app.exec())


def fedora_version_str():
    try:
        return next(l.split("=", 1)[1].strip().strip('"') for l in OS_RELEASE.read_text().splitlines()
                    if l.startswith("PRETTY_NAME="))
    except (OSError, StopIteration):
        return "Linux"


def guess_source():
    """Lokální ZIP s Paint.NET (nepovinné) – kdyby už ležel ve Stažených."""
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-") and Path(sys.argv[1]).exists():
        return sys.argv[1]
    return ""


if __name__ == "__main__":
    if "--print" in sys.argv:
        print(build_root_script(DEFAULTS))
    else:
        try:
            import PyQt6  # noqa: F401
        except ImportError:
            sys.exit("Chybí PyQt6: " + install_hint("pyqt6"))
        run_gui()
