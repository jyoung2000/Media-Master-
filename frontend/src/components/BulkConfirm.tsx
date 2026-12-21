import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api, keys, type PublicSettings } from "../lib/api";

export const BULK_LIMIT = 50;
type Verb = "SORT" | "RENAME" | "DELETE" | "FILTER";
type Confirm = (verb: Verb, count: number) => Promise<boolean>;
const Context = createContext<Confirm>(async (_, n) => n < BULK_LIMIT);
export const useBulkConfirm = () => useContext(Context);

export function BulkConfirmProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const [request, setRequest] = useState<{ verb: Verb; count: number } | null>(null);
  const pending = useRef<((approved: boolean) => void) | null>(null);
  const confirm = useCallback<Confirm>(async (verb, count) => {
    if (count < BULK_LIMIT) return true;
    const settings = await qc.ensureQueryData({
      queryKey: keys.settings, queryFn: () => api<PublicSettings>("/settings"),
    }).catch(() => null);
    if (settings?.bulk_confirm === false) return true;
    if (pending.current) return false;
    return new Promise<boolean>((resolve) => {
      pending.current = resolve;
      setRequest({ verb, count });
    });
  }, [qc]);
  useEffect(() => () => pending.current?.(false), []);
  const finish = (approved: boolean) => {
    pending.current?.(approved);
    pending.current = null;
    setRequest(null);
  };
  return <Context.Provider value={confirm}>
    {children}
    {request && <Challenge {...request} finish={finish} />}
  </Context.Provider>;
}

function Challenge({ verb, count, finish }: { verb: Verb; count: number; finish: (ok: boolean) => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [value, setValue] = useState("");
  useEffect(() => {
    const el = dialog.current!;
    el.showModal();
    el.querySelector("input")?.focus();
    return () => el.close();
  }, []);
  const action = verb[0] + verb.slice(1).toLowerCase();
  return <dialog className="dialog bulk-confirm" ref={dialog} aria-labelledby="bulk-title"
    onCancel={(e) => { e.preventDefault(); finish(false); }}>
    <form onSubmit={(e) => { e.preventDefault(); if (value === verb) finish(true); }}>
      <h2 id="bulk-title">{action} {count.toLocaleString()} files?</h2>
      <label>Type <strong>{verb}</strong> to continue
        <input autoComplete="off" spellCheck={false} value={value} onChange={(e) => setValue(e.target.value)} />
      </label>
      <div className="dialog-actions">
        <button type="button" className="btn" onClick={() => finish(false)}>Cancel</button>
        <button type="submit" className={verb === "DELETE" ? "btn-danger" : "btn-primary"} disabled={value !== verb}>{action}</button>
      </div>
    </form>
  </dialog>;
}
