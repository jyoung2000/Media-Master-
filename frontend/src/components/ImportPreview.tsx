import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { ApiError } from "../lib/api";
import {
  applyImport, errorWords, EXPIRED_WORDS, CHANGED_WORDS, jobItems, jobEnded, replanImport, seedJob, useJob,
  type ImportItem, type ImportPlan, type Job, type JobItemRow,
} from "../lib/api_history_settings";
import { midTrim, formatSize } from "../lib/format";

/** UI_SPEC v4 §8 "Import backup" and §9: the import preview. Choices (rules, folder questions,
 * candidates) re-plan on the server; nothing changes until Apply. A 404 sends the user back to
 * the file picker; a 409 plans again. */

/** The words of each outcome (plan §6.7). */
export const OUTCOME_WORDS: Record<string, string> = {
  move: "Will be moved",
  already: "Already as in the backup",
  match: "Match will be put back",
  not_found: "This file is in the backup but mediaMaster can't find it.",
  in_quarantine: "In Quarantine now",
  ambiguous: "Several files match this one. Choose which one",
  refused_target: "Something else is at the target, so this file is not moved. It is not overwritten.",
  refused_locked: "Locked: unlock it first",
  refused_busy: "In use by a running job",
  refused_fs: "The file system will not do this move",
  not_in_backup: "Not in the backup. Left as it is.",
  unchecked: "This folder has not been checked since the backup was made. Scan first.",
  stale: "This file changed since the preview. Preview again to include it.",
};
const ORDER = Object.keys(OUTCOME_WORDS);
const PAGE = 50;
const NONE = "__none"; // the option "Leave these files out"

type Watch = { id: number; kind: "plan" };

/** A select's value for a choice: unanswered is "", "leave out" is NONE, else the id. */
const answerValue = (m: Record<string, number | null>, k: string) => (k in m ? String(m[k] ?? NONE) : "");
const picked = (v: string): number | null => (v === NONE ? null : Number(v));

