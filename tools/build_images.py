#!/usr/bin/env python3
"""BROM image builder.

Turns a staged port tree (system/, system_ext/, product/, vendor/, odm/ +
config/) into 4.19-compatible legacy-LZ4 EROFS images, applying the Android
fs_config metadata and SELinux file contexts.

Usage:
    fakeroot python3 tools/build_images.py <source-tree> <output-dir> [partitions...]

Run under fakeroot so UID/GID/capabilities match fs_config.

qoij was here - BROM
"""
from pathlib import Path
import math
import os
import re
import struct
import subprocess
import sys

PARTS = ("system", "system_ext", "product", "vendor", "odm")
# erofs-utils >= 1.9 refuses the ancient !lz4_0padding layout required by
# Linux 4.19 (our kernel). Prefer the system 1.7.x tool; bin/mkfs.erofs (1.9.3)
# is only useful for newer targets.
MKFS = Path("/usr/bin/mkfs.erofs")
if not MKFS.is_file():
    MKFS = Path(__file__).resolve().parents[1] / "bin" / "mkfs.erofs"
GROUP_LIMIT = 7_025_459_200   # A04 super group size
ALIGNMENT = 1_048_576

SOURCE = Path(sys.argv[1]).resolve()
OUT = Path(sys.argv[2]).resolve()
selected = sys.argv[3:] or list(PARTS)
bad = [p for p in selected if p not in PARTS]
if bad:
    raise SystemExit(f"unknown partitions: {bad}")
OUT.mkdir(parents=True, exist_ok=True)

if not os.environ.get("FAKEROOTKEY"):
    raise SystemExit("Run this builder under fakeroot so image UID/GID/capabilities match fs_config")

MERGED_CONTEXTS = OUT / "merged_file_contexts"


def apply_fs_config(part: str, source: Path, config: Path) -> int:
    entries = 0
    for line in config.read_text(errors="replace").splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        name = fields[0]
        if name == "/" or name in (part, part + "/"):
            rel = "."
        elif name.startswith(part + "/"):
            rel = name[len(part) + 1:].rstrip("/") or "."
        else:
            continue
        path = source if rel == "." else source / rel
        if not (path.exists() or path.is_symlink()):
            continue
        uid, gid, mode = int(fields[1]), int(fields[2]), int(fields[3], 8)
        os.chown(path, uid, gid, follow_symlinks=False)
        if not path.is_symlink():
            os.chmod(path, mode)
        for token in fields[4:]:
            match = re.fullmatch(r"capabilities=(0x[0-9a-fA-F]+|[0-9]+)", token)
            if match:
                caps = int(match.group(1), 0)
                value = struct.pack("<IIIII", 0x02000001, caps & 0xffffffff,
                                    0, (caps >> 32) & 0xffffffff, 0)
                os.setxattr(path, "security.capability", value, follow_symlinks=False)
        entries += 1
    return entries


CONTEXT_SOURCES = {
    "system": SOURCE / "system/system/etc/selinux/plat_file_contexts",
    "system_ext": SOURCE / "system_ext/etc/selinux/system_ext_file_contexts",
    "product": SOURCE / "product/etc/selinux/product_file_contexts",
    "vendor": SOURCE / "vendor/etc/selinux/vendor_file_contexts",
}
missing = [str(p) for p in CONTEXT_SOURCES.values() if not p.is_file()]
if missing:
    raise SystemExit("missing file_contexts:\n  " + "\n  ".join(missing))

with MERGED_CONTEXTS.open("w") as out:
    for path in CONTEXT_SOURCES.values():
        out.write(path.read_text(errors="replace").rstrip("\n") + "\n")
print(f"merged file_contexts: {MERGED_CONTEXTS} "
      f"({sum(1 for _ in MERGED_CONTEXTS.open())} rules)", flush=True)

sizes = {}
print(f"[images] building {len(selected)} partition(s): {list(selected)}", flush=True)
import time as _t; _t0=_t.time()
for _i, part in enumerate(selected, 1):
    print(f"[images] [{_i}/{len(selected)}] {part}", flush=True)
    source = SOURCE / part
    config = SOURCE / "config" / f"{part}_fs_config"
    image = OUT / f"{part}.img"
    if not source.is_dir() or not config.is_file():
        raise SystemExit(f"missing source/config for {part}")

    count = apply_fs_config(part, source, config)
    if image.exists():
        image.unlink()
    mount_point = "/" if part == "system" else f"/{part}"
    command = [
        str(MKFS), "-zlz4hc,9",
        "-Elegacy-compress,force-inode-compact,^xattr-name-filter" + ("" if part == "vendor" else ",noinline_data"),
        f"--mount-point={mount_point}", f"--file-contexts={MERGED_CONTEXTS}",
        str(image), str(source),
    ]
    print("MKFS PATH:", MKFS, flush=True)
    subprocess.run([str(MKFS), "-V"], check=True, flush=True)

    print("EROFS COMMAND:")
    print(" ".join(command))
    subprocess.run(command, check=True)
    if not image.is_file() or image.stat().st_size == 0:
        raise SystemExit(f"mkfs.erofs did not produce {image}")
    check = subprocess.run(["file", str(image)], check=True,
                           capture_output=True, text=True).stdout.strip()
    if "LZ4_0PADDING" in check:
        raise SystemExit(f"{part}: incompatible EROFS layout: {check}")
    sizes[part] = image.stat().st_size
    print(f"[images] [{_i}/{len(selected)}] {part}: {sizes[part]:,} bytes, {count} fs_config entries, {_t.time()-_t0:.0f}s", flush=True)

allocated = {p: math.ceil(s / ALIGNMENT) * ALIGNMENT for p, s in sizes.items()}
total = sum(allocated.values())
print(f"aligned total {total:,} / A04 super group limit {GROUP_LIMIT:,}", flush=True)
if total > GROUP_LIMIT:
    raise SystemExit(f"images exceed A04 super group by {total - GROUP_LIMIT:,} bytes")
