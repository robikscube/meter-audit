"""Deterministic Actual vs. Counterfactual Baseline chart generator.

Uses Matplotlib's object-oriented API (Figure + FigureCanvasAgg / FigureCanvasSVG)
with zero pyplot global state so chart rendering is stateless, thread-safe, and
reproducible in headless environments.
"""

from __future__ import annotations

import math
from decimal import Decimal
from pathlib import Path
from typing import Literal

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.backends.backend_svg import FigureCanvasSVG
from matplotlib.figure import Figure

from contracts import ChartArtifact, SavingsResult

_COUNTERFACTUAL_COLOR = "#1D4ED8"
_ACTUAL_COLOR = "#0F766E"
_SAVINGS_FILL_COLOR = "#10B981"
_INCREASE_FILL_COLOR = "#EF4444"
_TEMPERATURE_COLOR = "#64748B"
_GRID_COLOR = "#E2E8F0"
_TEXT_COLOR = "#0F172A"
_MUTED_TEXT_COLOR = "#475569"


def _fmt_number(value: float) -> str:
    """Format a finite float cleanly without scientific notation."""
    dec = Decimal(str(value)).normalize()
    if dec == 0:
        return "0.0"
    plain = format(dec, "f")
    if "." not in plain:
        return f"{int(plain):,}.0"
    neg = plain.startswith("-")
    unsigned = plain[1:] if neg else plain
    int_part, frac_part = unsigned.split(".", maxsplit=1)
    return f"{'-' if neg else ''}{int(int_part):,}.{frac_part}"


