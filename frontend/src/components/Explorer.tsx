import { useEffect, useRef, useState, type ReactNode } from "react";
import { useLocation, useNavigate, useNavigationType } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { keys } from "../lib/api";

const paths: Record<string, string> = {
  all: "M3 7V5a2 2 0 0 1 2-2h5l2.5 3H19a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Zm0 2h18",
  undo: "M9 4 3 10l6 6M3 10h11a7 7 0 0 1 7 7v2",
  history: "M3 11a9 9 0 1 1 2 7M3 5v6h6m3-4v5l3 2",
  shares: "M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7L12 5m2 6a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7L12 19",
  settings: "M4 6h7M15 6h5M4 12h2m4 0h10M4 18h9m4 0h3M11 6a2 2 0 1 0 4 0 2 2 0 1 0-4 0M6 12a2 2 0 1 0 4 0 2 2 0 1 0-4 0M13 18a2 2 0 1 0 4 0 2 2 0 1 0-4 0",
  left: "m3 13 3-9h12l3 9v6H3zm0 0h5l1.5 3h5L16 13h5",
  needs_you: "M12 3a9 9 0 1 0 .01 0M9 9a3 3 0 1 1 5 2.2c-1.5 1.1-2 1.4-2 2.8m0 3h.01",
  sorted: "M12 3a9 9 0 1 0 .01 0M8 12l3 3 5-6",
  duplicates: "M8 8h12v13H8zM4 16V3h12",
  suspicious: "M12 2 4 5v6q0 7 8 11 8-4 8-11V5zM12 7v5m0 3h.01",
  problems: "m10.3 4-8 14a1.8 1.8 0 0 0 1.6 2.5h16.2a1.8 1.8 0 0 0 1.6-2.5l-8-14a2 2 0 0 0-3.4 0M12 9v4m0 3h.01",
  locked: "M5 10h14v11H5zM8 10V7a4 4 0 1 1 8 0v3m-4 5v2",
  "compress-video": "M3 6h12v12H3zm12 4 6-4v12l-6-4",
  "compress-image": "M3 4h18v16H3zM3 17l6-6 5 5 3-3 4 4M16 8h.1",
  tv: "M3 5h18v13H3zM9 21h6",
  movie: "M3 4h18v16H3zM7 4v16M17 4v16M3 9h4M3 15h4M17 9h4m-4 6h4M7 12h10",
  anime: "M10 4q0 9 8 9-8 0-8 9 0-9-8-9 8 0 8-9zM19 2v6m-3-3h6",
  new: "M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
  trash: "M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15m-8 4v7m4-7v7",
  back: "m15 5-7 7 7 7", next: "m9 5 7 7-7 7", up: "M12 20V4M5 11l7-7 7 7",
  home: "m2 11 10-8 10 8m-17-2v12h5v-7h4v7h5V9",
  refresh: "M20 10a8 8 0 1 0-.5 6M20 4v6h-6",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0zm-2 5 6 6",
  order: "M4 6h10M4 12h7M4 18h4M17 5v15m-4-4 4 4 4-4",
  list: "M3 6h1m4 0h13M3 12h1m4 0h13M3 18h1m4 0h13",
  tiles: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  info: "M3 4h18v16H3zm12 0v16", side: "M3 4h18v16H3zM9 4v16",
  keyboard: "M2 5h20v14H2zm4 4h.1M10 9h.1M14 9h.1M18 9h.1M6 12h.1M10 12h.1M14 12h.1M18 12h.1M8 15h8",
  play: "M7 4v16l13-8z", edit: "m4 16 12-12 4 4L8 20H4zm10-10 4 4",
  more: "M5 12h.2m6.7 0h.2m6.7 0h.2",
};

export function Glyph({ name, size = 18 }: { name: string; size?: number }) {
  return <svg className="glyph" aria-hidden="true" width={size} height={size} viewBox="0 0 24 24"
    fill="none" stroke="currentColor" strokeWidth={name === "more" ? 3.5 : 1.8} strokeLinecap="round" strokeLinejoin="round">
    <path d={paths[name] ?? paths.all} />
  </svg>;
}

const menuIcons: [RegExp, string][] = [
  [/watch|play/, "play"], [/upgrade|release|download/, "new"], [/lock/, "locked"],
  [/trash|quarantine|remove|delete/, "trash"], [/copy|dup/, "duplicates"], [/sort|match/, "sorted"],
  [/scan|retry|refresh/, "refresh"], [/share|link/, "shares"], [/edit|rename|pattern/, "edit"],
  [/compress/, "compress-video"], [/missing|search|find/, "search"], [/history|undo|restore/, "history"],
  [/filter/, "settings"],
];

