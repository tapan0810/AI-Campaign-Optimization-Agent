from __future__ import annotations

import re
from typing import Any, Protocol

from .models import MarketingRequest
from .repository import CampaignRepository
from .validation import apply_explicit_cap_booking, build_decision_metrics, validate_comparisons, validate_creatives, validate_plan


class Planner(Protocol):
    ledger: Any

    def plan(self, request: MarketingRequest, evidence: dict[str, Any], comparisons: list[dict[str, Any]], references: list[dict[str, Any]], trace: dict[str, Any]) -> dict[str, Any]: ...


class MarketingBudgetAgent:
    def __init__(self, repository: CampaignRepository, planner: Planner):
        self.repository = repository
        self.planner = planner

    def _references(self, request: MarketingRequest, evidence: dict[str, Any], comparisons: list[dict[str, Any]], peer_refs: list[dict[str, Any]], used_ids: list[str], trace: dict[str, Any] | None = None) -> list[dict[str, str]]:
        refs: dict[str, str] = {request.case_id: f"Marketing request, budget ${request.budget_usd:.2f}, objective {request.objective}, evidence cutoff {request.as_of}."}
        brief = evidence.get("campaign_brief", {})
        if brief.get("found"):
            refs[f"campaign-brief:{request.campaign_id}"] = f"Shared campaign brief for {request.campaign_id}."
        for s in evidence.get("scopes", []):
            refs[str(s["scope_id"])] = f"Placement eligibility and spend cap for {s.get('region')} / {s.get('channel')}; eligible={s.get('eligible')}, scope cap={s.get('max_spend_usd')}."
        for c in evidence.get("candidates", []):
            aid = str(c["ad_id"])
            refs[f"ad:{aid}"] = f"Ad catalog copy, CTA and media references for {aid} ({c.get('brand')})."
            for path in c.get("media_paths", []):
                refs[f"media:{path}"] = f"Local creative asset referenced by ad {aid}."
            for d in c.get("deliveries", []):
                refs[str(d["delivery_id"])] = f"Delivery of {aid} in {c['scope'].get('region')} on {d.get('delivery_date')}; spend ${float(d.get('spend_usd') or 0):.2f}."
                o = d.get("outcome_report")
                if o:
                    refs[str(o["report_id"])] = f"Primary outcome {request.success_event}, status={o.get('status')}, count={o.get('count')}; {o.get('measurement_definition') or 'No additional definition supplied.'}"
                    for ignored in o.get("alternates_ignored", []):
                        refs[str(ignored)] = "Alternative report not selected because a higher-quality qualifying-outcome record was available by the cutoff."
                sec = d.get("secondary_report")
                if sec:
                    refs[str(sec["report_id"])] = f"Secondary metric {request.secondary_metric}: numerator={sec.get('numerator')}, denominator={sec.get('denominator')}, status={sec.get('status')}."
                    for ignored in sec.get("alternates_ignored", []):
                        refs[str(ignored)] = "Earlier secondary-metric snapshot superseded by the later report available at the cutoff."
                for v in d.get("video_segments", []):
                    refs[str(v["segment_report_id"])] = f"Video segment {v.get('segment_start_ms')}–{v.get('segment_end_ms')} ms; CTA clicks={v.get('cta_clicks')}."
            for limit in c.get("ad_limit_records", []):
                refs[str(limit["limit_id"])] = f"Ad-specific cap and clearance: ${limit.get('max_spend_usd')}; effective {limit.get('effective_on')}; {limit.get('reason')}"
        for comp in comparisons:
            refs[str(comp["comparison_id"])] = f"Completed A/B comparison design and arms, reported {comp.get('reported_on') or 'by the cutoff'}; actual arm deliveries are linked in the test record."
            for arm in comp.get("arms", []):
                refs[str(arm["arm_id"])] = f"Test arm {arm['arm_id']} for delivery {arm['delivery_id']}; {arm.get('changed_element') or ''}"
        for peer in peer_refs:
            did = str(peer["delivery_id"])
            refs[did] = f"Explicitly requested reference delivery for benchmarking; delivered ad={peer.get('ad_id')}, spend=${peer.get('spend_usd')}."
            if peer.get("ad"):
                refs[f"ad:{peer['ad_id']}"] = f"Reference ad creative and source metadata for {peer['ad_id']} ({peer['ad'].get('brand')})."
            if peer.get("outcome_report"):
                refs[peer["outcome_report"]["report_id"]] = "Reference delivery outcome report."
            if peer.get("secondary_report"):
                refs[peer["secondary_report"]["report_id"]] = "Reference delivery secondary metric report."
        for source_id in (trace or {}).get("creative_inspection_source_ids", []):
            source_id = str(source_id)
            if source_id.startswith("media:"):
                path = source_id.removeprefix("media:")
                refs[source_id] = f"Local image/video asset actually supplied to the vision inspector: {path}."
            elif source_id.startswith("ad:"):
                ad_id = source_id.removeprefix("ad:")
                refs[source_id] = f"Ad catalog copy and CTA for {ad_id}, supplied to the creative inspector as text evidence; no visual claim is implied."
        # Prioritize exact model-used IDs, then the complete support needed to reproduce the decision.
        ordered: list[dict[str, str]] = []
        for sid in used_ids:
            if sid in refs and sid not in {x["source_id"] for x in ordered}:
                ordered.append({"source_id": sid, "detail": refs[sid]})
        for sid, detail in refs.items():
            if sid not in {x["source_id"] for x in ordered}:
                ordered.append({"source_id": sid, "detail": detail})
        return ordered

    def run_case(self, request: MarketingRequest) -> tuple[dict[str, Any], dict[str, Any]]:
        evidence = self.repository.get_case_performance(request)
        comparisons = self.repository.get_comparisons(request, evidence)
        delivery_refs = sorted(set(re.findall(r"\bdelivery_\d+\b", request.question)))
        peer_refs = []
        for did in delivery_refs[:5]:
            item = self.repository.get_reference_delivery(did, request)
            if item:
                peer_refs.append(item)
        trace: dict[str, Any] = {
            "case_id": request.case_id,
            "campaign_id": request.campaign_id,
            "as_of": request.as_of,
            "tools_called": ["get_campaign_brief", "query_case_performance", "get_ab_comparisons"] + ["get_reference_delivery"] * len(peer_refs),
            "candidate_count": len(evidence.get("candidates", [])),
            "scope_count": len(evidence.get("scopes", [])),
            "delivery_count": evidence.get("delivery_count", 0),
            "comparison_count": len(comparisons),
            "reference_delivery_ids": [x["delivery_id"] for x in peer_refs],
            "reference_delivery_audit": [{
                "delivery_id": x.get("delivery_id"), "delivery_date": x.get("delivery_date"),
                "outcome_reported_on": (x.get("outcome_report") or {}).get("reported_on"),
                "secondary_reported_on": (x.get("secondary_report") or {}).get("reported_on"),
            } for x in peer_refs],
            "retrieved_source_ids": [],
        }
        plan = self.planner.plan(request, evidence, comparisons, peer_refs, trace)
        plan, cap_adjustments = apply_explicit_cap_booking(request, evidence, plan)
        if cap_adjustments:
            trace["allocation_cap_adjustments"] = cap_adjustments
        accepted, rejection_reasons = validate_plan(request, evidence, plan)
        spend = round(sum(x["allocation_usd"] for x in accepted), 2)
        unallocated = round(max(0.0, request.budget_usd - spend), 2)
        metrics = build_decision_metrics(request, evidence, plan)
        creatives = validate_creatives(plan, evidence)
        planned_comparisons = validate_comparisons(plan, comparisons, unallocated)
        used_sources = [str(x) for x in (plan.get("used_evidence_sources") or []) if isinstance(x, (str, int))]
        evidence_refs = self._references(request, evidence, comparisons, peer_refs, used_sources, trace)
        trace["retrieved_source_ids"] = [x["source_id"] for x in evidence_refs]
        trace["candidate_audit"] = [{
            "ad_id": c["ad_id"], "campaign_id": c.get("campaign_id"), "ad_source": c.get("ad_source"),
            "scope_id": c["scope"]["scope_id"], "eligible": c.get("eligibility_raw"),
            "spend_cap_usd": c.get("spend_cap_usd"), "fixed_block_usd": c.get("fixed_block_usd"), "primary": c.get("primary"),
            "secondary": c.get("secondary"), "qualifying_outcomes": c.get("qualifying_outcomes"),
            "delivery_ids": c.get("delivery_ids", []),
            "delivery_dates": [d.get("delivery_date") for d in c.get("deliveries", [])],
            "outcome_reports": [{"report_id": d["outcome_report"].get("report_id"), "reported_on": d["outcome_report"].get("reported_on"), "settles_on": d["outcome_report"].get("settles_on"), "status": d["outcome_report"].get("status")} for d in c.get("deliveries", []) if d.get("outcome_report")],
            "secondary_reports": [{"report_id": d["secondary_report"].get("report_id"), "reported_on": d["secondary_report"].get("reported_on"), "settles_on": d["secondary_report"].get("settles_on"), "status": d["secondary_report"].get("status")} for d in c.get("deliveries", []) if d.get("secondary_report")],
            "video_segments": [{"segment_report_id": v.get("segment_report_id"), "reported_on": v.get("reported_on")} for d in c.get("deliveries", []) for v in d.get("video_segments", [])],
            "ad_limits": [{"limit_id": x.get("limit_id"), "reported_on": x.get("reported_on"), "effective_on": x.get("effective_on"), "max_spend_usd": x.get("max_spend_usd")} for x in c.get("ad_limit_records", [])],
        } for c in evidence.get("candidates", [])]
        trace["completed_comparisons"] = [{
            "comparison_id": x["comparison_id"], "reported_on": x.get("reported_on"),
            "arms": [a["arm_id"] for a in x.get("arms", [])],
            "delivery_ids": [a["delivery_id"] for a in x.get("arms", [])],
            "changed_elements": [a.get("changed_element") for a in x.get("arms", [])],
            "held_fixed": [a.get("held_fixed") for a in x.get("arms", [])],
        } for x in comparisons]
        trace["accepted_allocations"] = accepted
        trace["rejected_allocations"] = rejection_reasons
        trace["offline_mode"] = plan.get("mode") == "offline_smoke_test"
        trace["creative_recommendation_count"] = len(creatives)
        trace["comparison_recommendation_count"] = len(planned_comparisons)
        trace["llm_usage"] = self.planner.ledger.aggregate()
        rationale = str(plan.get("rationale") or "No supported placement met the evidence and client constraints; leave the budget unallocated until a qualifying report or approval is available.")
        if rejection_reasons:
            rationale = rationale.rstrip() + " Deterministic validation removed unsupported allocations: " + " ".join(rejection_reasons[:3])
        if unallocated > 0.005 and not any(token in rationale.lower() for token in ("unallocated", "unspent", "hold", "wait", "pending", "available", "change", "revisit", "report", "approval")):
            rationale += f" ${unallocated:.2f} remains unallocated pending stronger evidence or additional eligible capacity."
        row = {
            "case_id": request.case_id,
            "allocations_json": accepted,
            "unallocated_budget_usd": unallocated,
            "decision_metrics_json": metrics,
            "creative_recommendations_json": creatives,
            "comparisons_json": planned_comparisons,
            "evidence_refs_json": evidence_refs,
            "rationale": rationale,
        }
        trace["output_row"] = row
        return row, trace
