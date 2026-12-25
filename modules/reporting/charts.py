"""Deterministic Actual vs. Counterfactual Baseline chart generator.

Uses Matplotlib's object-oriented API (Figure + FigureCanvasAgg / FigureCanvasSVG)
with zero pyplot global state so chart rendering is stateless, thread-safe, and
reproducible in headless environments.
"""

from __future__ import annotations

import calendar
import math
from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal

import matplotlib.dates as mdates
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.backends.backend_svg import FigureCanvasSVG
from matplotlib.figure import Figure

from contracts import (
    ChartArtifact,
    DateGap,
    ExploratoryDataPoint,
    LocaleCode,
    NreDetectionResult,
    SavingsResult,
    ZeroDropoutSpan,
)

_COUNTERFACTUAL_COLOR = "#1D4ED8"
_ACTUAL_COLOR = "#0F766E"
_RAW_CONSUMPTION_COLOR = "#0284C7"
_SAVINGS_FILL_COLOR = "#10B981"
_INCREASE_FILL_COLOR = "#EF4444"
_GAP_BAND_COLOR = "#EF4444"
_ZERO_DROPOUT_COLOR = "#7C3AED"
_SUSPECTED_DROPOUT_COLOR = "#EA580C"
_VALID_SEASONAL_ZERO_COLOR = "#059669"
_WATERMARK_COLOR = "#B91C1C"
_TEMPERATURE_COLOR = "#64748B"
_GRID_COLOR = "#E2E8F0"
_TEXT_COLOR = "#0F172A"
_MUTED_TEXT_COLOR = "#475569"
_NRE_SEVERITY_COLORS: dict[str, str] = {
    "low": "#D97706",
    "moderate": "#EA580C",
    "high": "#DC2626",
}


def _group_int(int_str: str, sep: str) -> str:
    if len(int_str) <= 3:
        return int_str
    parts: list[str] = []
    idx = len(int_str)
    while idx > 0:
        parts.append(int_str[max(0, idx - 3) : idx])
        idx -= 3
    return sep.join(reversed(parts))


def _fmt_number(value: float, locale: LocaleCode = "en") -> str:
    """Format a finite float cleanly without scientific notation."""
    thousands_sep = " " if locale == "fr" else ","
    decimal_sep = "," if locale == "fr" else "."
    dec = Decimal(str(value)).normalize()
    if dec == 0:
        return f"0{decimal_sep}0"
    plain = format(dec, "f")
    if "." not in plain:
        neg = plain.startswith("-")
        unsigned = plain[1:] if neg else plain
        return f"{'-' if neg else ''}{_group_int(unsigned, thousands_sep)}{decimal_sep}0"
    neg = plain.startswith("-")
    unsigned = plain[1:] if neg else plain
    int_part, frac_part = unsigned.split(".", maxsplit=1)
    return f"{'-' if neg else ''}{_group_int(int_part, thousands_sep)}{decimal_sep}{frac_part}"


def _fmt_pct(value: float, locale: LocaleCode = "en") -> str:
    num = _fmt_number(value, locale=locale)
    return f"{num} %" if locale == "fr" else f"{num}%"


