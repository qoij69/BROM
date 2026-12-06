#!/usr/bin/env python3
"""BROM patch engine - applies editable patches to a composed port tree.

Patch layout (all plain folders, no archives):

  patches/tree/                     files copied over the port tree verbatim
  patches/tree_deletions.txt        paths (relative to port root) to remove
  patches/zip/<file.apk|jar>/       per-archive patches (member level)
      members/<entry path>          new/changed zip members (e.g. classes2.dex)
      delete.txt                    member names to delete
      sign                          marker: zipalign + apksigner after patching
  patches/keystore                  signing key (android:android, alias ps)

Member-level patching keeps the rest of the archive untouched; APKs must be
re-signed, which is only valid if every app sharing a UID is signed with the
same key (see docs/PATCHES.md).

qoij was here - BROM
"""
from pathlib import Path
import argparse
import os
import shutil
import subprocess
import sys
import zipfile

DEFAULT_KS = Path(__file__).resolve().parents[1] / "keys" / "portsettings.keystore"
DEFAULT_KS = Path(os.environ.get("BROM_KEYSTORE", DEFAULT_KS))
KEY_ALIAS = os.environ.get("BROM_KEYSTORE_ALIAS", "ps")
KEY_PASS = os.environ.get("BROM_KEYSTORE_PASS", "android")


def log(m): print(f"[patch] {m}", flush=True)


def replace_zip(archive: Path, patch_dir: Path, key: dict) -> None:
    members_dir = patch_dir / "members"
    delete = []
    df = patch_dir / "delete.txt"
    if df.is_file():
        delete = [x.strip() for x in df.read_text().splitlines() if x.strip() and not x.startswith("#")]

    changed = {}
    if members_dir.is_dir():
        for p in members_dir.rglob("*"):
            if p.is_file():
                changed[p.relative_to(members_dir).as_posix()] = p

    tmp = archive.with_suffix(archive.suffix + ".patched")
    src = zipfile.ZipFile(archive, "r")
    dst = zipfile.ZipFile(tmp, "w")
    names = set(src.namelist())
    try:
        for info in src.infolist():
            name = info.filename
            if name in changed or name in delete:
                continue
            data = src.read(name)
            dst.writestr(info, data)
        for name, path in changed.items():
            data = path.read_bytes()
            # match original compression when the member already existed
            method = zipfile.ZIP_DEFLATED
            if name in names:
                method = src.getinfo(name).compress_type
            elif name.endswith((".arsc", ".dex", ".so")):
                method = zipfile.ZIP_STORED
            zi = zipfile.ZipInfo(name, date_time=(2022, 1, 1, 0, 0, 0))
            zi.compress_type = method
            zi.external_attr = 0o644 << 16
            dst.writestr(zi, data)
    finally:
        src.close(); dst.close()
    tmp.replace(archive)

    if (patch_dir / "sign").is_file() or key.get("resign_all"):
        if archive.suffix == ".apk":
            signed = archive.with_suffix(".aligned.apk")
            subprocess.run(["zipalign", "-p", "-f", "4", str(archive), str(signed)], check=True)
            signed.replace(archive)
            subprocess.run(["apksigner", "sign",
                            "--ks", key["ks"], "--ks-key-alias", key["alias"],
                            "--ks-pass", f"pass:{key['pass']}",
                            "--key-pass", f"pass:{key['pass']}",
                            "--v4-signing-enabled", "false",
                            str(archive)], check=True)
            for old in archive.parent.glob(archive.name + ".idsig"):
                old.unlink()
            log(f"signed {archive}")


def apply_edits(port: Path, patches: Path) -> None:
    """Apply small text edits instead of storing whole files.

    patches/edits/<relpath>.sed    sed -i -f script on <relpath>
    patches/edits/<relpath>.patch  unified diff applied with `patch`
    """
    edir = patches / "edits"
    if not edir.is_dir():
        return
    count = 0
    specs=[x for x in sorted(edir.rglob("*")) if x.is_file()]
    total=len(specs)
    for n, spec in enumerate(specs):
        rel = spec.relative_to(edir)
        print(f"[patch]   edit [{n+1}/{total}] {rel}", flush=True)
        if spec.suffix == ".sed":
            target = port / rel.with_suffix("")
            if not target.is_file():
                log(f"skip edit (missing target): {rel.with_suffix('')}")
                continue
            subprocess.run(["sed", "-i", "-f", str(spec), str(target)], check=True)
            count += 1
        elif spec.suffix == ".patch":
            target = port / rel.with_suffix("")
            if not target.is_file():
                log(f"skip patch (missing target): {rel.with_suffix('')}")
                continue
            print(f"\n===== PATCH TARGET: {target} =====", flush=True)

            if target.is_file():
                for i, line in enumerate(
                    target.read_text(errors="replace").splitlines()[:20], 1
                ):
                    print(f"{i:02}: {line!r}", flush=True)
            subprocess.run(["patch", "-s", "-p0", "-i", str(spec), str(target)], check=True)
            count += 1
    log(f"applied {count} text edits")


def apply(port: Path, patches: Path, resign_all: bool) -> None:
    tree = patches / "files"
    if not tree.is_dir():
        tree = patches / "tree"
    if tree.is_dir():
        log("copying patches/files over port")
        subprocess.run(["rsync", "-a", f"{tree}/", f"{port}/"], check=True)

    apply_edits(port, patches)

    dels = patches / "tree_deletions.txt"
    n = 0
    if dels.is_file():
        for line in dels.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            t = port / line
            if t.is_dir() and not t.is_symlink():
                shutil.rmtree(t); n += 1
            elif t.exists() or t.is_symlink():
                t.unlink(); n += 1
        log(f"removed {n} paths")

    gfile = patches / "deletions_glob.txt"
    if gfile.is_file():
        import fnmatch
        pats = [l.strip() for l in gfile.read_text().splitlines() if l.strip() and not l.startswith("#")]
        g = 0
        for p in sorted(port.rglob("*"), key=lambda x: -len(x.parts)):
            rel = p.relative_to(port).as_posix()
            if any(fnmatch.fnmatch(rel, pat) for pat in pats):
                if p.is_dir() and not p.is_symlink(): shutil.rmtree(p)
                elif p.exists() or p.is_symlink(): p.unlink()
                g += 1
        log(f"glob deletions: {g}")

    zdir = patches / "zip"
    key = {"ks": str(DEFAULT_KS), "alias": KEY_ALIAS, "pass": KEY_PASS, "resign_all": resign_all}
    if zdir.is_dir():
        allz=[x for x in sorted(zdir.rglob("*")) if x.is_dir()]
        nzip=len(allz)
        for idx, pdir in enumerate(allz, 1):
            if not pdir.is_dir():
                continue
            rel = pdir.relative_to(zdir)
            archive = port / rel
            if not archive.is_file():
                log(f"skip (missing target): {rel}")
                continue
            replace_zip(archive, pdir, key)
            log(f"[{idx}/{nzip}] patched members: {rel}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port")
    ap.add_argument("patches", nargs="?", default="patches")
    ap.add_argument("--resign-all", action="store_true", help="re-sign every patched apk")
    a = ap.parse_args()
    apply(Path(a.port).resolve(), Path(a.patches).resolve(), a.resign_all)


if __name__ == "__main__":
    main()
