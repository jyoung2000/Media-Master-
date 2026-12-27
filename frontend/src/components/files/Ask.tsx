import { useQueries, useQuery } from "@tanstack/react-query";
import { api, keys, type PublicSettings } from "../../lib/api";
import { formatSize } from "../../lib/format";
import { ConfirmDialog } from "../ConfirmDialog";
import type { SelectionSummary } from "./Pane";
import type { Ask as AskSpec } from "./menu";

/** The question before an action that changes files (UI_SPEC v4 §5): what happens, and to how many
 * files. The count comes from the server (the same selection resolver the action uses), so the number
 * on the button is the number that will change. Confirm runs `go` once; Cancel does nothing. */
export function AskDialog({ ask, onClose }: { ask: AskSpec; onClose: () => void }) {
  const bodies = ask.bodies ?? [];
  const sums = useQueries({
    queries: bodies.map((b) => ({
      queryKey: [...keys.selection, b],
      queryFn: () => api<SelectionSummary>("/selection/summary", { method: "POST", body: JSON.stringify({ selection: b }) }),
    })),
  });
  const dups = useQuery({
    queryKey: [...keys.duplicates, "approved-count"],
    queryFn: () => api<{ total: number }>("/duplicates?status=approved&limit=1"),
    enabled: !!ask.countDups,
  });
  const settings = useQuery({ queryKey: keys.settings, queryFn: () => api<PublicSettings>("/settings"), enabled: !!ask.detailFor });
  const pending = sums.some((s) => s.isPending) || (!!ask.countDups && dups.isPending) || (!!ask.detailFor && settings.isPending);
  const failed = sums.find((s) => s.isError)?.error ?? (ask.countDups && dups.isError ? dups.error : null);
  const files = sums.reduce((a, s) => a + (s.data?.files ?? 0), 0);
  const bytes = sums.reduce((a, s) => a + (s.data?.bytes ?? 0), 0);
  const groups = dups.data?.total ?? 0;

  let question: string;
  if (ask.countDups) {
    question = pending ? "Counting the approved groups…" : `Review ${groups.toLocaleString()} approved duplicate ${groups === 1 ? "group" : "groups"}?`;
  } else if (!ask.bodies) {
    question = `${ask.verb} the ${ask.noun}?`;
  } else {
    question = pending ? "Counting…" : `${ask.verb} ${files.toLocaleString()} ${files === 1 ? ask.noun.replace(/s$/, "") : ask.noun} (${formatSize(bytes)})?`;
  }

  return (
    <ConfirmDialog
      title={ask.title}
      confirm={ask.countDups && settings.data
        ? (settings.data.duplicate_permanent === true ? "Review permanent deletion" : "Review quarantine")
        : ask.confirm}
      cancel="Cancel"
      danger={ask.danger}
      busy={pending}
      error={failed ? (failed as Error).message : null}
      onCancel={onClose}
      onConfirm={() => { onClose(); ask.go(); }}
    >
      <p><strong>{question}</strong></p>
      <p>{ask.detailFor && settings.data ? ask.detailFor(settings.data) : ask.detail}</p>
    </ConfirmDialog>
  );
}
