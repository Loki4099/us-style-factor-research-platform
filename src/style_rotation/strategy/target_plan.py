"""A fully composed investment target plan consumed by the shared execution loop."""

from dataclasses import dataclass
from uuid import NAMESPACE_URL, UUID, uuid5

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.strategy.market_timing import TimingTargetDecision


@dataclass(frozen=True)
class InvestmentTargetPlan:
    run_context_id: str
    configuration_fingerprint: str
    decisions: tuple[TimingTargetDecision, ...]

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(
            {
                "schema": "investment_target_plan.v1",
                "context": self.run_context_id,
                "configuration": self.configuration_fingerprint,
                "decisions": self.decisions,
            }
        )

    @property
    def target_id(self) -> UUID:
        return uuid5(NAMESPACE_URL, self.fingerprint)
