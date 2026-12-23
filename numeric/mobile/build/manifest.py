#!/usr/bin/env python3
"""Python 3.9+ fallback for this project's AndroidManifest.xml and launcher icon.

Only this manifest and one PNG are supported. See androidfw/ResourceTypes.h for
the binary layout. No Java compiler, DEX compiler or signer is embedded.

python3 manifest.py --out out/apk --icon icon.png --text out/src/AndroidManifest.xml
python3 manifest.py --out out/apk --icon icon.png --dex classes.dex \
    --assets assets --unsigned out/unsigned.apk
"""
import argparse
from pathlib import Path
from struct import pack, unpack_from
import xml.etree.ElementTree as ET
import zipfile
import zlib

PACKAGE = "cn.gqlab.pulse"
LABEL = "量化视窗"
ACTIVITY = ".MainActivity"
ANDROID = "http://schemas.android.com/apk/res/android"
THEME = 0x01030241
ICON = 0x7F010000
ICON_PATH = "res/mipmap-xxxhdpi/ic_launcher.png"
NONE = 0xFFFFFFFF
REFERENCE, STRING, INT, BOOL = 1, 3, 16, 18
# Stable public android.R.attr IDs, in ascending order.
ATTR = {
    "theme": 0x01010000,
    "label": 0x01010001,
    "icon": 0x01010002,
    "name": 0x01010003,
    "authorities": 0x01010018,
    "grantUriPermissions": 0x0101001B,
    "exported": 0x01010010,
    "minSdkVersion": 0x0101020C,
    "versionCode": 0x0101021B,
    "versionName": 0x0101021C,
    "targetSdkVersion": 0x01010270,
    "allowBackup": 0x01010280,
    "usesCleartextTraffic": 0x010104EC,
    "enableOnBackInvokedCallback": 0x0101066C,
}
REFS = {"@android:style/Theme.Material.Light.NoActionBar": THEME,
        "@mipmap/ic_launcher": ICON}


def manifest_tree(icon=False):
    ET.register_namespace("android", ANDROID)

    def tag(parent, element, **ka):
        attrs = {"{%s}%s" % (ANDROID, k): str(v) for k, v in ka.items()}
        return ET.SubElement(parent, element, attrs)

    root = ET.Element("manifest", {
        "package": PACKAGE,
        "{%s}versionCode" % ANDROID: "15",
        "{%s}versionName" % ANDROID: "1.0.14",
    })
    tag(root, "uses-sdk", minSdkVersion=26, targetSdkVersion=35)
    tag(root, "uses-permission", name="android.permission.INTERNET")
    tag(root, "uses-permission", name="android.permission.REQUEST_INSTALL_PACKAGES")
    app = tag(root, "application", label=LABEL, enableOnBackInvokedCallback="true", allowBackup="false",
              usesCleartextTraffic="false",
              theme="@android:style/Theme.Material.Light.NoActionBar")
    if icon:
        app.set("{%s}icon" % ANDROID, "@mipmap/ic_launcher")
    # Let Android handle orientation and recreation normally.
    activity = tag(app, "activity", name=ACTIVITY, exported="true")
    filt = tag(activity, "intent-filter")
    tag(filt, "action", name="android.intent.action.MAIN")
    tag(filt, "category", name="android.intent.category.LAUNCHER")
    tag(app, "provider", name=".ReleaseProvider", authorities=PACKAGE+".updates", exported="false", grantUriPermissions="true")
    return root


def u32(*values):
    return pack("<%dI" % len(values), *values)


def chunk(kind, header, body=b""):
    size = 8 + len(header)
    total = size + len(body)
    if total % 4:
        raise ValueError("Resource chunk alignment")
    return pack("<HHI", kind, size, total) + header + body


def string_pool(strings):
    data = bytearray()
    offsets = []
    for s in strings:
        raw = s.encode("utf-16le")
        units = len(raw) // 2
        if units >= 0x8000:
            raise ValueError("String too long")
        offsets.append(len(data))
        data += pack("<H", units) + raw + b"\0\0"
    data += b"\0" * (-len(data) % 4)
    return chunk(1, u32(len(strings), 0, 0, 28 + 4 * len(strings), 0),
                 u32(*offsets) + data)


def typed(kind, value):
    return pack("<HBBI", 8, 0, kind, value)


def binary_manifest(root):
    # The first strings correspond exactly to XML_RESOURCE_MAP IDs.
    used = {a.split("}")[-1] for node in root.iter() for a in node.attrib}
    ordered = sorted(used.intersection(ATTR), key=ATTR.get)
    indices = {s: i for i, s in enumerate(ordered)}

    def idx(s):
        return indices.setdefault(s, len(indices))

    def node(typ, data):
        return chunk(typ, u32(1, NONE), data)

    prefix, android = idx("android"), idx(ANDROID)

    def attr(k, v):
        key = k.split("}")[-1]
        ns = android if k.startswith("{") else NONE
        raw = NONE
        if key in ("theme", "icon"):
            value = typed(REFERENCE, REFS[v])
        elif key in ("minSdkVersion", "targetSdkVersion", "versionCode"):
            value = typed(INT, int(v))
        elif key in ("allowBackup", "grantUriPermissions", "usesCleartextTraffic", "exported", "enableOnBackInvokedCallback"):
            value = typed(BOOL, {"true": NONE, "false": 0}[v])
        else:
            raw = idx(v)
            value = typed(STRING, raw)
        return u32(ns, idx(key), raw) + value

    def walk(element):
        ref = u32(NONE, idx(element.tag))
        pairs = sorted(element.attrib.items(),
                       key=lambda kv: ATTR.get(kv[0].split("}")[-1], NONE))
        attrs = b"".join(attr(k, v) for k, v in pairs)
        ext = ref + pack("<6H", 20, 20, len(pairs), 0, 0, 0)
        return (node(0x102, ext + attrs)
                + b"".join(walk(child) for child in element)
                + node(0x103, ref))

    ns = u32(prefix, android)
    xml = node(0x100, ns) + walk(root) + node(0x101, ns)
    mapping = chunk(0x180, b"", u32(*(ATTR[n] for n in ordered)))
    return chunk(3, b"", string_pool(indices) + mapping + xml)


