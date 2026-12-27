import { useState } from "react";
import { post } from "../../lib/api";
import { ConfirmDialog } from "../ConfirmDialog";
import { FolderPicker } from "../FoldersCard";

interface Preview {
  preview_token: string;
  ops: { src: string; dst: string }[];
}
interface Result { job: { status: string; result?: { moved: number; error?: string } } }

export function CombineFolders({ paths, onClose, onDone }: {
  paths: string[]; onClose: () => void; onDone: (message: string) => void;
}) {
  const [source, setSource] = useState(paths[0]);
  const [destination, setDestination] = useState(paths[1] ?? "");
  const [picking, setPicking] = useState(!paths[1]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const run = async () => {
    if (busy) return;
    if (!destination || picking) { setError("Choose the folder to keep first."); return; }
    setBusy(true);
    setError("");
    try {
      const preview = await post<Preview>("/items/combine", { source, destination, preview: true });
      if (!preview.preview_token || !preview.ops.length) throw new Error("No eligible files to move.");
      const { job } = await post<Result>("/items/combine?wait=true", {
        source, destination, preview: false, preview_token: preview.preview_token,
      });
      if (job.status !== "done" || job.result?.moved !== preview.ops.length) {
        onDone(`Moved ${job.result?.moved ?? 0} of ${preview.ops.length} files. ${job.result?.error ?? "Check Jobs and History before retrying."}`);
      } else onDone(`Combined ${job.result.moved} files into ${destination}.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally { setBusy(false); }
  };
  return <ConfirmDialog title="Combine folders" confirm="Combine folders"
    cancel="Cancel" busy={busy} error={error} onConfirm={run} onCancel={onClose}>
    <div style={{ overflowWrap: "anywhere" }}>
      <p>Move contents from<br /><strong>{source}</strong></p>
      <p>Keep this folder<br /><strong>{destination || "Choose a destination"}</strong></p>
      {!picking && <div className="actions">
        <button className="btn" disabled={busy} onClick={() => { setSource(destination); setDestination(source); setError(""); }}>Swap folders</button>
        <button className="btn" disabled={busy} onClick={() => setPicking(true)}>Choose another folder</button>
      </div>}
      {picking && <FolderPicker label="destination" start={source.slice(0, source.lastIndexOf("/"))}
        onCancel={() => destination ? setPicking(false) : onClose()}
        onPick={(p) => { setDestination(p); setPicking(false); setError(""); }} />}
      <p className="small">Moves all files, including subtitles and artwork, into one folder. Existing season folders are used when possible. Nothing is overwritten or deduplicated.</p>
    </div>
  </ConfirmDialog>;
}
