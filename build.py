#!/usr/bin/env python3
"""BROM (BudgetROM) multi-device build system.

Targets:
  a04   Galaxy A04  (SM-A045F) - A05s system + A04 stock super
  a04e  Galaxy A04e (SM-A042F) - A05s system + A04e boot/vendor

Layout:
  stock/target/<device>/   stock images (super/boot or boot/vendor)
  patches/target/<device>/ device patch set
  tmp/target/<device>/     unpacked trees + composed port
  out/target/<device>/     images, boot, vbmeta, BROM_v<version>_<device>.zip

Usage:
  ./run.sh --device-a04 --zip
  ./run.sh --device-a04e --zip
  ./run.sh --device-a04 --rebuild --zip
"""
from pathlib import Path
import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
DONOR = ROOT / "donor"
STOCK_ROOT = ROOT / "stock" / "target"
PATCH_ROOT = ROOT / "patches" / "target"
TMP_ROOT = ROOT / "tmp" / "target"
OUT_ROOT = ROOT / "out" / "target"
TOOLS = ROOT / "tools"

DEVICES = {
    "a04": {
        "brand": "Galaxy A04",
        "model": "SM-A045F",
        "device": "a04",
        "name": "a04xx",
        "super": True,
    },
    "a04e": {
        "brand": "Galaxy A04e",
        "model": "SM-A042F",
        "device": "a04e",
        "name": "a04exx",
        "super": False,
    },
}

IMGKIT = ROOT / "bin" / "imgkit"

# Build identity lives in config.json so it can be changed without touching
# build.py.  Fall back to these defaults when the file or a key is missing.
import json as _json
_CONFIG_PATH = ROOT / "config.json"
_DEFAULTS = {"version": "1.6", "version_name": "BROM 1.6", "maintainer": "qoij"}
if _CONFIG_PATH.is_file():
    try:
        _DEFAULTS.update(_json.loads(_CONFIG_PATH.read_text()))
    except _json.JSONDecodeError as exc:
        raise SystemExit(f"config.json is not valid JSON: {exc}")
VERSION = str(_DEFAULTS["version"])
VERSION_NAME = _DEFAULTS["version_name"] or f"BROM {VERSION}"
MAINTAINER = _DEFAULTS["maintainer"]
PARTS = ("system", "system_ext", "product", "vendor", "odm")
DONOR_PARTS = ("system", "system_ext", "product")

DEVICE = "a04"
META = DEVICES[DEVICE]
STOCK = STOCK_ROOT / DEVICE
PATCH = PATCH_ROOT / DEVICE
TMP = TMP_ROOT / DEVICE
OUT = OUT_ROOT / DEVICE
PORT = TMP / "port"

_STEP = {"n": 0, "total": 9, "t0": 0.0}


def log(msg: str) -> None:
    print(f"[brom] {msg}", flush=True)


def step(name: str) -> None:
    _STEP["n"] += 1
    _STEP["t0"] = time.time()
    print(f"[brom] [{_STEP['n']}/{_STEP['total']}] {name} ...", flush=True)


def step_done(extra: str = "") -> None:
    dt = time.time() - _STEP["t0"]
    print(f"[brom] [{_STEP['n']}/{_STEP['total']}] done in {dt:.0f}s {extra}".rstrip(), flush=True)


def die(msg: str) -> None:
    print(f"[brom] ERROR: {msg}", file=sys.stderr, flush=True)
    sys.exit(1)


