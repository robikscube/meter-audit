import type { Meta, StoryObj } from "@storybook/react-vite";
import { Button } from "./Button";

const meta: Meta<typeof Button> = {
  title: "Primitives/Button",
  component: Button,
  tags: ["autodocs"],
  args: {
    children: "Expand Review Board",
    variant: "primary",
    size: "md",
  },
};

export default meta;
type Story = StoryObj<typeof Button>;

export const Primary: Story = {};
export const Secondary: Story = { args: { variant: "secondary", children: "Save Flag" } };
export const Ghost: Story = { args: { variant: "ghost", children: "Exit Fullscreen" } };
export const Danger: Story = { args: { variant: "danger", children: "Audit Blocked" } };
export const Small: Story = { args: { size: "sm", variant: "secondary", children: "Flag Row" } };
export const Disabled: Story = { args: { disabled: true, children: "Export Locked (403)" } };
