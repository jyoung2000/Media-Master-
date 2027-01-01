import type { Results } from "../lib/arr";
import { formatSize } from "../lib/format";

export function ReleaseChoices({ releases, index, select, busy, unavailable }: {
  releases: Results["releases"]; index: number; select: (index: number) => void;
  busy: boolean; unavailable?: string;
}) {
  return (
    <fieldset className="arr-results" disabled={busy}>
      <legend>{releases.some(r => r.requestable) ? "Choose a release" : "Better versions found"}</legend>
      {releases.map((r, i) => <label key={i}>
        {r.requestable && <input type="radio" name="release" checked={index === i} onChange={() => select(i)} />}
        <span><strong>{r.title}</strong>
          <span className="muted">{[r.quality, r.languages.join(", "), r.size ? formatSize(r.size) : "", r.indexer,
            "Score " + r.score].filter(Boolean).join(" · ")}</span>
          {!r.requestable && <span>{unavailable}</span>}
        </span>
      </label>)}
    </fieldset>
  );
}