def icon_table():
    """One package, one mipmap type, one public entry for the launcher PNG."""
    types = string_pool(["mipmap"])
    keys = string_pool(["ic_launcher"])
    name = PACKAGE.encode("utf-16le").ljust(256, b"\0")
    package_header = u32(0x7F) + name + u32(288, 1, 288 + len(types), 1, 0)
    spec = chunk(0x202, pack("<BBHI", 1, 0, 0, 1), u32(0x40000100))
    # Stable 52-byte ResTable_config layout. Density is xxxhdpi (640 dpi).
    config = u32(52) + bytes(10) + pack("<H", 640) + bytes(36)
    entries_start = 20 + len(config) + 4
    header = pack("<BBHII", 1, 0, 0, 1, entries_start) + config
    entry = pack("<HHI", 8, 2, 0) + typed(STRING, 0)
    table_type = chunk(0x201, header, u32(0) + entry)
    package = chunk(0x200, package_header, types + keys + spec + table_type)
    return chunk(2, u32(1), string_pool([ICON_PATH]) + package)


def check_png(data):
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Expected PNG")
    pos, seen = 8, set()
    while pos + 12 <= len(data):
        n, name = unpack_from(">I4s", data, pos)
        end = pos + 8 + n
        if end + 4 > len(data) or zlib.crc32(data[pos+4:end]) != unpack_from(">I", data, end)[0]:
            raise ValueError("Invalid PNG chunk")
        if pos == 8:
            if name != b"IHDR" or n != 13:
                raise ValueError("Missing PNG header")
            width, height = unpack_from(">II", data, pos+8)
            if not 0 < width == height <= 4096:
                raise ValueError("Launcher icon must be a square PNG")
        seen.add(name)
        pos = end + 4
        if name == b"IEND":
            if pos == len(data) and b"IDAT" in seen:
                return
            break
    raise ValueError("Incomplete PNG")


def unsigned_apk(dest, entries):
    """Use a deterministic ZIP layout. All stored file data starts on 4-byte boundaries."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", allowZip64=False) as z:
        for name, data in entries.items():
            item = zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0))
            item.external_attr = 0o100644 << 16
            base = z.fp.tell() + 30 + len(name.encode("utf-8"))
            if base % 4:
                # Android's 0xd935 field stores a 2-byte alignment and optional padding.
                padding = -(base + 6) % 4
                item.extra = pack("<HHH", 0xD935, 2 + padding, 4) + bytes(padding)
            z.writestr(item, data, compress_type=zipfile.ZIP_STORED)
    with zipfile.ZipFile(dest) as z:
        if z.testzip() is not None:
            raise ValueError("ZIP CRC error")
        for item in z.infolist():
            offset = item.header_offset + 30 + len(item.filename.encode("utf-8")) + len(item.extra)
            if offset % 4:
                raise ValueError("Misaligned APK entry " + item.filename)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="Manifest and resource directory")
    parser.add_argument("--icon", type=Path, help="Square PNG, ideally 192 x 192")
    parser.add_argument("--text", type=Path, help="Also emit a plain source AndroidManifest.xml")
    parser.add_argument("--dex", type=Path, help="Compiled classes.dex for --unsigned")
    parser.add_argument("--assets", type=Path, help="Folder packaged under assets/ in --unsigned")
    parser.add_argument("--unsigned", type=Path, help="Create an unsigned, aligned APK")
    a = parser.parse_args()
    if bool(a.unsigned) != bool(a.dex) or (a.assets and not a.unsigned):
        parser.error("--unsigned requires --dex and vice versa. Assets require --unsigned.")
    if a.text and a.text.resolve() == (a.out / "AndroidManifest.xml").resolve():
        parser.error("--text must have a different path from the binary manifest")
    tree = manifest_tree(bool(a.icon))
    entries = {"AndroidManifest.xml": binary_manifest(tree)}
    if a.icon:
        png = a.icon.read_bytes()
        check_png(png)
        entries.update({"resources.arsc": icon_table(), ICON_PATH: png})
    for name, data in entries.items():
        path = a.out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    if a.text:
        a.text.parent.mkdir(parents=True, exist_ok=True)
        ET.indent(tree)
        ET.ElementTree(tree).write(a.text, encoding="utf-8", xml_declaration=True)
    if a.unsigned:
        dex = a.dex.read_bytes()
        if not dex.startswith(b"dex\n") or len(dex) < 112 or unpack_from("<I", dex, 32)[0] != len(dex):
            parser.error("Invalid classes.dex file or DEX length")
        entries["classes.dex"] = dex
        if a.assets:
            if not a.assets.is_dir():
                parser.error("--assets must be a directory")
            for path in sorted(a.assets.rglob("*")):
                if path.is_symlink():
                    parser.error("Asset symlinks are unsupported")
                if path.is_file():
                    entries["assets/" + path.relative_to(a.assets).as_posix()] = path.read_bytes()
        unsigned_apk(a.unsigned, entries)
    print("AXML bytes", len(entries["AndroidManifest.xml"]), "PNG", bool(a.icon),
          "unsigned APK", a.unsigned or "not requested")


if __name__ == "__main__":
    main()