def generate_actual_vs_counterfactual_chart(
    savings: SavingsResult,
    output_path: Path | str,
    *,
    site_id: str | None = None,
    image_format: Literal["png", "svg"] = "png",
    dpi: int = 180,
) -> ChartArtifact:
    """Render a deterministic Actual vs. Counterfactual Baseline chart.

    Parameters
    ----------
    savings:
        Frozen ``SavingsResult`` contract containing monthly comparison rows and
        headline savings/uncertainty figures.
    output_path:
        Destination file path for the rendered PNG or SVG image.
    site_id:
        Optional building/site identifier shown in the chart subtitle.
    image_format:
        Output image format: ``"png"`` or ``"svg"``.
    dpi:
        Resolution for PNG rendering (ignored for SVG).

    Returns
    -------
    ChartArtifact
        Frozen contract metadata pointing to the generated chart file.
    """
    if image_format not in ("png", "svg"):
        raise ValueError(f"Unsupported image_format '{image_format}'; expected 'png' or 'svg'.")
    if dpi <= 0:
        raise ValueError(f"dpi must be positive, got {dpi}.")

    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)

    rows = savings.monthly_comparison
    labels = [row.period_start.strftime("%Y-%m") for row in rows]
    positions = list(range(len(rows)))
    counterfactual = [row.counterfactual_kwh for row in rows]
    actual = [row.actual_kwh for row in rows]
    unit = savings.unit.value
    has_temperature = any(row.avg_temperature_c is not None for row in rows)

    fig = Figure(figsize=(8.6, 4.4), dpi=dpi, facecolor="white")
    ax = fig.add_subplot(111)
    ax.set_facecolor("#FFFFFF")

    if len(rows) == 1:
        bar_width = 0.34
        cf_bars = ax.bar(
            [p - bar_width / 2 for p in positions],
            counterfactual,
            width=bar_width,
            color=_COUNTERFACTUAL_COLOR,
            alpha=0.88,
            label=f"Counterfactual Baseline ({unit})",
            zorder=3,
        )
        act_bars = ax.bar(
            [p + bar_width / 2 for p in positions],
            actual,
            width=bar_width,
            color=_ACTUAL_COLOR,
            alpha=0.92,
            label=f"Actual Consumption ({unit})",
            zorder=3,
        )
        ax.bar_label(
            cf_bars,
            labels=[_fmt_number(v) for v in counterfactual],
            padding=4,
            fontsize=8,
            color=_TEXT_COLOR,
        )
        ax.bar_label(
            act_bars,
            labels=[_fmt_number(v) for v in actual],
            padding=4,
            fontsize=8,
            color=_TEXT_COLOR,
        )
        y_max = max(max(counterfactual), max(actual), 0.0)
        if y_max > 0.0:
            ax.set_ylim(top=y_max * 1.18)
    else:
        ax.plot(
            positions,
            counterfactual,
            color=_COUNTERFACTUAL_COLOR,
            linestyle="--",
            linewidth=2.0,
            marker="o",
            markersize=5.0,
            label=f"Counterfactual Baseline ({unit})",
            zorder=4,
        )
        ax.plot(
            positions,
            actual,
            color=_ACTUAL_COLOR,
            linestyle="-",
            linewidth=2.2,
            marker="s",
            markersize=4.8,
            label=f"Actual Consumption ({unit})",
            zorder=5,
        )
        ax.fill_between(
            positions,
            actual,
            counterfactual,
            where=[cf >= act for cf, act in zip(counterfactual, actual, strict=True)],
            interpolate=True,
            color=_SAVINGS_FILL_COLOR,
            alpha=0.18,
            label="Avoided Energy (Savings)",
            zorder=2,
        )
        ax.fill_between(
            positions,
            actual,
            counterfactual,
            where=[act > cf for cf, act in zip(counterfactual, actual, strict=True)],
            interpolate=True,
            color=_INCREASE_FILL_COLOR,
            alpha=0.18,
            label="Increased Usage",
            zorder=2,
        )

    ax.set_xticks(positions)
    rotation = 30 if len(rows) > 8 else 0
    ha = "right" if rotation > 0 else "center"
    ax.set_xticklabels(labels, rotation=rotation, ha=ha, fontsize=8.5, color=_MUTED_TEXT_COLOR)
    ax.set_ylabel(f"Energy ({unit})", fontsize=9.5, color=_TEXT_COLOR, labelpad=8)
    ax.tick_params(axis="y", labelsize=8.5, colors=_MUTED_TEXT_COLOR)
    ax.grid(axis="y", color=_GRID_COLOR, linewidth=0.8, zorder=0)
    ax.spines["top"].set_visible(False)
    ax.spines["left"].set_color("#CBD5E1")
    ax.spines["bottom"].set_color("#CBD5E1")

    handles, legend_labels = ax.get_legend_handles_labels()

    if has_temperature:
        temps = [
            row.avg_temperature_c if row.avg_temperature_c is not None else math.nan for row in rows
        ]
        ax_temp = ax.twinx()
        ax_temp.plot(
            positions,
            temps,
            color=_TEMPERATURE_COLOR,
            linestyle=":",
            linewidth=1.5,
            marker="^",
            markersize=4.0,
            alpha=0.85,
            label="Avg Outdoor Temp (°C)",
            zorder=3,
        )
        ax_temp.set_ylabel(
            "Avg Outdoor Temp (°C)", fontsize=9.0, color=_TEMPERATURE_COLOR, labelpad=8
        )
        ax_temp.tick_params(axis="y", labelsize=8.5, colors=_TEMPERATURE_COLOR)
        ax_temp.spines["top"].set_visible(False)
        ax_temp.spines["right"].set_color("#CBD5E1")
        ax_temp.spines["left"].set_visible(False)
        temp_handles, temp_labels = ax_temp.get_legend_handles_labels()
        handles.extend(temp_handles)
        legend_labels.extend(temp_labels)
    else:
        ax.spines["right"].set_visible(False)

    title = "Actual Consumption vs. Weather-Normalized Counterfactual Baseline"
    fig.suptitle(title, fontsize=11.5, fontweight="bold", color=_TEXT_COLOR, y=0.96)

    subtitle_parts: list[str] = []
    if site_id:
        subtitle_parts.append(f"Site: {site_id}")
    subtitle_parts.append(f"Model: {savings.baseline_model_id}")
    subtitle_parts.append(
        f"Period: {savings.reporting_start.isoformat()} to {savings.reporting_end.isoformat()}"
    )
    ax.set_title("  |  ".join(subtitle_parts), fontsize=8.5, color=_MUTED_TEXT_COLOR, pad=18)

    ax.legend(
        handles,
        legend_labels,
        loc="upper center",
        bbox_to_anchor=(0.5, 1.07),
        ncol=min(len(handles), 4),
        frameon=False,
        fontsize=8.0,
    )

    confidence_pct = _fmt_number(round(savings.confidence_level * 100.0, 6))
    footer = (
        f"Avoided energy: {_fmt_number(savings.avoided_kwh)} {unit} "
        f"({_fmt_number(savings.savings_pct)}% ±{_fmt_number(savings.uncertainty_pct)}% "
        f"at {confidence_pct}% confidence)"
    )
    fig.text(0.5, 0.018, footer, ha="center", va="bottom", fontsize=8.2, color=_MUTED_TEXT_COLOR)
    fig.subplots_adjust(
        left=0.10,
        right=0.89 if has_temperature else 0.96,
        top=0.79,
        bottom=0.17 if rotation > 0 else 0.14,
    )

    if image_format == "png":
        FigureCanvasAgg(fig)
        fig.savefig(str(dest), format="png", dpi=dpi)
        mime_type: Literal["image/png", "image/svg+xml"] = "image/png"
    else:
        FigureCanvasSVG(fig)
        fig.savefig(str(dest), format="svg")
        mime_type = "image/svg+xml"

    if not dest.exists() or dest.stat().st_size == 0:
        raise RuntimeError(f"Failed to write non-empty chart artifact to '{dest}'.")

    caption = (
        f"Actual consumption vs. weather-normalized counterfactual baseline ({unit}). "
        f"Avoided energy: {_fmt_number(savings.avoided_kwh)} {unit} "
        f"({_fmt_number(savings.savings_pct)}% ±{_fmt_number(savings.uncertainty_pct)}%)."
    )
    return ChartArtifact(
        chart_type="actual_vs_counterfactual",
        file_path=str(dest),
        mime_type=mime_type,
        caption=caption,
    )
