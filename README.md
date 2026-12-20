# NetPanel

Jednoduchý grafický ovládací panel pro Linux (PyQt6), určený i pro méně technické uživatele.
Podporuje **Fedoru, Debian/Ubuntu/Mint, Arch/Manjaro a openSUSE**.

- **Průvodci:** připojení složek z NASu, připojení disku, sdílení složky
- **Síť:** stav, Wi‑Fi, vlastní DNS server, statistiky, **zařízení v síti** (routery, přístupové body, tiskárny, počítače)
- **Sdílené složky a disky:** Samba klient i server, editor fstab
- **DLNA / TV:** minidlna server
- **Software:** doplňkové repozitáře (RPM Fusion / non‑free / multilib / Packman), Flathub, Steam, Insync, aktuální Mesa + VA‑API, plný ffmpeg, Wine, Paint.NET (automatické stažení)
- Moderní vzhled sdílený s ostatními aplikacemi (Čistič, Strážce): motivy Tmavý, Světlý a Mušle, SVG ikony, responzivní okno

## Instalace

| Distribuce | Balíček |
|---|---|
| Fedora | `sudo dnf install ./netpanel-*.noarch.rpm` |
| Debian / Ubuntu / Mint | `sudo apt install ./netpanel_*_all.deb` |
| Arch / Manjaro | rozbal `netpanel-*-arch-PKGBUILD.tar.gz` a spusť `makepkg -si` |
| openSUSE / ostatní | `python3 src/netpanel.py` (potřebuje PyQt6), volitelně `--install-launcher` |

Balíčky najdeš v sekci **Releases**.

## Spuštění ze zdrojů

```
python3 src/netpanel.py
python3 src/netpanel.py --install-launcher   # zástupce v nabídce
```

## Build balíčků

```
./build.sh        # vytvoří dist/*.deb, dist/*.rpm a archiv pro Arch
```

Vydání: změň číslo ve `VERSION` (a v `src/netpanel.py`), commitni a vytvoř tag `vX.Y.Z` – GitHub Actions sestaví balíčky a přiloží je k Release.

## Poznámky

- Změny v systému se dělají přes `pkexec` (jedno zadání hesla); hesla se nikdy nepředávají v parametrech ani souborech.
- Pro stránky Síť a DNS je potřeba NetworkManager.
- Kroky instalace softwaru byly testovány hlavně na Fedoře; ostatní distribuce prosím zkoušej a hlas chyby v Issues.

Licence: MIT
