import { AlertTriangle, ChevronLeft, ChevronRight, Flag, Slash } from "lucide-react";
import { useMemo, useState } from "react";
import { Badge } from "../../primitives/Badge/Badge";
import { Button } from "../../primitives/Button/Button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "../../primitives/Table/Table";
import type {
  AskAiPayload,
  BillTableRow,
  LocaleCode,
  MarkupSelection,
  PreAuditFlag,
} from "../../types/contracts";
import { cn, formatNumber } from "../../utils/cn";
import { MarkupAskPopover } from "../MarkupAskPopover/MarkupAskPopover";

export interface BillTableInspectorProps {
  siteId: string;
  auditStatus: "AUDIT_READY" | "NOT_AUDIT_READY" | "ERROR";
  rows: readonly BillTableRow[];
  flags?: readonly PreAuditFlag[];
  pageSize?: number;
  locale?: LocaleCode;
  onAskAi: (payload: AskAiPayload) => void;
  onSaveFlag: (flag: PreAuditFlag) => void;
  className?: string;
}

type FilterMode = "all" | "flagged" | "gaps" | "estimated";

export function BillTableInspector({
  siteId,
  auditStatus,
  rows,
  flags = [],
  pageSize = 6,
  locale = "en",
  onAskAi,
  onSaveFlag,
  className,
}: BillTableInspectorProps) {
  const [filter, setFilter] = useState<FilterMode>("all");
  const [page, setPage] = useState(0);
  const [activeRowId, setActiveRowId] = useState<string | null>(null);

  const flaggedRowIds = useMemo(
    () => new Set(flags.filter((f) => f.target_type === "table_row").map((f) => f.target_id)),
    [flags],
  );

  const filtered = useMemo(() => {
    switch (filter) {
      case "flagged":
        return rows.filter((r) => flaggedRowIds.has(r.row_id));
      case "gaps":
        return rows.filter((r) => r.status === "missing" || r.status === "dropout");
      case "estimated":
        return rows.filter((r) => r.status === "estimated" || r.status === "outlier");
      default:
        return rows;
    }
  }, [rows, filter, flaggedRowIds]);

  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const safePage = Math.min(page, totalPages - 1);
  const pageRows = filtered.slice(safePage * pageSize, safePage * pageSize + pageSize);

  const statusBadge = (status: BillTableRow["status"]) => {
    switch (status) {
      case "missing":
        return (
          <Badge variant="gap" icon={<Slash className="h-3 w-3" />}>
            {locale === "fr" ? "Manquant" : "Missing"}
          </Badge>
        );
      case "dropout":
        return (
          <Badge variant="fail" icon={<Slash className="h-3 w-3" />}>
            {locale === "fr" ? "Décrochage" : "Dropout"}
          </Badge>
        );
      case "outlier":
        return (
          <Badge variant="nre" icon={<AlertTriangle className="h-3 w-3" />}>
            {locale === "fr" ? "Anomalie" : "Outlier"}
          </Badge>
        );
      case "estimated":
        return <Badge variant="nre">{locale === "fr" ? "Estimé" : "Estimated"}</Badge>;
      default:
        return <Badge variant="pass">OK</Badge>;
    }
  };

  const toSelection = (row: BillTableRow): MarkupSelection => ({
    target_type: "table_row",
    target_id: row.row_id,
    target_label: `${row.period_start} (${row.fuel_type === "natural_gas" ? "Gas" : "Elec"})`,
    start_date: row.period_start,
    end_date: row.period_end,
    summary:
      row.consumption_value === null
        ? `${row.status.toUpperCase()} — ${row.source_note}`
        : `${formatNumber(row.consumption_value)} ${row.unit} · ${row.source_note}`,
    suggested_category:
      row.status === "missing" || row.status === "dropout"
        ? "gap"
        : row.status === "outlier"
          ? "outlier"
          : "billing",
  });

  const filters: ReadonlyArray<{ id: FilterMode; en: string; fr: string }> = [
    { id: "all", en: `All (${rows.length})`, fr: `Tout (${rows.length})` },
    { id: "flagged", en: `Flagged (${flaggedRowIds.size})`, fr: `Signalés (${flaggedRowIds.size})` },
    { id: "gaps", en: "Gaps / Dropouts", fr: "Lacunes" },
    { id: "estimated", en: "Estimated / Outliers", fr: "Estimés / Anomalies" },
  ];

  return (
    <div
      className={cn(
        "space-y-3 rounded-[var(--ma-radius-md)] border border-[var(--ma-border-subtle)] bg-[var(--ma-bg-surface)] p-3",
        className,
      )}
    >
      {/* Filter Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div role="group" aria-label="Filter utility bill rows" className="flex flex-wrap gap-1.5">
          {filters.map((item) => (
            <Button
              key={item.id}
              size="sm"
              variant={filter === item.id ? "primary" : "secondary"}
              aria-pressed={filter === item.id}
              onClick={() => {
                setFilter(item.id);
                setPage(0);
              }}
            >
              {locale === "fr" ? item.fr : item.en}
            </Button>
          ))}
        </div>
        <span className="text-[11px] text-[var(--ma-text-secondary)]">
          {locale === "fr"
            ? "Lecture seule — aucune exclusion directe"
            : "Read-only — flag rows for review only"}
        </span>
      </div>

      {/* Table */}
      <div className="overflow-x-auto rounded-[var(--ma-radius-sm)] border border-[var(--ma-border-subtle)]">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>{locale === "fr" ? "Période" : "Period"}</TableHead>
              <TableHead>{locale === "fr" ? "Énergie" : "Fuel"}</TableHead>
              <TableHead className="text-right">
                {locale === "fr" ? "Consommation" : "Consumption"}
              </TableHead>
              <TableHead className="text-right">Peak kW</TableHead>
              <TableHead className="text-right">Avg °C</TableHead>
              <TableHead>{locale === "fr" ? "Statut" : "Status"}</TableHead>
              <TableHead className="text-right">{locale === "fr" ? "Action" : "Action"}</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {pageRows.length === 0 ? (
              <TableRow>
                <TableCell colSpan={7} className="py-6 text-center text-[var(--ma-text-secondary)]">
                  {locale === "fr" ? "Aucune ligne correspondante." : "No matching rows."}
                </TableCell>
              </TableRow>
            ) : (
              pageRows.map((row) => {
                const isFlagged = flaggedRowIds.has(row.row_id);
                return (
                  <TableRow key={row.row_id} flagged={isFlagged}>
                    <TableCell className="ma-tabular whitespace-nowrap">
                      {row.period_start}
                    </TableCell>
                    <TableCell className="whitespace-nowrap text-[var(--ma-text-secondary)]">
                      {row.fuel_type === "natural_gas"
                        ? locale === "fr"
                          ? "Gaz"
                          : "Gas"
                        : locale === "fr"
                          ? "Élec."
                          : "Elec."}
                    </TableCell>
                    <TableCell className="ma-tabular whitespace-nowrap text-right">
                      {row.consumption_value === null
                        ? "—"
                        : `${formatNumber(row.consumption_value)} ${row.unit}`}
                    </TableCell>
                    <TableCell className="ma-tabular whitespace-nowrap text-right">
                      {row.peak_kw === null ? "—" : formatNumber(row.peak_kw, 1)}
                    </TableCell>
                    <TableCell className="ma-tabular whitespace-nowrap text-right">
                      {row.avg_temperature_c === null
                        ? "—"
                        : formatNumber(row.avg_temperature_c, 1)}
                    </TableCell>
                    <TableCell className="whitespace-nowrap">{statusBadge(row.status)}</TableCell>
                    <TableCell className="whitespace-nowrap text-right">
                      <MarkupAskPopover
                        open={activeRowId === row.row_id}
                        onOpenChange={(open) => setActiveRowId(open ? row.row_id : null)}
                        selection={toSelection(row)}
                        siteId={siteId}
                        auditStatus={auditStatus}
                        locale={locale}
                        onAskAi={onAskAi}
                        onSaveFlag={onSaveFlag}
                        trigger={
                          <Button
                            size="sm"
                            variant={isFlagged ? "primary" : "ghost"}
                            aria-label={`${locale === "fr" ? "Annoter" : "Flag / Ask"} ${row.period_start}`}
                          >
                            <Flag className="h-3.5 w-3.5" aria-hidden="true" />
                            <span>{locale === "fr" ? "Annoter" : "Flag / Ask"}</span>
                          </Button>
                        }
                      />
                    </TableCell>
                  </TableRow>
                );
              })
            )}
          </TableBody>
        </Table>
      </div>

      {/* Pagination Footer */}
      <div className="flex items-center justify-between text-xs text-[var(--ma-text-secondary)]">
        <span className="ma-tabular">
          {locale === "fr" ? "Page" : "Page"} {safePage + 1} / {totalPages} · {filtered.length}{" "}
          {locale === "fr" ? "lignes" : "rows"}
        </span>
        <div className="flex items-center gap-1.5">
          <Button
            size="sm"
            variant="secondary"
            disabled={safePage === 0}
            aria-label={locale === "fr" ? "Précédent" : "Previous page"}
            onClick={() => setPage((p) => Math.max(0, p - 1))}
          >
            <ChevronLeft className="h-3.5 w-3.5" aria-hidden="true" />
            {locale === "fr" ? "Précédent" : "Previous"}
          </Button>
          <Button
            size="sm"
            variant="secondary"
            disabled={safePage >= totalPages - 1}
            aria-label={locale === "fr" ? "Suivant" : "Next page"}
            onClick={() => setPage((p) => Math.min(totalPages - 1, p + 1))}
          >
            {locale === "fr" ? "Suivant" : "Next"}
            <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
          </Button>
        </div>
      </div>
    </div>
  );
}
