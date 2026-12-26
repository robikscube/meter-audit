import type { Meta, StoryObj } from "@storybook/react-vite";
import { Button } from "../Button/Button";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "./Tooltip";

const meta: Meta = {
  title: "Primitives/Tooltip",
  tags: ["autodocs"],
};

export default meta;
type Story = StoryObj;

export const Default: Story = {
  render: () => (
    <TooltipProvider>
      <Tooltip defaultOpen>
        <TooltipTrigger asChild>
          <Button variant="secondary" size="sm">
            CV(RMSE) 10.21%
          </Button>
        </TooltipTrigger>
        <TooltipContent>
          ASHRAE Guideline 14 daily threshold is 25.0% maximum.
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  ),
};
