import { useState } from "react";
import { api } from "../lib/api";
import type { ShareColors, ShareSettings } from "./files/ShareDialog";

const labels = { movie: "Movies", tv: "TV", anime: "Anime", other: "Other" } as const;
const keys = Object.keys(labels) as Array<keyof ShareColors>;

export function ShareColorsEditor({ data, onSaved }: { data: ShareSettings; onSaved: () => void }) {
  const [draft, setDraft] = useState<ShareColors>(data.accents);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const edit = (colors: ShareColors) => {
    setDraft(colors);
    setError("");
    setNotice("");
  };
  const save = async () => {
    setSaving(true);
    setError("");
    try {
      const result = await api<ShareSettings>("/shares-settings", {
        method: "PUT", body: JSON.stringify({ accents: draft }),
      });
      setDraft(result.accents);
      setNotice("Colors saved. Artwork updates in the background. Copy a fresh link for Discord.");
      onSaved();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  };
  return (
    <fieldset className="share-colors" disabled={saving}>
      <legend>Share accent colors</legend>
      <p className="mm-muted">For thumbnails, watch pages and Discord. Anime keeps its own color. Other covers unclassified media.</p>
      <div className="accent-grid">
        {keys.map(key => (
          <div className="accent-option" key={key}>
            <label>
              <input type="color" aria-label={labels[key] + " accent"} value={draft[key]}
                onChange={e => edit({ ...draft, [key]: e.currentTarget.value })} />
              <span>{labels[key]}<code>{draft[key].toUpperCase()}</code></span>
            </label>
            <button type="button" className="linkish" aria-label={"Reset " + labels[key] + " color"}
              disabled={draft[key] === data.default_accents[key]}
              onClick={() => edit({ ...draft, [key]: data.default_accents[key] })}>Reset</button>
          </div>
        ))}
      </div>
      <div className="accent-actions">
        <button type="button" className="btn" onClick={() => edit(data.default_accents)}>Reset to defaults</button>
        <button type="button" className="btn-primary" disabled={keys.every(k => draft[k] === data.accents[k])}
          onClick={() => void save()}>{saving ? "Saving…" : "Save colors"}</button>
      </div>
      {notice && <p className="small" role="status">{notice}</p>}
      {error && <p className="error small" role="alert">{error}</p>}
    </fieldset>
  );
}
