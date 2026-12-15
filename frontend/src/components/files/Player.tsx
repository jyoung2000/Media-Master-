import { useEffect, useRef, useState } from "react";

/** The player dialog (UI_SPEC v4 §2.5): most of the window, the file streamed with HTTP Range
 * (`GET /files/{id}/stream`), previous and next in the view, "Open in the side pane", Escape closes.
 * A format the browser cannot play shows the stills and the words "This format cannot play in the
 * browser". */
export function Player(props: {
  id: number;
  quarantine?: boolean;
  name: string;
  hasPrev: boolean;
  hasNext: boolean;
  onPrev: () => void;
  onNext: () => void;
  onPane: () => void;
  onClose: () => void;
}) {
  const { id, name, hasPrev, hasNext, onPrev, onNext, onPane, onClose } = props;
  const [failed, setFailed] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const closeBtn = useRef<HTMLButtonElement>(null);
  const opener = useRef<HTMLElement | null>(document.activeElement as HTMLElement | null);

  useEffect(() => {
    closeBtn.current?.focus();
    const back = opener.current;
    return () => back?.focus?.();
  }, []);
  useEffect(() => setFailed(false), [id]);

  const onKey = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "Escape") { e.preventDefault(); onClose(); }
    else if (e.key === "ArrowLeft" && hasPrev && e.altKey) onPrev();
    else if (e.key === "ArrowRight" && hasNext && e.altKey) onNext();
    else if (e.key === "Tab") {
      const focusables = [...(ref.current?.querySelectorAll<HTMLElement>("button:not([disabled]), video[controls], a[href]") ?? [])];
      if (focusables.length === 0) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    }
  };

  return (
    <div className="player-backdrop" onClick={onClose}>
      <div ref={ref} className="mm-player" role="dialog" aria-modal="true" aria-label={`Watch ${name}`}
        onClick={(e) => e.stopPropagation()} onKeyDown={onKey}>
        <div className="player-head">
          <span className="player-name" title={name}>{name}</span>
          <span className="player-actions">
            <button type="button" className="btn" disabled={!hasPrev} onClick={onPrev}>Previous</button>
            <button type="button" className="btn" disabled={!hasNext} onClick={onNext}>Next</button>
            <button type="button" className="btn" onClick={onPane}>Open in the side pane</button>
            <button type="button" className="btn" ref={closeBtn} onClick={onClose}>Close</button>
          </span>
        </div>
        {failed && props.quarantine ? (
          <p role="alert">This file cannot play in this browser. Download it to use another player.</p>
        ) : failed ? (
          <div className="player-stills">
            <p className="muted">This format cannot play in the browser. The stills are at the start, a quarter, half and three quarters of the way through.</p>
            <div className="stills">
              {[0, 1, 2, 3].map((n) => (
                <img key={n} src={`/api/v1/files/${id}/frames/${n}`} alt={`Still ${n + 1} of 4`} />
              ))}
            </div>
          </div>
        ) : (
          <video key={id} className="player-video" controls preload="metadata" src={`/api/v1/${props.quarantine ? "quarantine" : "files"}/${id}/stream`}
            onError={() => setFailed(true)} aria-label={`Video: ${name}`} />
        )}
      </div>
    </div>
  );
}
