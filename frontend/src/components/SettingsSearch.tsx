import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { useLocation } from "react-router-dom";

// Only index settings copy, never input values, placeholders, test responses or share links.
const searchable = [
  "h2", "h2 + .mm-muted", ".mm-key > h3", "legend", "label", "summary", ".mm-label", ".mm-cond-label", ".mm-help",
  ".mm-toggle-row .mm-src-text", "[aria-labelledby='h-sources'] h3",
  "[aria-labelledby='h-sources'] .mm-src-name", "[aria-labelledby='h-servers'] .mm-src-name",
].join(", ");

export default function SettingsSearch({ children }: { children: ReactNode }) {
  const input = useRef<HTMLInputElement>(null);
  const sections = useRef<HTMLDivElement>(null);
  const [query, setQuery] = useState("");
  const [count, setCount] = useState(0);
  const location = useLocation();
  const search = query.trim().toLowerCase();

  // A link to another settings section must reveal its scroll target.
  useLayoutEffect(() => { setQuery(""); }, [location]);

  useLayoutEffect(() => {
    const root = sections.current!;
    const terms = search.split(/\s+/);
    const filter = () => {
      let matches = 0;
      // Keep forms mounted so hidden edits still participate in Save changes.
      for (const card of root.querySelectorAll<HTMLElement>("section.mm-card")) {
        const text = Array.from(card.querySelectorAll(searchable), (el) => el.textContent).join(" ").toLowerCase();
        card.hidden = !terms.every((term) => text.includes(term));
        if (!card.hidden) matches++;
      }
      setCount(matches);
    };
    if (!search) {
      for (const card of root.querySelectorAll<HTMLElement>("section.mm-card[hidden]")) card.hidden = false;
      return;
    }
    filter();
    // Lazy chunks and query results can supply new labels after the last keystroke.
    const observer = new MutationObserver(filter);
    observer.observe(root, { childList: true, characterData: true, subtree: true });
    return () => observer.disconnect();
  }, [search]);

  function clear() {
    setQuery("");
    input.current?.focus();
  }

  return (
    <>
      <div className="mm-key">
        <label className="mm-label" htmlFor="settings-search">Search settings</label>
        <div className="settings-search-row">
          <input ref={input} id="settings-search" type="search" autoComplete="off" placeholder="Try duplicates, folders or API keys"
            value={query} onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => { if (event.key === "Escape" && !event.nativeEvent.isComposing) clear(); }} />
          {query && <button className="mm-btn" type="button" onClick={clear}>Clear</button>}
        </div>
        <span className="mm-muted" role="status">
          {search && (count ? `${count} matching ${count === 1 ? "section" : "sections"}` : "No matching settings. Try another search or clear the filter.")}
        </span>
      </div>
      <div className="settings-sections" ref={sections} data-filtering={!!search}>{children}</div>
    </>
  );
}
