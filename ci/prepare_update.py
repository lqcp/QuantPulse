"""Prepare a reviewed web-only release locally. Never commit, sign or publish here."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
MOBILE = ROOT / "numeric/mobile"
MANIFEST = MOBILE / "AndroidManifest.xml"
UI = MOBILE / "assets/index.html"
MARKER = ROOT / "ci/android-release.json"
ANDROID = "{http://schemas.android.com/apk/res/android}"


def prepare(version_code, notes):
    manifest = MANIFEST.read_text(encoding="utf-8")
    attrs = ET.fromstring(manifest).attrib
    old_code = int(attrs[ANDROID + "versionCode"])
    old_name = attrs[ANDROID + "versionName"]
    if (attrs["package"] != "cn.gqlab.pulse" or old_name != f"1.0.{old_code-1}"
            or not 15 < version_code < 1_000_000 or version_code != old_code + 1):
        raise ValueError("Use the next consecutive Android version code")
    notes = notes.strip()
    if not notes or len(notes.encode("utf-16-le")) > 800:
        raise ValueError("Use 1 to 400 UTF-16 code units of release notes")
    version = f"1.0.{version_code-1}"
    new = manifest
    for key, old, value in (("versionCode", old_code, version_code), ("versionName", old_name, version)):
        old_attr = f'android:{key}="{old}"'
        if new.count(old_attr) != 1:
            raise ValueError("Unexpected manifest structure")
        new = new.replace(old_attr, f'android:{key}="{value}"')
    previous = {p: p.read_bytes() if p.exists() else None for p in (MANIFEST, UI, MARKER)}
    try:
        MANIFEST.write_text(new, encoding="utf-8")
        subprocess.run([sys.executable, "-B", "release15/render.py", "--write"], cwd=ROOT, check=True)
        data = {"versionCode": version_code, "versionName": version, "notes": notes,
                "uiSha256": sha256(UI.read_bytes()).hexdigest()}
        MARKER.write_text(json.dumps(data, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    except BaseException:
        for path, data in previous.items():
            if data is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(data)
        raise
    print("Prepared", version, "locally. Review the manifest, UI and release marker together.")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--code", required=True, type=int)
    cli.add_argument("--notes", required=True)
    args = cli.parse_args()
    prepare(args.code, args.notes)