def run(cmd, **kw) -> None:
    log(" ".join(str(c) for c in cmd))
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(8 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def configure(device: str) -> None:
    global DEVICE, META, STOCK, PATCH, TMP, OUT, PORT
    if device not in DEVICES:
        die(f"unknown device: {device}")
    DEVICE = device
    META = DEVICES[device]
    STOCK = STOCK_ROOT / device
    PATCH = PATCH_ROOT / device
    TMP = TMP_ROOT / device
    OUT = OUT_ROOT / device
    PORT = TMP / "port"
    log(f"target {DEVICE}: {META['brand']} ({META['model']})")


def check_inputs() -> None:
    # Each source is a single image; the build extracts the rest itself.
    required = [DONOR / "super.img"]
    # stock: super.img for dynamic-partition targets, or vendor.img for the
    # a04e (its stock ships a standalone F2FS vendor).  boot + AVB come from
    # the patched images in patches/ (committed to the repo), not from stock.
    required += [STOCK / "super.img"] if META["super"] else [STOCK / "vendor.img"]
    required += [PATCH / "vbmeta.img", PATCH / "vbmeta_system.img", PATCH / "boot.img"]
    missing = [str(p) for p in required if not p.is_file()]
    if missing:
        die("missing input files:\n  " + "\n  ".join(missing))
    if not IMGKIT.is_file():
        die(f"imgkit not found at {IMGKIT}")
    log(f"inputs ok: {STOCK} + donor/super.img")


def _magic(img: Path) -> bytes:
    with img.open("rb") as f:
        f.seek(1024)
        return f.read(4)


def extract_f2fs(img: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    cmd = [
        "docker", "run", "--rm", "--privileged",
        "-v", f"{img}:/v.img:ro", "-v", f"{dest}:/out", "ubuntu:16.04",
        "sh", "-c",
        "mkdir -p /mnt && mount -t f2fs -o loop,ro /v.img /mnt && "
        "cp -a /mnt/. /out && chmod -R a+rX /out",
    ]
    log(f"extracting F2FS vendor via docker -> {dest}")
    subprocess.run(cmd, check=True)


def unpack(force: bool) -> None:
    # donor system tree is shared between devices; a04e can reuse a04's
    if not (TMP / "donor").is_dir() or force:
        if DEVICE != "a04" and not force and (TMP_ROOT / "a04" / "donor").is_dir():
            (TMP / "donor").symlink_to(TMP_ROOT / "a04" / "donor")
            log(f"donor tree linked from a04 -> {TMP / 'donor'}")
        else:
            dest = TMP / "donor"
            if dest.exists() or dest.is_symlink():
                if dest.is_symlink():
                    dest.unlink()
                else:
                    shutil.rmtree(dest)
            dest.mkdir(parents=True)
            run([IMGKIT, "unpack", "-i", DONOR / "super.img", "-o", dest, "-c", "-l", "0"])
            for part in PARTS:
                img_file = dest / f"{part}.img"
                if not img_file.is_file():
                    continue
                run([IMGKIT, "unpack", "-i", img_file, "-o", dest / part, "-c", "-l", "0"])

                if part == "product":
                    print("[brom] ===== DONOR PRODUCT BUILD.PROP =====", flush=True)

                    product_prop = dest / "product" / "product" / "etc" / "build.prop"

                    if product_prop.is_file():
                        for i, line in enumerate(
                            product_prop.read_text(errors="replace").splitlines()[:20], 1
                        ):
                            print(f"[brom] {i:02}: {line!r}", flush=True)
                    else:
                        print(f"[brom] Missing: {product_prop}", flush=True)
                img_file.unlink()
            log(f"donor unpacked -> {dest}")

    stock = TMP / "stock"
    if META["super"]:
        if force or not (stock / "system").is_dir():
            if stock.exists():
                shutil.rmtree(stock)
            stock.mkdir(parents=True)
            run([IMGKIT, "unpack", "-i", STOCK / "super.img", "-o", stock, "-c", "-l", "0"])
            for part in PARTS:
                img_file = stock / f"{part}.img"
                if not img_file.is_file():
                    continue
                run([IMGKIT, "unpack", "-i", img_file, "-o", stock / part, "-c", "-l", "0"])
                img_file.unlink()
            log(f"stock unpacked -> {stock}")
        return

    # a04e: vendor from its own image, odm from the a04 stock tree
    stock.mkdir(parents=True, exist_ok=True)
    vendor_tree = stock / "vendor"
    if force and (vendor_tree.exists() or vendor_tree.is_symlink()):
        shutil.rmtree(vendor_tree) if not vendor_tree.is_symlink() else vendor_tree.unlink()
    if not vendor_tree.is_dir():
        vendor_img = STOCK / "vendor.img"
        magic = _magic(vendor_img)
        if magic == b"\x10\x20\xf5\xf2":  # F2FS 0xF2F52010 little-endian
            extract_f2fs(vendor_img, vendor_tree)
        else:
            vendor_tree.mkdir(parents=True, exist_ok=True)
            run([IMGKIT, "unpack", "-i", vendor_img, "-o", vendor_tree, "-c", "-l", "0"])
        log(f"stock vendor extracted -> {vendor_tree}")
    odm_link = stock / "odm"
    if not odm_link.exists():
        a04_odm = TMP_ROOT / "a04" / "stock" / "odm"
        if not a04_odm.is_dir():
            die("a04e needs tmp/target/a04/stock/odm (unpack a04 first)")
        odm_link.symlink_to(a04_odm)
        log(f"stock odm linked from a04 -> {odm_link}")


def compose() -> Path:
    port = PORT
    if port.exists():
        shutil.rmtree(port)
    port.mkdir(parents=True)
    for part in DONOR_PARTS:
        src = TMP / "donor" / part
        if (src / part).is_dir():
            src = src / part
        if not src.is_dir():
            die(f"donor tree has no {part}/")
        shutil.copytree(src, port / part, symlinks=True)
    stock = TMP / "stock"
    for part in ("vendor", "odm"):
        src = stock / part
        if (src / part).is_dir():
            src = src / part
        if not src.is_dir():
            die(f"stock tree has no {part}/")
        shutil.copytree(src, port / part, symlinks=True)
    cfg = PATCH / "config"
    if not cfg.is_dir():
        die(f"missing build metadata: {cfg}")
    shutil.copytree(cfg, port / "config", symlinks=True)
    log(f"composed port tree at {port}")
    return port


def apply_overlay(port: Path) -> None:
    engine = TOOLS / "apply_patches.py"
    if not engine.is_file():
        die(f"missing patch engine: {engine}")
    run([sys.executable, engine, str(port), str(PATCH)])


def set_prop(bp: Path, key: str, value: str) -> None:
    if not bp.is_file():
        return
    lines = bp.read_text(errors="replace").splitlines()
    out = []
    found = False
    for line in lines:
        if "=" in line and line.split("=", 1)[0].strip() == key:
            if not found:
                out.append(f"{key}={value}")
                found = True
        else:
            out.append(line)
    if not found:
        out.append(f"{key}={value}")
    bp.write_text("\n".join(out) + "\n")


def strip_credits(port: Path) -> None:
    for rel in ("system/system/build.prop", "product/etc/build.prop",
                "system_ext/etc/build.prop", "odm/etc/build.prop",
                "vendor/build.prop"):
        bp = port / rel
        if not bp.is_file():
            continue
        lines = []
        for line in bp.read_text(errors="replace").splitlines():
            low = line.lower()
            if "brom.credits" in low or ("qoij" in low and "ro.brom.maintainer" not in low):
                continue
            lines.append(line)
        bp.write_text("\n".join(lines) + "\n")
    credits = port / "system/system/etc/brom_credits.txt"
    if credits.exists():
        credits.unlink()


def apply_device(port: Path) -> None:
    dev, model, name = META["device"], META["model"], META["name"]
    props = {
        "system/system/build.prop": "system",
        "product/etc/build.prop": "product",
        "system_ext/etc/build.prop": "system_ext",
        "odm/etc/build.prop": "odm",
        "vendor/build.prop": "vendor",
    }
    for rel, part in props.items():
        bp = port / rel
        set_prop(bp, f"ro.product.{part}.brand", "samsung")
        set_prop(bp, f"ro.product.{part}.device", dev)
        set_prop(bp, f"ro.product.{part}.manufacturer", "samsung")
        set_prop(bp, f"ro.product.{part}.model", model)
        set_prop(bp, f"ro.product.{part}.name", name)
    sysbp = port / "system/system/build.prop"
    for key in ("ro.product.brand", "ro.product.device", "ro.product.manufacturer",
                "ro.product.model", "ro.product.name"):
        set_prop(sysbp, key, {"ro.product.brand": "samsung", "ro.product.device": dev,
                              "ro.product.manufacturer": "samsung", "ro.product.model": model,
                              "ro.product.name": name}[key])
    set_prop(sysbp, "ro.build.product", dev)
    # PowerVR cannot sample RGB_565 EGLImages, so 16-bit task snapshots come
    # back as a null Bitmap and Recents shows black cards. Samsung's
    # PersistInfoProvider honours this property to capture 32-bit instead.
    set_prop(sysbp, "persist.disable.low.snapshot.memory", "true")
    for part in ("vendor", "odm"):
        set_prop(port / f"{part}/build.prop", "ro.product.board", dev)

    ff = port / "vendor/etc/floating_feature.xml"
    if ff.is_file():
        text = ff.read_text(errors="replace")
        text = re.sub(
            r"(<SEC_FLOATING_FEATURE_SETTINGS_CONFIG_BRAND_NAME>).*?(</SEC_FLOATING_FEATURE_SETTINGS_CONFIG_BRAND_NAME>)",
            rf"\g<1>{META['brand']}\g<2>", text)
        ff.write_text(text)
    strip_credits(port)
    log(f"device props: {META['brand']} / {model} / {dev}")


def fix_xml_prolog(port: Path) -> None:
    """Make `<?xml` the first bytes of vendor XML configs.

    A comment placed before the XML declaration is a parse error, and Android
    silently drops the whole file - which is how the codec list once lost every
    video decoder. Strip anything ahead of the declaration.
    """
    root = port / "vendor" / "etc"
    if not root.is_dir():
        return
    fixed = []
    for p in sorted(root.glob("*.xml")):
        data = p.read_bytes()
        idx = data[:256].find(b"<?xml")
        if idx > 0:
            prefix = data[:idx]
            if prefix.strip() and prefix.strip(b"\xef\xbb\xbf") != b"":
                p.write_bytes(data[idx:])
                fixed.append(p.name)
    if fixed:
        log(f"fixed XML prolog: {', '.join(fixed)}")


def bad_xml_prolog(port: Path) -> list:
    root = port / "vendor" / "etc"
    if not root.is_dir():
        return []
    bad = []
    for p in sorted(root.glob("*.xml")):
        data = p.read_bytes()
        idx = data[:256].find(b"<?xml")
        if idx > 0:
            prefix = data[:idx]
            if prefix.strip() and prefix.strip(b"\xef\xbb\xbf") != b"":
                bad.append(p.name)
    return bad


def tweaks(port: Path) -> None:
    fix_xml_prolog(port)
    apply_device(port)
    initrc = port / "system/system/etc/init/hw/init.rc"
    script = port / "system/system/bin/brom_debloat.sh"
    if initrc.is_file() and script.is_file() and "service brom_debloat" not in initrc.read_text(errors="replace"):
        text = initrc.read_text(errors="replace")
        block = (
            "\n# BROM installer: apply the optional debloat selection once\n"
            "service brom_debloat /system/bin/sh /system/bin/brom_debloat.sh\n"
            "    class late_start\n"
            "    user shell\n"
            "    group shell\n"
            "    seclabel u:r:shell:s0\n"
            "    oneshot\n"
            "    disabled\n\n"
            "on property:sys.boot_completed=1\n"
            "    start brom_debloat\n")
        initrc.write_text(text.rstrip("\n") + "\n" + block)

    # PIF: Play Integrity / Photos spoofing hook in framework.jar is a no-op
    # unless this property is set to 1 (BROM Settings toggles it at runtime).
    bp0 = port / "system/system/build.prop"
    if bp0.is_file() and "persist.sys.brom.spoof" not in bp0.read_text(errors="replace"):
        bp0.write_text(bp0.read_text(errors="replace").rstrip("\n")
                       + "\npersist.sys.brom.spoof=1\n")
        log("pif prop default set")

    # One UI blur: SurfaceFlinger background blur + launcher app-launch blur
    bp = port / "system/system/build.prop"
    if bp.is_file():
        props = bp.read_text(errors="replace")
        wanted = {
            "ro.surface_flinger.supports_background_blur": "1",
            "ro.launcher.blur.appLaunch": "1",
        }
        missing = {k: v for k, v in wanted.items() if f"\n{k}=" not in "\n" + props}
        if missing:
            props = props.rstrip("\n") + "\n" + "".join(
                f"{k}={v}\n" for k, v in missing.items())
            bp.write_text(props)
            log("blur props: " + ", ".join(missing))

    cleanup = port / "system/system/bin/brom_cleanup.sh"
    if initrc.is_file() and cleanup.is_file() and "service brom_cleanup" not in initrc.read_text(errors="replace"):
        text = initrc.read_text(errors="replace")
        block = (
            "\n# BROM updater: delete the flashed OTA zip after the first boot\n"
            "service brom_cleanup /system/bin/sh /system/bin/brom_cleanup.sh\n"
            "    class late_start\n"
            "    user shell\n"
            "    seclabel u:r:shell:s0\n"
            "    oneshot\n"
            "    disabled\n\n"
            "on property:sys.boot_completed=1\n"
            "    start brom_cleanup\n")
        initrc.write_text(text.rstrip("\n") + "\n" + block)
    log("tweaks applied")


def verify(port: Path) -> None:
    required = [
        "system/system/build.prop",
        "system/system/framework/framework.jar",
        "system/system/etc/init/hw/init.rc",
        "system/system/bin/brom_debloat.sh",
        "system/system/bin/brom_cleanup.sh",
        "system/system/etc/selinux/plat_sepolicy.cil",
        "system/system/lib64/libgui.so",
        "vendor/etc/init/hw/init.mt6765.usb.rc",
    ]
    missing = [p for p in required if not (port / p).exists()]
    if missing:
        die("port tree is incomplete:\n  " + "\n  ".join(missing))
    initrc = (port / "system/system/etc/init/hw/init.rc").read_text(errors="replace")
    if "service brom_debloat" not in initrc:
        die("init.rc has no brom_debloat service")
    if "service brom_cleanup" not in initrc:
        die("init.rc has no brom_cleanup service")
    if f"ro.product.system.device={META['device']}" not in (port / "system/system/build.prop").read_text(errors="replace"):
        die("system build.prop has the wrong device")
    bad = bad_xml_prolog(port)
    if bad:
        die("XML declaration is not at the start of: " + ", ".join(bad))
    log("verify: port tree looks complete")


def stamp_build(port: Path) -> None:
    from datetime import datetime
    now = datetime.now().astimezone()
    stamp = now.strftime("%Y-%m-%d %H:%M:%S %Z")
    bp = port / "system/system/build.prop"
    if not bp.is_file():
        return
    lines = bp.read_text(errors="replace").splitlines()
    updates = {
        "ro.brom.version": VERSION,
        "ro.brom.version_name": VERSION_NAME,
        "ro.brom.maintainer": MAINTAINER,
        "ro.brom.device": DEVICE,
        "ro.brom.date": stamp,
    }
    seen = set()
    out = []
    for line in lines:
        if "brom.credits" in line:
            continue
        key = line.split("=", 1)[0].strip()
        if key in updates:
            out.append(f"{key}={updates[key]}")
            seen.add(key)
        else:
            out.append(line)
    for k, v in updates.items():
        if k not in seen:
            out.append(f"{k}={v}")
    bp.write_text("\n".join(out) + "\n")
    log(f"build stamp: {stamp}")


def build_images(port: Path) -> Path:
    images = OUT / "images"
    if images.exists():
        shutil.rmtree(images)
    images.mkdir(parents=True)
    run(["fakeroot", sys.executable, TOOLS / "build_images.py", port, images])
    for name in ("vendor", "system_ext", "odm"):
        if name == "vendor" and DEVICE != "a04":
            continue
        pinned = PATCH / f"{name}.img"
        if pinned.is_file():
            shutil.copy2(pinned, images / f"{name}.img")
            log(f"{name}.img pinned from {pinned} ({pinned.stat().st_size:,} bytes)")
    boot_src = PATCH / "boot.img"
    if not boot_src.is_file():
        boot_src = STOCK / "boot.img"
        log("WARNING: target boot.img missing, using stock boot.img")
    shutil.copy2(boot_src, OUT / "boot.img")
    log(f"boot.img taken from {boot_src}")
    for avb in ("vbmeta.img", "vbmeta_system.img"):
        src = PATCH / avb
        if not src.is_file():
            die(f"missing patched {avb} in {PATCH}")
        shutil.copy2(src, OUT / avb)
    log("patched vbmeta images copied")
    return images


def write_sums() -> None:
    lines = []
    for name in ("system.img", "system_ext.img", "product.img", "vendor.img", "odm.img"):
        p = OUT / "images" / name
        lines.append(f"{md5(p)}  images/{name}")
    lines.append(f"{md5(OUT / 'boot.img')}  boot.img")
    for avb in ("vbmeta.img", "vbmeta_system.img"):
        lines.append(f"{md5(OUT / avb)}  {avb}")
    (OUT / "md5sums.txt").write_text("\n".join(lines) + "\n")
    log("md5sums written")


def package_zip() -> None:
    base = TOOLS / "installer"
    if not (base / "META-INF/com/google/android/update-binary").is_file():
        die("tools/installer is missing")
    stage = TMP / "zip"
    if stage.exists():
        shutil.rmtree(stage)
    shutil.copytree(base, stage)
    for name in ("system.img", "system_ext.img", "product.img", "vendor.img", "odm.img"):
        shutil.copy2(OUT / "images" / name, stage / name)
    shutil.copy2(OUT / "boot.img", stage / "boot.img")
    up = PATCH / "up_param.img"
    if up.is_file():
        shutil.copy2(up, stage / "up_param.img")
    for avb in ("vbmeta.img", "vbmeta_system.img"):
        shutil.copy2(OUT / avb, stage / avb)
    repl = {
        "@VERSION@": VERSION,
        "@DATE@": time.strftime("%Y-%m-%d"),
        "@DEVICE@": META["device"],
        "@MODEL@": META["model"],
        "@BRAND@": META["brand"],
    }
    for p in stage.rglob("*"):
        if p.is_file() and (p.suffix in (".txt", ".sh", ".xml")
                            or p.name in ("update-binary", "updater-script")):
            try:
                text = p.read_text()
                for k, v in repl.items():
                    text = text.replace(k, v)
                p.write_text(text)
            except UnicodeDecodeError:
                pass
    zip_path = OUT / f"BROM_v{VERSION}_{DEVICE}.zip"
    if zip_path.exists():
        zip_path.unlink()
    run(["zip", "-0", "-X", "-r", "-q", zip_path, "."], cwd=stage)
    log(f"zip: {zip_path} ({zip_path.stat().st_size:,} bytes, md5 {md5(zip_path)})")


def build_one(args) -> None:
    global _STEP
    _STEP = {"n": 0, "total": 9, "t0": 0.0}
    started = time.time()
    TMP.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)

    if args.clean and TMP.exists():
        shutil.rmtree(TMP)
        log(f"tmp wiped: {TMP}")

    if args.rebuild:
        if not (PORT / "system").is_dir():
            die(f"--rebuild needs an existing {PORT}")
        log("rebuild mode: images from existing port tree")
        _STEP["total"] = 4 if args.resign else 3
        if args.resign:
            step("re-signing all APKs"); run([sys.executable, TOOLS / "resign.py", str(PORT)]); step_done()
        tweaks(PORT)
        stamp_build(PORT)
        step("building EROFS images"); build_images(PORT); step_done()
        step("writing checksums"); write_sums(); step_done()
        if args.zip:
            step("packaging flashable zip"); package_zip(); step_done()
        log(f"done in {time.time() - started:.0f}s")
        return

    step("checking inputs"); check_inputs(); step_done()
    if not args.skip_unpack:
        step("unpacking stock/donor"); unpack(args.force_unpack); step_done()
    else:
        log("skipping unpack")
    step("composing port tree"); port = compose(); step_done()
    step("applying patches"); apply_overlay(port); step_done()
    if args.resign:
        step("re-signing all APKs"); run([sys.executable, TOOLS / "resign.py", str(port)]); step_done()
    step("tweaks (device props, debloat hook)"); tweaks(port); step_done()
    stamp_build(port)
    step("verifying port tree"); verify(port); step_done()
    step("building EROFS images"); build_images(port); step_done()
    step("writing checksums"); write_sums(); step_done()
    if args.zip:
        step("packaging flashable zip"); package_zip(); step_done()
    log(f"done in {time.time() - started:.0f}s")
    log(f"output: {OUT}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--device-a04", action="store_true", help="build for Galaxy A04")
    ap.add_argument("--device-a04e", action="store_true", help="build for Galaxy A04e")
    ap.add_argument("--all-devices", action="store_true", help="build both targets")
    ap.add_argument("--zip", action="store_true", help="also build the flashable zip")
    ap.add_argument("--rebuild", action="store_true", help="only rebuild images from port")
    ap.add_argument("--resign", action="store_true", help="re-sign all APKs")
    ap.add_argument("--skip-unpack", action="store_true", help="reuse unpacked trees")
    ap.add_argument("--clean", action="store_true", help="wipe target tmp")
    ap.add_argument("--force-unpack", action="store_true", help="re-unpack images")
    args = ap.parse_args()

    devices = []
    if args.all_devices or (args.device_a04 and args.device_a04e):
        devices = ["a04", "a04e"]
    elif args.device_a04e:
        devices = ["a04e"]
    else:
        devices = ["a04"]

    for dev in devices:
        configure(dev)
        build_one(args)


if __name__ == "__main__":
    main()
