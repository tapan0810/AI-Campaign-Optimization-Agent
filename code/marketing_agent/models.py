from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any
import math


@dataclass(frozen=True)
class MarketingRequest:
    case_id: str
    campaign_id: str
    question: str
    as_of: str
    decision_deadline: str
    budget_usd: float
    objective: str
    success_event: str
    outcome_value_usd: float | None
    incentive_cost_usd: float | None
    secondary_metric: str
    secondary_operator: str
    secondary_limit_pct: float

    @classmethod
    def from_mapping(cls, row: dict[str, Any]) -> "MarketingRequest":
        def number(v: Any) -> float | None:
            if v is None or (isinstance(v, float) and math.isnan(v)) or str(v).strip() == "":
                return None
            return float(v)
        return cls(
            case_id=str(row["case_id"]),
            campaign_id=str(row["campaign_id"]),
            question=str(row.get("question") or ""),
            as_of=str(row["as_of"]),
            decision_deadline=str(row["decision_deadline"]),
            budget_usd=float(row["budget_usd"]),
            objective=str(row["objective"]),
            success_event=str(row["success_event"]),
            outcome_value_usd=number(row.get("outcome_value_usd")),
            incentive_cost_usd=number(row.get("incentive_cost_usd")),
            secondary_metric=str(row["secondary_metric"]),
            secondary_operator=str(row["secondary_operator"]),
            secondary_limit_pct=float(row["secondary_limit_pct"]),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
