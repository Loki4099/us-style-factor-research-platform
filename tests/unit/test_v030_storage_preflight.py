from copy import deepcopy

import pytest

from style_rotation.runtime.storage_preflight import STORES, validate_store


def postgres():
    name, volume, destination = STORES[0]
    return dict(
        Name="/" + name,
        Mounts=[dict(Type="volume", Name=volume, Destination=destination, RW=True)],
        HostConfig=dict(
            Privileged=False,
            PortBindings={"5432/tcp": [dict(HostIp="127.0.0.1", HostPort="55525")]},
        ),
    )


def test_existing_database_identity_is_required_before_start():
    validate_store(postgres(), *STORES[0])
    wrong = deepcopy(postgres())
    wrong["Mounts"][0]["Name"] = "another-project"
    with pytest.raises(ValueError, match="volume_identity"):
        validate_store(wrong, *STORES[0])
    wrong = deepcopy(postgres())
    wrong["HostConfig"]["PortBindings"]["5432/tcp"][0]["HostIp"] = "0.0.0.0"
    with pytest.raises(ValueError, match="port_binding"):
        validate_store(wrong, *STORES[0])


def test_preflight_validates_all_stores_before_starting_any(monkeypatch):
    import json

    from style_rotation.runtime import storage_preflight as module

    calls = []

    def docker(*args):
        calls.append(args)
        return json.dumps([postgres()]).encode()

    monkeypatch.setattr(module, "docker", docker)
    with pytest.raises(ValueError, match="container_identity"):
        module.ensure_storage()
    assert all(c[0] == "inspect" for c in calls)
