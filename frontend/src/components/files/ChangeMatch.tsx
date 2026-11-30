import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, post, type Candidate, type FileDetail } from "../../lib/api";
import { useSaySo } from "../SaySo";

/** Change match (UI_SPEC v4 §2.5 and §2.6; SPEC §4.8): one file's title, chosen from up to five
 * candidates or a title search. The choice applies to the whole series group and is remembered. A
 * file that needs you answers the same question: its group's review is the one it is sent to. A sorted
 * file is put back first (through the preview when preview mode is on). Escape closes. */
export function ChangeMatch({ id, onClose, onDone }: { id: number; onClose: () => void; onDone: (text: string) => void }) {
  const qc = useQueryClient();
  const saySo = useSaySo();
  const titleId = useId();
  const box = useRef<HTMLDivElement>(null);
  const detail = useQuery({ queryKey: [...keys.pane, id], queryFn: () => api<FileDetail>(`/files/${id}`) });
  const d = detail.data;
  const review = d?.status === "needs_you" && d.group?.review_id ? d.group.review_id : null;
  const base = review ? `/review/${review}` : `/files/${id}`;
  const [title, setTitle] = useState<string | null>(null);
  const [year, setYear] = useState("");
  const [found, setFound] = useState<Candidate[] | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    document.addEventListener("keydown", onKey);
    box.current?.querySelector<HTMLInputElement>("input")?.focus();
    return () => {
      document.removeEventListener("keydown", onKey);
      opener?.focus?.();
    };
  }, [onClose]);

  const refresh = () => {
    for (const k of [keys.browse, keys.summary, keys.sizes, keys.activity, keys.history]) qc.invalidateQueries({ queryKey: k });
    qc.invalidateQueries({ queryKey: [...keys.pane, id] });
  };
  const search = useMutation({
    mutationFn: () => post<{ items: Candidate[]; errors: string[] }>(`${base}/search`, {
      title: (title ?? d?.match?.title ?? d?.group?.title ?? "").trim(), year: year ? Number(year) : null,
    }),
    onSuccess: (r) => { setFound(r.items); setMsg(r.items.length ? null : "No title found. Try fewer words."); },
    onError: (e) => setMsg((e as Error).message),
  });
  const choose = useMutation({
    mutationFn: async ({ c, own }: { c: Candidate; own?: boolean }) => {
      if (d?.status === "sorted") {
        const r = await saySo<unknown>(`/files/${id}/undo`);
        if (r === null) throw new Error("The file was not put back, so the match was not changed.");
      }
      return post<{ matched: number }>(`${base}/choose`, { source: c.source, ext_id: c.ext_id, ...(own ? { layout: "entries" } : {}) });
    },
    onSuccess: (r) => { refresh(); onDone(`Matched${r && typeof r.matched === "number" ? ` ${r.matched} ${r.matched === 1 ? "file" : "files"}` : ""} to the new title.`); },
    onError: (e) => setMsg((e as Error).message),
  });

  const list = (found ?? d?.group?.candidates ?? []).slice(0, 5);
  const ownFolder = d?.category === "anime";
  const busy = search.isPending || choose.isPending;
  const reason = d?.status === "sorted"
    ? "Pick the right title. The file is put back first, then waits for you to sort it again under the new title. The choice applies to the whole group and is remembered."
    : "Pick the right title. The choice applies to the whole group and is remembered.";
  const submit = (e: FormEvent) => { e.preventDefault(); search.mutate(); };

  return (
    <div className="dialog-wrap" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="dialog cm-dialog" role="dialog" aria-modal="true" aria-labelledby={titleId} ref={box}>
        <h2 id={titleId}>{review ? "Match this file" : "Change match"}</h2>
        {detail.isPending && <p className="muted">Loading…</p>}
        {detail.isError && <p className="error" role="alert">{(detail.error as Error).message}</p>}
        {d && (
          <>
            <p className="muted small">{reason}</p>
            {list.length > 0 && (
              <ul className="cm-cands">
                {list.map((c, i) => (
                  <li key={`${c.source}-${c.ext_id}`}>
                    <button type="button" className="cm-cand" disabled={busy} onClick={() => choose.mutate({ c })}
                      autoFocus={i === 0}>
                      <span className="strong">{c.title}{c.year ? ` (${c.year})` : ""}</span>
                      <span className="muted small">{c.kind === "movie" ? "Movie" : "Series"} · {c.source.toUpperCase()}{c.score != null ? ` · ${c.score}% fit` : ""}</span>
                    </button>
                    {ownFolder && c.source === "local" && c.kind !== "movie" && (
                      <button type="button" className="cm-own" disabled={busy} onClick={() => choose.mutate({ c, own: true })}>
                        Keep {c.title} as its own series folder
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            )}
            <form className="cm-search" onSubmit={submit}>
              <label>
                <span className="sr-only">Title</span>
                <input type="text" value={title ?? d.match?.title ?? d.group?.title ?? ""} onChange={(e) => setTitle(e.target.value)} placeholder="Title" />
              </label>
              <label>
                <span className="sr-only">Year (optional)</span>
                <input type="text" inputMode="numeric" value={year} placeholder="Year"
                  onChange={(e) => setYear(e.target.value.replace(/\D/g, "").slice(0, 4))} className="cm-year" />
              </label>
              <button type="submit" className="btn-primary" disabled={busy || !(title ?? d.match?.title ?? d.group?.title ?? "").trim()}>
                {search.isPending ? "Searching…" : "Search for a title"}
              </button>
            </form>
          </>
        )}
        {msg && <p className="error" role="alert">{msg}</p>}
        <div className="dialog-actions">
          <button type="button" className="btn" onClick={onClose}>Close</button>
        </div>
      </div>
    </div>
  );
}
