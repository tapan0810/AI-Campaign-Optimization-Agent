from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from .media_inspector import MediaInspector
from .models import MarketingRequest
from .repository import CampaignRepository
from .usage import UsageLedger
from .validation import has_creative_intent

SYSTEM_PROMPT = r'''You are a senior performance-marketing decision agent. Produce one defensible campaign plan from the supplied request and evidence.

NON-NEGOTIABLE DECISION RULES
1. Optimize the request's objective and exact success_event, not clicks, impressions, starts, or a different funnel event.
2. Enforce the request's secondary_metric and operator/limit at the selected delivery/scope level. `<=` is a ceiling; `>=` is a floor. If the metric is pending, unavailable, partial, or otherwise cannot establish compliance, do not allocate to that candidate.
3. Use only evidence published by `as_of`. A future report is unavailable today. Prefer final/signed/reconciled unique-outcome reports over dashboard, provisional, planning-deck, or repeated-submission figures. Check the record's definition, not just its numeric size.
4. Only fund campaign-owned ads (`ad_source=campaign`) in a scope with `eligible=true`. Respect the scope spend cap and latest applicable ad-specific limit. A limit reported after `as_of` is not usable. A future-effective limit may only be considered when it is effective by the decision deadline and was already reported by `as_of`. IMPORTANT: `spend_usd` is historical spend on past deliveries; it is used to calculate CPA or historical economics only. It is NOT already consumed from this request's new budget. `spend_cap_usd` / `incremental_booking_cap_usd` is the maximum NEW spend that can be booked in this decision. Never calculate new capacity as cap minus historical spend.
5. Do not combine unrelated audiences, regions, attribution windows, or reporting cohorts. If pooling deliveries, sum spend and qualifying outcomes from the same comparable, settled cohort; calculate rate as total numerator / total denominator, never average the rates.
6. Treat `pending`, `unavailable`, `partial_window`, measured zero, and undefined ratio distinctly. Do not convert null to zero.
7. If the request requires a fixed/indivisible block, allocate the quoted full block or do not book it. For a projection explicitly requested, use floor(reservation_price / historical_spend * confirmed_qualifying_outcomes), using the same delivery and a settled secondary rate. Respect any minimum outcome threshold.
8. For `net_value`, if `request.outcome_value_usd` is populated, it is the authoritative client-supplied signed value per qualifying outcome. Use it exactly; do not replace, haircut, or reinterpret it with a model estimate. For historical observed net contribution use qualifying outcomes * (outcome_value_usd - incentive_cost_usd) - historical spend. If the request value is absent, extract signed per-outcome contribution terms from the request and/or signed ad-limit records. Calculate projected whole outcomes exactly as requested, subtract per-order incentives and media price, and fund only positive net value. Do not use an unsigned/next-cycle revision.
9. Use peer ads only as benchmarks when relevant. A peer's results are not direct client performance unless objective, audience, event definition, and window are comparable.
10. Completed A/B tests: report both actual arms, what changed, what was held fixed, primary results, secondary results, spend/outcomes where relevant, and whether the limit changes the funding choice. For contribution economics, set scope_id when the contribution or booking terms differ by placement; otherwise use null. Credit an element only when the design isolates it. If several things changed, describe the comparison as a whole-ad comparison.
11. Proposed tests: clearly state the single variable, the items held fixed, the primary and secondary decision rule, and any cost/deadline feasibility. Test cost is not deducted from rollout allocations or `unallocated_budget_usd`.
12. Inspect creative details when the request or placement clearance depends on image/video/copy/CTA/crop/shot/sequence. If an ad has a local image/video, inspect the supplied media and cite a precise supported detail or timestamp. If the ad has no media_path but does have catalog copy/CTA, perform a text-only creative analysis, cite the exact ad catalog record, and explicitly make no visual claims. Never invent a visual detail or timestamp.
13. Leave unsupported budget unallocated. Explain which new report, approval, stock, settled cohort, or test result would change the plan.

ALLOCATION BEHAVIOUR
- For `cost_per_outcome`, prefer lowest confirmed cost among eligible candidates that pass the secondary rule; use local caps and available scope capacity. Do not fund a dominated candidate without a reason.
- For `max_confirmed_outcomes`, compare confirmed qualifying counts or explicit requested projections, then apply the secondary rule and block constraints.
- For `net_value`, rank only positive net contribution after incentives and media cost; if no supported positive choice exists, leave the money unallocated.
- Do not spend the budget simply because it is available. Do not duplicate allocations for the same ad/scope.
- Where the request asks for allocations in multiple approved markets, assess each independently and preserve local caps; do not transfer local capacity across markets.

AVAILABLE TOOLS
- Call `get_campaign_brief` and `query_case_performance` to verify the campaign goal, scopes, reports, and candidate performance.
- Call `get_ab_comparisons` when a completed test may affect the decision.
- Call `get_reference_delivery` for an explicitly named delivery benchmark.
- Call `inspect_creatives` whenever creative details could change the decision or the user asks about an edit/test. Include the served media, not a generic idea inferred from the ad copy.

RETURN FORMAT
Return exactly one JSON object, no markdown fences, with these keys:
{
  "allocations": [{"ad_variant_id":"ad_1","scope_id":"scope_1","allocation_usd":50,"reason":"..."}],
  "economics_by_ad": [{"ad_variant_id":"ad_1","scope_id":null,"contribution_per_outcome_usd":12.5,"incentive_cost_per_outcome_usd":0.5,"reservation_price_usd":125,"projected_outcomes":10,"net_value_usd":110}],
  "creative_recommendations": [{"ad_variant_id":"ad_1 or null","element":"...","reference":"exact line/detail/timestamp or null","proposed_change":"...","reason":"...","source_id":"source id"}],
  "comparisons": [{"status":"analyzed or proposed","comparison_id":"ab-test_1 or null","arms":["arm_1","arm_2"],"varied":["..."],"held_fixed":["..."],"finding":"... or null","decision_rule":"... or null","estimated_cost_usd":null,"available_for_test_usd":null,"fits_budget":null,"fits_deadline":null}],
  "rationale":"Brief decision explanation, including what would change the plan.",
  "used_evidence_sources":["source_id"]
}

Use empty arrays when there is no supported item. Use JSON null for undefined values. Never invent IDs. All allocation fields must correspond to supplied candidates.
'''

