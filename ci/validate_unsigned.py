"""Repack SDK outputs deterministically, then validate the unsigned APK."""
from pathlib import Path
import re
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
MOBILE = ROOT / "numeric/mobile"
sys.path.insert(0, str(ROOT / "release15"))
from pack import write_zip

# Reserve room for page alignment and this app's v2/v3 signature.
MAX_UNSIGNED = 300_000 - 8192
ANDROID = "{http://schemas.android.com/apk/res/android}"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def assemble(resources, dex_folder, output):
    require(sorted(p.name for p in dex_folder.glob("*.dex")) == ["classes.dex"],
            "The updater currently supports only a single DEX")
    dex = (dex_folder / "classes.dex").read_bytes()
    require(dex.startswith(b"dex\n") and len(dex) >= 112
            and struct.unpack_from("<I", dex, 32)[0] == len(dex)
            and struct.unpack_from("<I", dex, 8)[0] == zlib.adler32(dex[12:]),
            "Invalid classes.dex")
    with zipfile.ZipFile(resources) as z:
        expected = ["AndroidManifest.xml", "assets/index.html", "resources.arsc"]
        icons = [n for n in z.namelist()
                 if n in ("res/mipmap-xxxhdpi-v4/ic_launcher.png", "res/mipmap-xxxhdpi/ic_launcher.png")]
        require(len(icons) == 1 and sorted(z.namelist()) == sorted(expected + icons),
                "Unexpected aapt2 entries or duplicates")
        parts = {name: z.read(name) for name in expected + icons}
    require(parts[icons[0]] == (MOBILE / "res/mipmap-xxxhdpi/ic_launcher.png").read_bytes(),
            "Launcher icon mismatch")
    require(parts["assets/index.html"] == (MOBILE / "assets/index.html").read_bytes(),
            "Packaged UI differs from the tested UI")
    parts["classes.dex"] = dex
    write_zip(output, parts)
    require(output.stat().st_size <= MAX_UNSIGNED, "APK too large for the private update channel")
    with zipfile.ZipFile(output) as z:
        require(z.namelist() == list(parts) and all(z.read(k) == v for k, v in parts.items()),
                "Invalid APK contents")
        require(z.getinfo("resources.arsc").compress_type == zipfile.ZIP_STORED,
                "resources.arsc must be uncompressed")


def verify_manifest(apk, aapt2):
    xml = ET.parse(MOBILE / "AndroidManifest.xml").getroot()
    version = xml.attrib[ANDROID + "versionName"]
    code = xml.attrib[ANDROID + "versionCode"]
    require(re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", version)
            and re.fullmatch(r"[1-9][0-9]*", code) and int(code) <= 2_100_000_000,
            "Invalid release version")
    report = subprocess.check_output([aapt2, "dump", "badging", apk], encoding="utf-8")
    package = next(line for line in report.splitlines() if line.startswith("package: "))
    fields = dict(re.findall(r"(?:^|\s)(name|versionCode|versionName)='([^']+)'", package))
    require(fields == {"name": "cn.gqlab.pulse", "versionName": version, "versionCode": code},
            f"Unexpected package or version: {fields!r}")
    require("sdkVersion:'26'" in report.splitlines() and "targetSdkVersion:'35'" in report.splitlines(),
            "Unexpected SDK levels")
    permissions = sorted(re.findall(r"^uses-permission[^:]*: name='([^']+)'", report, re.M))
    require(permissions == ["android.permission.INTERNET", "android.permission.REQUEST_INSTALL_PACKAGES"]
            and "application-debuggable" not in report, f"Unexpected Android privileges: {permissions!r}")
    print(f"Verified unsigned cn.gqlab.pulse {version} ({code}), {apk.stat().st_size} bytes")


if __name__ == "__main__":
    resources, dex_folder, output, aapt2 = map(Path, sys.argv[1:])
    assemble(resources, dex_folder, output)
    verify_manifest(output, aapt2)
