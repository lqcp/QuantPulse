"""Generate the release web asset or verify it without modifying the source."""
import argparse
import sys
from pathlib import Path
from xml.etree import ElementTree
root=Path(__file__).resolve().parents[1]
mobile=root/'numeric/mobile'
sys.path.insert(0,str(root/'server'/'strategy'/'bnb_fee_hedge'))
from integrate import integrate
p=argparse.ArgumentParser()
p.add_argument('--write',action='store_true')
args=p.parse_args()
version=ElementTree.parse(mobile/'AndroidManifest.xml').getroot().attrib['{http://schemas.android.com/apk/res/android}versionName']
base=(root/'release15/base-1.0.13.html').read_text(encoding='utf-8')
html=integrate(base).replace('1.0.13',version)
path=mobile/'assets/index.html'
if args.write:
    path.write_text(html,encoding='utf-8')
if path.read_text(encoding='utf-8')!=html:
    raise SystemExit('The Android UI differs from the strategy source. Run python3 -B release15/render.py --write and review the diff.')
print('Verified Android UI',version)