TOOL_SCHEMAS = [
    {"type": "function", "name": "get_campaign_brief", "description": "Retrieve the campaign's shared brief, success criteria, audience, budget and deadline.", "parameters": {"type": "object", "properties": {"campaign_id": {"type": "string"}}, "required": ["campaign_id"], "additionalProperties": False}},
    {"type": "function", "name": "query_case_performance", "description": "Retrieve all case scopes, eligible client ad placements, delivery-level spend, exact qualifying outcomes, secondary metric counts, caps and evidence IDs at the request cutoff.", "parameters": {"type": "object", "properties": {"case_id": {"type": "string"}}, "required": ["case_id"], "additionalProperties": False}},
    {"type": "function", "name": "get_ab_comparisons", "description": "Retrieve completed A/B test designs and both actual delivery arms with the request's primary and secondary results.", "parameters": {"type": "object", "properties": {"case_id": {"type": "string"}}, "required": ["case_id"], "additionalProperties": False}},
    {"type": "function", "name": "get_reference_delivery", "description": "Retrieve an explicitly named historic delivery for peer or past-campaign benchmarking.", "parameters": {"type": "object", "properties": {"delivery_id": {"type": "string"}}, "required": ["delivery_id"], "additionalProperties": False}},
    {"type": "function", "name": "inspect_creatives", "description": "Inspect the ad copy, CTA, local image assets, or sampled video frames using a vision-capable model. Call when creative or placement constraints matter.", "parameters": {"type": "object", "properties": {"ad_ids": {"type": "array", "items": {"type": "string"}}, "focus": {"type": "string"}}, "required": ["ad_ids", "focus"], "additionalProperties": False}},
]


