import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { Button } from "../../primitives/Button/Button";
import type { AskAiPayload, PreAuditFlag } from "../../types/contracts";
import { MarkupAskPopover } from "./MarkupAskPopover";

const meta: Meta<typeof MarkupAskPopover> = {
  title: "Components/MarkupAskPopover",
  component: MarkupAskPopover,
  tags: ["autodocs"],
};

export default meta;
type Story = StoryObj<typeof MarkupAskPopover>;

function PopoverDemo() {
  const [open, setOpen] = useState(true);
  const [lastEvent, setLastEvent] = useState<string>("Interact with Save Flag or Ask AI.");

  const handleAsk = (payload: AskAiPayload) => {
    setLastEvent(`ui/message + ui/update-model-context -> "${payload.prompt_text}"`);
  };
  const handleSave = (flag: PreAuditFlag) => {
    setLastEvent(`Saved flag ${flag.flag_id} (${flag.category}) -> ${flag.source_file}`);
  };

  return (
    <div className="space-y-4">
      <MarkupAskPopover
        open={open}
        onOpenChange={setOpen}
        siteId="MTL-OFFICE-001"
        auditStatus="AUDIT_READY"
        selection={{
          target_type: "chart_range",
          target_id: "range-2025-03",
          target_label: "2025-03-01 to 2025-03-31",
          start_date: "2025-03-01",
          end_date: "2025-03-31",
          summary: "PELT change point (+144.5 kWh/day) overlaps commissioning window.",
          suggested_category: "nre",
        }}
        onAskAi={handleAsk}
        onSaveFlag={handleSave}
        trigger={
          <Button variant="secondary" size="sm">
            Inspect Flagged Range
          </Button>
        }
      />
      <p className="ma-tabular text-xs text-[var(--ma-text-secondary)]">{lastEvent}</p>
    </div>
  );
}

export const Default: Story = {
  render: () => <PopoverDemo />,
};
