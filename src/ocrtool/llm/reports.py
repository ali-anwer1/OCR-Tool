"""Markdown validation report renderers for requirements and templates."""

from __future__ import annotations

import json

from ocrtool.schemas import RequirementsOutput, TemplateOutput
from ocrtool.templates import TemplateSpec


def render_validation_report(output: RequirementsOutput, low_conf_threshold: float) -> str:
    """Build validation_report.md summarizing verification, mismatches, and timings."""
    lines: list[str] = [
        "# Requirements Extraction & Validation Report",
        "",
    ]
    if output.incomplete:
        lines.extend(
            [
                "> **INCOMPLETE RUN:** One or more LLM chunks failed; results below reflect "
                "partial extraction from the chunks that succeeded.",
                "",
            ]
        )

    lines.extend(
        [
            f"- **Generated at:** `{output.generated_at}`",
            f"- **Source:** `{output.source_elements_file}`",
            f"- **Model:** `{output.model}` (`think={output.think_enabled}`, `num_ctx={output.num_ctx}`)",
            f"- **Total requirements extracted:** {output.summary.get('total', 0)}",
            f"- **Verified:** {output.summary.get('verified', 0)}",
            f"- **Unsupported / mismatched:** {output.summary.get('unsupported_or_mismatched', 0)} "
            f"(value_mismatch={output.summary.get('value_mismatch', 0)}, "
            f"unit_mismatch={output.summary.get('unit_mismatch', 0)}, "
            f"label_unverified={output.summary.get('label_unverified', 0)}, "
            f"missing_id={output.summary.get('missing_id', 0)}, "
            f"empty_citation={output.summary.get('empty_citation', 0)})",
            f"- **Low-confidence citations (< {low_conf_threshold:.2f}):** "
            f"{output.summary.get('low_confidence_warnings', 0)}",
            f"- **Total time:** {output.timings_sec.get('total', 0.0):.2f} s "
            f"(LLM: {output.timings_sec.get('llm_total', 0.0):.2f} s)",
            "",
            "## LLM Call Timings",
            "",
            "| Chunk | Pages | Chars Sent | Status | Wall Time (s) | Prompt Tokens | Output Tokens | Output tok/s | Error |",
            "|---:|---|---:|---|---:|---:|---:|---:|---|",
        ]
    )

    for call in output.llm_calls:
        pg_str = ", ".join(str(p) for p in call.pages)
        err_str = call.error.replace("|", "/") if call.error else "-"
        lines.append(
            f"| {call.chunk_index} | {pg_str} | {call.chars_sent} | {call.status} | "
            f"{call.wall_time_sec:.2f} | {call.prompt_eval_count} | "
            f"{call.eval_count} | {call.tokens_per_sec:.2f} | {err_str} |"
        )

    verified = [r for r in output.requirements if r.status == "verified"]
    flagged = [r for r in output.requirements if r.status != "verified"]
    low_conf = [r for r in verified if r.low_confidence_warning]

    lines.extend(["", "## Verified Requirements", ""])
    if verified:
        lines.extend(
            [
                "| Requirement | Value | Unit | Source IDs | Pages | Min OCR Conf |",
                "|---|---|---|---|---|---:|",
            ]
        )
        for r in verified:
            ids_str = ", ".join(r.source_element_ids)
            pg_str = ", ".join(str(p) for p in r.pages)
            conf_str = (
                f"{r.min_ocr_confidence:.3f}" if r.min_ocr_confidence is not None else "N/A"
            )
            warn = " (!)" if r.low_confidence_warning else ""
            crop_note = f" ([crop]({r.crop_file}))" if r.crop_file else ""
            lines.append(
                f"| {r.requirement} | `{r.value}` | {r.unit or '-'} | "
                f"`{ids_str}` | {pg_str} | {conf_str}{warn}{crop_note} |"
            )
    else:
        lines.append("_No verified requirements._")

    lines.extend(["", "## Unsupported or Mismatched Values", ""])
    if flagged:
        for idx, r in enumerate(flagged, start=1):
            lines.append(f"### {idx}. {r.requirement}")
            lines.append(f"- **Status:** `{r.status}`")
            lines.append(f"- **Stated value:** `{r.value}` (unit: `{r.unit}`)")
            lines.append(f"- **Cited IDs:** `{', '.join(r.source_element_ids) or 'NONE'}`")
            lines.append(f"- **Issues:** {'; '.join(r.issues)}")
            if r.crop_file:
                lines.append(f"- **Verification crop:** [{r.crop_file}]({r.crop_file})")
            if r.cited_texts:
                for eid, txt in r.cited_texts.items():
                    lines.append(f"- **Cited `{eid}` text:** `{txt}`")
            lines.append("")
    else:
        lines.append("_All extracted requirements passed citation, value, unit, and label verification._")

    if low_conf:
        lines.extend(["", "## Low-Confidence Verification Warnings", ""])
        for r in low_conf:
            crop_link = f" ([crop]({r.crop_file}))" if r.crop_file else ""
            lines.append(
                f"- **{r.requirement}** (`{r.value}`) — cited `{', '.join(r.source_element_ids)}` "
                f"has min OCR confidence `{r.min_ocr_confidence:.3f}`{crop_link}"
            )

    lines.append("")
    return "\n".join(lines)


