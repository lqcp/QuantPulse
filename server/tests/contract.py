"""Round-trip the ABI with real compiled workers and synthetic fault fixtures."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
from ctypes.util import find_library
import hashlib, json, os, shutil, sqlite3, subprocess, tempfile
ROOT=Path(__file__).resolve().parents[1]
TEST=ROOT/'tests'
ts=lambda hour: int(datetime(2026,12,23,hour,tzinfo=timezone(timedelta(hours=8))).timestamp())
sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
build=['g++','-std=c++17','-O0','-ffp-contract=off','-DQP_FIXTURE','-DHH_OFFLINE_TEST']+[
 '-I'+str(ROOT/x) for x in 'execution storage market strategy monitor risk'.split()]
libs=['-l:'+find_library(n) for n in ('json-c','sqlite3','crypto')]
assert __debug__
with tempfile.TemporaryDirectory() as d:
    d=Path(d)
    for slot,venue in [('rotation','demo'),('rotation','live'),('zhipu','live')]:
        single=slot=='zhipu'
        base=ROOT/'strategy'/slot
        package=d/(slot+venue)
        shutil.copytree(base,package)
        shutil.copyfile(ROOT/'risk'/(slot+'-config-live.json'),package/'config-live.json')
        exe=package/('worker-'+venue)
        host=d/'probe'
        flags=(['-DHH_CONTROL','-DHH_LIVE'] if venue=='live' else [])+(['-DQP_SINGLE'] if single else [])
        subprocess.run(build+flags+[str(TEST/'port_fixture.cpp'),'-o',str(host)]+libs,check=True)
        before=sha(host)
        def invoke(op='choose',bad=False):
            r=subprocess.run([host,package,str(ts(8 if single else 9)),op],capture_output=True,text=True,timeout=15,
                             env=dict(os.environ,CREDENTIALS_DIRECTORY='test-sentinel'))
            if bad:
                assert r.returncode==2 and r.stderr,(r.returncode,r.stdout,r.stderr)
                return
            assert not r.returncode,(r.stdout,r.stderr)
            return json.loads(r.stdout)
        # Reuse the actual worker source, with an isolated read-only market fixture.
        src=d/'fixture.cpp'
        src.write_text('#define main run_worker\n#include "worker.cpp"\n#undef main\n'
                       'int main(){MARKET_ROOT=std::filesystem::current_path().string();return run_worker();}\n')
        subprocess.run(build+flags+['-I'+str(package),str(src),'-o',str(exe)]+libs,check=True)
        assert invoke('hello')['subscriptions']==(1 if single else 236)
        t=ts(8 if single else 9)
        names=sorted(s for v in json.loads((base/'universe.json').read_text())['groups'].values() for s in v)
        db=sqlite3.connect(package/'market.db')
        db.executescript("CREATE TABLE ready(slot INTEGER PRIMARY KEY,symbols TEXT,completed INTEGER);"
                         "CREATE TABLE bars(symbol TEXT,t INTEGER,o REAL,n INTEGER,PRIMARY KEY(symbol,t)) WITHOUT ROWID;")
        db.execute("INSERT INTO ready VALUES(?,?,?)",(t,json.dumps(names),t+5))
        db.executemany('INSERT INTO bars VALUES(?,?,100,1)',[(s,t-1800) for s in names])
        db.executemany('INSERT INTO bars VALUES(?,?,?,1)',[('ZHIPUUSDT',t-86400,100),('ZHIPUUSDT',t-86400+1800,110)])
        db.commit()
        signal=invoke()['choice']
        assert signal['symbol']=='ZHIPUUSDT' and signal['side']==1,signal
        assert invoke('crash')['choice']==signal
        if not single and venue=='live':assert invoke('filter')['choice'] is None
        db.execute('DELETE FROM ready');db.commit();db.close()
        invoke(bad=True)
        # Replace only the strategy. The host file must remain byte-identical.
        text=(TEST/'example_worker.py').read_text()
        exe.write_text(text);exe.chmod(0o755)
        assert invoke()['choice']['side']==-1
        for injection in ['result["symbol"]="BTCUSDT"','result["market"]="US"','result["side"]=2',
                          'result["quantity"]=10','res["slot"]-=1800','res["id"]+=1',
                          'res["engine"]="wrong"','res["abi"]=2','res["venue"]="wrong"',
                          'res["version"]="stale"','res["ok"]=False','result["side"]=True']:
            exe.write_text(text.replace('    res["result"] = result',
                '    if req["op"]=="choose": '+injection+'\n    res["result"] = result'))
            invoke(bad=True)
        exe.chmod(0o777)
        invoke(bad=True)
        assert before==sha(host)
        print('PASS',slot,venue,'market snapshot, crash + recovery, replacement, wrong packet rejection, permissions',flush=True)