export function menuGlyph(id: string) {
  return menuIcons.find(([pattern]) => pattern.test(id))?.[1] ?? "all";
}

export function FolderIcon({ brand = false }: { brand?: boolean }) {
  return <span aria-hidden="true" className={brand ? "folder-icon brand-icon" : "folder-icon"}>
    {brand && <span />}
  </span>;
}

export function useViewOption(key: string, initial: boolean) {
  const [value, set] = useState(() => {
    try { return (localStorage.getItem(key) ?? String(initial)) === "true"; }
    catch { return initial; }
  });
  useEffect(() => {
    try { localStorage.setItem(key, String(value)); } catch { /* Private browsing */ }
  }, [key, value]);
  return [value, set] as const;
}

export function Tool({ name, label, onClick, pressed, disabled, className }: {
  name: string; label: string; onClick: () => void; pressed?: boolean; disabled?: boolean; className?: string;
}) {
  return <button type="button" className={"explorer-tool " + (className ?? "")} title={label}
    aria-label={label} aria-pressed={pressed} disabled={disabled} onClick={onClick}>
    <Glyph name={name} />
  </button>;
}

export function Shortcuts() {
  const ref = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    function close(e: Event) {
      const panel = ref.current;
      if (!panel?.open) return;
      if (e instanceof KeyboardEvent) {
        if (e.key !== "Escape") return;
        panel.querySelector("summary")?.focus();
      } else if (panel.contains(e.target as Node)) return;
      panel.open = false;
    }
    document.addEventListener("pointerdown", close);
    document.addEventListener("keydown", close);
    document.addEventListener("focusin", close);
    return () => {
      document.removeEventListener("pointerdown", close);
      document.removeEventListener("keydown", close);
      document.removeEventListener("focusin", close);
    };
  }, []);
  return <details className="shortcuts" ref={ref}>
    <summary className="explorer-tool" title="Keyboard shortcuts" aria-label="Keyboard shortcuts"><Glyph name="keyboard" size={20}/></summary>
    <div><strong>File shortcuts</strong>
      {Object.entries({"Search":"Ctrl / ⌘ F", "Open":"Enter", "Parent folder":"Alt ↑", "Extend selection":"Shift ↑ ↓", "Select all":"Ctrl / ⌘ A", "Rename":"F2", "Clear selection":"Esc", "Activity":"F8"}).map(([label,key]) =>
        <p key={key}>{label}<kbd>{key}</kbd></p>)}
    </div>
  </details>;
}

// BrowserRouter indexes only entries inside this app. Keep the forward limit in
// the shell so a trip to History or Settings doesn't reset it.
export function useHistoryBounds() {
  const location = useLocation();
  const type = useNavigationType();
  const index: number = window.history.state?.idx ?? 0;
  const [end, setEnd] = useState(index);
  useEffect(() => {
    setEnd((old) => type === "PUSH" ? index : Math.max(old, index));
  }, [location.key, type, index]);
  return { back: index > 0, forward: index < end };
}

export function AddressBar({ children, search, goUp, history }: {
  children: ReactNode; search: ReactNode; goUp?: () => void; history: ReturnType<typeof useHistoryBounds>;
}) {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  const trail = useRef<HTMLElement>(null);
  const location = useLocation();
  useEffect(() => {
    const node = trail.current;
    if (node) node.scrollLeft = node.scrollWidth;
  }, [location.search]);
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (document.querySelector('[aria-modal="true"], [role="menu"], dialog[open]') || e.defaultPrevented) return;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "f") {
        e.preventDefault();
        document.querySelector<HTMLInputElement>("#files-search")?.select();
      } else if (e.altKey && e.key === "ArrowUp" && goUp) {
        e.preventDefault();
        goUp();
      }
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [goUp]);
  async function refresh() {
    setBusy(true);
    try { await Promise.all([keys.browse, keys.sizes, keys.libraries, keys.quarantine].map(queryKey => qc.invalidateQueries({queryKey}))); }
    finally { setBusy(false); }
  }
  return <div className="address-bar">
    <Tool name="back" label="Back" disabled={!history.back} onClick={() => navigate(-1)} />
    <Tool name="next" label="Forward" disabled={!history.forward} onClick={() => navigate(1)} />
    <Tool name="up" label="Up one folder" disabled={!goUp} onClick={() => goUp?.()} />
    <nav ref={trail} className="address-path" aria-label="Folder path">
      <Tool name="home" label="All files" onClick={() => navigate("/?view=all")} />
      {children}
    </nav>
    <Tool name="refresh" label="Refresh" disabled={busy} onClick={refresh} />
    {search}
  </div>;
}
