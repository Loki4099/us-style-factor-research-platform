"""Bounded W0 read-only deployed-input probe. Never starts updater or publishes heads."""
import ctypes
import argparse, functools, hashlib, importlib, json, os, sys, threading, time, traceback
from datetime import datetime,UTC,date
from pathlib import Path
from sqlalchemy import event,text
from sqlalchemy.engine import Engine
ROOT=Path(__file__).resolve().parents[1]; OUT=ROOT/"reports/v0.30/p1/w7"
sys.path.insert(0,str(ROOT/"scripts"))
# Keep DB read-only even if a missing persistent cache would normally be published.
@event.listens_for(Engine,"connect")
def readonly(connection,record):
    with connection.cursor() as c:c.execute("SET default_transaction_read_only=on")
stats={}; lock=threading.RLock();start=time.perf_counter();active=[];sql={"calls":0,"seconds":0};phase="imports"
def save():
    with lock:
        report["memory"]=memory() if "memory" in globals() else {}
        report.update(elapsed_seconds=time.perf_counter()-start,phase=phase,measurements=dict(stats),sql=dict(sql),active=list(active))
        tmp=out.with_suffix(".tmp");tmp.write_text(json.dumps(report,ensure_ascii=False,default=str,indent=2),encoding="utf-8");tmp.replace(out)
def wrap(module,owner,name,label):
    obj=getattr(importlib.import_module(module),owner) if owner else importlib.import_module(module)
    old=getattr(obj,name)
    @functools.wraps(old)
    def measured(*a,**kw):
        t=time.perf_counter()
        with lock:active.append(label)
        try:return old(*a,**kw)
        finally:
            with lock:
                s=stats.setdefault(label,{"calls":0,"inclusive_seconds":0});s["calls"]+=1;s["inclusive_seconds"]+=time.perf_counter()-t
                active.remove(label)
    setattr(obj,name,measured)
@event.listens_for(Engine,"before_cursor_execute")
def before(conn,cursor,statement,parameters,context,many):context._w0_start=time.perf_counter()
@event.listens_for(Engine,"after_cursor_execute")
def after(conn,cursor,statement,parameters,context,many):
    with lock:sql["calls"]+=1;sql["seconds"]+=time.perf_counter()-context._w0_start
parser=argparse.ArgumentParser();parser.add_argument("--product",required=True);parser.add_argument("--seconds",type=int,default=300);parser.add_argument("--short",action="store_true");parser.add_argument("--repeat",type=int,default=1);parser.add_argument("--swap-model",action="store_true");args=parser.parse_args()
OUT.mkdir(parents=True,exist_ok=True);out=OUT/("diagnostic-"+args.product+("-short" if args.short else "-full")+("-swap" if args.swap_model else "")+".json")
report={"started_at":datetime.now(UTC).isoformat(),"product":args.product,"database_read_only":True,"auto_update":False,"sql_time_is_inclusive":True,"function_times_overlap":True,"cold_application_cache":True,"persistent_caches_preserved":True,"os_cache_flushed":False,"timeout_seconds":args.seconds,"status":"running","pid":os.getpid()}
class PM(ctypes.Structure):
    _fields_=[("cb",ctypes.c_ulong),("PageFaultCount",ctypes.c_ulong)]+[(x,ctypes.c_size_t) for x in ["PeakWorkingSetSize","WorkingSetSize","QuotaPeakPagedPoolUsage","QuotaPagedPoolUsage","QuotaPeakNonPagedPoolUsage","QuotaNonPagedPoolUsage","PagefileUsage","PeakPagefileUsage"]]
def memory():
    m=PM();m.cb=ctypes.sizeof(m);h=ctypes.windll.kernel32.GetCurrentProcess;h.restype=ctypes.c_void_p
    f=ctypes.windll.psapi.GetProcessMemoryInfo;f.argtypes=[ctypes.c_void_p,ctypes.POINTER(PM),ctypes.c_ulong]
    f(h(),ctypes.byref(m),m.cb)
    return {k:getattr(m,k) for k in ["PeakWorkingSetSize","WorkingSetSize","PeakPagefileUsage"]}
main_id=threading.get_ident()
def watch():
    while True:
        time.sleep(10)
        if time.perf_counter()-start>=args.seconds:
            report["status"]="timeout";report["main_stack"]=traceback.format_stack(sys._current_frames()[main_id])[-16:];save();print("bounded_timeout",phase,flush=True);os._exit(2)
        report["sampled_main_stack"]=traceback.format_stack(sys._current_frames()[main_id])[-12:]
        report["thread_stacks"]={str(k):traceback.format_stack(v)[-20:] for k,v in sys._current_frames().items()}
        save()
