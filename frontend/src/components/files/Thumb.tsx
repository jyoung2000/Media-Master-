import { FolderIcon, Glyph } from "../Explorer";
import { useState } from "react";
import { formatDuration } from "../../lib/format";

/** The row stays a folder even when its poster fails or no video is indexed. */
export function FolderThumb({ id }: { id?: number | null }) {
  const [failed, setFailed] = useState(false);
  return (
    <span className="thumb thumb-folder" aria-hidden="true">
      {id != null && !failed && (
        <img src={`/api/v1/files/${id}/thumb`} alt="" loading="lazy" decoding="async" width={72} height={40}
          draggable={false} onLoad={e => e.currentTarget.classList.add("loaded")} onError={() => setFailed(true)} />
      )}
      <FolderIcon />
    </span>
  );
}

/** The poster frame of a video (v3 §3, kept): a real frame, or "No preview" when it cannot be read. */
export function Thumb({ id, duration, changed }: { id: number; changed?: number | null; duration: number | null }) {
  const [failed, setFailed] = useState(false);
  return (
    <span className="thumb">
      {failed ? (
        <span className="no-preview" title="No preview"><Glyph name="movie" size={24} /></span>
      ) : (
        <img src={`/api/v1/files/${id}/thumb?v=${changed ?? 0}`} alt="" loading="lazy" decoding="async" width={72} height={40}
          onError={() => setFailed(true)} />
      )}
      {duration ? <span className="clock">{formatDuration(duration)}</span> : null}
    </span>
  );
}
