"""Render a Shorts script with the connected video agent without changing its repository.

The adapter uses the video agent's public Python package from the workflow checkout.
It places the one approved comments CTA in the renderer's own outro slot, suppresses
the renderer's automatic end card in memory, and keeps affiliate disclosure in
description.txt / pinned_comment.txt only.
"""
from __future__ import annotations

import os
import sys
from argparse import Namespace
from pathlib import Path


def _apply_shorts_timing(cfg: dict, shorts_timing: dict | None = None) -> dict:
    """Map the Shorts timing config into the fields actually consumed by the video renderer."""
    timing = shorts_timing or {}
    length = cfg.setdefault("length", {})
    voice = cfg.setdefault("voice", {})
    length.update(
        {
            "wpm": timing.get("wpm", length.get("wpm", 155)),
            "lead_in": timing.get("lead_in", 0.20),
            "tail": timing.get("tail", 2.00),
        }
    )
    voice.update(
        {
            "pause_sentence": timing.get("pause_sentence", 0.12),
            "pause_section": timing.get("pause_section", 0.04),
        }
    )
    return cfg

def _apply_shorts_voice_rate(cfg: dict, voice_key: str) -> dict:
    """Speed up the selected Edge male voice for Shorts only."""
    voice_options = cfg.get("voice", {}).get("options", {})
    selected = voice_options.get(voice_key)
    if voice_key == "edge_male" and isinstance(selected, dict) and selected.get("provider") == "edge":
        selected["rate"] = "+20%"
    return cfg


def _build_render_args(project_name: str, template: str, voice: str) -> Namespace:
    """Use the saved selection and local prescan without remote vision-provider calls."""
    return Namespace(
        asin=project_name,
        length="shorts",
        template=template,
        voice=voice,
        width=1080,
        height=1920,
        fps=None,
        crf=None,
        # The video agent's local prescan and selection.json remain active. Remote
        # vision screening is deliberately skipped for Shorts so provider quotas or
        # outages cannot consume the entire 30-minute render job.
        no_vision=True,
        reselect=False,
        all_assets=False,
        max_seconds=None,
        no_length_check=False,
        cmd="render",
    )


def main() -> None:
    root = Path(__file__).resolve().parent
    video_root = root / "video-agent"
    if not video_root.is_dir():
        raise SystemExit("The connected video-agent checkout is missing.")
    sys.path.insert(0, str(video_root))
    os.chdir(video_root)  # the video agent resolves config.yaml and projects/ from its working directory

    from adagent import cli  # imported only after the connected checkout is on sys.path

    project_name = os.environ.get("VIDEO_PROJECT", "").strip()
    if not project_name:
        raise SystemExit("VIDEO_PROJECT is not set.")
    script_path = root / "output" / os.environ.get("PROJECT", project_name) / "script.md"
    if not script_path.is_file():
        raise SystemExit(f"Generated Shorts script is missing: {script_path}")

    args = _build_render_args(
        project_name,
        os.environ.get("TEMPLATE", "best"),
        os.environ.get("VOICE", "inworld_female"),
    )

    # _prep loads the renderer's own project/facts/assets and applies its normal checks.
    cfg, project, entries, warnings = cli._prep(args)
    # The video agent's SHORTS_FORMAT switch forces an in-video disclosure. Override
    # that setting on this in-memory config only; the checked-out repository is untouched.
    cfg["video"]["width"], cfg["video"]["height"] = 1080, 1920
    cfg["cta"]["intro"] = False
    cfg["cta"]["outro"] = False
    cfg["disclosure"]["mode"] = "description_only"
    cfg["length"].update({"min_minutes": 0.10, "max_minutes": 0.50, "target_minutes": 0.42})
    import yaml

    shorts_config = yaml.safe_load((root / "config.yaml").read_text(encoding="utf-8")) or {}
    _apply_shorts_timing(cfg, shorts_config.get("shorts_timing") or {})
    _apply_shorts_voice_rate(cfg, args.voice)

    script = cli.S.md_to_script(script_path.read_text(encoding="utf-8"))
    cta = "The link is in the comments." if project.compare is None else "The links are in the comments."
    cta_rows = [s for s in script["segments"] if s["text"].strip() == cta]
    if len(cta_rows) != 1 or not script["segments"] or script["segments"][-1] is not cta_rows[0]:
        raise SystemExit("Shorts handoff requires exactly one final comments CTA; refusing to render.")
    # The renderer otherwise appends its stock subscribe/like/share/thanks outro.
    # Using its own-outro path prevents that; the CTA remains the only spoken close.
    cta_rows[0]["section"] = "outro"

    original_assemble = cli.S.assemble

    def assemble_without_endcard(current_script, current_project, current_cfg):
        segments = original_assemble(current_script, current_project, current_cfg)
        for segment in segments:
            segment.pop("endcard", None)
        spoken_outros = [s for s in segments if s["section"] == "outro"]
        if len(spoken_outros) != 1 or spoken_outros[0]["text"].strip() != cta:
            raise RuntimeError("Renderer assembly added or changed spoken outro content.")
        return segments

    # In-memory adapter only. No source file in amazon-video-agent is edited.
    cli.S.assemble = assemble_without_endcard

    # The list showcase already carries the product name and rank. Remove the
    # duplicate rank chip from the generic overlay layer for a cleaner callout.
    original_build_overlays = cli.build_overlays

    def build_overlays_without_duplicate_rank(*overlay_args, **overlay_kwargs):
        if overlay_kwargs.get("kind") == "list":
            overlay_kwargs["product_labels"] = None
            overlay_kwargs["rank_notes"] = None
        return original_build_overlays(*overlay_args, **overlay_kwargs)

    cli.build_overlays = build_overlays_without_duplicate_rank

    # The video agent's ranked-list showcase has a final recap card that says
    # "PRODUCT LINKS IN THE DESCRIPTION". Keep its brief per-product callout
    # panels, but suppress that promotional recap for Shorts.
    for class_name in ("ListShowcase", "BroadcastHUD"):
        original_class = getattr(cli, class_name)

        class ShortsCalloutOnly(original_class):
            def __init__(self, *callout_args, **callout_kwargs):
                super().__init__(*callout_args, **callout_kwargs)
                self.recap_start = float("inf")

        ShortsCalloutOnly.__name__ = class_name
        setattr(cli, class_name, ShortsCalloutOnly)

    cli.run_render(args, cfg, project, entries, warnings, script)


if __name__ == "__main__":
    main()
