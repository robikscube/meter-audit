"""Minimal 1-page web UI and CLI runner consuming only contracts/ and modules/mcp_server/."""

from apps.demo_ui.datasets import PresetDataset, discover_presets, find_preset
from apps.demo_ui.orchestrator import DemoRunResult, ToolTraceEntry, run_mcp_workflow
from apps.demo_ui.web import create_demo_app

__all__ = [
    "DemoRunResult",
    "PresetDataset",
    "ToolTraceEntry",
    "create_demo_app",
    "discover_presets",
    "find_preset",
    "run_mcp_workflow",
]
