from contextlib import contextmanager
from types import SimpleNamespace
from threading import Event
from unittest.mock import Mock
import pytest
from style_rotation.runtime.maintenance_receipt import MaintenanceReceipts

READY=dict(state="ready",fence=1)


def test_unchanged_scan_reuses_but_real_change_or_external_publication_does_not():
    r=MaintenanceReceipts();audit=Mock(return_value=True)
    assert not r.reusable("us","one",READY,audit)
    r.remember("us","one","one",READY)
    assert r.reusable("us","one",READY,audit)
    audit.assert_not_called()
    assert not r.reusable("us","two",READY,audit)
    assert not r.reusable("us","one",dict(state="publishing",fence=1),audit)
    assert not r.reusable("us","one",dict(state="ready",fence=2),audit)
    assert not MaintenanceReceipts().reusable("us","one",READY,audit)


@pytest.mark.parametrize("after,state",[("two",READY),("one",dict(state="retry",fence=1))])
def test_incomplete_or_changed_publication_cannot_be_remembered(after,state):
    r=MaintenanceReceipts();r.remember("us","one",after,state)
    assert not r.reusable("us",after,READY,lambda:True)


def test_periodic_audit_does_not_close_gate_and_failure_invalidates_receipt():
    clock=[0];r=MaintenanceReceipts(clock=lambda:clock[0]);audit=Mock(return_value=True)
    r.remember("us","one","one",READY)
    clock[0]=301
    assert r.reusable("us","one",READY,audit) and audit.call_count==1
    clock[0]=602;audit.side_effect=FileNotFoundError("fixture")
    assert not r.reusable("us","one",READY,audit)
    assert "us" not in r.values


def test_pipeline_noop_does_not_open_another_publication(monkeypatch):
    import style_rotation.runtime.maintenance_receipt as module
    from style_rotation.runtime.pipeline_worker import PipelineWorker
    token=["one"];state=dict(READY);published=[]
    monkeypatch.setattr(module,"input_token",lambda *args:token[0])
    monkeypatch.setattr(module,"publication_state",lambda *args:dict(state))
    monkeypatch.setattr("style_rotation.product.run_revision.candidate_inputs",lambda *args,**kwargs:{})
    @contextmanager
    def publish(*args):
        state["fence"]+=1;state["state"]="publishing";published.append(1)
        yield {}
        state["state"]="ready"
    monkeypatch.setattr("style_rotation.data.publication_readiness.publication",publish)
    w=object.__new__(PipelineWorker);w.engine=None;w.stop=Event()
    w.pools=SimpleNamespace(resolve=lambda **kwargs:SimpleNamespace(asset_states=()))
    w._maintain_lane=Mock(side_effect=lambda *args,**kwargs:token[0])
    w.audit_lane_projections=Mock(return_value=True)
    for _ in range(2):w.cycle(lanes=["us_stock_sp500"],acquire=False,recommendations=False,backtests=False)
    assert len(published)==1 and w._maintain_lane.call_count==1
    token[0]="changed"
    w.cycle(lanes=["us_stock_sp500"],acquire=False,recommendations=False,backtests=False)
    assert len(published)==2 and w._maintain_lane.call_count==2
