import type { Decorator, Preview } from "@storybook/react-vite";
import { useEffect, type ReactNode } from "react";
import { HOST_THEME_LIST, type HostThemeId } from "../src/bridge/hostThemes";
import { applySimulatedHostTheme } from "../src/bridge/mcpHostBridge";
import "../src/styles/index.css";

function HostThemeFrame({
  themeId,
  children,
}: {
  themeId: HostThemeId;
  children: ReactNode;
}) {
  useEffect(() => {
    applySimulatedHostTheme(themeId, document.documentElement);
  }, [themeId]);

  if (typeof document !== "undefined") {
    applySimulatedHostTheme(themeId, document.documentElement);
  }

  return (
    <div
      data-host-theme={themeId}
      className="ma-host-stage min-h-[120px] p-4 transition-colors"
    >
      {children}
    </div>
  );
}

const withHostTheme: Decorator = (Story, context) => {
  const themeId = (context.globals["hostTheme"] as HostThemeId | undefined) ?? "claude-light";
  return (
    <HostThemeFrame themeId={themeId}>
      <Story />
    </HostThemeFrame>
  );
};

const preview: Preview = {
  globalTypes: {
    hostTheme: {
      name: "Host Theme",
      description: "Simulated MCP Apps host environment",
      toolbar: {
        title: "Host Theme",
        icon: "paintbrush",
        dynamicTitle: true,
        items: HOST_THEME_LIST.map((theme) => ({
          value: theme.id,
          title: theme.label,
        })),
      },
    },
  },
  initialGlobals: {
    hostTheme: "claude-light",
  },
  decorators: [withHostTheme],
  parameters: {
    layout: "fullscreen",
    a11y: {
      test: "error",
      options: {
        runOnly: {
          type: "tag",
          values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"],
        },
      },
    },
  },
};

export default preview;
