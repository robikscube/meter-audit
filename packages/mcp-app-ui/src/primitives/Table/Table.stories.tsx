import type { Meta, StoryObj } from "@storybook/react-vite";
import { Badge } from "../Badge/Badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "./Table";

const meta: Meta = {
  title: "Primitives/Table",
  tags: ["autodocs"],
};

export default meta;
type Story = StoryObj;

export const TabularUtilityRows: Story = {
  render: () => (
    <div className="max-w-xl overflow-x-auto rounded-[var(--ma-radius-md)] border border-[var(--ma-border-subtle)]">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Period</TableHead>
            <TableHead className="text-right">Consumption</TableHead>
            <TableHead className="text-right">Avg °C</TableHead>
            <TableHead>Status</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          <TableRow>
            <TableCell className="ma-tabular">2025-01</TableCell>
            <TableCell className="ma-tabular text-right">73,400 kWh</TableCell>
            <TableCell className="ma-tabular text-right">-12.4</TableCell>
            <TableCell><Badge variant="pass">OK</Badge></TableCell>
          </TableRow>
          <TableRow flagged>
            <TableCell className="ma-tabular">2025-03</TableCell>
            <TableCell className="ma-tabular text-right">61,200 kWh</TableCell>
            <TableCell className="ma-tabular text-right">-1.5</TableCell>
            <TableCell><Badge variant="nre">NRE</Badge></TableCell>
          </TableRow>
        </TableBody>
      </Table>
    </div>
  ),
};
