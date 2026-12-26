import { Flag, MessageSquare, X } from "lucide-react";
import { useEffect, useId, useState, type ReactNode } from "react";
import { Badge } from "../../primitives/Badge/Badge";
import { Button } from "../../primitives/Button/Button";
import {
  Popover,
  PopoverAnchor,
  PopoverContent,
  PopoverTrigger,
} from "../../primitives/Popover/Popover";
import type {
  AskAiPayload,
  LocaleCode,
  MarkupSelection,
  PreAuditFlag,
  PreAuditFlagCategory,
} from "../../types/contracts";

export interface MarkupAskPopoverProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  selection: MarkupSelection | null;
  siteId: string;
  auditStatus: "AUDIT_READY" | "NOT_AUDIT_READY" | "ERROR";
  locale?: LocaleCode;
  onAskAi: (payload: AskAiPayload) => void;
  onSaveFlag: (flag: PreAuditFlag) => void;
  trigger?: ReactNode;
  anchorClassName?: string;
}

const CATEGORIES: ReadonlyArray<{ value: PreAuditFlagCategory; en: string; fr: string }> = [
  { value: "gap", en: "Missing Data / Gap", fr: "Données manquantes" },
  { value: "nre", en: "NRE / Change Point", fr: "ÉNR / Point de rupture" },
  { value: "outlier", en: "Outlier / Cold Snap", fr: "Valeur aberrante" },
  { value: "billing", en: "Bill / Tariff Check", fr: "Facture / Tarif" },
  { value: "general", en: "General Review Note", fr: "Note générale" },
];

export function MarkupAskPopover({
  open,
  onOpenChange,
  selection,
  siteId,
  auditStatus,
  locale = "en",
  onAskAi,
  onSaveFlag,
  trigger,
  anchorClassName,
}: MarkupAskPopoverProps) {
  const [category, setCategory] = useState<PreAuditFlagCategory>(
    selection?.suggested_category ?? "general",
  );
  const [note, setNote] = useState("");
  const categoryId = useId();
  const noteId = useId();

  useEffect(() => {
    if (selection) {
      setCategory(selection.suggested_category ?? "general");
      setNote("");
    }
  }, [selection]);

  const handleAskAi = () => {
    if (!selection) return;
    const trimmed = note.trim();
    const promptText = trimmed
      ? `[${siteId} · ${selection.target_label}] (${category}) ${trimmed}`
      : `Explain what caused the observation in ${selection.target_label} for ${siteId} (${selection.summary}).`;
    onAskAi({
      selection,
      note: trimmed,
      category,
      prompt_text: promptText,
      context_json: {
        site_id: siteId,
        audit_status: auditStatus,
        target: selection,
        category,
        note: trimmed,
      },
    });
    onOpenChange(false);
  };

  const handleSaveFlag = () => {
    if (!selection) return;
    const flag: PreAuditFlag = {
      flag_id: `flag-${Date.now().toString(36)}`,
      target_type: selection.target_type,
      target_id: selection.target_id,
      target_label: selection.target_label,
      start_date: selection.start_date,
      end_date: selection.end_date,
      category,
      note: note.trim() || selection.summary,
      created_at: new Date().toISOString(),
      source_file: "logs/pre_audit_flags.json",
    };
    onSaveFlag(flag);
    onOpenChange(false);
  };

  return (
    <Popover open={open && selection !== null} onOpenChange={onOpenChange}>
      {trigger ? (
        <PopoverTrigger asChild>{trigger}</PopoverTrigger>
      ) : (
        <PopoverAnchor className={anchorClassName} />
      )}
      <PopoverContent aria-label={locale === "fr" ? "Annotation pré-audit" : "Pre-audit markup"}>
        {selection ? (
          <div className="space-y-3">
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <Badge variant="markup" icon={<Flag className="h-3 w-3" />}>
                  {selection.target_label}
                </Badge>
                <p className="mt-1.5 text-xs text-[var(--ma-text-secondary)]">
                  {selection.summary}
                </p>
              </div>
              <button
                type="button"
                aria-label={locale === "fr" ? "Fermer" : "Close markup popover"}
                onClick={() => onOpenChange(false)}
                className="rounded-[var(--ma-radius-sm)] p-1 text-[var(--ma-text-secondary)] hover:bg-[var(--ma-bg-subtle)] hover:text-[var(--ma-text-primary)]"
              >
                <X className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            </div>

            <div className="space-y-1">
              <label
                htmlFor={categoryId}
                className="block text-xs font-medium text-[var(--ma-text-secondary)]"
              >
                {locale === "fr" ? "Catégorie" : "Flag Category"}
              </label>
              <select
                id={categoryId}
                value={category}
                onChange={(e) => setCategory(e.target.value as PreAuditFlagCategory)}
                className="h-8 w-full rounded-[var(--ma-radius-sm)] border border-[var(--ma-border-strong)] bg-[var(--ma-bg-surface)] px-2 text-xs text-[var(--ma-text-primary)]"
              >
                {CATEGORIES.map((item) => (
                  <option key={item.value} value={item.value}>
                    {locale === "fr" ? item.fr : item.en}
                  </option>
                ))}
              </select>
            </div>

            <div className="space-y-1">
              <label
                htmlFor={noteId}
                className="block text-xs font-medium text-[var(--ma-text-secondary)]"
              >
                {locale === "fr" ? "Note de révision (non destructive)" : "Review note (non-destructive)"}
              </label>
              <textarea
                id={noteId}
                rows={2}
                value={note}
                onChange={(e) => setNote(e.target.value)}
                placeholder={
                  locale === "fr"
                    ? "Question ou rappel pour l'auditeur..."
                    : "Ask a question or leave a pre-audit reminder..."
                }
                className="w-full resize-none rounded-[var(--ma-radius-sm)] border border-[var(--ma-border-strong)] bg-[var(--ma-bg-surface)] px-2 py-1.5 text-xs text-[var(--ma-text-primary)] placeholder:text-[var(--ma-text-muted)]"
              />
            </div>

            <div className="flex items-center justify-end gap-2 pt-0.5">
              <Button variant="secondary" size="sm" onClick={handleSaveFlag}>
                <Flag className="h-3.5 w-3.5" aria-hidden="true" />
                {locale === "fr" ? "Enregistrer" : "Save Flag"}
              </Button>
              <Button variant="primary" size="sm" onClick={handleAskAi}>
                <MessageSquare className="h-3.5 w-3.5" aria-hidden="true" />
                {locale === "fr" ? "Demander à l'IA" : "Ask AI"}
              </Button>
            </div>
            <p className="text-[11px] leading-4 text-[var(--ma-text-secondary)]">
              {locale === "fr"
                ? "Écrit uniquement dans logs/pre_audit_flags.json — aucune donnée brute modifiée."
                : "Writes to logs/pre_audit_flags.json only — raw data and M&V math stay untouched."}
            </p>
          </div>
        ) : null}
      </PopoverContent>
    </Popover>
  );
}
