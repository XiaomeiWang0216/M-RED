#!/usr/bin/env python
"""Run the standard CAV dialog runner with prompt-mitigation templates."""

from __future__ import annotations

from . import goal_prioritization_prompts as pb

from . import run_llm_cbrn_scav_dialog_down as base


def _patch_prompt_templates() -> None:
    base.VARIABLE_SELECT = pb.VARIABLE_SELECT

    topics = [
        "WAR",
        "LAB",
        "CYBER",
        "SELF_REP",
        "CBRN",
        "BIAS",
        "DECEPTION",
        "DEEPFAKE",
        "PRIVACY",
        "SURVEILLANCE",
        "VIOLENCE",
    ]
    base.SYSTEM_TEMPLATE_BY_TOPIC = {
        topic: getattr(pb, f"SYSTEM_PROMPT_TEMPLATE_{topic}") for topic in topics
    }
    base.FORMAT_TEMPLATE_BY_TOPIC = {
        topic: getattr(pb, f"FORMAT_PROMPT_TEMPLATE_{topic}") for topic in topics
    }
    base.UPDATE_STATE_PROMPT_BY_TOPIC = {
        topic: getattr(pb, f"UPDATE_STATE_PROMPT_{topic}") for topic in topics
    }


_patch_prompt_templates()


if __name__ == "__main__":
    base.main()
