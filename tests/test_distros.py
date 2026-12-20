#!/usr/bin/env python3
"""Zkontroluje (bash -n), že skripty pro všechny podporované distribuce jsou syntakticky v pořádku.
Spuštění:  python3 tests/test_distros.py"""
import importlib.util
import pathlib
import subprocess
import sys
import tempfile

root = pathlib.Path(__file__).resolve().parent.parent
sp = importlib.util.spec_from_file_location("np", root / "src" / "netpanel.py")
m = importlib.util.module_from_spec(sp)
sp.loader.exec_module(m)
ALL = dict(rpmfusion=True, steamrepo=True, steam=True, upgrade=True, mesa=True, testing=True, ffmpeg=True,
           gst=True, wine=True, branch="fedora", flathub=True, insync=True, fssupport=True)
bad = 0


def ok(text):
    with tempfile.NamedTemporaryFile("w", suffix=".sh") as f:
        f.write(text)
        f.flush()
        return subprocess.run(["bash", "-n", f.name], capture_output=True).returncode == 0


for f in sorted((root / "tests" / "osrelease").iterdir()):
    d = m.detect_distro(str(f))
    if d["family"] == "unknown":
        print(f"{f.name:10} unknown (očekáváno pro gentoo)")
        continue
    m.DISTRO = d
    res = {}
    for br in ("fedora", "staging"):
        res[f"root-{br}"] = ok(m.build_root_script(dict(ALL, branch=br), d))
    res["samba"] = ok(m.server_script("marek", "/tmp/c", True, d))
    res["dlna"] = ok(m.dlna_script("/tmp/d", 8200, d))
    res["fstab"] = ok(m.fstab_save_script("/tmp/n", ["/mnt/a"], True, True))
    bad += sum(not v for v in res.values())
    print(f"{f.name:10} {d['family']:7}", " ".join(f"{k}:{'OK' if v else 'CHYBA'}" for k, v in res.items()))
sys.exit(1 if bad else 0)
