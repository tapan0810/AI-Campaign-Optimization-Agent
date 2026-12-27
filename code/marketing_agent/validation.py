from __future__ import annotations

import math
import re
from typing import Any

from .models import MarketingRequest


# Detect genuine requests to inspect a creative element. Word boundaries avoid
# false positives such as "credit" accidentally matching "edit".
_CREATIVE_EXACT_TERMS = (
    "image", "photo", "video", "caption", "copy", "cta", "shot", "visual",
    "artwork", "frame", "opening", "crop", "wording", "headline", "clip",
)


def has_creative_intent(question: str) -> bool:
    import re

    text = (question or "").lower()
    for term in _CREATIVE_EXACT_TERMS:
        if re.search(rf"(?<![a-z0-9_]){re.escape(term)}(?![a-z0-9_])", text):
            return True
    # "Creative" alone often means an ad variant in marketing language. Only
    # trigger visual inspection when the request asks about the asset itself.
    creative_patterns = (
        r"\bactual\s+(?:peer\s+)?creative\b",
        r"\bcreative\s+(?:edit|detail|element|execution|asset|treatment|opening|test)\b",
        r"\binspect(?:ing)?\s+(?:the\s+)?creative\b",
        r"\bcreative\s+change\b",
    )
    return any(re.search(pattern, text) for pattern in creative_patterns)


