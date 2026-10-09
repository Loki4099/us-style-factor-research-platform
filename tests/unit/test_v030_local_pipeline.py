import subprocess
from unittest.mock import Mock

import pytest

from style_rotation.runtime.local_pipeline import LocalPipeline


def test_application_owns_single_hidden_python_worker(tmp_path, monkeypatch):
    process = Mock(pid=123, poll=Mock(return_value=None))
    spawn = Mock(return_value=process)
    terminate = Mock()
    monkeypatch.setattr(subprocess, "Popen", spawn)
    monkeypatch.setattr(subprocess, "run", terminate)
    owner = LocalPipeline(tmp_path, tmp_path / "output")
    owner.start()
    command = spawn.call_args.args[0]
    assert command[-1].endswith("run_v030_pipeline.py")
    assert "powershell" not in " ".join(command).lower()
    assert "database_url" not in " ".join(command)
    with pytest.raises(RuntimeError, match="already_started"):
        owner.start()
    log = owner.log
    owner.close()
    assert log.closed
    process.wait.assert_called_once()
    owner.close()
    spawn.assert_called_once()


def test_failed_spawn_closes_log(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "Popen", Mock(side_effect=OSError("failed")))
    owner = LocalPipeline(tmp_path, tmp_path / "output")
    with pytest.raises(OSError):
        owner.start()
    assert owner.log is None


def test_lake_transport_does_not_open_console(monkeypatch):
    import os

    from style_rotation.data.ingestion.lake import DockerVolumeBlobStore

    run = Mock(return_value=Mock(returncode=0, stdout=b"ok"))
    monkeypatch.setattr(subprocess, "run", run)
    assert DockerVolumeBlobStore._docker(["version"]) == b"ok"
    expected = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    assert run.call_args.kwargs["creationflags"] == expected


def test_supervisor_restarts_exited_worker_without_user_action(tmp_path, monkeypatch):
    from io import BytesIO

    dead = Mock(poll=Mock(return_value=1))
    healthy = Mock(poll=Mock(return_value=None))
    spawn = Mock(return_value=healthy)
    monkeypatch.setattr(subprocess, "Popen", spawn)
    owner = LocalPipeline(tmp_path, tmp_path / "output")
    owner.process = dead
    owner.log = BytesIO()
    owner.stopped = Mock(wait=Mock(side_effect=[False, False, False, True]))
    owner._supervise()
    dead.wait.assert_called_once()
    spawn.assert_called_once()
    assert owner.process is healthy
    assert b"worker_supervisor_restarted" in owner.log.getvalue()


def test_shutdown_during_restart_delay_does_not_spawn(tmp_path, monkeypatch):
    from io import BytesIO

    spawn = Mock()
    monkeypatch.setattr(subprocess, "Popen", spawn)
    owner = LocalPipeline(tmp_path, tmp_path / "output")
    owner.process = Mock(poll=Mock(return_value=1))
    owner.log = BytesIO()
    owner.stopped = Mock(wait=Mock(side_effect=[False, True]))
    owner._supervise()
    spawn.assert_not_called()
