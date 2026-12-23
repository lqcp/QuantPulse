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


def validate_binary(data, version, code):
    """Decode the typed AXML fields instead of depending on human-facing SDK labels."""
    def uint(at):
        return struct.unpack_from("<I", data, at)[0]
    def pool_string(at, utf8):
        def length(offset, unit):
            v = int.from_bytes(data[offset:offset+unit], "little")
            flag = 1 << (8 * unit - 1)
            offset += unit
            if v & flag:
                v = (v - flag) * (2 * flag) + int.from_bytes(data[offset:offset+unit], "little")
                offset += unit
            return v, offset
        if utf8:
            _, at = length(at, 1)
        count, at = length(at, 1 if utf8 else 2)
        return (data[at:at+count].decode() if utf8 else
                data[at:at+2*count].decode("utf-16-le"))
    require(struct.unpack_from("<HHI", data) == (3, 8, len(data)), "Invalid binary XML")
    pos, strings, tags, permissions = 8, [], {}, []
    while pos < len(data):
        kind, head, size = struct.unpack_from("<HHI", data, pos)
        require(8 <= head <= size <= len(data)-pos, "Bad AXML chunk")
        if kind == 1:
            start = pos + uint(pos+20)
            utf8 = bool(uint(pos+16) & 256)
            strings = [pool_string(start + uint(pos+head+4*i), utf8)
                       for i in range(uint(pos+8))]
        if kind == 0x102:
            elem = pos + head
            name = strings[uint(elem+4)]
            start, width, count = struct.unpack_from("<HHH", data, elem+8)
            attrs = {}
            for i in range(count):
                a = elem + start + width*i
                value = uint(a+16)
                attrs[strings[uint(a+4)]] = strings[value] if data[a+15] == 3 else value
            if name.startswith("uses-permission"):
                permissions.append(attrs["name"])
            tags[name] = attrs
        pos += size
    manifest, sdk, app = tags["manifest"], tags["uses-sdk"], tags["application"]
    require((manifest["package"], manifest["versionCode"], manifest["versionName"]) ==
            ("cn.gqlab.pulse", code, version), "Manifest mismatch")
    require((sdk["minSdkVersion"],sdk["targetSdkVersion"]) == (26,35), "Unexpected SDK levels")
    require(sorted(permissions)==["android.permission.INTERNET","android.permission.REQUEST_INSTALL_PACKAGES"]
            and not app.get("debuggable") and not app["allowBackup"] and not app["usesCleartextTraffic"]
            and not tags["provider"]["exported"], "Unexpected Android privileges")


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
    with zipfile.ZipFile(apk) as z:
        validate_binary(z.read("AndroidManifest.xml"), version, int(code))
    print(f"Verified unsigned cn.gqlab.pulse {version} ({code}), {apk.stat().st_size} bytes")


if __name__ == "__main__":
    resources, dex_folder, output, aapt2 = map(Path, sys.argv[1:])
    assemble(resources, dex_folder, output)
    verify_manifest(output, aapt2)