def safe_float(value: Any) -> float | None:
    try:
        if value is None:
            return None
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def _economics_map(plan: dict[str, Any]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for item in plan.get("economics_by_ad", []) or []:
        if isinstance(item, dict) and item.get("ad_variant_id"):
            ad_id = str(item["ad_variant_id"])
            scope_id = item.get("scope_id")
            result[f"{ad_id}:{scope_id}"] = item if scope_id else item
            result.setdefault(ad_id, item)
    return result


def _economics_for(economics: dict[str, dict[str, Any]], candidate: dict[str, Any]) -> dict[str, Any]:
    ad_id = str(candidate.get("ad_id", ""))
    scope_id = str((candidate.get("scope") or {}).get("scope_id", ""))
    return economics.get(f"{ad_id}:{scope_id}") or economics.get(ad_id) or {}


def _signed_contribution(request: MarketingRequest, candidate: dict[str, Any]) -> float | None:
    """Read unit contribution only from the request or an in-scope signed limit."""
    ad_id = re.escape(str(candidate.get("ad_id", "")))
    if not ad_id:
        return None
    text = request.question or ""
    # Request wording in the supplied data ties the signed amount to an ad ID.
    match = re.search(
        rf"\$\s*([0-9]+(?:\.[0-9]+)?)\s+per\s+qualifying\s+(?:unit|order|outcome)\s+for\s+{ad_id}\b",
        text, re.IGNORECASE,
    )
    if match:
        return float(match.group(1))
    # Otherwise accept only a signed, cutoff-filtered ad-limit record.
    for row in candidate.get("ad_limit_records", []):
        reason = str(row.get("reason") or "")
        if "signed" not in reason.lower():
            continue
        match = re.search(
            r"contribution\s+is\s+\$\s*([0-9]+(?:\.[0-9]+)?)\s+per\s+qualifying\s+(?:unit|order|outcome)",
            reason, re.IGNORECASE,
        )
        if match:
            return float(match.group(1))
    return None


def _verified_incentive(request: MarketingRequest, candidate: dict[str, Any], proposed: Any) -> float | None:
    if request.incentive_cost_usd is not None:
        return float(request.incentive_cost_usd)
    # Explicit language that the signed contribution already includes credits
    # makes an additional per-order deduction inappropriate.
    terms = [request.question or ""] + [str(x.get("reason") or "") for x in candidate.get("ad_limit_records", [])]
    if any(re.search(r"already reflect(?:s|ing)? .*offer credits?|after .*offer credits?", t, re.I) for t in terms):
        return 0.0
    for row in candidate.get("ad_limit_records", []):
        reason = str(row.get("reason") or "")
        if "signed" not in reason.lower():
            continue
        match = re.search(r"(?:per[- ]order incentive|incentive(?: cost)? is)\s*[:=]?\s*\$\s*([0-9]+(?:\.[0-9]+)?)", reason, re.I)
        if match:
            return float(match.group(1))
    return None


def _verified_net_value(request: MarketingRequest, candidate: dict[str, Any], econ: dict[str, Any]) -> float | None:
    """Recompute value from authoritative request economics or signed booking evidence.

    A populated request.outcome_value_usd is the client's canonical unit value. It
    must take precedence over any model-generated contribution estimate or
    reservation projection. For these requests the historical net contribution is
    qualifying outcomes * (unit value - incentive) - observed historical spend.
    """
    incentive = request.incentive_cost_usd or 0.0
    historical_spend = safe_float(candidate.get("spend_usd"))
    historical_outcomes = candidate.get("qualifying_outcomes")

    if request.outcome_value_usd is not None:
        if (
            candidate.get("primary", {}).get("status") != "confirmed"
            or historical_spend is None
            or historical_outcomes is None
        ):
            return None
        return int(historical_outcomes) * (float(request.outcome_value_usd) - incentive) - historical_spend

    contribution = safe_float(econ.get("contribution_per_outcome_usd"))
    verified_contribution = _signed_contribution(request, candidate)
    if contribution is None or verified_contribution is None or abs(contribution - verified_contribution) > 0.005:
        return None
    verified_incentive = _verified_incentive(request, candidate, econ.get("incentive_cost_per_outcome_usd"))
    supplied_incentive = safe_float(econ.get("incentive_cost_per_outcome_usd"))
    if verified_incentive is None or (supplied_incentive is not None and abs(supplied_incentive - verified_incentive) > 0.005):
        return None
    incentive = verified_incentive

    reservation = safe_float(econ.get("reservation_price_usd"))
    if reservation is None:
        reservation = safe_float(candidate.get("fixed_block_usd"))

    historical_spend = safe_float(candidate.get("spend_usd")) or 0.0
    historical_outcomes = candidate.get("qualifying_outcomes")
    if contribution is not None and reservation is not None:
        if historical_spend <= 0 or historical_outcomes is None or int(historical_outcomes) <= 0:
            return None
        if reservation <= 0 or reservation > float(candidate.get("spend_cap_usd") or 0.0) + 0.01:
            return None
        if candidate.get("fixed_block_usd") is not None and abs(reservation - float(candidate["fixed_block_usd"])) > 0.01:
            return None
        projected = math.floor((reservation / historical_spend) * int(historical_outcomes) + 1e-9)
        reported_projection = safe_float(econ.get("projected_outcomes"))
        if reported_projection is not None and int(reported_projection) != projected:
            return None
        expected = projected * (contribution - incentive) - reservation
        reported_value = safe_float(econ.get("net_value_usd"))
        if reported_value is not None and abs(reported_value - expected) > 0.02:
            return None
        return expected

    per_outcome_value = contribution if contribution is not None else request.outcome_value_usd
    if per_outcome_value is not None and candidate.get("primary", {}).get("status") == "confirmed" and historical_outcomes is not None:
        return int(historical_outcomes) * (per_outcome_value - incentive) - historical_spend

    return None


def build_decision_metrics(request: MarketingRequest, evidence: dict[str, Any], plan: dict[str, Any]) -> list[dict[str, Any]]:
    economics = _economics_map(plan)
    metrics: list[dict[str, Any]] = []
    for c in evidence.get("candidates", []):
        primary = dict(c.get("primary") or {})
        if request.objective == "net_value":
            econ = _economics_for(economics, c)
            # The request's stated unit value is authoritative; ignore any
            # conflicting LLM-supplied contribution/reservation fields.
            if request.outcome_value_usd is not None and c.get("primary", {}).get("status") == "confirmed":
                incentive = request.incentive_cost_usd or 0.0
                historical_outcomes = int(c.get("qualifying_outcomes") or 0)
                historical_spend = float(c.get("spend_usd") or 0.0)
                primary["value"] = round(historical_outcomes * (request.outcome_value_usd - incentive) - historical_spend, 4)
                primary["unit"] = "USD"
                primary["status"] = "confirmed"
                primary["contribution_per_outcome_usd"] = request.outcome_value_usd
                primary["incentive_cost_per_outcome_usd"] = incentive
                reservation = None
                contribution = request.outcome_value_usd
            else:
                contribution = safe_float(econ.get("contribution_per_outcome_usd"))
                incentive = safe_float(econ.get("incentive_cost_per_outcome_usd"))
                if incentive is None:
                    incentive = request.incentive_cost_usd or 0.0
                reservation = safe_float(econ.get("reservation_price_usd"))
            if request.outcome_value_usd is None:
                if reservation is None:
                    reservation = safe_float(c.get("fixed_block_usd"))
                if contribution is not None and reservation is not None:
                    value = _verified_net_value(request, c, econ)
                    primary["value"] = round(value, 4) if value is not None else None
                    primary["unit"] = "USD"
                    primary["status"] = "projected" if value is not None else "unavailable"
                    primary["projected_outcomes"] = math.floor((reservation / float(c.get("spend_usd") or 1)) * int(c.get("qualifying_outcomes") or 0)) if value is not None else None
                    primary["reservation_price_usd"] = reservation
                    primary["contribution_per_outcome_usd"] = contribution
                    primary["incentive_cost_per_outcome_usd"] = incentive
                elif contribution is not None and c.get("primary", {}).get("status") == "confirmed":
                    historical_outcomes = int(c.get("qualifying_outcomes") or 0)
                    historical_spend = float(c.get("spend_usd") or 0.0)
                    primary["value"] = round(historical_outcomes * (contribution - incentive) - historical_spend, 4)
                    primary["unit"] = "USD"
                    primary["status"] = "confirmed"
                    primary["contribution_per_outcome_usd"] = contribution
                    primary["incentive_cost_per_outcome_usd"] = incentive
                else:
                    verified_value = _verified_net_value(request, c, econ)
                    if verified_value is not None:
                        primary["value"] = round(verified_value, 4)
                        primary["unit"] = "USD"
                        primary["status"] = "projected"
                    else:
                        primary["value"] = None
                        primary["unit"] = "USD"
                        primary["status"] = c.get("primary", {}).get("status", "unavailable")
        else:
            primary = dict(c.get("primary") or {})
        secondary = dict(c.get("secondary") or {})
        metrics.append({
            "ad_variant_id": c["ad_id"],
            "scope": {"scope_id": c["scope"]["scope_id"]},
            "delivery_ids": c.get("delivery_ids", []),
            "spend_usd": round(float(c.get("spend_usd") or 0.0), 4),
            "qualifying_outcomes": c.get("qualifying_outcomes"),
            "primary": primary,
            "secondary": secondary,
        })
    return metrics


def _fixed_block(candidate: dict[str, Any]) -> bool:
    for row in candidate.get("ad_limit_records", []):
        reason = (row.get("reason") or "").lower()
        if any(token in reason for token in ("indivisible", "no partial", "full block price", "full-budget alternative", "full $")):
            return True
    return False


def apply_explicit_cap_booking(request: MarketingRequest, evidence: dict[str, Any], plan: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """For explicit 'up to cap / fully book to cap' requests, use fresh booking capacity.

    This only adjusts ad/scope pairs that the agent already selected. Historical
    delivery spend is never subtracted from the new booking cap. Fixed blocks are
    left untouched because they must use their exact signed price.
    """
    import re

    question = (request.question or "").lower()
    explicit_cap_intent = bool(
        re.search(r"\bup to\b.{0,100}\b(?:rollout\s+|signed\s+|placement\s+|ad\s+)?(?:spend\s+)?(?:cap|capacity|limit)\b", question)
        or re.search(r"\bfully\s+book(?:ed|ing)?\b.{0,100}\b(?:cap|capacity|limit)\b", question)
        or re.search(r"\bfill\b.{0,50}\b(?:cap|capacity|limit)\b", question)
    )
    if not explicit_cap_intent or not isinstance(plan.get("allocations"), list):
        return plan, []

    candidates = {
        (str(c.get("ad_id")), str((c.get("scope") or {}).get("scope_id"))): c
        for c in evidence.get("candidates", [])
    }
    remaining = float(request.budget_usd)
    seen: set[tuple[str, str]] = set()
    adjustments: list[str] = []
    normalized: list[Any] = []
    for item in plan["allocations"]:
        if not isinstance(item, dict):
            normalized.append(item)
            continue
        ad_id = str(item.get("ad_variant_id") or "")
        scope_id = str(item.get("scope_id") or (item.get("scope") or {}).get("scope_id") or "")
        key = (ad_id, scope_id)
        candidate = candidates.get(key)
        if candidate is None or key in seen:
            normalized.append(item)
            continue
        seen.add(key)
        # Keep the ordinary validation as the final authority. Do not increase
        # unsupported, unapproved, pending or secondary-limit-failing candidates.
        if (
            candidate.get("campaign_id") != request.campaign_id
            or candidate.get("ad_source") != "campaign"
            or candidate.get("eligibility_raw") != 1
            or candidate.get("primary", {}).get("status") != "confirmed"
            or not (candidate.get("qualifying_outcomes") or 0) > 0
            or candidate.get("secondary", {}).get("status") != "confirmed"
            or candidate.get("secondary", {}).get("meets_limit") is not True
        ):
            normalized.append(item)
            continue
        # Preserve exact indivisible signed booking prices.
        if candidate.get("fixed_block_usd") is not None:
            normalized.append(item)
            continue
        cap = safe_float(candidate.get("spend_cap_usd")) or 0.0
        amount = round(min(cap, max(0.0, remaining)), 2)
        old_amount = safe_float(item.get("allocation_usd"))
        if amount > 0 and old_amount is not None and abs(amount - old_amount) > 0.01:
            new_item = dict(item)
            new_item["allocation_usd"] = amount
            normalized.append(new_item)
            adjustments.append(f"{ad_id}/{scope_id}: ${old_amount:.2f} -> ${amount:.2f}; applied incremental local cap ${cap:.2f}.")
            remaining -= amount
        else:
            normalized.append(item)
            if old_amount is not None and old_amount > 0:
                remaining = max(0.0, remaining - old_amount)
    result = dict(plan)
    result["allocations"] = normalized
    return result, adjustments


def validate_plan(request: MarketingRequest, evidence: dict[str, Any], plan: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    candidates = {(str(c["ad_id"]), str(c["scope"]["scope_id"])): c for c in evidence.get("candidates", [])}
    economics = _economics_map(plan)
    reasons: list[str] = []
    accepted: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    remaining = float(request.budget_usd)
    raw_allocations = plan.get("allocations", [])
    if not isinstance(raw_allocations, list):
        raw_allocations = []
        reasons.append("Allocation field was not an array; treated as no allocation.")
    for idx, allocation in enumerate(raw_allocations, start=1):
        if not isinstance(allocation, dict):
            reasons.append(f"Allocation {idx} rejected: not an object.")
            continue
        ad_id = str(allocation.get("ad_variant_id") or "")
        scope_id = str(allocation.get("scope_id") or (allocation.get("scope") or {}).get("scope_id") or "")
        key = (ad_id, scope_id)
        c = candidates.get(key)
        amount = safe_float(allocation.get("allocation_usd"))
        if not c:
            reasons.append(f"Allocation {idx} rejected: {ad_id}/{scope_id} is not an observed or approved candidate for this case.")
            continue
        if key in seen:
            reasons.append(f"Allocation {idx} rejected: duplicate ad/scope allocation {ad_id}/{scope_id}.")
            continue
        if c.get("campaign_id") != request.campaign_id or c.get("ad_source") != "campaign":
            reasons.append(f"Allocation {idx} rejected: peer or wrong-campaign ad {ad_id} cannot receive client budget.")
            continue
        if c.get("eligibility_raw") != 1:
            reasons.append(f"Allocation {idx} rejected: scope {scope_id} is not explicitly eligible.")
            continue
        if c.get("primary", {}).get("status") != "confirmed" or (c.get("qualifying_outcomes") or 0) <= 0:
            reasons.append(f"Allocation {idx} rejected: no settled positive qualifying-outcome evidence for {ad_id}/{scope_id}.")
            continue
        sec = c.get("secondary", {})
        if sec.get("status") != "confirmed" or sec.get("meets_limit") is not True:
            reasons.append(f"Allocation {idx} rejected: secondary metric is not confirmed within the client's limit for {ad_id}/{scope_id}.")
            continue
        if amount is None or amount <= 0:
            reasons.append(f"Allocation {idx} rejected: allocation amount is not positive.")
            continue
        cap = float(c.get("spend_cap_usd") or 0.0)
        if cap <= 0:
            reasons.append(f"Allocation {idx} rejected: local spend capacity is zero or unavailable.")
            continue
        if amount > cap + 0.01:
            if _fixed_block(c):
                reasons.append(f"Allocation {idx} rejected: fixed/indivisible block amount exceeds local cap.")
                continue
            reasons.append(f"Allocation {idx} reduced from ${amount:.2f} to local cap ${cap:.2f}.")
            amount = cap
        if _fixed_block(c):
            required_block = safe_float(c.get("fixed_block_usd"))
            if required_block is None:
                required_block = cap
            if abs(amount - required_block) > 0.01:
                reasons.append(f"Allocation {idx} rejected: this booking is indivisible and must use its full signed price (${required_block:.2f}).")
                continue
            if required_block > cap + 0.01:
                reasons.append(f"Allocation {idx} rejected: signed block price (${required_block:.2f}) exceeds the local spend cap (${cap:.2f}).")
                continue
        if request.objective == "net_value":
            econ = _economics_for(economics, c)
            net_value = _verified_net_value(request, c, econ)
            if net_value is None or net_value <= 0:
                reasons.append(f"Allocation {idx} rejected: positive net value cannot be recomputed from request economics and retrieved historical evidence for {ad_id}/{scope_id}.")
                continue
        if amount > remaining + 0.01:
            if _fixed_block(c):
                reasons.append(f"Allocation {idx} rejected: indivisible block exceeds remaining request budget.")
                continue
            amount = max(0.0, remaining)
            reasons.append(f"Allocation {idx} reduced to remaining budget ${amount:.2f}.")
        if amount <= 0:
            continue
        accepted.append({"ad_variant_id": ad_id, "scope": {"scope_id": scope_id}, "allocation_usd": round(amount, 2)})
        seen.add(key)
        remaining -= amount
    if raw_allocations and not accepted:
        reasons.append("All model-proposed allocations failed deterministic constraint validation; budget left unallocated.")
    return accepted, reasons


def validate_creatives(plan: dict[str, Any], evidence: dict[str, Any]) -> list[dict[str, Any]]:
    known_ads = {str(a["ad_id"]) for a in evidence.get("ad_catalog", [])}
    known_ads.update(str(c["ad_id"]) for c in evidence.get("candidates", []))
    items = []
    for r in plan.get("creative_recommendations", []) or []:
        if not isinstance(r, dict):
            continue
        ad_id = r.get("ad_variant_id")
        if ad_id is not None and str(ad_id) not in known_ads:
            continue
        if not r.get("element") or not r.get("proposed_change"):
            continue
        items.append({
            "ad_variant_id": str(ad_id) if ad_id is not None else None,
            "element": str(r["element"]),
            "reference": r.get("reference"),
            "proposed_change": str(r["proposed_change"]),
            "reason": r.get("reason"),
            "source_id": r.get("source_id"),
        })
    return items


def validate_comparisons(plan: dict[str, Any], comparisons: list[dict[str, Any]], unallocated: float) -> list[dict[str, Any]]:
    known_tests = {x["comparison_id"]: x for x in comparisons}
    out = []
    for item in plan.get("comparisons", []) or []:
        if not isinstance(item, dict):
            continue
        status = item.get("status")
        if status == "analyzed":
            cid = item.get("comparison_id")
            if cid not in known_tests:
                continue
            actual = known_tests[cid]
            valid_arms = {a["arm_id"] for a in actual.get("arms", [])}
            arms = [str(a) for a in item.get("arms", []) if str(a) in valid_arms]
            if len(arms) < 2:
                arms = [a["arm_id"] for a in actual.get("arms", [])]
            out.append({
                "status": "analyzed", "comparison_id": cid, "arms": arms,
                "varied": item.get("varied") or [], "held_fixed": item.get("held_fixed") or [],
                "finding": item.get("finding") or "Completed comparison is available; no unsupported causal claim should be made.",
            })
        elif status == "proposed":
            arms = item.get("arms") or []
            varied = item.get("varied") or []
            held = item.get("held_fixed") or []
            decision_rule = item.get("decision_rule")
            if len(arms) < 2 or not varied or not held or not decision_rule:
                continue
            rec = {
                "status": "proposed", "comparison_id": None,
                "arms": [str(x) for x in arms], "varied": [str(x) for x in varied],
                "held_fixed": [str(x) for x in held], "decision_rule": str(decision_rule),
            }
            cost = safe_float(item.get("estimated_cost_usd"))
            if cost is not None:
                rec["estimated_cost_usd"] = round(cost, 2)
                rec["available_for_test_usd"] = round(max(0.0, unallocated), 2)
                rec["fits_budget"] = cost <= unallocated + 0.01
            if item.get("fits_deadline") is not None:
                rec["fits_deadline"] = bool(item.get("fits_deadline"))
            if item.get("sample_size") is not None:
                rec["sample_size"] = item.get("sample_size")
            if item.get("timing") is not None:
                rec["timing"] = item.get("timing")
            out.append(rec)
    return out
