import json
from unittest.mock import Mock

from style_rotation.runtime import application


def test_normal_entry_uses_candidate_when_development_binding_is_active(tmp_path, monkeypatch):
    (tmp_path / "deployment").mkdir()
    path = tmp_path / "deployment/active-runtime.json"
    path.write_text(json.dumps({"development_runtime": "v0.30"}))
    candidate, formal = Mock(), Mock()
    monkeypatch.setattr(application, "ROOT", tmp_path)
    monkeypatch.setattr(application, "compose_candidate", candidate)
    monkeypatch.setattr(application, "_compose", formal)
    assert application.compose_active() is candidate.return_value
    candidate.assert_called_once_with()
    formal.assert_not_called()


def test_legacy_binding_stays_formal_without_development_marker(tmp_path, monkeypatch):
    (tmp_path / "deployment").mkdir()
    (tmp_path / "deployment/active-runtime.json").write_text("{}")
    formal = Mock()
    monkeypatch.setattr(application, "ROOT", tmp_path)
    monkeypatch.setattr(application, "_compose", formal)
    application.compose_active()
    formal.assert_called_once_with(candidate=False)


def test_candidate_defaults_to_unified_inputs_but_formal_composition_does_not(monkeypatch):
    import inspect

    assert inspect.signature(application._compose).parameters["unified_inputs"].default is False
    factory = Mock()
    monkeypatch.setattr(application, "_compose", factory)
    application.compose_candidate(acquire_runtime_lease=False, auto_update=False)
    factory.assert_called_once_with(
        candidate=True, acquire_runtime_lease=False, auto_update=False, unified_inputs=True
    )
    assert (
        inspect.signature(application.compose_candidate).parameters["unified_inputs"].default
        is True
    )