threading.Thread(target=watch,daemon=True).start()
try:
    for mod,owner,name,label in [
      ("experiment.factor_session",None,"dependency_coverage","dependency_coverage"),
      ("experiment.framework_snapshot",None,"build_framework_snapshot","build_snapshot"),
      ("experiment.framework_snapshot",None,"resolve_snapshot_window","resolve_window"),
      ("experiment.unified_eligibility",None,"resolve_investment_eligibility","resolve_eligibility"),
      ("experiment.run_context","ResolvedRunContext","identity_document","context_identity"),
      ("experiment.run_context","RunContextService","_load_required_inputs_uncached","load_inputs_uncached"),
      ("data.unified","UnifiedAssetData","iter_security_frames","iter_frames_generator_creation"),
      ("data.market_history",None,"extend_listing_history","extend_history"),
      ("experiment.unified_eligibility",None,"replay_investment_eligibility","replay_eligibility"),
      ("factor.materialization","FactorMaterializationService","materialize","factor_materialize"),
      ("factor.data_access","CatalogFactorDataService","materialize","owned_factor_materialize"),
      ("experiment.framework_runtime",None,"prepare_framework_execution","prepare_framework"),
      ("experiment.framework_runtime",None,"run_aligned_supervised_model","supervised_model"),
      ("experiment.factor_execution",None,"run_aligned_supervised_model","owned_supervised_model"),
      ("experiment.framework_runtime",None,"run_investment_target_plan","simulate"),
      ("experiment.framework_runtime",None,"build_framework_targets","targets")]:
        wrap("style_rotation."+mod,owner,name,label)
    from style_rotation.runtime.application import compose_candidate
    from style_rotation.experiment.framework_session import FrameworkDraft,FrameworkSubmit
    from style_rotation.data.consumer_channels import canonical_selection
    from style_rotation.core.canonical import sha256_hexdigest
    from uuid import uuid4
    fixed_end=date(2026,9,30) if args.product.startswith("cn_") else date(2026,10,1)
    phase="compose"; app=compose_candidate(acquire_runtime_lease=False,auto_update=False,unified_inputs=True)
    sessions=app.state.framework_sessions
    binding=app.state.product_recommendations._binding(args.product)
    report["product_version_id"]=str(binding.product_version_id);report["configuration_hash"]=sha256_hexdigest(binding.configuration)
    from style_rotation.product.run_revision import candidate_inputs
    envelope=candidate_inputs(app.state.runtime_engine,unified=True,configuration=binding.configuration)
    report["input_envelope_hash"]=sha256_hexdigest(envelope)
    draft=FrameworkDraft(selection=canonical_selection(binding.configuration["framework_selection"]),maximum_signal_age_days=binding.configuration.get("maximum_signal_age_days",10),**({"start":(date(2025,10,9) if args.product.startswith("cn_") else date(2025,10,1)),"end":fixed_end} if args.short else {"end":fixed_end}))
    if args.swap_model:
        import copy
        selected=copy.deepcopy(binding.configuration["framework_selection"])
        branch=next(b for b in selected["branches"] if b["framework"]=="cross_sectional")
        branch["signals"]["model"].update(family_key="ridge_cross_sectional_regression",target_key="forward_rank_h5",training_preset_key="expanding_daily_ridge_alpha1_standardized_v2",parameter_preset_key=None)
        draft=FrameworkDraft(selection=canonical_selection(selected),maximum_signal_age_days=draft.maximum_signal_age_days,start=draft.start,end=draft.end)
        report["model_variant"]="same assets and factors; ridge forward_rank_h5, expanding_daily_ridge_alpha1_standardized_v2"
    actor="w7-readonly-benchmark"
    for iteration in range(args.repeat):
        phase="compile";t=time.perf_counter();compiled=sessions.compile(draft,actor=actor)
        report["compile_seconds"]=time.perf_counter()-t;report["compiled"]=compiled.model_dump(mode="json");save();print("compiled",report["compile_seconds"],flush=True)
        phase="execute";t=time.perf_counter();task=sessions.submit(FrameworkSubmit(compiled_id=compiled.compiled_id,submission_key=uuid4()),actor=actor)
        while task.status in {"queued","running"}:
            time.sleep(.5);task=sessions.get(task.task_id,actor=actor);phase="execute:"+str(task.stage)
        report["execute_seconds"]=time.perf_counter()-t;report["task"]=task.model_dump(mode="json")
        report["details"]=sessions.task_detail(task.task_id,actor=actor).model_dump(mode="json")
        if task.status=="completed":
            report["result"]=sessions.result(task.task_id,actor=actor).model_dump(mode="json")
        report["status"]=task.status;report.setdefault("runs",[]).append({k:report.get(k) for k in ("compile_seconds","execute_seconds","compiled","task","details","result")});save();print(report["status"],flush=True)
        sessions.release(task.task_id,actor=actor)

except Exception as e:
    report["status"]="failed";report["error_type"]=type(e).__name__;report["error_code"]=str(e).split("[SQL:")[0][:500];report["stack"]=traceback.format_tb(e.__traceback__)[-10:];save();print("failed",type(e).__name__,flush=True)
finally:
    report["finished_at"]=datetime.now(UTC).isoformat();save()
# Process exit only closes this benchmark's executor; all durable DB operations were read-only.
os._exit(0 if report["status"]=="completed" else 1)
