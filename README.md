# BROM — BudgetROM

A One UI **7** (Android 15) port for the Samsung **Galaxy A04** family, built by
an automated build system that composes a donor system image with the device's
own vendor/kernel.

| | |
|---|---|
| **Current version** | `1.7` |
| **Maintainer** | **qoij** ([@qoij69](https://github.com/qoij69)) |
| **Base** | A05s (SM-A057G) One UI 7 / Android 15 |
| **License** | See individual sources; this build system is provided as-is |

## Supported devices

| Codename | Device | Model | One UI | Status |
|---|---|---|---|---|
| `a04` | Galaxy A04 | SM-A045F | 7 (Android 15) | Stable |
| `a04e` | Galaxy A04e | SM-A042F | 7 (Android 15) | Stable |

## What this is

BROM turns two stock firmware dumps into a flashable, debloated One UI 7 image:

- **donor** `A05s` → `system`, `system_ext`, `product`
- **target** `A04 / A04e` → `vendor`, `odm`, kernel (`boot.img`)

The build system unpacks both, retargets the identity to the A04, merges the
MediaTek hardware contracts, applies the port patches, and repacks everything
as legacy-LZ4 EROFS images plus a TWRP-flashable zip.

## Quick start

Requirements: Linux x86_64 with `python3`, `fakeroot`, `mkfs.erofs` 1.7+,
`tar` (zstd), and `zip`. Everything else is bundled in `bin/`.

```bash
git clone git@github.com:qoij69/BROM.git
cd BROM

# place the inputs (firmware images are not stored in git — see docs/BUILD.md):
#   stock/target/a04/super.img    (A04 firmware)
#   stock/target/a04e/vendor.img  (A04e firmware)
#   donor/super.img               (A05s One UI 7)

./run.sh --device-a04  --zip    # builds BROM_v1.6_a04.zip
./run.sh --device-a04e --zip    # builds BROM_v1.6_a04e.zip
./run.sh --all-devices --zip    # both
```

Output lands in `out/target/<device>/`. See [`docs/BUILD.md`](docs/BUILD.md)
for the full walkthrough, patch system, and OTA/release flow.

## Flashing

Flash the generated zip in TWRP (3.7+), then **Wipe → Format Data → yes** and
reboot. Never flash `super` as a whole and never run `fastboot -w`.

## Documentation

- [`docs/BUILD.md`](docs/BUILD.md) — build guide, folder layout, troubleshooting
- [`docs/VERSIONING.md`](docs/VERSIONING.md) — how to change the version
- [`docs/PATCHES.md`](docs/PATCHES.md) — the patch system
- [`docs/BUGS-1.7.md`](docs/BUGS-1.7.md) — bug triage for the next release
- [`docs/HF.md`](docs/HF.md) / [`docs/R2.md`](docs/R2.md) — update hosting
- [`CHANGELOG.md`](CHANGELOG.md) — version history

## Versioning & maintainer

The single source of truth is **`config.json`** (edit it — no need to touch
`build.py`):

```json
{
  "version": "1.6",
  "version_name": "BROM 1.6",
  "maintainer": "qoij"
}
```

At build time these are stamped into the ROM as `ro.brom.version`,
`ro.brom.version_name`, `ro.brom.maintainer`, `ro.brom.device` and
`ro.brom.date`. Bump `version` (and write the matching
`ota/notes/<device>/<ver>.md` changelog) to cut a release.

## Disclaimer

Flashing custom firmware voids your warranty and can brick the device. BROM is
provided without any warranty. Back up first.
