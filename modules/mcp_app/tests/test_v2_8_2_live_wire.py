"""Gate 2.8.2 (`v2.8.2` `live_wire`) end-to-end SEP-1865 live-wire tests.

Exercises the full production path with ZERO mocked server handlers:
- Real ``create_mcp_server(workspace_dir=...)`` + ``mcp.Client(server)``.
- Exact unmodified ``ui://meter-audit/review-board`` HTML returned by ``read_resource``.
- Real Node 24 + ``jsdom`` SEP-1865 host simulator executing the board's inline JS,
  JSON-RPC 2.0 ``postMessage`` handshake (``ui/initialize`` -> ``ui/notifications/initialized``),
  ``ui/notifications/tool-result`` hydration, app-originated ``tools/call`` proxying to
  the live MCP server (``paginate_meter_rows``, ``save_pre_audit_flag``,
  ``list_pre_audit_flags``, ``delete_pre_audit_flag``, ``export_review_artifact``),
  ``ui/message``, ``ui/update-model-context``, ``ui/notifications/tool-cancelled``, and
  ``ui/resource-teardown``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import math
import os
import shutil
import textwrap
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from mcp import Client
from mcp.types import TextContent, TextResourceContents

from contracts import (
    MCP_APP_RESOURCE_URI,
    NOT_AUDIT_READY_BANNER,
    CompareRetrofitPeriodsOutput,
    DeletePreAuditFlagOutput,
    Granularity,
    PaginateMeterRowsOutput,
    PreAuditFlagsLog,
    ReviewBoardPayload,
    ToolStatus,
    WeatherPoint,
    WeatherSeries,
    WeatherStationMetadata,
)
from modules.mcp_app import MAX_INITIAL_PAYLOAD_BYTES, verify_html_csp_and_design_invariants
from modules.mcp_app.tests.test_v2_8_payload_budget import _make_24mo_hourly_audit_comparison
from modules.mcp_server import create_mcp_server

_REPO_ROOT = Path(__file__).resolve().parents[3]
_JSDOM_PATH = _REPO_ROOT / "packages" / "mcp-app-ui" / "node_modules" / "jsdom"
_HAS_NODE_JSDOM = shutil.which("node") is not None and _JSDOM_PATH.is_dir()

_JSDOM_HARNESS_JS = textwrap.dedent(
    """
    const readline = require("readline");
    const { JSDOM } = require(process.env.MA_JSDOM_PATH);

    let dom = null;
    let mockParent = null;

    function emit(obj) {
      process.stdout.write(JSON.stringify(obj) + "\\n");
    }

    const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
    rl.on("line", (line) => {
      if (!line.trim()) return;
      let cmd;
      try {
        cmd = JSON.parse(line);
      } catch (err) {
        emit({ kind: "cmd_error", id: null, error: String(err) });
        return;
      }

      if (cmd.cmd === "boot") {
        try {
          mockParent = {
            postMessage(msg) {
              emit({ kind: "from_view", msg });
            },
          };
          dom = new JSDOM(cmd.html, {
            runScripts: "dangerously",
            url: "http://localhost/",
            beforeParse(win) {
              Object.defineProperty(win, "parent", {
                value: mockParent,
                configurable: true,
              });
              win.matchMedia = (query) => ({
                matches: false,
                media: query,
                addEventListener() {},
                removeEventListener() {},
                addListener() {},
                removeListener() {},
              });
            },
          });
          emit({ kind: "cmd_ok", id: cmd.id, result: { booted: true } });
        } catch (err) {
          emit({ kind: "cmd_error", id: cmd.id, error: String(err && err.stack || err) });
        }
        return;
      }

      if (cmd.cmd === "post") {
        try {
          const ev = new dom.window.MessageEvent("message", {
            data: cmd.msg,
            source: mockParent,
          });
          dom.window.dispatchEvent(ev);
          setTimeout(() => emit({ kind: "cmd_ok", id: cmd.id, result: { posted: true } }), 15);
        } catch (err) {
          emit({ kind: "cmd_error", id: cmd.id, error: String(err && err.stack || err) });
        }
        return;
      }

      if (cmd.cmd === "eval") {
        try {
          const fn = new dom.window.Function("document", "window", cmd.code);
          const result = fn(dom.window.document, dom.window);
          setTimeout(() => emit({ kind: "cmd_ok", id: cmd.id, result }), 15);
        } catch (err) {
          emit({ kind: "cmd_error", id: cmd.id, error: String(err && err.stack || err) });
        }
        return;
      }

      if (cmd.cmd === "close") {
        if (dom) dom.window.close();
        emit({ kind: "cmd_ok", id: cmd.id, result: { closed: true } });
        process.exit(0);
      }
    });
    """
).strip()


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_daily_csv_and_weather(
    csv_path: Path,
    *,
    start: date,
    days: int,
    site_id: str,
    savings_offset: float = 0.0,
) -> WeatherSeries:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["date,kwh,temp_c,note"]
    w_points: list[WeatherPoint] = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        ts = datetime(day.year, day.month, day.day, tzinfo=UTC)
        temp_c = round(
            12.0 - 15.0 * math.cos(2.0 * math.pi * (day.timetuple().tm_yday - 15) / 365.0),
            3,
        )
        hdd = max(0.0, 18.3 - temp_c)
        cdd = max(0.0, temp_c - 18.3)
        usage = round(max(10.0, 100.0 + 4.0 * hdd + 2.5 * cdd - savings_offset), 4)
        note = "Account: 987654321" if offset == 0 else f"day_{offset}"
        lines.append(f"{day.isoformat()},{usage},{temp_c},{note}")
        w_points.append(WeatherPoint(timestamp=ts, temperature_c=temp_c))
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return WeatherSeries(
        weather_series_id=f"wx-{site_id}-{start.isoformat()}",
        granularity=Granularity.DAILY,
        start_date=start,
        end_date=start + timedelta(days=days - 1),
        missing_temperature_count=0,
        missing_temperature_pct=0.0,
        station=WeatherStationMetadata(
            provider="noaa_ghcnh",
            station_id="USW00014771",
            latitude=43.0392,
            longitude=-76.1351,
            attribution="Test fixture derived weather series",
        ),
        points=tuple(w_points),
    )


def _call_tool_result_to_wire(res: Any) -> dict[str, Any]:
    """Convert an ``mcp.types.CallToolResult`` into exact SEP-1865 JSON-RPC wire shape."""
    return cast(dict[str, Any], json.loads(res.model_dump_json(by_alias=True, exclude_none=True)))


class _Sep1865HostSimulator:
    """Async SEP-1865 host driving unmodified review-board HTML against a live MCP Client."""

    def __init__(
        self,
        *,
        mcp_client: Client,
        host_info: dict[str, str] | None = None,
        host_context: dict[str, Any] | None = None,
        reject_ui_message: bool = False,
        reject_update_context: bool = False,
    ) -> None:
        self.mcp_client = mcp_client
        self.host_info = host_info or {"name": "Claude Desktop", "version": "1.0.0"}
        self.host_context = host_context or {"theme": "dark", "displayMode": "fullscreen"}
        self.reject_ui_message = reject_ui_message
        self.reject_update_context = reject_update_context
        self.proc: asyncio.subprocess.Process | None = None
        self.cmd_seq = 0
        self.pending_cmds: dict[int, asyncio.Future[Any]] = {}
        self.reader_task: asyncio.Task[None] | None = None
        self.view_messages: list[dict[str, Any]] = []
        self.tool_calls: list[dict[str, Any]] = []
        self.init_done = asyncio.Event()
        self.teardown_ack: dict[str, Any] | None = None
        self.teardown_event = asyncio.Event()
        self._tool_call_tasks: set[asyncio.Task[None]] = set()

    async def start(self, html: str) -> None:
        full_env = {**os.environ, "MA_JSDOM_PATH": str(_JSDOM_PATH)}
        self.proc = await asyncio.create_subprocess_exec(
            "node",
            "-e",
            _JSDOM_HARNESS_JS,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=full_env,
        )
        self.reader_task = asyncio.create_task(self._read_loop())
        await self._send_cmd({"cmd": "boot", "html": html})
        await asyncio.wait_for(self.init_done.wait(), timeout=5.0)
        await asyncio.sleep(0.05)

    async def close(self) -> None:
        if self._tool_call_tasks:
            await asyncio.gather(*list(self._tool_call_tasks), return_exceptions=True)
        if self.proc is not None and self.proc.returncode is None:
            try:
                await asyncio.wait_for(self._send_cmd({"cmd": "close"}), timeout=3.0)
            except Exception:
                self.proc.kill()
            await self.proc.wait()
        if self.reader_task is not None:
            self.reader_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.reader_task

    async def _send_cmd(self, payload: dict[str, Any]) -> Any:
        assert self.proc is not None and self.proc.stdin is not None
        self.cmd_seq += 1
        cid = self.cmd_seq
        payload["id"] = cid
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self.pending_cmds[cid] = fut
        self.proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
        await self.proc.stdin.drain()
        return await asyncio.wait_for(fut, timeout=10.0)

    async def post_to_view(self, msg: dict[str, Any]) -> None:
        await self._send_cmd({"cmd": "post", "msg": msg})

    async def eval_dom(self, code: str) -> Any:
        return await self._send_cmd({"cmd": "eval", "code": code})

    async def wait_for_view_method(
        self, method: str, min_count: int = 1, timeout: float = 5.0
    ) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while sum(1 for m in self.view_messages if m.get("method") == method) < min_count:
            if loop.time() > deadline:
                raise TimeoutError(
                    f"Timed out waiting for view method {method!r} (count>={min_count})."
                )
            await asyncio.sleep(0.02)
        if self._tool_call_tasks:
            await asyncio.gather(*list(self._tool_call_tasks), return_exceptions=True)
        await asyncio.sleep(0.05)

    async def wait_for_tool_calls(self, expected_count: int, timeout: float = 5.0) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while len(self.tool_calls) < expected_count:
            if loop.time() > deadline:
                raise TimeoutError(
                    f"Expected {expected_count} tool calls, saw {len(self.tool_calls)}: "
                    f"{[c['name'] for c in self.tool_calls]}"
                )
            await asyncio.sleep(0.02)
        if self._tool_call_tasks:
            await asyncio.gather(*list(self._tool_call_tasks), return_exceptions=True)
        await asyncio.sleep(0.05)

    async def _read_loop(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        while True:
            raw = await self.proc.stdout.readline()
            if not raw:
                break
            event = json.loads(raw.decode("utf-8"))
            kind = event.get("kind")
            if kind == "cmd_ok":
                fut = self.pending_cmds.pop(event["id"], None)
                if fut is not None and not fut.done():
                    fut.set_result(event.get("result"))
            elif kind == "cmd_error":
                fut = self.pending_cmds.pop(event["id"], None)
                if fut is not None and not fut.done():
                    fut.set_exception(RuntimeError(event.get("error", "JSDOM error")))
            elif kind == "from_view":
                msg = event["msg"]
                self.view_messages.append(msg)
                task = asyncio.create_task(self._handle_view_message(msg))
                self._tool_call_tasks.add(task)
                task.add_done_callback(self._tool_call_tasks.discard)

    async def _handle_view_message(self, msg: dict[str, Any]) -> None:
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}

        if method is None and msg_id is not None:
            self.teardown_ack = msg
            self.teardown_event.set()
            return

        if method == "ui/initialize":
            await self.post_to_view(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "protocolVersion": "2026-01-26",
                        "hostInfo": self.host_info,
                        "hostCapabilities": {
                            "serverTools": {},
                            "message": {"text": {}},
                            "updateModelContext": {"text": {}, "structuredContent": {}},
                        },
                        "hostContext": self.host_context,
                    },
                }
            )
            return

        if method == "ui/notifications/initialized":
            self.init_done.set()
            return

        if method == "ui/request-display-mode":
            await self.post_to_view(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {"mode": params.get("mode", "fullscreen")},
                }
            )
            return

        if method == "ui/update-model-context":
            if self.reject_update_context:
                await self.post_to_view(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "error": {"code": -32000, "message": "Host context update rejected."},
                    }
                )
            else:
                await self.post_to_view({"jsonrpc": "2.0", "id": msg_id, "result": {}})
            return

        if method == "ui/message":
            if self.reject_ui_message:
                await self.post_to_view(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {
                            "isError": True,
                            "content": [{"type": "text", "text": "Host chat message denied."}],
                        },
                    }
                )
            else:
                await self.post_to_view({"jsonrpc": "2.0", "id": msg_id, "result": {}})
            return

        if method == "tools/call":
            tool_name = params["name"]
            tool_args = params.get("arguments") or {}
            res = await self.mcp_client.call_tool(tool_name, tool_args)
            wire = _call_tool_result_to_wire(res)
            self.tool_calls.append({"name": tool_name, "arguments": tool_args, "result": wire})
            await self.post_to_view({"jsonrpc": "2.0", "id": msg_id, "result": wire})


def test_open_review_board_contract_budget_metadata_and_errors(tmp_path: Path) -> None:
    """Verify open_review_board tool metadata, <98 KB 24-mo hourly budget, flags & errors."""
    workspace = tmp_path / "workspace"
    (workspace / "raw").mkdir(parents=True)
    server = create_mcp_server(workspace_dir=workspace)
    hourly_cmp = _make_24mo_hourly_audit_comparison()

    async def _run() -> None:
        async with Client(server) as client:
            listed = await client.list_tools()
            by_name = {t.name: t for t in listed.tools}

            ui_tools_with_uri = {
                name
                for name, tool in by_name.items()
                if isinstance(tool.meta, dict)
                and isinstance(tool.meta.get("ui"), dict)
                and tool.meta["ui"].get("resourceUri") == MCP_APP_RESOURCE_URI
            }
            assert ui_tools_with_uri == {
                "open_review_board",
                "paginate_meter_rows",
                "save_pre_audit_flag",
                "list_pre_audit_flags",
                "delete_pre_audit_flag",
                "export_review_artifact",
            }
            for non_ui in (
                "calculate_savings",
                "build_exploratory_trend",
                "compare_retrofit_periods",
            ):
                assert non_ui not in ui_tools_with_uri

            await client.call_tool(
                "save_pre_audit_flag",
                {
                    "site_id": "BDG2-HOURLY",
                    "flag": {
                        "flag_id": "flag-preload-1",
                        "site_id": "BDG2-HOURLY",
                        "target_type": "chart_range",
                        "target_id": "span-1",
                        "target_label": "Jan Cold Snap",
                        "start_date": "2024-01-10",
                        "end_date": "2024-01-15",
                        "category": "nre",
                        "note": "Verify boiler staging during cold snap.",
                        "created_at": "2026-04-01T12:00:00+00:00",
                        "source_file": "logs/pre_audit_flags.json",
                    },
                },
            )

            res = await client.call_tool(
                "open_review_board",
                {"audit_comparison": json.loads(hourly_cmp.model_dump_json())},
            )
            assert res.is_error is False
            assert res.structured_content is not None
            sc_bytes = len(
                json.dumps(res.structured_content, separators=(",", ":")).encode("utf-8")
            )
            wire_bytes = len(
                res.model_dump_json(by_alias=True, exclude_none=True).encode("utf-8")
            )
            assert sc_bytes < MAX_INITIAL_PAYLOAD_BYTES
            assert wire_bytes < MAX_INITIAL_PAYLOAD_BYTES

            payload = ReviewBoardPayload.model_validate(res.structured_content)
            assert payload.mode == "audit_ready"
            assert payload.audit_ready is True
            assert [f.flag_id for f in payload.flags] == ["flag-preload-1"]
            assert res.content and hasattr(res.content[0], "text")
            summary_text = res.content[0].text
            assert "AUDIT-READY" in summary_text
            assert "18000.00 kWh" in summary_text
            assert "15.00%" in summary_text
            assert "CV(RMSE)=9.40%" in summary_text

            err_missing = await client.call_tool("open_review_board", {})
            assert err_missing.is_error is True
            assert err_missing.structured_content is None
            assert isinstance(err_missing.content[0], TextContent)
            assert "open_review_board requires" in err_missing.content[0].text

            failed_cmp = CompareRetrofitPeriodsOutput(
                status=ToolStatus.VALIDATION_ERROR,
                audit_ready=False,
                error_message="Baseline and post periods must not overlap.",
            )
            err_cmp = await client.call_tool(
                "open_review_board",
                {"comparison_output": json.loads(failed_cmp.model_dump_json())},
            )
            assert err_cmp.is_error is True
            assert err_cmp.structured_content is None
            assert isinstance(err_cmp.content[0], TextContent)
            assert "must not overlap" in err_cmp.content[0].text

    asyncio.run(_run())


@pytest.mark.skipif(not _HAS_NODE_JSDOM, reason="Node.js or local jsdom not available")
def test_sep1865_host_simulator_audit_ready_full_live_wire(tmp_path: Path) -> None:
    """Full live-wire E2E: handshake -> tool-result -> paginate -> flag CRUD -> exports."""
    workspace = tmp_path / "workspace"
    raw_dir = workspace / "raw"
    pre_csv = raw_dir / "Acme_Corp_Acct987654321_pre.csv"
    post_csv = raw_dir / "Acme_Corp_Acct987654321_post.csv"
    pre_wx = _write_daily_csv_and_weather(
        pre_csv, start=date(2023, 1, 1), days=365, site_id="SITE-LIVE", savings_offset=0.0
    )
    post_wx = _write_daily_csv_and_weather(
        post_csv, start=date(2024, 1, 1), days=365, site_id="SITE-LIVE", savings_offset=18.0
    )
    pre_sha = _sha256_file(pre_csv)
    post_sha = _sha256_file(post_csv)

    server = create_mcp_server(workspace_dir=workspace)

    async def _run() -> None:
        async with Client(server) as client:
            res_read = await client.read_resource(MCP_APP_RESOURCE_URI)
            first_res = res_read.contents[0]
            assert isinstance(first_res, TextResourceContents)
            html = first_res.text
            assert verify_html_csp_and_design_invariants(html) == []

            cmp_res = await client.call_tool(
                "compare_retrofit_periods",
                {
                    "pre_profile_input": {"file_path": f"raw/{pre_csv.name}"},
                    "post_profile_input": {"file_path": f"raw/{post_csv.name}"},
                    "site_id": "SITE-LIVE",
                    "pre_weather_series": json.loads(pre_wx.model_dump_json()),
                    "post_weather_series": json.loads(post_wx.model_dump_json()),
                    "rate_per_kwh": 0.14,
                    "co2_factor_kg_per_kwh": 0.20,
                    "run_nre_detection": True,
                },
            )
            cmp_out = CompareRetrofitPeriodsOutput.model_validate(cmp_res.structured_content)
            assert cmp_out.status == ToolStatus.OK, cmp_out.error_message
            assert cmp_out.audit_ready is True
            assert cmp_out.audit_comparison is not None
            assert "987654321" not in cmp_out.audit_comparison.reporting_profile.file_path

            board_res = await client.call_tool(
                "open_review_board",
                {"comparison_output": cmp_res.structured_content},
            )
            assert board_res.is_error is False
            assert board_res.structured_content is not None
            wire_res = _call_tool_result_to_wire(board_res)
            assert len(json.dumps(wire_res, separators=(",", ":")).encode("utf-8")) < (
                MAX_INITIAL_PAYLOAD_BYTES
            )

            sim = _Sep1865HostSimulator(mcp_client=client)
            await sim.start(html)
            try:
                init_msgs = [m for m in sim.view_messages if m.get("method") == "ui/initialize"]
                assert len(init_msgs) == 1
                init_params = init_msgs[0]["params"]
                assert init_params["protocolVersion"] == "2026-01-26"
                assert init_params["appInfo"]["version"] == "2.8.2"
                assert "fullscreen" in init_params["appCapabilities"]["availableDisplayModes"]
                assert any(
                    m.get("method") == "ui/notifications/initialized" for m in sim.view_messages
                )

                pre_state = await sim.eval_dom(
                    """
                    return {
                      skelHidden: document.getElementById("ma-skeleton").hidden,
                      skelText: document.getElementById("ma-skeleton-text").textContent,
                      fsHidden: document.getElementById("ma-fullscreen-view").hidden,
                      theme: document.documentElement.getAttribute("data-host-theme"),
                    };
                    """
                )
                assert pre_state["skelHidden"] is False
                assert "open_review_board" in pre_state["skelText"]
                assert pre_state["fsHidden"] is True
                assert pre_state["theme"] == "claude-dark"

                await sim.post_to_view(
                    {
                        "jsonrpc": "2.0",
                        "method": "ui/notifications/tool-result",
                        "params": wire_res,
                    }
                )
                await sim.wait_for_tool_calls(1)
                assert sim.tool_calls[0]["name"] == "list_pre_audit_flags"

                hydrated = await sim.eval_dom(
                    """
                    return {
                      skelHidden: document.getElementById("ma-skeleton").hidden,
                      fsHidden: document.getElementById("ma-fullscreen-view").hidden,
                      errHidden: document.getElementById("ma-error-box").hidden,
                      errText: document.getElementById("ma-error-msg").textContent,
                      bannerHidden: document.getElementById("ma-fs-banner").hidden,
                      topbar: document.getElementById("ma-topbar").textContent,
                      kpi: document.getElementById("ma-kpi-strip-wrap").textContent,
                    };
                    """
                )
                assert hydrated["skelHidden"] is True
                assert hydrated["fsHidden"] is False
                assert hydrated["errHidden"] is True
                assert hydrated["bannerHidden"] is True
                assert "SITE-LIVE" in hydrated["topbar"]
                assert "Avoided Energy" in hydrated["kpi"]

                calls_before = len(sim.tool_calls)
                await sim.eval_dom(
                    """
                    document.getElementById("tab-table").click();
                    const search = document.querySelector("#panel-table input");
                    search.value = "2024-01-05";
                    search.dispatchEvent(new window.Event("input", { bubbles: true }));
                    document.querySelector("[data-action='load-workspace-rows']").click();
                    return true;
                    """
                )
                await sim.wait_for_tool_calls(calls_before + 1)
                pag_call = sim.tool_calls[-1]
                assert pag_call["name"] == "paginate_meter_rows"
                pag_out = PaginateMeterRowsOutput.model_validate(
                    pag_call["result"]["structuredContent"]
                )
                assert pag_out.status == ToolStatus.OK, pag_out.error_message
                assert len(pag_out.rows) >= 1
                pag_serialized = json.dumps(pag_call["result"])
                assert "987654321" not in pag_serialized
                assert "day_5" not in pag_serialized
                assert not (workspace / "logs" / "pii_token_map.json").exists()

                calls_before = len(sim.tool_calls)
                await sim.eval_dom(
                    """
                    const search = document.querySelector("#panel-table input");
                    search.value = "";
                    search.dispatchEvent(new window.Event("input", { bubbles: true }));
                    document.querySelector("[data-action='load-workspace-rows']").click();
                    return true;
                    """
                )
                await sim.wait_for_tool_calls(calls_before + 1)

                calls_before = len(sim.tool_calls)
                await sim.eval_dom(
                    """
                    const flagBtn = Array.from(document.querySelectorAll("#panel-table button"))
                      .find((b) => b.textContent.trim() === "Flag");
                    flagBtn.click();
                    const ta = document.querySelector("#panel-table textarea");
                    ta.value = "Live-wire note on first reporting interval.";
                    const saveBtn = Array.from(document.querySelectorAll("#panel-table button"))
                      .find((b) => b.textContent.trim() === "Save Flag");
                    saveBtn.click();
                    return true;
                    """
                )
                await sim.wait_for_tool_calls(calls_before + 1)
                assert sim.tool_calls[-1]["name"] == "save_pre_audit_flag"
                assert any(
                    m.get("method") == "ui/update-model-context" for m in sim.view_messages
                )

                flags_json_path = workspace / "logs" / "pre_audit_flags.json"
                checklist_md_path = workspace / "logs" / "pre_audit_checklist.md"
                assert flags_json_path.is_file()
                assert checklist_md_path.is_file()
                saved_log = PreAuditFlagsLog.model_validate_json(
                    flags_json_path.read_text(encoding="utf-8")
                )
                assert len(saved_log.flags) == 1
                assert "Live-wire note" in saved_log.flags[0].note

                calls_before = len(sim.tool_calls)
                await sim.eval_dom(
                    """
                    document.querySelector("[data-action='edit-flag']").click();
                    const ta = document.querySelector("#ma-flags-rail textarea");
                    ta.value = "Updated live-wire note.";
                    document.querySelector("[data-action='save-edit-flag']").click();
                    return true;
                    """
                )
                await sim.wait_for_tool_calls(calls_before + 1)
                updated_log = PreAuditFlagsLog.model_validate_json(
                    flags_json_path.read_text(encoding="utf-8")
                )
                assert updated_log.flags[0].note == "Updated live-wire note."

                calls_before = len(sim.tool_calls)
                await sim.eval_dom(
                    """
                    document.querySelector("[data-action='delete-flag']").click();
                    return true;
                    """
                )
                await sim.wait_for_tool_calls(calls_before + 1)
                del_call = sim.tool_calls[-1]
                assert del_call["name"] == "delete_pre_audit_flag"
                del_out = DeletePreAuditFlagOutput.model_validate(
                    del_call["result"]["structuredContent"]
                )
                assert del_out.status == ToolStatus.OK
                assert del_out.flags_json_path == "logs/pre_audit_flags.json"
                assert del_out.checklist_md_path == "logs/pre_audit_checklist.md"
                after_del_log = PreAuditFlagsLog.model_validate_json(
                    flags_json_path.read_text(encoding="utf-8")
                )
                assert after_del_log.flags == ()

                sim.reject_ui_message = True
                await sim.eval_dom(
                    """
                    const flagBtn = Array.from(document.querySelectorAll("#panel-table button"))
                      .find((b) => b.textContent.trim() === "Flag");
                    flagBtn.click();
                    const askBtn = Array.from(document.querySelectorAll("#panel-table button"))
                      .find((b) => b.textContent.trim() === "Ask AI");
                    askBtn.click();
                    return true;
                    """
                )
                await sim.wait_for_view_method("ui/message", min_count=1)
                msg_err = await sim.eval_dom(
                    """
                    const box = document.getElementById("ma-error-box");
                    const wasHidden = box.hidden;
                    const txt = document.getElementById("ma-error-msg").textContent;
                    document.getElementById("ma-error-dismiss").click();
                    return { hidden: wasHidden, txt };
                    """
                )
                assert msg_err["hidden"] is False
                assert "Host chat message denied." in msg_err["txt"]
                assert any(m.get("method") == "ui/message" for m in sim.view_messages)

                export_count = await sim.eval_dom(
                    """
                    document.getElementById("tab-report").click();
                    return document.querySelectorAll("#panel-report .ma-export-row button").length;
                    """
                )
                assert export_count == 3
                for idx in range(export_count):
                    calls_before = len(sim.tool_calls)
                    await sim.eval_dom(
                        f"""
                        const sel = "#panel-report .ma-export-row button";
                        const btns = document.querySelectorAll(sel);
                        btns[{idx}].click();
                        return true;
                        """
                    )
                    await sim.wait_for_tool_calls(calls_before + 1, timeout=15.0)
                    exp_call = sim.tool_calls[-1]
                    assert exp_call["name"] == "export_review_artifact"
                    exp_sc = exp_call["result"]["structuredContent"]
                    assert exp_sc["status"] == "ok", exp_sc
                    out_rel = exp_sc["output_path"]
                    assert out_rel.startswith("exports/")
                    written = workspace / out_rel
                    assert written.is_file()
                    assert _sha256_file(written) == exp_sc["sha256"]

                report_text = await sim.eval_dom(
                    'return document.getElementById("panel-report").textContent;'
                )
                assert "Saved to exports/" in report_text
                assert "SHA-256:" in report_text

                await sim.post_to_view(
                    {"jsonrpc": "2.0", "id": 999, "method": "ui/resource-teardown", "params": {}}
                )
                await asyncio.wait_for(sim.teardown_event.wait(), timeout=3.0)
                assert sim.teardown_ack == {"jsonrpc": "2.0", "id": 999, "result": {}}

                assert _sha256_file(pre_csv) == pre_sha
                assert _sha256_file(post_csv) == post_sha
            finally:
                await sim.close()

    asyncio.run(_run())


@pytest.mark.skipif(not _HAS_NODE_JSDOM, reason="Node.js or local jsdom not available")
def test_sep1865_host_simulator_exploratory_error_cancelled_and_remote(tmp_path: Path) -> None:
    """Verify error envelope, tool-cancelled, fail-closed exploratory, and remote-mode UX."""
    workspace = tmp_path / "workspace"
    partial_csv = workspace / "raw" / "partial_6mo.csv"
    _write_daily_csv_and_weather(
        partial_csv, start=date(2023, 1, 1), days=180, site_id="SITE-PARTIAL"
    )
    local_server = create_mcp_server(workspace_dir=workspace)
    remote_server = create_mcp_server(workspace_dir=workspace, remote_mode=True)

    async def _run() -> None:
        async with Client(local_server) as client:
            first_local = (await client.read_resource(MCP_APP_RESOURCE_URI)).contents[0]
            assert isinstance(first_local, TextResourceContents)
            html = first_local.text
            sim = _Sep1865HostSimulator(mcp_client=client)
            await sim.start(html)
            try:
                err_res = await client.call_tool("open_review_board", {})
                assert err_res.is_error is True
                await sim.post_to_view(
                    {
                        "jsonrpc": "2.0",
                        "method": "ui/notifications/tool-result",
                        "params": _call_tool_result_to_wire(err_res),
                    }
                )
                err_dom = await sim.eval_dom(
                    """
                    return {
                      hidden: document.getElementById("ma-error-box").hidden,
                      msg: document.getElementById("ma-error-msg").textContent,
                    };
                    """
                )
                assert err_dom["hidden"] is False
                assert "open_review_board requires" in err_dom["msg"]
                assert "Invalid ReviewBoardPayload mode" not in err_dom["msg"]

                await sim.post_to_view(
                    {
                        "jsonrpc": "2.0",
                        "method": "ui/notifications/tool-cancelled",
                        "params": {"reason": "User aborted run"},
                    }
                )
                cancel_dom = await sim.eval_dom(
                    'return document.getElementById("ma-error-msg").textContent;'
                )
                assert "User aborted run" in cancel_dom

                prof_res = await client.call_tool(
                    "profile_meter_file", {"file_path": "raw/partial_6mo.csv"}
                )
                exp_res = await client.call_tool(
                    "build_exploratory_trend",
                    {
                        "payload_id": "exp-live-1",
                        "site_id": "SITE-PARTIAL",
                        "meter_profile": prof_res.structured_content["profile"],
                    },
                )
                board_exp = await client.call_tool(
                    "open_review_board",
                    {"exploratory_trend": exp_res.structured_content},
                )
                assert board_exp.is_error is False
                await sim.post_to_view(
                    {
                        "jsonrpc": "2.0",
                        "method": "ui/notifications/tool-result",
                        "params": _call_tool_result_to_wire(board_exp),
                    }
                )
                await sim.wait_for_tool_calls(1)

                exp_dom = await sim.eval_dom(
                    """
                    document.getElementById("tab-report").click();
                    const btns = Array.from(
                      document.querySelectorAll("#panel-report .ma-export-row button")
                    );
                    return {
                      errHidden: document.getElementById("ma-error-box").hidden,
                      bannerHidden: document.getElementById("ma-fs-banner").hidden,
                      bannerText: document.getElementById("ma-fs-banner").textContent,
                      allLocked: btns.length > 0 && btns.every(
                        (b) => b.disabled && b.textContent === "LOCKED"
                      ),
                    };
                    """
                )
                assert exp_dom["errHidden"] is True
                assert exp_dom["bannerHidden"] is False
                assert NOT_AUDIT_READY_BANNER in exp_dom["bannerText"]
                assert exp_dom["allLocked"] is True
            finally:
                await sim.close()

        async with Client(remote_server) as r_client:
            first_remote = (await r_client.read_resource(MCP_APP_RESOURCE_URI)).contents[0]
            assert isinstance(first_remote, TextResourceContents)
            html = first_remote.text
            hourly_cmp = _make_24mo_hourly_audit_comparison()
            remote_board = await r_client.call_tool(
                "open_review_board",
                {"audit_comparison": json.loads(hourly_cmp.model_dump_json())},
            )
            assert remote_board.is_error is False
            parsed = ReviewBoardPayload.model_validate(remote_board.structured_content)
            assert parsed.flags == ()

            sim_r = _Sep1865HostSimulator(mcp_client=r_client)
            await sim_r.start(html)
            try:
                await sim_r.post_to_view(
                    {
                        "jsonrpc": "2.0",
                        "method": "ui/notifications/tool-result",
                        "params": _call_tool_result_to_wire(remote_board),
                    }
                )
                await sim_r.wait_for_tool_calls(1)
                calls_before = len(sim_r.tool_calls)
                await sim_r.eval_dom(
                    """
                    document.getElementById("tab-table").click();
                    document.querySelector("[data-action='load-workspace-rows']").click();
                    return true;
                    """
                )
                await sim_r.wait_for_tool_calls(calls_before + 1)
                rem_dom = await sim_r.eval_dom(
                    """
                    return {
                      hidden: document.getElementById("ma-error-box").hidden,
                      msg: document.getElementById("ma-error-msg").textContent,
                    };
                    """
                )
                assert rem_dom["hidden"] is False
                assert "remote" in rem_dom["msg"].lower()
            finally:
                await sim_r.close()

    asyncio.run(_run())
