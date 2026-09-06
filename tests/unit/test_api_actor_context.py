from __future__ import annotations

import pytest

from style_rotation.api.actor_context import (
    ActorRoleDenied,
    TrustedLocalActorContext,
    require_actor_role,
)


def test_trusted_local_actor_has_server_configured_roles() -> None:
    context = TrustedLocalActorContext(actor_key="local_researcher", operator_enabled=True)
    actor = context.current()
    assert actor.actor_key == "local_researcher"
    assert actor.roles == frozenset({"researcher", "operator"})
    assert require_actor_role(context, required_role="researcher") == "local_researcher"
    assert require_actor_role(context, required_role="operator") == "local_researcher"


def test_server_owned_actor_role_check_fails_before_business_operation() -> None:
    context = TrustedLocalActorContext(actor_key="local", operator_enabled=False)
    with pytest.raises(ActorRoleDenied):
        require_actor_role(context, required_role="operator")