export function ImportPreview({ uploadJobId, onClose, onStarted }: {
  uploadJobId: number;
  onClose: () => void;
  /** The apply job has started; the page shows it in its job line. */
  onStarted: (job: Job) => void;
}) {
  const qc = useQueryClient();
  const [plan, setPlan] = useState<ImportPlan | null>(null);
  const [planJobId, setPlanJobId] = useState<number | null>(null);
  const [rules, setRules] = useState<string[]>([]);
  const [folderMap, setFolderMap] = useState<Record<string, number | null>>({});
  const [choices, setChoices] = useState<Record<string, number | null>>({});
  const [watch, setWatch] = useState<Watch | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [expired, setExpired] = useState(false);
  const [pages, setPages] = useState<Record<string, JobItemRow[]>>({});
  const job = useJob(watch?.id ?? null);

  // The first plan: the upload's own plan job (the upload job is the plan's source).
  useEffect(() => {
    setWatch({ id: uploadJobId, kind: "plan" });
  }, [uploadJobId]);

  // When the watched job ends: a plan becomes the preview; an apply closes the dialog.
  useEffect(() => {
    if (!watch || !job || !jobEnded(job)) return;
    if (job.status !== "done") {
      setError(job.reason ?? "The backup could not be read.");
      setWatch(null);
      return;
    }
    if (watch.kind === "plan") {
      const p = job.result as unknown as ImportPlan;
      setPlan(p);
      setPlanJobId(p.job); // the items of this plan are under its own job (a re-plan has a new one)
      setRules(p.sections.filter((s) => s.ticked).map((s) => s.key));
      setPages({});
      setError(null);
      setWatch(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job?.status, watch?.id]);

  const current = { rules, folder_map: folderMap, choices };

  /** Plan again with the choices made here. */
  const replan = async (next: typeof current) => {
    setError(null);
    try {
      const r = await replanImport(uploadJobId, next);
      seedJob(qc, r.job);
      setWatch({ id: r.job.id, kind: "plan" });
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) setExpired(true);
      else setError(errorWords(e));
    }
  };

  const toggleRule = (key: string) => {
    const next = rules.includes(key) ? rules.filter((k) => k !== key) : [...rules, key];
    setRules(next);
    void replan({ ...current, rules: next });
  };

  const answerFolder = (backupPath: string, v: string) => {
    const next = { ...folderMap, [backupPath]: picked(v) };
    setFolderMap(next);
    void replan({ ...current, folder_map: next });
  };

  const answerChoice = (uid: string, v: string) => {
    const next = { ...choices, [uid]: picked(v) };
    setChoices(next);
    void replan({ ...current, choices: next });
  };

  const apply = async () => {
    if (!plan) return;
    setError(null);
    try {
      const r = await applyImport(uploadJobId, plan.preview_token, current);
      seedJob(qc, r.job);
      onStarted(r.job);
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) setExpired(true);
      else if (e instanceof ApiError && e.status === 409) {
        setError(CHANGED_WORDS);
        void replan(current);
      } else setError(errorWords(e));
    }
  };

  // Escape closes the preview (the import is not started).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const loadMore = async (outcome: string, offset: number) => {
    if (planJobId == null) return;
    const r = await jobItems(planJobId, outcome, offset, PAGE);
    setPages((p) => ({ ...p, [outcome]: [...(p[outcome] ?? []), ...r.items] }));
  };

  if (expired) {
    return (
      <div className="dialog-backdrop">
        <div className="dialog hs-import" role="dialog" aria-modal="true" aria-labelledby="imp-title">
          <h2 id="imp-title">Import a backup</h2>
          <p role="alert">{EXPIRED_WORDS}</p>
          <div className="dialog-actions">
            <button type="button" className="btn-primary" onClick={onClose}>Choose a backup file</button>
          </div>
        </div>
      </div>
    );
  }

  const busy = !!watch;
  const n = plan ? plan.counts.move + plan.counts.rules : 0;
  return (
    <div className="dialog-backdrop">
      <div className="dialog hs-import" role="dialog" aria-modal="true" aria-labelledby="imp-title">
        <h2 id="imp-title">
          {plan ? `Import a backup from ${dateWords(plan.created_at)}: ${plan.counts.move} ${plan.counts.move === 1 ? "file" : "files"} will change` : "Reading the backup…"}
        </h2>
        {watch && <p className="hs-muted" role="status">{job?.title ?? "Planning the import"}… Progress is in the activity bar.</p>}
        {error && <p className="hs-error" role="alert">{error}</p>}
        {plan && (
          <div className="dialog-body hs-import-body">
            <p className="hs-muted">
              {plan.file} · {plan.files} files in the backup · {plan.counts.already} already as in the backup · {plan.counts.left_out} left out.
            </p>

            {plan.sections.length > 0 && (
              <section aria-label="Rules that differ">
                <h3>Rules that differ ({plan.sections.length})</h3>
                <ul className="hs-plain">
                  {plan.sections.map((s) => (
                    <li key={s.key} className="hs-rule">
                      <label className="hs-check">
                        <input type="checkbox" checked={rules.includes(s.key)} disabled={busy}
                          onChange={() => toggleRule(s.key)} />
                        <span>{s.label}: <span className="hs-muted">Now → In the backup</span> {words(s.now)} → {words(s.backup)}</span>
                      </label>
                      {!rules.includes(s.key) && s.note && <p className="hs-note">{s.note}.</p>}
                    </li>
                  ))}
                </ul>
              </section>
            )}

            {plan.questions.map((q) => (
              <section key={q.backup_path} aria-label="Folder question" className="hs-question">
                <label htmlFor={`fq-${q.backup_path}`} className="hs-label">{q.question}</label>
                <select id={`fq-${q.backup_path}`} disabled={busy} value={answerValue(folderMap, q.backup_path)}
                  onChange={(e) => answerFolder(q.backup_path, e.target.value)}>
                  <option value="">Choose a folder</option>
                  {q.options.map((o) => <option key={o.id} value={o.id}>{o.path}</option>)}
                  <option value={NONE}>{q.leave_out}</option>
                </select>
              </section>
            ))}

            {plan.scan.length > 0 && (
              <p className="hs-note">Some folders have not been checked since the backup was made. <Link to="/">Scan them in Files</Link> first.</p>
            )}

            {ORDER.filter((o) => (plan.counts[o] ?? 0) > 0).map((o) => {
              const first: ImportItem[] = plan.pages[o] ?? [];
              const shown = pages[o] ? pages[o] : first.map((it) => ({ id: it.seq, seq: it.seq, media_file_id: it.media_file_id, path: it.path, size: null, state: "done", reason: it.words, outcome: it.outcome }));
              const total = plan.counts[o] ?? 0;
              return (
                <section key={o} aria-label={OUTCOME_WORDS[o]}>
                  <h3>{OUTCOME_WORDS[o]} ({total})</h3>
                  {o === "move" && <p className="hs-muted hs-legend">from where it is now, to where the backup has it</p>}
                  <ul className="hs-plain">
                    {shown.map((it) => (
                      <li key={`${o}-${it.seq}`} className="hs-item">
                        {o === "move" && (it as unknown as Partial<ImportItem>).move_to ? (
                          <span className="hs-move">
                            <span className="hs-muted">{OUTCOME_WORDS.move}: </span>
                            <span title={it.path}>{midTrim(it.path, 80)}</span>
                            <span aria-hidden="true"> → </span><span className="sr-only"> to </span>
                            <span title={(it as unknown as ImportItem).move_to ?? ""}>{midTrim((it as unknown as ImportItem).move_to ?? "", 80)}</span>
                          </span>
                        ) : o === "move" ? (
                          <span className="hs-move"><span className="hs-muted">{OUTCOME_WORDS.move}: </span><span title={it.path}>{midTrim(it.path, 80)}</span></span>
                        ) : (
                          <span title={it.path}>{midTrim(it.path, 80)}</span>
                        )}
                        {it.reason && o !== "move" && <span className="hs-muted"> {it.reason}</span>}
                        {o === "ambiguous" && first.find((f) => f.seq === it.seq)?.candidates && (
                          <AmbiguousChoice item={first.find((f) => f.seq === it.seq) as ImportItem}
                            value={answerValue(choices, first.find((f) => f.seq === it.seq)?.uid ?? "")}
                            disabled={busy} onAnswer={answerChoice} />
                        )}
                      </li>
                    ))}
                  </ul>
                  {shown.length < total && (
                    <button type="button" className="btn" onClick={() => void loadMore(o, shown.length)}>
                      Show more ({shown.length} of {total})
                    </button>
                  )}
                </section>
              );
            })}
            {plan.counts.in_quarantine > 0 && (
              <p className="hs-note"><Link to="/?view=quarantine">See the files in Quarantine</Link>.</p>
            )}
          </div>
        )}
        <div className="dialog-actions">
          {plan && (
            <button type="button" className="btn-primary" disabled={busy || n === 0} onClick={() => void apply()}>
              {`Apply these ${n} ${n === 1 ? "change" : "changes"}`}
            </button>
          )}
          <button type="button" className="btn" onClick={onClose}>Close</button>
        </div>
      </div>
    </div>
  );
}

function AmbiguousChoice({ item, value, disabled, onAnswer }: {
  item: ImportItem; value: string; disabled: boolean;
  onAnswer: (uid: string, v: string) => void;
}) {
  const uid = item.uid ?? "";
  return (
    <div className="hs-choice">
      <label className="hs-label" htmlFor={`cand-${uid}`}>Which file is this?</label>
      <select id={`cand-${uid}`} disabled={disabled || !uid} value={String(value)} onChange={(e) => onAnswer(uid, e.target.value)}>
        <option value="">Choose a file</option>
        {(item.candidates ?? []).map((c) => <option key={c.id} value={c.id}>{midTrim(c.path, 70)}</option>)}
        <option value={NONE}>Leave these files out</option>
      </select>
    </div>
  );
}

function words(v: unknown): string {
  if (v == null) return "none";
  if (typeof v === "string") return midTrim(v, 60);
  if (typeof v === "number") return formatSize(v);
  if (typeof v === "boolean") return v ? "on" : "off";
  return "changed";
}

function dateWords(iso: string | null): string {
  if (!iso) return "an earlier date";
  return new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short" });
}
