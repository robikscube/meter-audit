import type {
  AuditReadyFixture,
  ExploratoryFixture,
  ToolErrorPayload,
} from "../types/contracts";
import auditReadyRaw from "./audit_ready_dual_fuel.json";
import exploratoryRaw from "./exploratory_partial_syracuse.json";
import toolErrorRaw from "./tool_error_state.json";

export const auditReadyDualFuelFixture = auditReadyRaw as unknown as AuditReadyFixture;
export const exploratoryPartialSyracuseFixture =
  exploratoryRaw as unknown as ExploratoryFixture;
export const toolErrorStateFixture = toolErrorRaw as unknown as ToolErrorPayload;