def _jsonable(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    return str(obj)


def _compact_candidate(c: dict[str, Any]) -> dict[str, Any]:
    scope = c["scope"]
    return {
        "ad_id": c["ad_id"], "campaign_id": c.get("campaign_id"), "ad_source": c.get("ad_source"), "brand": c.get("brand"),
        "ad_copy": (c.get("ad_copy") or "")[:500], "cta": c.get("cta"), "media_paths": c.get("media_paths", []),
        "scope": {k: scope.get(k) for k in ("scope_id", "country", "region", "audience", "platform", "channel", "device", "os", "language", "age_band", "eligible", "max_spend_usd")},
        "eligible": c.get("eligible"), "spend_usd": c.get("spend_usd"), "qualifying_outcomes": c.get("qualifying_outcomes"),
        "primary": c.get("primary"), "secondary": c.get("secondary"), "spend_cap_usd": c.get("spend_cap_usd"), "cap_sources": c.get("cap_sources"),
        "ad_limit_records": [{k: x.get(k) for k in ("limit_id", "max_spend_usd", "remaining_capacity", "effective_on", "reported_on", "reason")} for x in c.get("ad_limit_records", [])],
        "fundable_by_evidence": c.get("fundable_by_evidence"),
        "fixed_block_usd": c.get("fixed_block_usd"),
        "deliveries": [{
            "delivery_id": d.get("delivery_id"), "delivery_date": d.get("delivery_date"), "spend_usd": d.get("spend_usd"),
            "impressions": d.get("impressions"), "clicks": d.get("clicks"), "outcome_report": d.get("outcome_report"),
            "secondary_report": d.get("secondary_report"), "video_segments": d.get("video_segments", []),
        } for d in c.get("deliveries", [])],
    }


class LLMPlanner:
    def __init__(self, repository: CampaignRepository, ledger: UsageLedger, media_inspector: MediaInspector, client: Any | None, model: str):
        self.repository = repository
        self.ledger = ledger
        self.media_inspector = media_inspector
        self.client = client
        self.model = model

    @property
    def enabled(self) -> bool:
        return self.client is not None

    def _build_context(
        self,
        request: MarketingRequest,
        evidence: dict[str, Any],
        comparisons: list[dict[str, Any]],
        references: list[dict[str, Any]],
        creative_inspection: dict[str, Any] | None = None,
    ) -> str:
        compact = {
            "request": request.to_dict(),
            "campaign_brief": evidence.get("campaign_brief"),
            "scopes": evidence.get("scopes"),
            "candidate_performance": [_compact_candidate(c) for c in evidence.get("candidates", [])],
            "ad_catalog": evidence.get("ad_catalog", []),
            "completed_comparisons": comparisons,
            "named_reference_deliveries": references,
            "creative_inspection": creative_inspection,
            "decision_instructions": (
                "Use source/report IDs exactly. Tool data is authoritative and includes as-of filters. "
                "Do not infer missing metrics. Consider all local caps and placement-specific clearance reasons. "
                "Historical_delivery_spend_usd is not deducted from incremental_booking_cap_usd or request budget. "
                "Use the actual creative-inspection findings when provided; make no visual claim beyond them."
            ),
        }
        return json.dumps(_jsonable(compact), ensure_ascii=False, separators=(",", ":"))

    def _tool_call(self, name: str, args: dict[str, Any], request: MarketingRequest, evidence: dict[str, Any], comparisons: list[dict[str, Any]]) -> Any:
        if name == "get_campaign_brief":
            return self.repository.get_campaign_brief(args["campaign_id"])
        if name == "query_case_performance":
            # Prevent the model from switching case IDs outside the active request.
            if args["case_id"] != request.case_id:
                return {"error": "Only the active case_id can be queried."}
            return {"request": request.to_dict(), "candidates": [_compact_candidate(c) for c in evidence.get("candidates", [])], "scopes": evidence.get("scopes", [])}
        if name == "get_ab_comparisons":
            if args["case_id"] != request.case_id:
                return {"error": "Only the active case_id can be queried."}
            return comparisons
        if name == "get_reference_delivery":
            result = self.repository.get_reference_delivery(args["delivery_id"], request)
            return result or {"error": "Delivery not available by the as_of cutoff."}
        if name == "inspect_creatives":
            ids = [str(x) for x in args["ad_ids"]][:4]
            ads = self.repository.get_creative_paths(ids)
            segments_by_ad: dict[str, list[dict[str, Any]]] = {}
            for candidate in evidence.get("candidates", []):
                if candidate["ad_id"] in ids:
                    segments_by_ad[candidate["ad_id"]] = [s for d in candidate.get("deliveries", []) for s in d.get("video_segments", [])]
            return self.media_inspector.inspect_ads(ads, str(args["focus"]), segments_by_ad)
        return {"error": f"Unknown tool: {name}"}

    @staticmethod
    def _extract_plan(text: str) -> dict[str, Any]:
        text = text.strip()
        if text.startswith("```"):
            text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I | re.S).strip()
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", text, flags=re.S)
            if not match:
                raise
            data = json.loads(match.group(0))
        if not isinstance(data, dict):
            raise ValueError("Planner response must be a JSON object")
        return data

    def _select_creative_ad_ids(
        self,
        request: MarketingRequest,
        evidence: dict[str, Any],
        references: list[dict[str, Any]],
        limit: int = 4,
    ) -> list[str]:
        """Select relevant assets for a multimodal preflight, without asking the LLM to opt in."""
        ordered: list[str] = []

        def add(ad_id: Any) -> None:
            value = str(ad_id or "").strip()
            if value and value not in ordered and len(ordered) < limit:
                ordered.append(value)

        # Explicit IDs and explicitly named peer-delivery ads take precedence.
        for ad_id in re.findall(r"\bad_\d+\b", request.question or "", flags=re.I):
            add(ad_id)
        for ref in references:
            add(ref.get("ad_id"))
            if isinstance(ref.get("ad"), dict):
                add(ref["ad"].get("ad_id"))

        question = (request.question or "").lower()
        # When a named peer brand is requested, include its supplied peer creative.
        try:
            all_ads = self.repository.get_ads()
        except Exception:
            all_ads = {}
        peer_ads = []
        for ad in all_ads.values():
            brand = str(ad.get("brand") or "").strip().lower()
            if brand and brand in question and ad.get("ad_source") != "campaign":
                peer_ads.append(ad)
        for ad in sorted(peer_ads, key=lambda x: str(x.get("ad_id", ""))):
            add(ad.get("ad_id"))

        # Rank campaign candidates by fundability and objective-specific performance.
        candidates = list(evidence.get("candidates", []))
        def rank(c: dict[str, Any]) -> tuple[Any, ...]:
            primary = (c.get("primary") or {}).get("value")
            primary_status = (c.get("primary") or {}).get("status")
            value = float(primary) if primary is not None else float("inf")
            if request.objective == "max_confirmed_outcomes":
                value = -value if primary_status == "confirmed" else float("inf")
            elif request.objective == "net_value":
                value = -value if primary_status == "confirmed" else float("inf")
            else:
                value = value if primary_status == "confirmed" else float("inf")
            return (
                0 if c.get("fundable_by_evidence") else 1,
                0 if c.get("eligible") else 1,
                value,
                str(c.get("ad_id", "")),
            )

        for candidate in sorted(candidates, key=rank):
            if candidate.get("media_paths"):
                add(candidate.get("ad_id"))
        # If no image/video exists for a candidate, use catalog creative with actual copy/CTA.
        if not ordered:
            for candidate in sorted(candidates, key=rank):
                add(candidate.get("ad_id"))
        return ordered[:limit]

    def _preinspect_creatives(
        self,
        request: MarketingRequest,
        evidence: dict[str, Any],
        references: list[dict[str, Any]],
        trace: dict[str, Any],
    ) -> dict[str, Any] | None:
        if not has_creative_intent(request.question):
            return None
        ad_ids = self._select_creative_ad_ids(request, evidence, references)
        if not ad_ids:
            trace.setdefault("llm_tool_calls", []).append({
                "name": "inspect_creatives",
                "arguments": {"ad_ids": [], "focus": request.question[:500]},
                "result_summary": {"analysis_status": "no_relevant_ads", "visual_count": 0},
            })
            return {"status": "no_relevant_ads", "analyses": []}

        ads = self.repository.get_creative_paths(ad_ids)
        segments_by_ad: dict[str, list[dict[str, Any]]] = {}
        for candidate in evidence.get("candidates", []):
            if str(candidate.get("ad_id")) in ad_ids:
                segments_by_ad[str(candidate["ad_id"])] = [
                    segment
                    for delivery in candidate.get("deliveries", [])
                    for segment in delivery.get("video_segments", [])
                ]
        result = self.media_inspector.inspect_ads(
            ads,
            f"Request-specific creative question: {request.question[:1200]}",
            segments_by_ad,
        )
        source_ids = []
        for ad in ads:
            # The ad catalog row is the source for copy/CTA in both visual and
            # text-only analysis. Visual files are additionally cited when used.
            if str(ad.get("ad_copy") or "").strip() or str(ad.get("cta") or "").strip():
                source_ids.append(f"ad:{ad['ad_id']}")
            for media_path in ad.get("media_paths", []):
                source_ids.append(f"media:{media_path}")
        trace["creative_inspection_ad_ids"] = ad_ids
        trace["creative_inspection_source_ids"] = sorted(set(source_ids))
        trace.setdefault("llm_tool_calls", []).append({
            "name": "inspect_creatives",
            "arguments": {"ad_ids": ad_ids, "focus": request.question[:500]},
            "result_summary": self._summarize_tool_result(result),
        })
        return result

    def plan(self, request: MarketingRequest, evidence: dict[str, Any], comparisons: list[dict[str, Any]], references: list[dict[str, Any]], trace: dict[str, Any]) -> dict[str, Any]:
        if not self.enabled:
            return self.offline_plan(request, evidence)

        from google.genai import types

        creative_inspection = self._preinspect_creatives(request, evidence, references, trace)
        context = self._build_context(request, evidence, comparisons, references, creative_inspection)
        declarations = []
        for item in TOOL_SCHEMAS:
            # A creative-intent case has already had a mandatory vision preflight;
            # don't expose the same tool again and pay for duplicate inspection.
            if creative_inspection is not None and item["name"] == "inspect_creatives":
                continue
            declarations.append(types.FunctionDeclaration(
                name=item["name"],
                description=item["description"],
                parameters_json_schema=item["parameters"],
            ))
        gemini_tools = [types.Tool(function_declarations=declarations)]
        config = types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            tools=gemini_tools,
            temperature=0,
            max_output_tokens=4500,
        )
        contents = [types.Content(
            role="user",
            parts=[types.Part.from_text(text=(
                "Create the campaign plan for this request. Retrieval has already been performed. "
                "When creative_inspection.status is analyzed, use its visual findings; when status is text_analyzed, use only its supplied copy/CTA findings. "
                "Return at least one specific keep/edit/test recommendation if the request asks about a creative element. "
                "For visual analysis, cite the exact media source ID supplied in the evidence package. For text-only analysis, cite the exact ad catalog source ID (ad:<ad_id>) and quote only supplied copy/CTA wording. "
                "Never invent visual details or timestamps. When no usable copy or media is supplied, do not pretend that a creative was inspected. "
                "Return only the required JSON object.\nEVIDENCE PACKAGE:\n" + context
            ))],
        )]

        response = self.client.models.generate_content(
            model=self.model,
            contents=contents,
            config=config,
        )
        self.ledger.add_response(self.model, response, "planner")
        rounds = 0
        tool_log: list[dict[str, Any]] = list(trace.get("llm_tool_calls", []))
        while rounds < 8:
            calls = list(getattr(response, "function_calls", None) or [])
            if not calls:
                break
            # Preserve the complete model turn (including its function calls) in history.
            candidates = getattr(response, "candidates", None) or []
            if not candidates or getattr(candidates[0], "content", None) is None:
                raise ValueError("Gemini returned function calls without candidate content")
            contents.append(candidates[0].content)
            function_response_parts = []
            for call in calls:
                name = str(getattr(call, "name", ""))
                raw_args = getattr(call, "args", {}) or {}
                args = dict(raw_args) if isinstance(raw_args, dict) else _jsonable(raw_args)
                try:
                    tool_result = self._tool_call(name, args, request, evidence, comparisons)
                except Exception as exc:
                    tool_result = {"error": f"Tool execution failed: {type(exc).__name__}: {exc}"}
                tool_log.append({"name": name, "arguments": args, "result_summary": self._summarize_tool_result(tool_result)})
                function_response_parts.append(types.Part.from_function_response(
                    name=name,
                    response={"result": _jsonable(tool_result)},
                ))
            contents.append(types.Content(role="tool", parts=function_response_parts))
            response = self.client.models.generate_content(
                model=self.model,
                contents=contents,
                config=config,
            )
            self.ledger.add_response(self.model, response, "planner")
            rounds += 1

        trace["llm_tool_calls"] = tool_log
        trace["tool_rounds"] = rounds
        output_text = getattr(response, "text", None) or ""
        try:
            plan = self._extract_plan(output_text)
        except Exception as exc:
            # One constrained repair call. No extra data or IDs are introduced.
            repair_prompt = (
                f"Your previous answer could not be parsed as JSON ({exc}). Return the same campaign plan "
                "as one valid JSON object with the required keys. Do not invent evidence or IDs.\n"
                f"Previous answer:\n{output_text}"
            )
            repair = self.client.models.generate_content(
                model=self.model,
                contents=repair_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    response_mime_type="application/json",
                    temperature=0,
                    max_output_tokens=2500,
                ),
            )
            self.ledger.add_response(self.model, repair, "planner_repair")
            plan = self._extract_plan(getattr(repair, "text", "") or "")
        return plan

    @staticmethod
    def _summarize_tool_result(result: Any) -> dict[str, Any]:
        if isinstance(result, dict):
            summary = {
                "keys": list(result.keys()),
                "candidate_count": len(result.get("candidates", [])),
                "analysis_status": result.get("status"),
            }
            if result.get("analysis"):
                summary["analysis_excerpt"] = str(result["analysis"])[:3500]
                summary["visual_count"] = result.get("visual_count", 0)
                summary["text_count"] = result.get("text_count", 0)
                summary["source_type"] = result.get("source_type")
            if result.get("analyses"):
                summary["creative_assets"] = result.get("analyses", [])
            if result.get("brief"):
                summary["brief_excerpt"] = str(result["brief"])[:1800]
            if result.get("delivery_id"):
                summary["delivery"] = {k: result.get(k) for k in ("delivery_id", "delivery_date", "scope_id", "ad_id", "spend_usd")}
            return summary
        if isinstance(result, list):
            return {
                "items": len(result),
                "comparisons": [{
                    "comparison_id": item.get("comparison_id"),
                    "reported_on": item.get("reported_on"),
                    "arms": [{
                        "arm_id": arm.get("arm_id"),
                        "delivery_id": arm.get("delivery_id"),
                        "changed_element": arm.get("changed_element"),
                        "held_fixed": arm.get("held_fixed"),
                    } for arm in item.get("arms", [])],
                } for item in result if isinstance(item, dict)][:20],
            }
        return {"type": type(result).__name__}

    def offline_plan(self, request: MarketingRequest, evidence: dict[str, Any]) -> dict[str, Any]:
        """Conservative local smoke-test planner. Not a replacement for the AI planner in submission runs."""
        candidates = [c for c in evidence.get("candidates", []) if c.get("fundable_by_evidence")]
        if request.objective == "cost_per_outcome":
            candidates.sort(key=lambda c: (c["primary"].get("value") if c["primary"].get("value") is not None else float("inf"), c["ad_id"]))
        elif request.objective == "max_confirmed_outcomes":
            candidates.sort(key=lambda c: (-(c.get("qualifying_outcomes") or 0), c["ad_id"]))
        else:
            candidates = [c for c in candidates if c["primary"].get("value") is not None and c["primary"]["value"] > 0]
            candidates.sort(key=lambda c: (-float(c["primary"]["value"]), c["ad_id"]))
        remaining = request.budget_usd
        allocations = []
        for c in candidates:
            if remaining <= 0:
                break
            cap = float(c.get("spend_cap_usd") or 0)
            if cap <= 0:
                continue
            fixed_price = c.get("fixed_block_usd")
            if fixed_price is not None:
                amount = float(fixed_price)
                if amount > cap + 0.01 or amount > remaining + 0.01:
                    continue
            else:
                amount = min(remaining, cap)
            allocations.append({
                "ad_variant_id": c["ad_id"], "scope_id": c["scope"]["scope_id"],
                "allocation_usd": round(amount, 2),
                "reason": "Offline smoke-test baseline: best currently supported candidate under local constraints.",
            })
            remaining -= amount
        return {
            "allocations": allocations,
            "economics_by_ad": [],
            "creative_recommendations": [],
            "comparisons": [],
            "rationale": "Offline smoke-test result only. For a scored run, configure GEMINI_API_KEY so the multimodal AI planner can inspect creative context, reason over comparisons and extract request-specific commercial terms. Unsupported spend remains unallocated.",
            "used_evidence_sources": [],
            "mode": "offline_smoke_test",
        }

