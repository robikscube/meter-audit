import type { Meta, StoryObj } from "@storybook/react-vite";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "./Tabs";

const meta: Meta = {
  title: "Primitives/Tabs",
  tags: ["autodocs"],
};

export default meta;
type Story = StoryObj;

export const ReviewBoardTabs: Story = {
  render: () => (
    <Tabs defaultValue="series" className="w-full max-w-2xl rounded-[var(--ma-radius-md)] border border-[var(--ma-border-subtle)]">
      <TabsList aria-label="Review board views">
        <TabsTrigger value="series">Time-Series & Anomaly Board</TabsTrigger>
        <TabsTrigger value="table">Bill / Interval Table Inspector</TabsTrigger>
        <TabsTrigger value="report">Report & Export Preview</TabsTrigger>
      </TabsList>
      <TabsContent value="series" className="p-4 text-sm text-[var(--ma-text-primary)]">
        Time-series review canvas content.
      </TabsContent>
      <TabsContent value="table" className="p-4 text-sm text-[var(--ma-text-primary)]">
        Paginated utility bill table content.
      </TabsContent>
      <TabsContent value="report" className="p-4 text-sm text-[var(--ma-text-primary)]">
        Grounded executive report preview content.
      </TabsContent>
    </Tabs>
  ),
};
