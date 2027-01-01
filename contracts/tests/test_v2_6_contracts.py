"""Gate 2.6 (v2.6.0) contract tests for MCP App review board, flags, and app-only tools."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from contracts import (
    MCP_APP_MIME_TYPE,
    MCP_APP_RESOURCE_URI,
    NOT_AUDIT_READY_BANNER,
    SCHEMA_VERSION,
    BillTableRow,
    ExecutiveReportPayload,
    ListPreAuditFlagsInput,
    ListPreAuditFlagsOutput,
    MarkupSelection,
    MeterSeries,
    PaginateMeterRowsInput,
    PaginateMeterRowsOutput,
    PreAuditFlag,
    PreAuditFlagsLog,
    ReviewBoardPayload,
    SavePreAuditFlagInput,
    SavePreAuditFlagOutput,
    ToolStatus,
    WeatherSeries,
)
from contracts.tests.factories import (
    make_bill_table_row,
    make_executive_report,
    make_exploratory_trend_payload,
    make_markup_selection,
    make_meter_series,
    make_pre_audit_flag,
    make_pre_audit_flags_log,
    make_review_board_payload,
    make_time_series_plot_point,
    make_weather_series,
)


def test_schema_version_2_6_and_backward_compatibility() -> None:
    assert SCHEMA_VERSION == "2.8.1"
    assert MCP_APP_RESOURCE_URI == "ui://meter-audit/review-board"
    assert MCP_APP_MIME_TYPE == "text/html;profile=mcp-app"
    assert NOT_AUDIT_READY_BANNER == "NOT AUDIT-READY — INSUFFICIENT BASELINE DATA"

    for legacy_version in ("1.0.0", "2.0.0", "2.1.0", "2.2.0", "2.5.0"):
        raw_meter = json.loads(make_meter_series().model_dump_json())
        raw_meter["schema_version"] = legacy_version
        assert MeterSeries.model_validate(raw_meter).schema_version == legacy_version

        raw_weather = json.loads(make_weather_series().model_dump_json())
        raw_weather["schema_version"] = legacy_version
        assert WeatherSeries.model_validate(raw_weather).schema_version == legacy_version

        raw_report = json.loads(make_executive_report().model_dump_json())
        raw_report["schema_version"] = legacy_version
        assert ExecutiveReportPayload.model_validate(raw_report).schema_version == legacy_version

    with pytest.raises(ValidationError):
        MeterSeries.model_validate({**make_meter_series().model_dump(), "schema_version": "3.0.0"})


def test_markup_selection_and_pre_audit_flag_contracts() -> None:
    sel = make_markup_selection()
    assert MarkupSelection.model_validate_json(sel.model_dump_json()) == sel

    with pytest.raises(ValidationError, match="end_date"):
        MarkupSelection.model_validate(
            {
                **sel.model_dump(),
                "start_date": date(2024, 3, 1),
                "end_date": date(2024, 2, 1),
            }
        )

    flag = make_pre_audit_flag()
    assert PreAuditFlag.model_validate_json(flag.model_dump_json()) == flag
    assert flag.source_file == "logs/pre_audit_flags.json"

    with pytest.raises(ValidationError, match="end_date"):
        PreAuditFlag.model_validate(
            {
                **flag.model_dump(),
                "start_date": date(2024, 3, 1),
                "end_date": date(2024, 2, 1),
            }
        )

    with pytest.raises(ValidationError):
        PreAuditFlag.model_validate({**flag.model_dump(), "source_file": "other.json"})

    with pytest.raises(ValidationError):
        PreAuditFlag.model_validate(
            {**flag.model_dump(), "created_at": datetime(2026, 3, 1, 12, 0)}  # noqa: DTZ001
        )

    log = make_pre_audit_flags_log()
    assert PreAuditFlagsLog.model_validate_json(log.model_dump_json()) == log


def test_review_board_payload_fail_closed_invariants() -> None:
    audit_board = make_review_board_payload(mode="audit_ready")
    assert ReviewBoardPayload.model_validate_json(audit_board.model_dump_json()) == audit_board

    exp_board = make_review_board_payload(mode="exploratory")
    assert ReviewBoardPayload.model_validate_json(exp_board.model_dump_json()) == exp_board
    assert exp_board.audit_ready is False
    assert exp_board.export_certified_report_allowed is False
    assert exp_board.warning_banner == NOT_AUDIT_READY_BANNER

    # Exploratory mode MUST fail closed on any leakage of counterfactuals, reports, or export rights
    with pytest.raises(ValidationError, match="audit_ready must be False"):
        ReviewBoardPayload.model_validate({**exp_board.model_dump(), "audit_ready": True})

    with pytest.raises(ValidationError, match="export_certified_report_allowed"):
        ReviewBoardPayload.model_validate(
            {**exp_board.model_dump(), "export_certified_report_allowed": True}
        )

    with pytest.raises(ValidationError, match="warning_banner"):
        ReviewBoardPayload.model_validate({**exp_board.model_dump(), "warning_banner": None})

    with pytest.raises(ValidationError, match="executive_report"):
        ReviewBoardPayload.model_validate(
            {**exp_board.model_dump(), "executive_report": make_executive_report().model_dump()}
        )

    with pytest.raises(ValidationError, match="counterfactual_kwh"):
        ReviewBoardPayload.model_validate(
            {
                **exp_board.model_dump(),
                "series": [make_time_series_plot_point(with_counterfactual=True).model_dump()],
            }
        )

    # Audit-ready mode cannot mix exploratory payload or drop both report & comparison
    with pytest.raises(ValidationError, match="exploratory_trend must be None"):
        ReviewBoardPayload.model_validate(
            {
                **audit_board.model_dump(),
                "exploratory_trend": make_exploratory_trend_payload().model_dump(),
            }
        )

    with pytest.raises(
        ValidationError, match="At least one of executive_report or audit_comparison"
    ):
        ReviewBoardPayload.model_validate(
            {
                **audit_board.model_dump(),
                "executive_report": None,
                "audit_comparison": None,
            }
        )


def test_app_only_tool_contracts() -> None:
    row = make_bill_table_row()
    assert BillTableRow.model_validate_json(row.model_dump_json()) == row

    page_in = PaginateMeterRowsInput(file_path="cleaned/bills.csv", offset=0, limit=50)
    assert PaginateMeterRowsInput.model_validate_json(page_in.model_dump_json()) == page_in

    with pytest.raises(ValidationError):
        PaginateMeterRowsInput(file_path="cleaned/bills.csv", limit=2000)

    page_out = PaginateMeterRowsOutput(
        status=ToolStatus.OK,
        rows=(row,),
        total_rows=10,
        offset=0,
        limit=1,
        has_more=True,
    )
    assert PaginateMeterRowsOutput.model_validate_json(page_out.model_dump_json()) == page_out

    with pytest.raises(ValidationError, match="has_more"):
        PaginateMeterRowsOutput(
            status=ToolStatus.OK,
            rows=(row,),
            total_rows=1,
            offset=0,
            limit=10,
            has_more=True,
        )

    page_err = PaginateMeterRowsOutput(
        status=ToolStatus.VALIDATION_ERROR,
        error_message="Path outside workspace_dir.",
    )
    assert page_err.rows == ()

    flag = make_pre_audit_flag()
    save_in = SavePreAuditFlagInput(flag=flag, site_id="site-syr-01")
    assert SavePreAuditFlagInput.model_validate_json(save_in.model_dump_json()) == save_in

    save_out = SavePreAuditFlagOutput(
        status=ToolStatus.OK,
        flag=flag,
        total_flags=1,
        flags_json_path="logs/pre_audit_flags.json",
        checklist_md_path="logs/pre_audit_checklist.md",
    )
    assert SavePreAuditFlagOutput.model_validate_json(save_out.model_dump_json()) == save_out

    with pytest.raises(ValidationError, match="flags_json_path"):
        SavePreAuditFlagOutput(status=ToolStatus.OK, flag=flag, total_flags=1)

    list_in = ListPreAuditFlagsInput(site_id="site-syr-01")
    assert ListPreAuditFlagsInput.model_validate_json(list_in.model_dump_json()) == list_in

    list_out = ListPreAuditFlagsOutput(
        status=ToolStatus.OK,
        flags=(flag,),
        flags_json_path="logs/pre_audit_flags.json",
        checklist_md_path="logs/pre_audit_checklist.md",
    )
    assert ListPreAuditFlagsOutput.model_validate_json(list_out.model_dump_json()) == list_out

    # Empty flags list is valid on status=ok
    empty_list = ListPreAuditFlagsOutput(
        status=ToolStatus.OK,
        flags=(),
        flags_json_path="logs/pre_audit_flags.json",
        checklist_md_path="logs/pre_audit_checklist.md",
    )
    assert empty_list.flags == ()

    # Ensure naive datetimes rejected in log
    with pytest.raises(ValidationError):
        PreAuditFlagsLog(updated_at=datetime(2026, 3, 1, 12, 0))  # noqa: DTZ001
    assert PreAuditFlagsLog(updated_at=datetime(2026, 3, 1, 12, 0, tzinfo=UTC)).flags == ()
