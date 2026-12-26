export type HostThemeId =
  | "claude-light"
  | "claude-dark"
  | "vscode-dark"
  | "chatgpt-light";

export interface SimulatedHostTheme {
  id: HostThemeId;
  label: string;
  description: string;
  colorScheme: "light" | "dark";
  variables: Record<string, string>;
}

/**
 * Four real MCP Apps host environments simulated for Storybook Chameleon verification.
 * All text tokens maintain >= 4.5:1 WCAG AA contrast against primary & subtle surfaces.
 */
export const HOST_THEMES: Record<HostThemeId, SimulatedHostTheme> = {
  "claude-light": {
    id: "claude-light",
    label: "Claude Light",
    description: "Warm off-white #FAF9F5 surface with editorial serif/sans pairing",
    colorScheme: "light",
    variables: {
      "--color-background-primary": "#FAF9F5",
      "--color-background-secondary": "#F0EDE4",
      "--color-background-tertiary": "#FFFFFF",
      "--color-text-primary": "#1F1D1A",
      "--color-text-secondary": "#524D46",
      "--color-text-tertiary": "#645E55",
      "--color-border-primary": "#D8D3C7",
      "--color-border-secondary": "#BDB6A8",
      "--color-ring-primary": "oklch(0.50 0.16 40)",
      "--font-sans": 'ui-sans-serif, "Inter", system-ui, -apple-system, sans-serif',
      "--font-mono": 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
      "--border-radius-sm": "6px",
      "--border-radius-md": "10px",
      "--border-radius-lg": "14px",
    },
  },
  "claude-dark": {
    id: "claude-dark",
    label: "Claude Dark",
    description: "Warm charcoal #1F1E1D surface with soft stone borders",
    colorScheme: "dark",
    variables: {
      "--color-background-primary": "#1F1E1D",
      "--color-background-secondary": "#2A2826",
      "--color-background-tertiary": "#33302D",
      "--color-text-primary": "#F4F1EC",
      "--color-text-secondary": "#C6C0B8",
      "--color-text-tertiary": "#ABA59C",
      "--color-border-primary": "#43403C",
      "--color-border-secondary": "#5D5852",
      "--color-ring-primary": "oklch(0.72 0.15 45)",
      "--font-sans": 'ui-sans-serif, "Inter", system-ui, -apple-system, sans-serif',
      "--font-mono": 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
      "--border-radius-sm": "6px",
      "--border-radius-md": "10px",
      "--border-radius-lg": "14px",
    },
  },
  "vscode-dark": {
    id: "vscode-dark",
    label: "VS Code Dark",
    description: "Neutral IDE dark #1E1E1E with crisp slate borders and tight radii",
    colorScheme: "dark",
    variables: {
      "--color-background-primary": "#1E1E1E",
      "--color-background-secondary": "#252526",
      "--color-background-tertiary": "#2D2D30",
      "--color-text-primary": "#EBEBEB",
      "--color-text-secondary": "#BDBDBD",
      "--color-text-tertiary": "#A1A1A1",
      "--color-border-primary": "#3F3F46",
      "--color-border-secondary": "#5A5A63",
      "--color-ring-primary": "oklch(0.70 0.18 245)",
      "--font-sans": '"Segoe UI", ui-sans-serif, system-ui, -apple-system, sans-serif',
      "--font-mono": '"Cascadia Code", ui-monospace, SFMono-Regular, Consolas, monospace',
      "--border-radius-sm": "3px",
      "--border-radius-md": "5px",
      "--border-radius-lg": "8px",
    },
  },
  "chatgpt-light": {
    id: "chatgpt-light",
    label: "ChatGPT Light",
    description: "Pure white #FFFFFF surface with neutral zinc borders",
    colorScheme: "light",
    variables: {
      "--color-background-primary": "#FFFFFF",
      "--color-background-secondary": "#F4F4F5",
      "--color-background-tertiary": "#FFFFFF",
      "--color-text-primary": "#0D0D0D",
      "--color-text-secondary": "#4A4A52",
      "--color-text-tertiary": "#5F5F68",
      "--color-border-primary": "#E4E4E7",
      "--color-border-secondary": "#C4C4CC",
      "--color-ring-primary": "oklch(0.52 0.18 255)",
      "--font-sans": 'ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif',
      "--font-mono": 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
      "--border-radius-sm": "6px",
      "--border-radius-md": "8px",
      "--border-radius-lg": "12px",
    },
  },
};

export const HOST_THEME_LIST: readonly SimulatedHostTheme[] = [
  HOST_THEMES["claude-light"],
  HOST_THEMES["claude-dark"],
  HOST_THEMES["vscode-dark"],
  HOST_THEMES["chatgpt-light"],
];