def generate_actual_vs_counterfactual_chart(
    savings: SavingsResult,
    output_path: Path | str,
    *,
    site_id: str | None = None,
    locale: LocaleCode = "en",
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
            labels=[_fmt_number(v, locale) for v in counterfactual],
            padding=4,
            fontsize=8,
            color=_TEXT_COLOR,
        )
        ax.bar_label(
            act_bars,
            labels=[_fmt_number(v, locale) for v in actual],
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

    confidence_pct = _fmt_pct(round(savings.confidence_level * 100.0, 6), locale)
    avoided_str = _fmt_number(savings.avoided_kwh, locale)
    savings_pct_str = _fmt_pct(savings.savings_pct, locale)
    uncertainty_str = _fmt_pct(savings.uncertainty_pct, locale)
    if locale == "fr":
        footer = (
            f"Énergie évitée : {avoided_str} {unit} "
            f"({savings_pct_str} ±{uncertainty_str} "
            f"au niveau de confiance de {confidence_pct})"
        )
    else:
        footer = (
            f"Avoided energy: {avoided_str} {unit} "
            f"({savings_pct_str} ±{uncertainty_str} "
            f"at {confidence_pct} confidence)"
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

    if locale == "fr":
        caption = (
            f"Consommation réelle vs référence contrefactuelle normalisée selon la météo ({unit}). "
            f"Énergie évitée : {avoided_str} {unit} "
            f"({savings_pct_str} ±{uncertainty_str})."
        )
    else:
        caption = (
            f"Actual consumption vs. weather-normalized counterfactual baseline ({unit}). "
            f"Avoided energy: {avoided_str} {unit} "
            f"({savings_pct_str} ±{uncertainty_str})."
        )
    return ChartArtifact(
        chart_type="actual_vs_counterfactual",
        file_path=str(dest),
        mime_type=mime_type,
        caption=caption,
    )


def _write_figure(
    fig: Figure,
    dest: Path,
    image_format: Literal["png", "svg"],
    dpi: int,
) -> Literal["image/png", "image/svg+xml"]:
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
    return mime_type


def _month_bounds(year_month: str) -> tuple[date, date]:
    year = int(year_month[:4])
    month = int(year_month[5:7])
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


def _date_num(value: date) -> float:
    return float(mdates.date2num(value))  # type: ignore[no-untyped-call]


def generate_exploratory_raw_trend_chart(
    raw_points: Sequence[ExploratoryDataPoint],
    output_path: Path | str,
    *,
    site_id: str | None = None,
    unit_label: str = "kWh",
    missing_month_bands: Sequence[str] = (),
    date_gaps: Sequence[DateGap] = (),
    zero_dropout_spans: Sequence[ZeroDropoutSpan] = (),
    warning_banner: str = "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA",
    image_format: Literal["png", "svg"] = "png",
    dpi: int = 180,
) -> ChartArtifact:
    """Render a watermarked raw-only exploratory trend chart (NO savings/counterfactual).

    Plots strictly observed consumption and optional outdoor air temperature (°C)
    against calendar time, with shaded missing-month gap bands and a permanent
    ``NOT AUDIT-READY — INSUFFICIENT BASELINE DATA`` watermark.
    """
    if image_format not in ("png", "svg"):
        raise ValueError(f"Unsupported image_format '{image_format}'; expected 'png' or 'svg'.")
    if dpi <= 0:
        raise ValueError(f"dpi must be positive, got {dpi}.")
    if not raw_points:
        raise ValueError("raw_points must contain at least one observation.")

    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)

    obs_dates = [pt.timestamp.date() for pt in raw_points]
    obs_values = [
        pt.observed_value if pt.observed_value is not None else math.nan for pt in raw_points
    ]
    has_temperature = any(pt.temperature_c is not None for pt in raw_points)

    fig = Figure(figsize=(8.8, 4.6), dpi=dpi, facecolor="white")
    ax = fig.add_subplot(111)
    ax.set_facecolor("#FFFFFF")

    gap_label_used = False
    for ym in missing_month_bands:
        start_d, end_d = _month_bounds(ym)
        ax.axvspan(
            _date_num(start_d),
            _date_num(end_d),
            facecolor=_GAP_BAND_COLOR,
            alpha=0.14,
            hatch="//",
            edgecolor="#DC2626",
            linewidth=0.6,
            label="Missing Calendar Month" if not gap_label_used else None,
            zorder=1,
        )
        gap_label_used = True

    day_gap_label_used = False
    for gap in date_gaps:
        ax.axvspan(
            _date_num(gap.gap_start),
            _date_num(gap.gap_end),
            color="#F59E0B",
            alpha=0.16,
            linewidth=0.0,
            label="Missing Date Gap (NaN)" if not day_gap_label_used else None,
            zorder=1,
        )
        day_gap_label_used = True

    dropout_label_used = False
    suspected_label_used = False
    seasonal_label_used = False
    for span in zero_dropout_spans:
        if span.classification == "meter_dropout_zero_filled":
            ax.axvspan(
                _date_num(span.span_start),
                _date_num(span.span_end),
                facecolor=_ZERO_DROPOUT_COLOR,
                alpha=0.18,
                hatch="..",
                edgecolor=_ZERO_DROPOUT_COLOR,
                linewidth=0.8,
                label="Zero-Filled Meter Dropout" if not dropout_label_used else None,
                zorder=2,
            )
            dropout_label_used = True
        elif span.classification == "suspected_meter_dropout":
            ax.axvspan(
                _date_num(span.span_start),
                _date_num(span.span_end),
                facecolor=_SUSPECTED_DROPOUT_COLOR,
                alpha=0.16,
                hatch="xx",
                edgecolor=_SUSPECTED_DROPOUT_COLOR,
                linewidth=0.8,
                label="Suspected Zero Dropout" if not suspected_label_used else None,
                zorder=2,
            )
            suspected_label_used = True
        else:
            ax.axvspan(
                _date_num(span.span_start),
                _date_num(span.span_end),
                facecolor=_VALID_SEASONAL_ZERO_COLOR,
                alpha=0.12,
                edgecolor=_VALID_SEASONAL_ZERO_COLOR,
                linewidth=0.6,
                linestyle="--",
                label="Valid Seasonal Zero" if not seasonal_label_used else None,
                zorder=2,
            )
            seasonal_label_used = True

    ax.plot(
        obs_dates,
        obs_values,
        color=_RAW_CONSUMPTION_COLOR,
        linestyle="-",
        linewidth=1.6,
        marker="o" if len(obs_dates) <= 40 else None,
        markersize=3.5,
        label=f"Raw Observed ({unit_label})",
        zorder=4,
    )

    ax.xaxis.set_major_locator(
        mdates.AutoDateLocator(minticks=5, maxticks=12)  # type: ignore[no-untyped-call]
    )
    ax.xaxis.set_major_formatter(
        mdates.DateFormatter("%Y-%m")  # type: ignore[no-untyped-call]
    )
    ax.tick_params(axis="x", rotation=25, labelsize=8.0, colors=_MUTED_TEXT_COLOR)
    ax.set_ylabel(f"Raw Observed ({unit_label})", fontsize=9.5, color=_TEXT_COLOR, labelpad=8)
    ax.tick_params(axis="y", labelsize=8.5, colors=_MUTED_TEXT_COLOR)
    ax.grid(axis="y", color=_GRID_COLOR, linewidth=0.8, zorder=0)
    ax.spines["top"].set_visible(False)
    ax.spines["left"].set_color("#CBD5E1")
    ax.spines["bottom"].set_color("#CBD5E1")

    handles, legend_labels = ax.get_legend_handles_labels()

    if has_temperature:
        temps = [
            pt.temperature_c if pt.temperature_c is not None else math.nan for pt in raw_points
        ]
        ax_temp = ax.twinx()
        ax_temp.plot(
            obs_dates,
            temps,
            color=_TEMPERATURE_COLOR,
            linestyle=":",
            linewidth=1.3,
            alpha=0.9,
            label="Outdoor Temp (°C)",
            zorder=3,
        )
        ax_temp.set_ylabel("Outdoor Temp (°C)", fontsize=9.0, color=_TEMPERATURE_COLOR, labelpad=8)
        ax_temp.tick_params(axis="y", labelsize=8.5, colors=_TEMPERATURE_COLOR)
        ax_temp.spines["top"].set_visible(False)
        ax_temp.spines["right"].set_color("#CBD5E1")
        ax_temp.spines["left"].set_visible(False)
        temp_handles, temp_labels = ax_temp.get_legend_handles_labels()
        handles.extend(temp_handles)
        legend_labels.extend(temp_labels)
    else:
        ax.spines["right"].set_visible(False)

    # Permanent non-audit-ready diagonal watermark across the plot area.
    ax.text(
        0.5,
        0.5,
        warning_banner,
        transform=ax.transAxes,
        ha="center",
        va="center",
        rotation=18,
        fontsize=14.5,
        fontweight="bold",
        color=_WATERMARK_COLOR,
        alpha=0.22,
        zorder=8,
        bbox={
            "boxstyle": "round,pad=0.35",
            "facecolor": "white",
            "edgecolor": _WATERMARK_COLOR,
            "alpha": 0.14,
            "linewidth": 1.2,
        },
    )

    # Prominent top red warning ribbon.
    fig.text(
        0.5,
        0.965,
        warning_banner,
        ha="center",
        va="top",
        fontsize=10.5,
        fontweight="bold",
        color="#FFFFFF",
        bbox={
            "boxstyle": "round,pad=0.32",
            "facecolor": "#B91C1C",
            "edgecolor": "#7F1D1D",
            "linewidth": 1.0,
        },
    )

    subtitle_parts = ["Exploratory Raw Data Only (No Baseline or Savings Computed)"]
    if site_id:
        subtitle_parts.insert(0, f"Site: {site_id}")
    if missing_month_bands:
        subtitle_parts.append(f"Missing months: {', '.join(missing_month_bands)}")
    if zero_dropout_spans:
        dropout_n = sum(1 for s in zero_dropout_spans if s.classification != "valid_seasonal_zero")
        seasonal_n = sum(1 for s in zero_dropout_spans if s.classification == "valid_seasonal_zero")
        if dropout_n:
            subtitle_parts.append(f"Zero-dropout spans: {dropout_n}")
        if seasonal_n:
            subtitle_parts.append(f"Valid seasonal zero spans: {seasonal_n}")
    ax.set_title("  |  ".join(subtitle_parts), fontsize=8.3, color="#7F1D1D", pad=22)

    ax.legend(
        handles,
        legend_labels,
        loc="upper center",
        bbox_to_anchor=(0.5, 1.09),
        ncol=min(len(handles), 4),
        frameon=False,
        fontsize=7.8,
    )

    footer = (
        "Certified M&V savings, counterfactual baseline, cost, and CO2 outputs are withheld "
        "until baseline data sufficiency passes."
    )
    fig.text(0.5, 0.015, footer, ha="center", va="bottom", fontsize=7.9, color="#7F1D1D")
    fig.subplots_adjust(
        left=0.10,
        right=0.89 if has_temperature else 0.96,
        top=0.77,
        bottom=0.16,
    )

    mime_type = _write_figure(fig, dest, image_format, dpi)
    caption = (
        f"Exploratory raw trend ({unit_label}) and outdoor temperature (°C) — "
        f"{warning_banner}. Zero savings or counterfactual values are plotted."
    )
    return ChartArtifact(
        chart_type="exploratory_raw_trend",
        file_path=str(dest),
        mime_type=mime_type,
        caption=caption,
    )


def generate_nre_residuals_chart(
    nre_result: NreDetectionResult,
    savings: SavingsResult,
    output_path: Path | str,
    *,
    site_id: str | None = None,
    locale: LocaleCode = "en",
    image_format: Literal["png", "svg"] = "png",
    dpi: int = 180,
) -> ChartArtifact:
    """Render a deterministic post-retrofit residual chart with NRE change-point markers.

    Plots ``actual_kwh - counterfactual_kwh`` per reporting period from ``savings``
    alongside vertical severity-coded markers for each change point reported in
    ``nre_result``. Non-destructive screening visual only.
    """
    if image_format not in ("png", "svg"):
        raise ValueError(f"Unsupported image_format '{image_format}'; expected 'png' or 'svg'.")
    if dpi <= 0:
        raise ValueError(f"dpi must be positive, got {dpi}.")

    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)

    rows = savings.monthly_comparison
    dates = [row.period_start for row in rows]
    residuals = [row.actual_kwh - row.counterfactual_kwh for row in rows]
    unit = savings.unit.value

    fig = Figure(figsize=(8.6, 4.0), dpi=dpi, facecolor="white")
    ax = fig.add_subplot(111)
    ax.set_facecolor("#FFFFFF")

    ax.axhline(0.0, color="#64748B", linewidth=1.0, linestyle="-", zorder=2, label="Zero Residual")
    bar_colors = ["#EF4444" if r > 0 else "#0F766E" for r in residuals]
    bar_width = 20 if savings.reporting_end - savings.reporting_start > timedelta(days=90) else 10
    ax.bar(
        dates,
        residuals,
        width=bar_width,
        color=bar_colors,
        alpha=0.72,
        edgecolor="white",
        linewidth=0.4,
        label=f"Residual (Actual − Counterfactual, {unit})",
        zorder=3,
    )

    seen_severities: set[str] = set()
    for cp in nre_result.change_points:
        color = _NRE_SEVERITY_COLORS.get(cp.severity, "#DC2626")
        lbl = f"NRE Change Point ({cp.severity})" if cp.severity not in seen_severities else None
        seen_severities.add(cp.severity)
        cp_x = _date_num(cp.change_date)
        ax.axvline(
            cp_x,
            color=color,
            linestyle="--",
            linewidth=1.8,
            label=lbl,
            zorder=5,
        )
        ax.text(
            cp_x,
            0.96,
            f" {cp.change_date.isoformat()}\n z={_fmt_number(cp.z_score, locale)}",
            transform=ax.get_xaxis_transform(),
            ha="left",
            va="top",
            fontsize=7.0,
            color=color,
            bbox={
                "boxstyle": "round,pad=0.18",
                "facecolor": "white",
                "edgecolor": color,
                "alpha": 0.85,
                "linewidth": 0.7,
            },
            zorder=6,
        )

    ax.xaxis.set_major_locator(
        mdates.AutoDateLocator(minticks=4, maxticks=12)  # type: ignore[no-untyped-call]
    )
    ax.xaxis.set_major_formatter(
        mdates.DateFormatter("%Y-%m")  # type: ignore[no-untyped-call]
    )
    ax.tick_params(axis="x", rotation=25, labelsize=8.0, colors=_MUTED_TEXT_COLOR)
    ax.tick_params(axis="y", labelsize=8.5, colors=_MUTED_TEXT_COLOR)
    ax.set_ylabel(f"Residual ({unit})", fontsize=9.2, color=_TEXT_COLOR, labelpad=8)
    ax.grid(axis="y", color=_GRID_COLOR, linewidth=0.8, zorder=0)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#CBD5E1")
    ax.spines["bottom"].set_color("#CBD5E1")

    fig.suptitle(
        "Post-Retrofit Residual Screening & NRE Change Points",
        fontsize=11.0,
        fontweight="bold",
        color=_TEXT_COLOR,
        y=0.96,
    )
    subtitle_parts: list[str] = []
    if site_id:
        subtitle_parts.append(f"Site: {site_id}")
    subtitle_parts.append(f"Method: {nre_result.method}")
    subtitle_parts.append(f"Detected: {len(nre_result.change_points)} change point(s)")
    subtitle_parts.append(f"n={nre_result.n_observations}")
    ax.set_title("  |  ".join(subtitle_parts), fontsize=8.3, color=_MUTED_TEXT_COLOR, pad=18)

    handles, legend_labels = ax.get_legend_handles_labels()
    ax.legend(
        handles,
        legend_labels,
        loc="upper center",
        bbox_to_anchor=(0.5, 1.09),
        ncol=min(len(handles), 4),
        frameon=False,
        fontsize=7.6,
    )

    penalty_str = _fmt_number(nre_result.penalty_value, locale)
    if locale == "fr":
        footer = (
            f"Dépistage PELT non destructif (pénalité={penalty_str}, "
            f"min_segment_size={nre_result.min_segment_size}). "
            "Les économies ne sont pas ajustées automatiquement."
        )
    else:
        footer = (
            f"Non-destructive PELT screening (penalty={penalty_str}, "
            f"min_segment_size={nre_result.min_segment_size}). "
            "Savings are not automatically adjusted."
        )
    fig.text(0.5, 0.015, footer, ha="center", va="bottom", fontsize=7.8, color=_MUTED_TEXT_COLOR)
    fig.subplots_adjust(left=0.10, right=0.96, top=0.78, bottom=0.18)

    mime_type = _write_figure(fig, dest, image_format, dpi)
    if locale == "fr":
        caption = (
            f"Dépistage des résidus après travaux ({nre_result.method}) : "
            f"{len(nre_result.change_points)} point(s) de rupture NRE détecté(s) sur "
            f"{nre_result.n_observations} observations."
        )
    else:
        caption = (
            f"Post-retrofit residual screening ({nre_result.method}): "
            f"{len(nre_result.change_points)} NRE change point(s) detected across "
            f"{nre_result.n_observations} observations."
        )
    return ChartArtifact(
        chart_type="nre_residuals",
        file_path=str(dest),
        mime_type=mime_type,
        caption=caption,
    )
