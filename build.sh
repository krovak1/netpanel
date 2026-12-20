#!/usr/bin/env bash
# Sestaví DEB, RPM a archiv pro Arch do složky dist/. Potřebuje: dpkg-deb, rpmbuild (volitelně).
set -euo pipefail
cd "$(dirname "$0")"
VER=$(tr -d '[:space:]' < VERSION)
ROOT=$(pwd); DIST="$ROOT/dist"; STAGE=$(mktemp -d); trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$DIST"

# 1) společný strom souborů
T="$STAGE/tree"
install -Dm755 src/netpanel.py "$T/usr/share/netpanel/netpanel.py"
mkdir -p "$T/usr/bin"
printf '#!/bin/sh\nexec python3 /usr/share/netpanel/netpanel.py "$@"\n' > "$T/usr/bin/netpanel"; chmod 755 "$T/usr/bin/netpanel"
install -Dm644 data/netpanel.desktop "$T/usr/share/applications/netpanel.desktop"
mkdir -p "$T/usr/share/icons"; cp -r data/icons "$T/usr/share/icons/hicolor"
install -Dm644 LICENSE "$T/usr/share/licenses/netpanel/LICENSE"

# 2) DEB
if command -v dpkg-deb >/dev/null; then
  D="$STAGE/deb"; cp -r "$T" "$D"
  mkdir -p "$D/usr/share/doc/netpanel"; mv "$D/usr/share/licenses/netpanel/LICENSE" "$D/usr/share/doc/netpanel/copyright"; rm -rf "$D/usr/share/licenses"
  mkdir -p "$D/DEBIAN"; cp packaging/postinst packaging/postrm "$D/DEBIAN/"; chmod 755 "$D/DEBIAN/"post*
  cat > "$D/DEBIAN/control" <<EOF
Package: netpanel
Version: $VER
Section: utils
Priority: optional
Architecture: all
Depends: python3 (>= 3.9), python3-pyqt6, python3-pyqt6.qtsvg, network-manager, pkexec | policykit-1
Recommends: cifs-utils, smbclient, avahi-utils, hicolor-icon-theme
Maintainer: Marek Chromý <marekchromy@seznam.cz>
Homepage: https://github.com/krovak1/netpanel
Description: Ovládací panel pro Linux: síť, disky, Samba, DLNA, software
 NetPanel je grafický ovládací panel (PyQt6) pro Linux (Fedora, Debian/Ubuntu/Mint,
 Arch, openSUSE): síť a statistiky, vlastní DNS, zařízení v síti, editor fstab,
 připojení a sdílení složek přes Sambu, DLNA server, kodeky, Flathub, Mesa/VA-API,
 ffmpeg, Wine a Paint.NET.
EOF
  dpkg-deb --root-owner-group -b "$D" "$DIST/netpanel_${VER}_all.deb" >/dev/null && echo "DEB ok"
fi

# 3) RPM (Fedora)
if command -v rpmbuild >/dev/null; then
  RB="$STAGE/rpm"; mkdir -p "$RB"/{BUILD,RPMS,SPECS}
  cat > "$RB/SPECS/netpanel.spec" <<EOF
Name: netpanel
Version: $VER
Release: 1
Summary: Ovládací panel pro Linux: síť, disky, Samba, DLNA, software
License: MIT
URL: https://github.com/krovak1/netpanel
BuildArch: noarch
Requires: python3 >= 3.9, python3-pyqt6, polkit, NetworkManager, hicolor-icon-theme
Recommends: cifs-utils, samba-client, avahi-tools
AutoReqProv: no
%description
NetPanel: průvodci pro složky a disky, síť, vlastní DNS, zařízení v síti, Samba, DLNA, fstab, kodeky, Flathub, Mesa, ffmpeg, Wine a Paint.NET.
%install
mkdir -p %{buildroot}
cp -a $T/usr %{buildroot}/
%post
gtk-update-icon-cache -q /usr/share/icons/hicolor 2>/dev/null || :
update-desktop-database -q /usr/share/applications 2>/dev/null || :
%files
/usr/bin/netpanel
/usr/share/netpanel
/usr/share/applications/netpanel.desktop
/usr/share/icons/hicolor/*/apps/netpanel.*
/usr/share/licenses/netpanel
EOF
  rpmbuild --define "_topdir $RB" -bb "$RB/SPECS/netpanel.spec" >"$STAGE/rpm.log" 2>&1 || { tail "$STAGE/rpm.log"; exit 1; }
  cp "$RB"/RPMS/noarch/*.rpm "$DIST/" && echo "RPM ok"
fi

# 4) Arch (PKGBUILD + zdroje)
A="$STAGE/arch"; mkdir -p "$A"
cp src/netpanel.py data/netpanel.desktop data/icons/scalable/apps/netpanel.svg "$A/"; cp packaging/PKGBUILD "$A/"
sed -i "s/^pkgver=.*/pkgver=$VER/" "$A/PKGBUILD"
tar czf "$DIST/netpanel-${VER}-arch-PKGBUILD.tar.gz" -C "$A" . && echo "Arch ok"
ls -1 "$DIST"
