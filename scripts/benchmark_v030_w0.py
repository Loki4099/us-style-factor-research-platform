"""W0 offline measurements. Reads fixed published files; writes reports only."""
import argparse, ast, ctypes, gc, hashlib, json, os, platform, sys, time
from datetime import datetime, date, UTC
from pathlib import Path
from types import SimpleNamespace
import pandas as pd
import pyarrow.parquet as pq
ROOT=Path(__file__).resolve().parents[1]
DATA=Path("C:/ProgramData/MigratoryBird/v030")
OUT=ROOT/"reports/v0.30/p1/w0"
class PM(ctypes.Structure):
    _fields_=[("cb",ctypes.c_ulong),("PageFaultCount",ctypes.c_ulong)]+[(x,ctypes.c_size_t) for x in ["PeakWorkingSetSize","WorkingSetSize","QuotaPeakPagedPoolUsage","QuotaPagedPoolUsage","QuotaPeakNonPagedPoolUsage","QuotaNonPagedPoolUsage","PagefileUsage","PeakPagefileUsage"]]
def mem():
    m=PM();m.cb=ctypes.sizeof(m)
    handle=ctypes.windll.kernel32.GetCurrentProcess
    handle.restype=ctypes.c_void_p
    fn=ctypes.windll.psapi.GetProcessMemoryInfo
    fn.argtypes=[ctypes.c_void_p,ctypes.POINTER(PM),ctypes.c_ulong]
    if not fn(handle(),ctypes.byref(m),m.cb): return {}
    return {k:getattr(m,k) for k in ["PeakWorkingSetSize","WorkingSetSize","PeakPagefileUsage"]}
def measure(label, fn):
    t=time.perf_counter(); result=fn(); elapsed=time.perf_counter()-t
    report["measurements"].append(dict(stage=label,seconds=elapsed,memory=mem()))
    save();print(label,round(elapsed,4),flush=True)
    return result
def save():
    OUT.mkdir(parents=True,exist_ok=True)
    (OUT/(args.mode+".json")).write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding="utf-8")
def pure_functions():
    p=ROOT/"scripts/refresh_v024_production_asset_pool.py"
    module=ast.parse(p.read_text(encoding="utf-8"))
    nodes=[ast.ImportFrom(module="__future__",names=[ast.alias(name="annotations")],level=0)]
    nodes += [n for n in module.body if isinstance(n,ast.FunctionDef) and n.name in {"_incremental_start","_same_market_facts"}]
    scope={"pd":pd,"date":date}
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes,type_ignores=[])),str(p),"exec"),scope)
    report["function_source_sha256"]=hashlib.sha256(p.read_bytes()).hexdigest()
    return scope
