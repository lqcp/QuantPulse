"""Build a QuantPulse Android web asset. Does not modify or sign any APK."""
from pathlib import Path
import sys, zipfile
BASE=Path(__file__).resolve().parent
def integrate(src):
    if 'const bnbHedge=' in src: raise ValueError("BNB card already integrated")
    def patch(before,after):
        nonlocal src
        if src.count(before)!=1: raise ValueError("App version changed: "+before[:65])
        src=src.replace(before,after)
    patch("function plaza(){return backtestView.card()}",(BASE/"plaza.js").read_text()+"\nfunction plaza(){return backtestView.card()}")
    src=src.replace("</style>","\n"+(BASE/"plaza.css").read_text()+"\n</style>",1)
    patch("function click(a){","function click(a){\n if(a==='bnHedge'&&page===2)return bnbHedge.detail();")
    patch("if(!rows.length)return '<div class=\"plBlank\">","const bnb=bnbHedge.entry(u,term,star('bnb_fee_hedge'));\n  if(!rows.length&&bnb)return bnb;\n  if(!rows.length)return '<div class=\"plBlank\">")
    patch("return rows.map(x=>strip(...x)).join('')+","return bnb+rows.map(x=>strip(...x)).join('')+")
    patch("if(type==='plFav'&&keys.includes(val)){","if(type==='plFav'&&(val==='bnb_fee_hedge'||keys.includes(val))){")
    patch("if(!canTune())return head+empty('strat','回测数据待同步'", "if(!canTune())return head+bnbHedge.entry(u,'','')+empty('strat','回测数据待同步'")
    patch("return sample?'<div class=\"infobox\">离线演示", "return sample?bnbHedge.entry({list:'all'},'','')+'<div class=\"infobox\">离线演示")
    if not all(s in src for s in ('function entries()', 'bnbHedge.detail()', 'BNB 手续费对冲策略','<style>', '#qp-bnb{','function replay11(')):
        raise ValueError("integration failed")
    return src
if __name__=='__main__':
    f=Path(sys.argv[1])
    if f.suffix=='.apk':
        with zipfile.ZipFile(f) as z: src=z.read('assets/index.html').decode()
    else: src=f.read_text(encoding='utf-8')
    dst=BASE/"android/assets/index.html"
    dst.parent.mkdir(parents=True,exist_ok=True)
    out=integrate(src)
    dst.write_text(out,encoding="utf-8")
    print("Android UI",len(out),"chars",out.count('const bnbHedge='),"calculator")

