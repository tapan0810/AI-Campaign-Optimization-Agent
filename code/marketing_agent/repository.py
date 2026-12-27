from __future__ import annotations

import csv
import json
import re
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

from .models import MarketingRequest

DB_TABLES = {
    "ads": ("ads.sqlite", "ads"),
    "scopes": ("case_scopes.sqlite", "case_scopes"),
    "deliveries": ("delivery_report.sqlite", "delivery_report"),
    "outcomes": ("outcome_reports.sqlite", "outcome_reports"),
    "secondary": ("secondary_reports.sqlite", "secondary_reports"),
    "limits": ("ad_limits.sqlite", "ad_limits"),
    "tests": ("ab_tests.sqlite", "ab_tests"),
    "video": ("video_segment_metrics.sqlite", "video_segment_metrics"),
}


def _row_dict(cur: sqlite3.Cursor, row: tuple[Any, ...]) -> dict[str, Any]:
    return {d[0]: row[i] for i, d in enumerate(cur.description)}


def _num(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


class CampaignRepository:
    """Read-only retrieval layer over the kickoff CSV, Markdown and SQLite evidence."""

    def __init__(self, dataset_dir: str | Path):
        self.dataset_dir = Path(dataset_dir).resolve()
        if not self.dataset_dir.exists():
            raise FileNotFoundError(f"Dataset directory not found: {self.dataset_dir}")
        self._connections: dict[str, sqlite3.Connection] = {}
        self._ads_cache: dict[str, dict[str, Any]] | None = None
        self._brief_cache: dict[str, str] | None = None

    def close(self) -> None:
        for con in self._connections.values():
            con.close()
        self._connections.clear()

    def _connect(self, name: str) -> sqlite3.Connection:
        if name not in self._connections:
            filename, _ = DB_TABLES[name]
            path = self.dataset_dir / filename
            if not path.exists():
                raise FileNotFoundError(f"Required database missing: {path}")
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            self._connections[name] = con
        return self._connections[name]

    def _all(self, name: str, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        cur = self._connect(name).execute(sql, tuple(params))
        return [dict(r) for r in cur.fetchall()]

    def load_requests(self, csv_path: str | Path | None = None) -> list[MarketingRequest]:
        path = Path(csv_path) if csv_path else self.dataset_dir / "marketing_requests.csv"
        if not path.exists():
            raise FileNotFoundError(f"Marketing request CSV not found: {path}")
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        return [MarketingRequest.from_mapping(r) for r in rows]

    def get_briefs(self) -> dict[str, str]:
        if self._brief_cache is None:
            result: dict[str, str] = {}
            for path in sorted((self.dataset_dir / "campaign_briefs").glob("*.md")):
                body = path.read_text(encoding="utf-8")
                match = re.search(r"Campaign ID[^`\n]*`([^`]+)`", body)
                if match:
                    result[match.group(1)] = body
            self._brief_cache = result
        return self._brief_cache

    def get_campaign_brief(self, campaign_id: str) -> dict[str, Any]:
        brief = self.get_briefs().get(campaign_id)
        return {"campaign_id": campaign_id, "brief": brief, "found": brief is not None}

    def get_ads(self) -> dict[str, dict[str, Any]]:
        if self._ads_cache is None:
            rows = self._all("ads", "SELECT * FROM ads")
            self._ads_cache = {str(r["ad_id"]): r for r in rows}
        return self._ads_cache

    def _scope_rows(self, case_id: str) -> list[dict[str, Any]]:
        return self._all("scopes", "SELECT * FROM case_scopes WHERE case_id=? ORDER BY scope_id", [case_id])

    def _delivery_rows(self, scope_ids: list[str], as_of: str) -> list[dict[str, Any]]:
        if not scope_ids:
            return []
        placeholders = ",".join("?" for _ in scope_ids)
        return self._all(
            "deliveries",
            f"SELECT * FROM delivery_report WHERE scope_id IN ({placeholders}) AND delivery_date<=? ORDER BY delivery_date,delivery_id",
            [*scope_ids, as_of],
        )

    @staticmethod
    def _outcome_quality(definition: str | None) -> int:
        """Score report language by evidence quality without relying on case/test IDs."""
        d = (definition or "").lower()
        negative_terms = (
            "placeholder", "planning", "provisional", "dashboard", "draft",
            "preliminary", "unreconciled", "duplicate", "repeated submission",
            "preview", "partial export", "rolling estimate", "forecast",
        )
        positive_terms = (
            "signed", "final", "reconciled", "verified", "audited", "settled", "unique",
        )
        score = 0
        score += 12 * sum(term in d for term in positive_terms)
        score -= 50 * sum(term in d for term in negative_terms)
        if "qualifying outcome" in d or "attributed outcome" in d:
            score += 3
        if not d:
            return 0
        return score

    @staticmethod
    def _outcome_review_open(definition: str | None) -> bool:
        d = (definition or "").lower()
        return any(term in d for term in ("review still open", "under review", "not yet settled", "awaiting review", "qualification pending"))

    def _latest_outcome(self, delivery_id: str, event: str, as_of: str) -> dict[str, Any] | None:
        rows = self._all(
            "outcomes",
            "SELECT * FROM outcome_reports WHERE delivery_id=? AND event=? AND stage='outcome' AND reported_on<=? ORDER BY reported_on, report_id",
            [delivery_id, event, as_of],
        )
        rows = [r for r in rows if self._outcome_quality(r.get("measurement_definition")) >= 0]
        if not rows:
            return None
        rows.sort(key=lambda r: (self._outcome_quality(r.get("measurement_definition")), r["reported_on"], r["report_id"]))
        chosen = rows[-1]
        if chosen.get("count") is None:
            chosen["status"] = "pending" if chosen.get("settles_on") and chosen["settles_on"] > as_of else "unavailable"
        elif self._outcome_review_open(chosen.get("measurement_definition")):
            chosen["status"] = "partial_window"
        else:
            chosen["status"] = "confirmed"
        chosen["alternates_ignored"] = [r["report_id"] for r in rows if r["report_id"] != chosen["report_id"]]
        return chosen

    def _latest_secondary(self, delivery_id: str, metric: str, as_of: str) -> dict[str, Any] | None:
        rows = self._all(
            "secondary",
            "SELECT * FROM secondary_reports WHERE delivery_id=? AND metric=? AND reported_on<=? ORDER BY reported_on, report_id",
            [delivery_id, metric, as_of],
        )
        if not rows:
            return None
        chosen = rows[-1]
        if chosen.get("numerator") is None:
            chosen["status"] = "pending" if chosen.get("settles_on") and chosen["settles_on"] > as_of else "unavailable"
        elif not chosen.get("denominator"):
            chosen["status"] = "unavailable"
        else:
            chosen["status"] = "confirmed"
            chosen["value_pct"] = 100.0 * float(chosen["numerator"]) / float(chosen["denominator"])
        chosen["alternates_ignored"] = [r["report_id"] for r in rows if r["report_id"] != chosen["report_id"]]
        return chosen

    def _latest_limits(self, scope_id: str, ad_id: str, as_of: str, deadline: str) -> list[dict[str, Any]]:
        rows = self._all(
            "limits",
            "SELECT * FROM ad_limits WHERE scope_id=? AND ad_id=? AND reported_on<=? AND effective_on<=? ORDER BY reported_on, limit_id",
            [scope_id, ad_id, as_of, deadline],
        )
        if not rows:
            return []
        latest_date = max(r["reported_on"] for r in rows)
        latest = [r for r in rows if r["reported_on"] == latest_date]
        # Multiple same-day records may be legitimate independent rules; preserve them and use the strictest cap.
        return latest

    @staticmethod
    def _limit_capacity(scope: dict[str, Any], limit_rows: list[dict[str, Any]], budget: float) -> tuple[float, str]:
        caps: list[tuple[float, str]] = []
        if scope.get("max_spend_usd") is not None:
            caps.append((float(scope["max_spend_usd"]), "scope.max_spend_usd"))
        for row in limit_rows:
            if row.get("max_spend_usd") is not None:
                caps.append((float(row["max_spend_usd"]), str(row["limit_id"])))
        if caps:
            # Preserve the full local cap separately from the request budget. The
            # validator must reject an indivisible block when the request budget
            # cannot cover its signed price; folding budget into this cap would
            # accidentally turn a full-block booking into a partial booking.
            return max(0.0, min(x[0] for x in caps)), ",".join(x[1] for x in caps)
        return max(0.0, budget), "request_budget_only_no_local_cap"

    def _delivery_evidence(self, delivery: dict[str, Any], request: MarketingRequest) -> dict[str, Any]:
        outcome = self._latest_outcome(delivery["delivery_id"], request.success_event, request.as_of)
        secondary = self._latest_secondary(delivery["delivery_id"], request.secondary_metric, request.as_of)
        video = self._all(
            "video",
            "SELECT * FROM video_segment_metrics WHERE delivery_id=? AND reported_on<=? ORDER BY segment_start_ms",
            [delivery["delivery_id"], request.as_of],
        )
        return {
            **delivery,
            "outcome_report": outcome,
            "secondary_report": secondary,
            "video_segments": video,
        }

    def get_case_performance(self, request: MarketingRequest) -> dict[str, Any]:
        scopes = self._scope_rows(request.case_id)
        scope_ids = [str(s["scope_id"]) for s in scopes]
        deliveries = self._delivery_rows(scope_ids, request.as_of)
        ads = self.get_ads()
        enriched = [self._delivery_evidence(d, request) | {"ad": ads.get(str(d["ad_id"]), {})} for d in deliveries]
        by_pair: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for d in enriched:
            by_pair[(str(d["scope_id"]), str(d["ad_id"]))].append(d)
        scope_map = {str(s["scope_id"]): s for s in scopes}

        candidate_pairs = set(by_pair)
        for s in scopes:
            limits = self._all("limits", "SELECT DISTINCT ad_id FROM ad_limits WHERE scope_id=? AND reported_on<=? AND effective_on<=?", [s["scope_id"], request.as_of, request.decision_deadline])
            for item in limits:
                ad = ads.get(str(item["ad_id"]))
                if ad and ad.get("campaign_id") == request.campaign_id:
                    candidate_pairs.add((str(s["scope_id"]), str(item["ad_id"])))

        candidates: list[dict[str, Any]] = []
        for scope_id, ad_id in sorted(candidate_pairs):
            scope = scope_map[scope_id]
            ad = ads.get(ad_id, {})
            if not ad:
                continue
            # Deliveries can be present for a peer ad; retain as evidence but never label as a client candidate.
            drows = by_pair.get((scope_id, ad_id), [])
            total_spend = sum(float(d.get("spend_usd") or 0) for d in drows)
            settled_outcomes = [d["outcome_report"] for d in drows if d.get("outcome_report") and d["outcome_report"].get("status") == "confirmed"]
            pending_outcomes = [d["outcome_report"] for d in drows if d.get("outcome_report") and d["outcome_report"].get("status") == "pending"]
            missing_outcomes = [d for d in drows if not d.get("outcome_report") or d["outcome_report"].get("status") == "unavailable"]
            outcome_count = sum(int(r["count"]) for r in settled_outcomes)
            if drows and len(settled_outcomes) == len(drows):
                primary_status = "confirmed"
            elif settled_outcomes:
                primary_status = "partial_window"
            elif pending_outcomes:
                primary_status = "pending"
            else:
                primary_status = "unavailable"
            sec_rows = [d["secondary_report"] for d in drows if d.get("secondary_report")]
            sec_confirmed = [r for r in sec_rows if r.get("status") == "confirmed"]
            sec_pending = [r for r in sec_rows if r.get("status") == "pending"]
            sec_num = sum(int(r["numerator"]) for r in sec_confirmed)
            sec_den = sum(int(r["denominator"]) for r in sec_confirmed)
            if drows and len(sec_confirmed) == len(drows) and sec_den > 0:
                secondary_status = "confirmed"
                secondary_value = 100.0 * sec_num / sec_den
            elif sec_confirmed:
                secondary_status = "partial_window"
                secondary_value = 100.0 * sec_num / sec_den if sec_den else None
            elif sec_pending:
                secondary_status = "pending"
                secondary_value = None
            else:
                secondary_status = "unavailable"
                secondary_value = None
            meets = None
            if secondary_value is not None and secondary_status == "confirmed":
                if request.secondary_operator == "<=":
                    meets = secondary_value <= request.secondary_limit_pct
                elif request.secondary_operator == ">=":
                    meets = secondary_value >= request.secondary_limit_pct
            cost = total_spend / outcome_count if outcome_count > 0 and primary_status == "confirmed" else None
            if request.objective == "cost_per_outcome":
                primary_value, primary_unit = cost, "USD"
            elif request.objective == "max_confirmed_outcomes":
                primary_value, primary_unit = (outcome_count if primary_status == "confirmed" else None), "count"
            else:
                # For net_value requests, this is the measured contribution only when per-outcome economics are provided in CSV.
                if request.outcome_value_usd is not None and primary_status == "confirmed":
                    unit_contribution = request.outcome_value_usd - (request.incentive_cost_usd or 0.0)
                    primary_value = outcome_count * unit_contribution - total_spend
                else:
                    primary_value = None
                primary_unit = "USD"
            limit_rows = self._latest_limits(scope_id, ad_id, request.as_of, request.decision_deadline)
            cap, cap_sources = self._limit_capacity(scope, limit_rows, request.budget_usd)
            fixed_rows = [r for r in limit_rows if any(token in (r.get("reason") or "").lower() for token in ("indivisible", "no partial", "full block price", "full-budget alternative", "full $"))]
            fixed_prices = sorted({round(float(r["max_spend_usd"]), 2) for r in fixed_rows if r.get("max_spend_usd") is not None})
            fixed_block_usd = fixed_prices[0] if len(fixed_prices) == 1 else None
            # Only campaign-owned ads are funding candidates; peers remain available for explicit benchmarking.
            candidates.append({
                "ad_id": ad_id,
                "campaign_id": ad.get("campaign_id"),
                "ad_source": ad.get("ad_source"),
                "brand": ad.get("brand"),
                "ad_copy": ad.get("ad_copy"),
                "cta": ad.get("cta"),
                "media_paths": self.split_media_paths(ad.get("media_path")),
                "scope": scope,
                "eligible": scope.get("eligible") == 1,
                "eligibility_raw": scope.get("eligible"),
                "delivery_ids": [d["delivery_id"] for d in drows],
                "deliveries": drows,
                "spend_usd": round(total_spend, 4),
                "qualifying_outcomes": outcome_count if primary_status == "confirmed" else None,
                "confirmed_delivery_count": len(settled_outcomes),
                "pending_delivery_count": len(pending_outcomes),
                "missing_delivery_count": len(missing_outcomes),
                "primary": {"name": request.objective, "value": round(primary_value, 4) if primary_value is not None else None, "unit": primary_unit, "status": primary_status},
                "secondary": {
                    "name": request.secondary_metric,
                    "value": round(secondary_value, 4) if secondary_value is not None else None,
                    "unit": "percent",
                    "status": secondary_status,
                    "operator": request.secondary_operator,
                    "limit": request.secondary_limit_pct,
                    "meets_limit": meets,
                    "numerator": sec_num if sec_confirmed else None,
                    "denominator": sec_den if sec_confirmed else None,
                },
                "spend_cap_usd": round(cap, 4),
                "fixed_block_usd": fixed_block_usd,
                "cap_sources": cap_sources,
                "ad_limit_records": limit_rows,
                "fundable_by_evidence": bool(
                    ad.get("campaign_id") == request.campaign_id
                    and scope.get("eligible") == 1
                    and cap > 0
                    and primary_status == "confirmed"
                    and outcome_count > 0
                    and secondary_status == "confirmed"
                    and meets is True
                ),
            })

        # Catalog is included for creative exploration, but these entries are not automatically fundable.
        catalog = [a for a in ads.values() if a.get("campaign_id") == request.campaign_id]
        return {
            "request": request.to_dict(),
            "campaign_brief": self.get_campaign_brief(request.campaign_id),
            "scopes": scopes,
            "candidates": candidates,
            "ad_catalog": catalog,
            "delivery_count": len(enriched),
            "evidence_cutoff": request.as_of,
        }

    @staticmethod
    def split_media_paths(value: str | None) -> list[str]:
        if not value:
            return []
        return [p.strip() for p in re.split(r"[\n;|]+", value) if p.strip()]

    def get_comparisons(self, request: MarketingRequest, evidence: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        if evidence is None:
            evidence = self.get_case_performance(request)
        delivery_ids = {d for c in evidence["candidates"] for d in c["delivery_ids"]}
        if not delivery_ids:
            return []
        placeholders = ",".join("?" for _ in delivery_ids)
        rows = self._all(
            "tests",
            f"SELECT * FROM ab_tests WHERE delivery_id IN ({placeholders}) AND reported_on<=? ORDER BY comparison_id,arm_id",
            [*sorted(delivery_ids), request.as_of],
        )
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            grouped[row["comparison_id"]].append(row)
        result: list[dict[str, Any]] = []
        delivery_map = {d["delivery_id"]: d for c in evidence["candidates"] for d in c["deliveries"]}
        for cid, arms in grouped.items():
            arms_out = []
            for arm in arms:
                d = delivery_map.get(arm["delivery_id"])
                if d is None:
                    # The same test arm may be attached to a peer or archived ad not in current client candidates.
                    drow = self._all("deliveries", "SELECT * FROM delivery_report WHERE delivery_id=? AND delivery_date<=?", [arm["delivery_id"], request.as_of])
                    d = self._delivery_evidence(drow[0], request) if drow else None
                arms_out.append({
                    "arm_id": arm["arm_id"], "delivery_id": arm["delivery_id"],
                    "assignment_method": arm["assignment_method"],
                    "changed_element": arm["changed_element"], "held_fixed": arm["held_fixed"],
                    "reported_on": arm["reported_on"],
                    "delivery": d,
                })
            result.append({"comparison_id": cid, "arms": arms_out, "arm_count": len(arms_out), "status": "completed"})
        return result

    def get_reference_delivery(self, delivery_id: str, request: MarketingRequest) -> dict[str, Any] | None:
        rows = self._all("deliveries", "SELECT * FROM delivery_report WHERE delivery_id=? AND delivery_date<=?", [delivery_id, request.as_of])
        if not rows:
            return None
        d = self._delivery_evidence(rows[0], request)
        d["ad"] = self.get_ads().get(str(d["ad_id"]), {})
        d["scope"] = self._all("scopes", "SELECT * FROM case_scopes WHERE scope_id=?", [d["scope_id"]])
        return d

    def get_ad(self, ad_id: str) -> dict[str, Any] | None:
        return self.get_ads().get(ad_id)

    def get_creative_paths(self, ad_ids: list[str]) -> list[dict[str, Any]]:
        result = []
        ads = self.get_ads()
        for aid in ad_ids:
            ad = ads.get(aid)
            if ad:
                result.append({"ad_id": aid, "campaign_id": ad.get("campaign_id"), "brand": ad.get("brand"), "ad_copy": ad.get("ad_copy"), "cta": ad.get("cta"), "media_paths": self.split_media_paths(ad.get("media_path"))})
        return result

    def get_validation_source_dates(self, source_ids: list[str]) -> dict[str, str]:
        """Return source dates for report/delivery IDs, used to audit as_of compliance."""
        dates: dict[str, str] = {}
        if not source_ids:
            return dates
        for name, table, key, date_col in [
            ("deliveries", "delivery_report", "delivery_id", "delivery_date"),
            ("outcomes", "outcome_reports", "report_id", "reported_on"),
            ("secondary", "secondary_reports", "report_id", "reported_on"),
            ("limits", "ad_limits", "limit_id", "reported_on"),
            ("tests", "ab_tests", "comparison_id", "reported_on"),
        ]:
            con = self._connect(name)
            for sid in source_ids:
                try:
                    row = con.execute(f"SELECT {date_col} FROM {table} WHERE {key}=? ORDER BY {date_col} DESC LIMIT 1", [sid]).fetchone()
                    if row and row[0]:
                        dates[sid] = str(row[0])
                except sqlite3.Error:
                    continue
        return dates
