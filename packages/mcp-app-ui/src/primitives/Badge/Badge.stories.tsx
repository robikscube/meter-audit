import type { Meta, StoryObj } from "@storybook/react-vite";
import { AlertTriangle, CheckCircle2, Flag, Slash, XCircle } from "lucide-react";
import { Badge } from "./Badge";

const meta: Meta<typeof Badge> = {
  title: "Primitives/Badge",
  component: Badge,
  tags: ["autodocs"],
};

export default meta;
type Story = StoryObj<typeof Badge>;

export const AllVariants: Story = {
  render: () => (
    <div className="flex flex-wrap gap-2">
      <Badge variant="neutral">Dual-Fuel</Badge>
      <Badge variant="pass" icon={<CheckCircle2 className="h-3 w-3" />}>
        ASHRAE G14 PASS
      </Badge>
      <Badge variant="nre" icon={<AlertTriangle className="h-3 w-3" />}>
        PELT NRE Flag
      </Badge>
      <Badge variant="gap" icon={<Slash className="h-3 w-3" />}>
        Missing 2022-07
      </Badge>
      <Badge variant="fail" icon={<XCircle className="h-3 w-3" />}>
        NOT AUDIT-READY
      </Badge>
      <Badge variant="markup" icon={<Flag className="h-3 w-3" />}>
        2 Flags
      </Badge>
    </div>
  ),
};
