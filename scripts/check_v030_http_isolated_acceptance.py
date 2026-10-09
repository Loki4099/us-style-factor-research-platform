import json,time
from pathlib import Path
from sqlalchemy import event
from sqlalchemy.engine import Engine
from fastapi.testclient import TestClient
from style_rotation.runtime.application import compose_candidate
@event.listens_for(Engine,"connect")
def readonly(conn,record):
    with conn.cursor() as c:c.execute("SET default_transaction_read_only=on")
    conn.commit()
app=compose_candidate(acquire_runtime_lease=False,auto_update=False,unified_inputs=True)
rows=[]
with TestClient(app) as client:
    for i in range(4):
        for path in ["/api/v2/data-freshness","/api/v2/current/products","/api/v2/current/products/sp500_realvol60_resi30_static_defense","/api/v2/products/sp500_realvol60_resi30_static_defense/rolling-backtest"]:
            t=time.perf_counter();r=client.get(path);rows.append(dict(iteration=i,path=path,seconds=time.perf_counter()-t,status=r.status_code,bytes=len(r.content)))
            Path("reports/v0.30/p1/round3-acceptance/http-isolated.json").write_text(json.dumps(dict(in_process_asgi=True,real_socket_transport=False,auto_update=False,database_readonly=True,rows=rows),indent=2))
print(json.dumps(rows[-4:]))