def render_template_report(
    output: TemplateOutput,
    spec: TemplateSpec,
    low_conf_threshold: float,
) -> str:
    """Build <template>_report.md summarizing extraction, validation, crops, and timings."""
    lines: list[str] = [
        f"# {spec.display_name} Extraction & Validation Report",
        "",
    ]
    if output.incomplete:
        lines.extend(
            [
                "> **INCOMPLETE RUN:** One or more LLM chunks failed; results below reflect "
                "partial extraction from the chunks that succeeded.",
                "",
            ]
        )

    lines.extend(
        [
            f"- **Generated at:** `{output.generated_at}`",
            f"- **Template:** `{output.template}` (`schema_version={output.schema_version}`)",
            f"- **Source:** `{output.source_file or output.source_elements_file}`",
            f"- **Model:** `{output.model}` (`think={output.think_enabled}`, `num_ctx={output.num_ctx}`)",
            f"- **Total records:** {output.summary.get('total', 0)}",
            f"- **Verified:** {output.summary.get('verified', 0)}",
            f"- **Unsupported / mismatched:** {output.summary.get('unsupported_or_mismatched', 0)} "
            f"(value_mismatch={output.summary.get('value_mismatch', 0)}, "
            f"unit_mismatch={output.summary.get('unit_mismatch', 0)}, "
            f"label_unverified={output.summary.get('label_unverified', 0)}, "
            f"missing_id={output.summary.get('missing_id', 0)}, "
            f"empty_citation={output.summary.get('empty_citation', 0)})",
            f"- **Low-confidence citations (< {low_conf_threshold:.2f}):** "
            f"{output.summary.get('low_confidence_warnings', 0)}",
            f"- **Total time:** {output.timings_sec.get('total', 0.0):.2f} s "
            f"(LLM: {output.timings_sec.get('llm_total', 0.0):.2f} s)",
            "",
            "## LLM Call Timings",
            "",
            "| Chunk | Pages | Chars Sent | Status | Wall Time (s) | Prompt Tokens | Output Tokens | Output tok/s | Error |",
            "|---:|---|---:|---|---:|---:|---:|---:|---|",
        ]
    )

    for call in output.llm_calls:
        pg_str = ", ".join(str(p) for p in call.pages)
        err_str = call.error.replace("|", "/") if call.error else "-"
        lines.append(
            f"| {call.chunk_index} | {pg_str} | {call.chars_sent} | {call.status} | "
            f"{call.wall_time_sec:.2f} | {call.prompt_eval_count} | "
            f"{call.eval_count} | {call.tokens_per_sec:.2f} | {err_str} |"
        )

    verified = [r for r in output.records if r.status == "verified"]
    flagged = [r for r in output.records if r.status != "verified"]
    low_conf = [r for r in verified if r.low_confidence_warning]

    lines.extend(["", "## Verified Records", ""])
    if verified:
        hdr_cols = [hdr for _, hdr in spec.columns] + ["Source IDs", "Pages", "Min OCR Conf"]
        lines.append("| " + " | ".join(hdr_cols) + " |")
        lines.append("|" + "|".join("---" for _ in hdr_cols) + "|")
        for r in verified:
            vals = [str(r.fields.get(k, "")).replace("|", "/") for k, _ in spec.columns]
            ids_str = ", ".join(r.source_element_ids)
            pg_str = ", ".join(str(p) for p in r.pages)
            conf_str = (
                f"{r.min_ocr_confidence:.3f}" if r.min_ocr_confidence is not None else "N/A"
            )
            warn = " (!)" if r.low_confidence_warning else ""
            crop_note = f" ([crop]({r.crop_file}))" if r.crop_file else ""
            lines.append(
                "| " + " | ".join([*vals, f"`{ids_str}`", pg_str, f"{conf_str}{warn}{crop_note}"]) + " |"
            )
    else:
        lines.append("_No verified records._")

    lines.extend(["", "## Unsupported or Mismatched Records", ""])
    if flagged:
        for idx, r in enumerate(flagged, start=1):
            label = spec.summary_label(r) or f"Record {r.row_index}"
            lines.append(f"### {idx}. {label}")
            lines.append(f"- **Status:** `{r.status}`")
            lines.append(f"- **Fields:** `{json.dumps(r.fields, ensure_ascii=False)}`")
            lines.append(f"- **Cited IDs:** `{', '.join(r.source_element_ids) or 'NONE'}`")
            lines.append(f"- **Issues:** {'; '.join(r.issues)}")
            if r.crop_file:
                lines.append(f"- **Verification crop:** [{r.crop_file}]({r.crop_file})")
            if r.cited_texts:
                for eid, txt in r.cited_texts.items():
                    lines.append(f"- **Cited `{eid}` text:** `{txt}`")
            lines.append("")
    else:
        lines.append("_All extracted records passed deterministic verification._")

    if low_conf:
        lines.extend(["", "## Low-Confidence Verification Warnings", ""])
        for r in low_conf:
            label = spec.summary_label(r) or f"Record {r.row_index}"
            crop_link = f" ([crop]({r.crop_file}))" if r.crop_file else ""
            lines.append(
                f"- **{label}** — cited `{', '.join(r.source_element_ids)}` "
                f"has min OCR confidence `{r.min_ocr_confidence:.3f}`{crop_link}"
            )

    lines.append("")
    return "\n".join(lines)