def maintenance():
    choices=[]
    for p in (DATA/"asset-data/production-current/us_stock_sp500/manifests").glob("*.json"):
        d=json.loads(p.read_bytes())
        if d["dataset_key"]=="market_daily_bar": choices.append((d["coverage_end"],d["row_count"],p,d))
    _,_,p,d=max(choices,key=lambda x:(x[0],x[1],str(x[2])))
    paths=[p.parent.parent/"objects"/x["relative_object_path"] for x in d["partitions"]]
    assert all(f.is_file() for f in paths)
    report["input"]={"manifest":str(p),"sha256":hashlib.sha256(p.read_bytes()).hexdigest(),"rows":d["row_count"],"partitions":len(paths),"bytes":sum(x.stat().st_size for x in paths),"start":d["coverage_start"],"end":d["coverage_end"]}
    frame=measure("read_full_parent",lambda:pd.concat([pq.ParquetFile(f).read().to_pandas() for f in paths],ignore_index=True))
    frame["session_date"]=pd.to_datetime(frame.session_date)
    frame=frame.set_index(["listing_sid","session_date"]).sort_index()
    scope=pure_functions(); subjects=frame.index.get_level_values("listing_sid").unique()
    plan=SimpleNamespace(acquisition_start=frame.index.get_level_values("session_date").min().date(),asset_history_sessions=sorted(set(frame.index.get_level_values("session_date").date)))
    measure("incremental_start_all_subjects",lambda:[scope["_incremental_start"](plan,subject=SimpleNamespace(listing_sid=s,listing_valid_from=plan.acquisition_start),parent_frame=frame,overlap_sessions=10) for s in subjects])
    report["subjects"]=len(subjects)
    for tag,other in [("unchanged",frame.copy()),("append_proxy",frame.iloc[:-1].copy()),("revision_proxy",frame.copy())]:
        if tag=="revision_proxy": other.iloc[0,other.columns.get_loc("close_adj")]*=1.001
        result=measure("compare_"+tag,lambda:scope["_same_market_facts"](frame,other))
        report.setdefault("comparisons",{})[tag]=result
    # Actual same-history append helper, with held-out last row: no invented market fact.
    from style_rotation.data.market_history import extend_listing_history
    sid=max(subjects,key=lambda s:len(frame.loc[s]))
    whole=frame.loc[[sid]].reset_index();old=whole.iloc[:-1].copy();fresh=whole.iloc[-11:].copy()
    for i in range(2):
        joined=measure("extend_one_listing_"+str(i),lambda:extend_listing_history(old,fresh))
        report["history_sample"]={"listing":str(sid),"rows":len(whole),"start":str(whole.session_date.min()),"end":str(whole.session_date.max()),"max_close_adj_diff":float((joined.close_adj.to_numpy()-whole.close_adj.to_numpy()).max())}
    report["scope"]="local pure-function measurements, no provider, quality admission or SQL publication; append_proxy compares held-out final row"
def artifact():
    key=args.product
    hashes={"sp500_mom12_7_raw_defense":"9380de9493459ae99781ef132a37ee9556fd7273ca708b01e2b85ee3fec7bb6a","cn_etf_industry_m_ew3_k1_base":"809880ce0edb0a3e80516eb3b3320991e5ed8c4a18af629a99a222429895f335"}
    p=DATA/"rolling-backtests"/(hashes[key]+".json")
    report["input"]={"product":key,"path":str(p),"bytes":p.stat().st_size,"hash":hashes[key]}
    for i in range(2):
        payload=measure("read_"+str(i),p.read_bytes)
        digest=measure("hash_"+str(i),lambda:hashlib.sha256(payload).hexdigest());assert digest==hashes[key]
        doc=measure("decode_"+str(i),lambda:json.loads(payload)); del payload
        assert doc["product_key"]==key
        report["fixed_input"]={k:doc[k] for k in ("start","end","product_version_id","input_fingerprint","compiled_input_fingerprint")}
        if i==0:
            report["configuration"]=doc["paths"][0]["configuration"]
            ev=doc["paths"][0]["provenance"]
            packed=measure("one_provenance_encode",lambda:json.dumps(ev,ensure_ascii=False,allow_nan=False,default=str).encode())
            report["provenance_bytes"]=len(packed)
            measure("one_provenance_decode",lambda:json.loads(packed));del packed
            report["common_provenance_equal"]=ev==doc["paths"][1]["provenance"]
            from style_rotation.core.canonical import sha256_hexdigest
            report["provenance_canonical_hash"]=measure("provenance_canonical_hash",lambda:sha256_hexdigest(ev))
            del ev
        del doc;gc.collect()
    report["scope"]="existing artifact read/hash/JSON and canonical identity probe only; OS cache not flushed; not complete experiment"
parser=argparse.ArgumentParser();parser.add_argument("mode",choices=["maintenance","artifact"]);parser.add_argument("--product",default="sp500_mom12_7_raw_defense");args=parser.parse_args()
report={"started_at":datetime.now(UTC).isoformat(),"python":sys.version,"platform":platform.platform(),"logical_cpu":os.cpu_count(),"measurements":[],"mode":args.mode,"mutates_business_data":False,"os_cache_flushed":False}
try:
    maintenance() if args.mode=="maintenance" else artifact()
    report["status"]="completed"
except Exception as e:
    report["status"]="failed";report["error"]=type(e).__name__+":"+str(e);raise
finally:
    report["finished_at"]=datetime.now(UTC).isoformat();save()
