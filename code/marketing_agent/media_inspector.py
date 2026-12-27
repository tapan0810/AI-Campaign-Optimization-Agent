from __future__ import annotations

import base64
import json
import mimetypes
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .usage import UsageLedger


class MediaInspector:
    """Multimodal creative inspector. Video is sampled into timestamp-labelled frames."""

    def __init__(self, dataset_dir: str | Path, client: Any | None, model: str, ledger: UsageLedger):
        self.dataset_dir = Path(dataset_dir).resolve()
        self.client = client
        self.model = model
        self.ledger = ledger
        self.enabled = client is not None

    def _video_duration(self, path: Path) -> float | None:
        ffprobe = shutil.which("ffprobe")
        if not ffprobe:
            return None
        try:
            p = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
                check=True, capture_output=True, text=True, timeout=20,
            )
            return float(p.stdout.strip())
        except Exception:
            return None

    def _video_frames(self, path: Path, segments: list[dict[str, Any]] | None, temp_dir: Path) -> list[tuple[Path, str]]:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            return []
        duration = self._video_duration(path) or 0.0
        chosen: list[float] = []
        if segments:
            # Prefer segments with high CTA activity, while including an early segment for hook analysis.
            ranked = sorted(segments, key=lambda x: (int(x.get("cta_clicks") or 0), int(x.get("playbacks_at_end") or 0)), reverse=True)
            chosen.extend((float(x["segment_start_ms"]) + float(x["segment_end_ms"])) / 2000.0 for x in ranked[:3])
            chosen.append(0.5)
        elif duration > 0:
            chosen = [min(duration - 0.1, duration * p) for p in (0.05, 0.25, 0.5, 0.8)]
        chosen = sorted({max(0.0, x) for x in chosen if duration == 0 or x < duration})[:4]
        outputs: list[tuple[Path, str]] = []
        for i, seconds in enumerate(chosen):
            dest = temp_dir / f"{path.stem}_{i}.jpg"
            try:
                subprocess.run(
                    [ffmpeg, "-y", "-ss", f"{seconds:.3f}", "-i", str(path), "-frames:v", "1", "-vf", "scale=1280:-2", str(dest)],
                    check=True, capture_output=True, timeout=30,
                )
                if dest.exists() and dest.stat().st_size:
                    outputs.append((dest, f"{path.name} at {seconds:.2f}s"))
            except Exception:
                continue
        return outputs

    def _collect_visuals(self, ad: dict[str, Any], segments_by_ad: dict[str, list[dict[str, Any]]]) -> tuple[list[tuple[Path, str]], tempfile.TemporaryDirectory]:
        temp = tempfile.TemporaryDirectory(prefix="marketing_media_")
        temp_dir = Path(temp.name)
        visuals: list[tuple[Path, str]] = []
        for rel in ad.get("media_paths", [])[:6]:
            path = (self.dataset_dir / rel).resolve()
            try:
                path.relative_to(self.dataset_dir)
            except ValueError:
                continue
            if not path.exists():
                continue
            suffix = path.suffix.lower()
            if suffix in {".jpg", ".jpeg", ".png", ".webp"}:
                visuals.append((path, path.name))
            elif suffix == ".mp4":
                visuals.extend(self._video_frames(path, segments_by_ad.get(ad["ad_id"], []), temp_dir))
            if len(visuals) >= 8:
                break
        return visuals[:8], temp

    def inspect_ads(self, ads: list[dict[str, Any]], focus: str, segments_by_ad: dict[str, list[dict[str, Any]]] | None = None) -> dict[str, Any]:
        segments_by_ad = segments_by_ad or {}
        if not ads:
            return {"status": "no_ads", "analyses": []}
        if not self.enabled:
            return {
                "status": "vision_not_run_no_api_key",
                "analyses": [{"ad_id": a["ad_id"], "copy": a.get("ad_copy"), "cta": a.get("cta"), "media_paths": a.get("media_paths", []), "visual_analysis": None} for a in ads],
            }
        from google.genai import types

        content_parts = [types.Part.from_text(text=(
            "Inspect the following actual ad creatives. For each labelled image/frame, report only directly visible details: "
            "people, products, setting, composition, on-screen text, CTA visibility, product/color/placement cues, and any mismatch "
            "with the supplied caption or request. Do not infer performance from appearance. Clearly identify uncertainty. "
            f"Decision focus: {focus}\n"
        ))]
        collected: list[dict[str, Any]] = []
        temps: list[tempfile.TemporaryDirectory] = []
        total_visuals = 0
        for ad in ads[:4]:
            visuals, temp = self._collect_visuals(ad, segments_by_ad)
            temps.append(temp)
            collected.append({"ad_id": ad["ad_id"], "ad_copy": ad.get("ad_copy"), "cta": ad.get("cta"), "frames": [label for _, label in visuals]})
            content_parts.append(types.Part.from_text(text=json.dumps({"creative_context": collected[-1]}, ensure_ascii=False)))
            for path, label in visuals:
                mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
                content_parts.append(types.Part.from_text(text=f"Visual evidence for ad {ad['ad_id']}: {label}"))
                content_parts.append(types.Part.from_bytes(data=path.read_bytes(), mime_type=mime))
                total_visuals += 1
        if total_visuals == 0:
            # Some campaign variants are intentionally copy-only: the ad catalog
            # contains real copy and CTA text but no image/video path. Treat that
            # as inspectable creative evidence instead of silently skipping it.
            text_assets = [
                {
                    "ad_id": item["ad_id"],
                    "ad_copy": item.get("ad_copy"),
                    "cta": item.get("cta"),
                }
                for item in collected
                if str(item.get("ad_copy") or "").strip() or str(item.get("cta") or "").strip()
            ]
            for t in temps:
                t.cleanup()
            if not text_assets:
                return {"status": "no_readable_media", "analyses": collected, "visual_count": 0, "text_count": 0}
            text_prompt = (
                "Analyze these actual ad-catalog text creatives (copy and CTA only). "
                "No image or video asset was supplied, so do not infer or describe any visual, scene, person, color, layout, or timestamp. "
                "For each ad, identify the exact opening line, proposition, sequencing, clarity of the requested action, and CTA wording. "
                "Compare versions only where their supplied text differs. If the request asks what can be claimed from a completed test, "
                "separate the observed text change from outcome evidence and do not assert causality unless the test design isolates it. "
                "Suggest one concrete copy edit or controlled test only when supported by the request and supplied variants. "
                "Quote exact supplied words; state limitations explicitly.\n\n"
                f"Decision focus: {focus}\n\n"
                f"Text creative records:\n{json.dumps(text_assets, ensure_ascii=False, indent=2)}"
            )
            response = self.client.models.generate_content(
                model=self.model,
                contents=text_prompt,
                config=types.GenerateContentConfig(temperature=0, max_output_tokens=1200),
            )
            self.ledger.add_response(self.model, response, "creative_text")
            return {
                "status": "text_analyzed",
                "visual_count": 0,
                "text_count": len(text_assets),
                "source_type": "ad_catalog_copy_cta",
                "analyses": collected,
                "analysis": getattr(response, "text", "") or "",
            }
        try:
            response = self.client.models.generate_content(
                model=self.model,
                contents=content_parts,
                config=types.GenerateContentConfig(temperature=0, max_output_tokens=1200),
            )
            self.ledger.add_response(self.model, response, "vision")
            return {"status": "analyzed", "visual_count": total_visuals, "analyses": collected, "analysis": getattr(response, "text", "") or ""}
        finally:
            for t in temps:
                t.cleanup()
