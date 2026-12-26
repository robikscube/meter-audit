import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
  type McpUiStyles,
} from "@modelcontextprotocol/ext-apps";
import type { AskAiPayload, PreAuditFlag } from "../types/contracts";
import { HOST_THEMES, type HostThemeId } from "./hostThemes";

export interface McpHostBridge {
  updateModelContext: (payload: AskAiPayload["context_json"]) => Promise<void> | void;
  sendMessage: (payload: AskAiPayload) => Promise<void> | void;
  requestDisplayMode: (mode: "inline" | "fullscreen") => Promise<"inline" | "fullscreen"> | "inline" | "fullscreen";
  saveFlag: (flag: PreAuditFlag) => Promise<void> | void;
}

/**
 * Applies a simulated host environment via the real @modelcontextprotocol/ext-apps
 * style helpers so Chameleon tokens resolve identically in Storybook and inside hosts.
 */
export function applySimulatedHostTheme(
  themeId: HostThemeId,
  root: HTMLElement = document.documentElement,
): void {
  const theme = HOST_THEMES[themeId];
  applyDocumentTheme(theme.colorScheme);
  applyHostStyleVariables(theme.variables as McpUiStyles, root);
  root.setAttribute("data-host-theme", themeId);
  root.style.colorScheme = theme.colorScheme;
}

/**
 * Creates a mock host bridge for Storybook, standalone preview, and unit tests.
 */
export function createMockHostBridge(
  handlers?: Partial<McpHostBridge>,
): McpHostBridge {
  return {
    updateModelContext: (payload) => {
      handlers?.updateModelContext?.(payload);
    },
    sendMessage: (payload) => {
      handlers?.sendMessage?.(payload);
    },
    requestDisplayMode: (mode) => {
      return handlers?.requestDisplayMode ? handlers.requestDisplayMode(mode) : mode;
    },
    saveFlag: (flag) => {
      handlers?.saveFlag?.(flag);
    },
  };
}

/**
 * Connects to a live SEP-1865 MCP Apps host iframe when embedded; falls back
 * gracefully to local mock mode when opened standalone in a browser.
 */
export async function connectLiveMcpApp(): Promise<{
  app: App | null;
  bridge: McpHostBridge;
}> {
  if (typeof window === "undefined" || window.parent === window) {
    return { app: null, bridge: createMockHostBridge() };
  }

  const app = new App(
    { name: "meter-audit-review-board", version: "0.1.0" },
    { availableDisplayModes: ["inline", "fullscreen"] },
  );

  app.onhostcontextchanged = (ctx) => {
    if (ctx.theme) {
      applyDocumentTheme(ctx.theme);
    }
    if (ctx.styles?.variables) {
      applyHostStyleVariables(ctx.styles.variables);
    }
  };

  try {
    await app.connect();
    const ctx = app.getHostContext();
    if (ctx?.theme) {
      applyDocumentTheme(ctx.theme);
    }
    if (ctx?.styles?.variables) {
      applyHostStyleVariables(ctx.styles.variables);
    }
  } catch {
    return { app: null, bridge: createMockHostBridge() };
  }

  const bridge: McpHostBridge = {
    updateModelContext: async (contextJson) => {
      await app.updateModelContext({
        structuredContent: contextJson as unknown as Record<string, unknown>,
      });
    },
    sendMessage: async (payload) => {
      await app.updateModelContext({
        structuredContent: payload.context_json as unknown as Record<string, unknown>,
      });
      await app.sendMessage({
        role: "user",
        content: [{ type: "text", text: payload.prompt_text }],
      });
    },
    requestDisplayMode: async (mode) => {
      const result = await app.requestDisplayMode({ mode });
      return result.mode === "fullscreen" ? "fullscreen" : "inline";
    },
    saveFlag: (flag) => {
      // Wired to app-only MCP tool `save_pre_audit_flag` in Gate 2.6 server integration.
      console.info("[meter-audit] pending save_pre_audit_flag", flag);
    },
  };

  return { app, bridge };
}
