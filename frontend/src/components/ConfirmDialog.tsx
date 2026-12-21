import { useEffect, useId, useRef, type ReactNode } from "react";

/** Phase 9 (UI_SPEC v3 §10): the confirmation before an action that changes files. It says
 * what will happen and to how many files (UI_SPEC §5). Escape closes it, Tab stays inside it,
 * and focus goes back to the button that opened it. */
export function ConfirmDialog(props: {
  title: string;
  children: ReactNode;
  confirm: string;
  cancel: string;
  danger?: boolean;
  busy?: boolean;
  error?: string | null;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const { title, children, confirm, cancel, danger, busy, error, onConfirm, onCancel } = props;
  const id = useId();
  const box = useRef<HTMLDivElement>(null);
  const okRef = useRef<HTMLButtonElement>(null);
  const noRef = useRef<HTMLButtonElement>(null);
  const cancelFn = useRef(onCancel);
  cancelFn.current = onCancel;

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    // A destructive question starts on the safe answer.
    (danger ? noRef.current : okRef.current)?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (document.querySelector("dialog.bulk-confirm[open]")) return;
      if (e.key === "Escape") {
        e.stopPropagation();
        cancelFn.current();
      } else if (e.key === "Tab") {
        const stops = [okRef.current, noRef.current].filter((b): b is HTMLButtonElement => !!b && !b.disabled);
        if (!stops.length) return;
        const at = stops.indexOf(document.activeElement as HTMLButtonElement);
        e.preventDefault();
        stops[(at + (e.shiftKey ? stops.length - 1 : 1)) % stops.length].focus();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      if (opener && document.contains(opener)) opener.focus();
    };
  }, [danger]);

  return (
    <div className="dialog-backdrop">
      <div ref={box} className="dialog confirm-dialog" role="alertdialog" aria-modal="true"
        aria-labelledby={`${id}-t`} aria-describedby={`${id}-d`}>
        <h2 id={`${id}-t`}>{title}</h2>
        <div id={`${id}-d`} className="confirm-text">{children}</div>
        {error && <p className="error" role="alert">{error}</p>}
        <div className="dialog-actions">
          <button ref={okRef} type="button" className={danger ? "btn-danger" : "btn-primary"} disabled={busy} onClick={onConfirm}>
            {busy ? "Working…" : confirm}
          </button>
          <button ref={noRef} type="button" className="btn" disabled={busy} onClick={onCancel}>{cancel}</button>
        </div>
      </div>
    </div>
  );
}
