import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { connectLiveMcpApp, createMockHostBridge, type McpHostBridge } from "./bridge/mcpHostBridge";
import { auditReadyDualFuelFixture, exploratoryPartialSyracuseFixture } from "./fixtures";
import { FullscreenReviewBoard } from "./shells/FullscreenReviewBoard/FullscreenReviewBoard";
import { InlineSummaryCard } from "./shells/InlineSummaryCard/InlineSummaryCard";
import "./styles/index.css";

function McpAppPreview() {
  const [mode, setMode] = useState<"inline" | "fullscreen">("inline");
  const [fixtureKey, setFixtureKey] = useState<"audit_ready" | "exploratory">("audit_ready");
  const [bridge, setBridge] = useState<McpHostBridge>(() => createMockHostBridge());

  useEffect(() => {
    void connectLiveMcpApp().then(({ bridge: liveBridge }) => {
      setBridge(liveBridge);
    });
  }, []);

  const data =
    fixtureKey === "audit_ready"
      ? auditReadyDualFuelFixture
      : exploratoryPartialSyracuseFixture;

  return (
    <main className="mx-auto flex max-w-6xl flex-col gap-3 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--ma-text-secondary)]">
        <span className="font-semibold text-[var(--ma-text-primary)]">
          meter-audit · MCP App Review Board (SEP-1865 Single-File Bundle)
        </span>
        <div className="flex gap-1.5">
          <button
            type="button"
            onClick={() => setFixtureKey("audit_ready")}
            className="rounded border border-[var(--ma-border-strong)] px-2 py-0.5 text-[var(--ma-text-primary)]"
          >
            Dual-Fuel Audit-Ready
          </button>
          <button
            type="button"
            onClick={() => setFixtureKey("exploratory")}
            className="rounded border border-[var(--ma-border-strong)] px-2 py-0.5 text-[var(--ma-text-primary)]"
          >
            Syracuse Exploratory
          </button>
        </div>
      </div>

      {mode === "inline" ? (
        <InlineSummaryCard
          data={data}
          onExpand={() => {
            void bridge.requestDisplayMode("fullscreen");
            setMode("fullscreen");
          }}
        />
      ) : (
        <FullscreenReviewBoard
          data={data}
          onAskAi={(payload) => void bridge.sendMessage(payload)}
          onSaveFlag={(flag) => void bridge.saveFlag(flag)}
          onExitFullscreen={() => {
            void bridge.requestDisplayMode("inline");
            setMode("inline");
          }}
        />
      )}
    </main>
  );
}

const rootEl = document.getElementById("root");
if (rootEl) {
  createRoot(rootEl).render(
    <StrictMode>
      <McpAppPreview />
    </StrictMode>,
  );
}
