import { Glyph, menuGlyph } from "./Explorer";
import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";

/** One entry of a menu: an action, a submenu, or a separator (UI_SPEC v4 §2.6). A disabled entry keeps
 * its reason on screen and for screen readers. */
export type MenuEntry =
  | { sep: true; id: string }
  | {
      sep?: false;
      id: string;
      label: string;
      shortcut?: string;
      disabled?: boolean;
      reason?: string;
      danger?: boolean;
      onSelect?: () => void;
      submenu?: MenuEntry[];
    };

export interface MenuPos { x: number; y: number; from: HTMLElement | null }

/** The menu (role="menu", menuitems, real submenus). Arrow keys, Home, End, Enter, Escape (returns
 * focus to where it opened), first-letter jump, flips inside the window, and closes on an outside
 * pointer, a scroll, a resize (the parent closes it on a change of view). On a phone it is a sheet. */
export function ContextMenu(props: { entries: MenuEntry[]; at: MenuPos; label: string; onClose: () => void }) {
  const { entries, at, label, onClose } = props;
  const box = useRef<HTMLDivElement>(null);
  const returnTo = useRef<HTMLElement | null>(at.from ?? (document.activeElement as HTMLElement | null));
  const [pos, setPos] = useState({ left: at.x, top: at.y });
  const [sub, setSub] = useState<string | null>(null);
  const [active, setActive] = useState<number>(-1);
  const sheet = typeof window !== "undefined" && (window.innerWidth <= 600 || window.matchMedia("(pointer: coarse)").matches);

  const enabledIdx = entries.map((e, i) => (!e.sep ? i : -1)).filter((i) => i >= 0);

  // place inside the window
  useLayoutEffect(() => {
    if (sheet) return;
    const el = box.current;
    if (!el) return;
    const w = el.offsetWidth;
    const h = el.offsetHeight;
    const anchor = at.x === 0 && at.y === 0 ? at.from?.getBoundingClientRect() : undefined;
    const x = anchor?.left ?? at.x;
    const y = anchor ? anchor.bottom + 4 : at.y;
    const left = Math.max(8, Math.min(x, window.innerWidth - w - 8));
    const top = Math.max(8, Math.min(y, window.innerHeight - h - 8));
    setPos({ left, top });
  }, [at.x, at.y, at.from, sheet]);

  // focus the first enabled entry
  useEffect(() => {
    const first = enabledIdx[0];
    if (first !== undefined) {
      setActive(first);
      box.current?.querySelector<HTMLElement>(`[data-i="${first}"]`)?.focus({ preventScroll: true });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // close on an outside pointer, scroll, resize
  useEffect(() => {
    const down = (e: PointerEvent) => {
      if (!sheet && box.current && !box.current.contains(e.target as Node)) onClose();
    };
    // A scroll inside the menu (a focus that brings a submenu into view) is not a reason to close it.
    // Opening via keyboard or click can finish scrolling the trigger into view.
    let positioned = false;
    const frame = requestAnimationFrame(() => { positioned = true; });
    const close = (e: Event) => {
      if (!positioned && e.type === "scroll") return;
      if (box.current && e.target instanceof Node && box.current.contains(e.target)) return;
      onClose();
    };
    window.addEventListener("pointerdown", down, true);
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("pointerdown", down, true);
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
    };
  }, [onClose, sheet]);

  const focusIdx = (i: number) => {
    setActive(i);
    const target = box.current?.querySelector<HTMLElement>(`[data-i="${i}"]`);
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: "nearest" });
  };

  const step = (dir: 1 | -1) => {
    if (enabledIdx.length === 0) return;
    const cur = enabledIdx.indexOf(active);
    const next = cur < 0 ? (dir === 1 ? 0 : enabledIdx.length - 1) : (cur + dir + enabledIdx.length) % enabledIdx.length;
    focusIdx(enabledIdx[next]);
  };

  const close = () => {
    onClose();
    const back = returnTo.current;
    if (back && typeof back.focus === "function") window.setTimeout(() => back.focus({ preventScroll: true }), 0);
  };

  const activate = (i: number) => {
    const e = entries[i];
    if (!e || e.sep || e.disabled) return;
    if (e.submenu) {
      setSub(e.id);
      return;
    }
    close();
    e.onSelect?.();
  };

  const onKey = (ev: ReactKeyboardEvent<HTMLDivElement>) => {
    const k = ev.key;
    if (k === "ArrowDown") { ev.preventDefault(); step(1); }
    else if (k === "ArrowUp") { ev.preventDefault(); step(-1); }
    else if (k === "Home") { ev.preventDefault(); focusIdx(enabledIdx[0]); }
    else if (k === "End") { ev.preventDefault(); focusIdx(enabledIdx[enabledIdx.length - 1]); }
    else if (k === "Enter" || k === " ") { ev.preventDefault(); activate(active); }
    else if (k === "ArrowRight") {
      const e = entries[active];
      if (e && !e.sep && e.submenu) { ev.preventDefault(); setSub(e.id); }
    } else if (k === "ArrowLeft") {
      if (sub) { ev.preventDefault(); setSub(null); }
    } else if (k === "Escape") {
      ev.preventDefault();
      ev.stopPropagation();
      if (sub) setSub(null);
      else close();
    } else if (k === "Tab") {
      ev.preventDefault();
      close();
    } else if (k.length === 1 && /\S/.test(k)) {
      const letter = k.toLowerCase();
      const order = enabledIdx;
      const start = order.indexOf(active);
      const rotated = [...order.slice(start + 1), ...order.slice(0, start + 1)];
      const hit = rotated.find((i) => !entries[i].sep && (entries[i] as { label: string }).label.toLowerCase().startsWith(letter));
      if (hit !== undefined) focusIdx(hit);
    }
  };

  return (
    <>
    {sheet && <button type="button" tabIndex={-1} className="menu-dismiss" aria-label="Dismiss menu" onClick={close} />}
    <div
      ref={box}
      className={`ctx-menu${sheet ? " ctx-sheet" : ""}`}
      role="menu"
      aria-label={label}
      style={sheet ? undefined : { left: pos.left, top: pos.top }}
      onKeyDown={onKey}
    >
      {sheet && <p className="ctx-title">{label}</p>}
      {entries.map((e, i) =>
        e.sep ? (
          <div key={e.id} className="ctx-sep" role="separator" />
        ) : (
          <div key={e.id} className="ctx-item-wrap">
            <button
              type="button"
              role="menuitem"
              data-i={i}
              tabIndex={-1}
              aria-disabled={e.disabled ? true : undefined}
              aria-haspopup={e.submenu ? "menu" : undefined}
              aria-expanded={e.submenu ? sub === e.id : undefined}
              title={e.disabled && e.reason ? e.reason : undefined}
              className={`ctx-item${e.disabled ? " is-disabled" : ""}${e.danger ? " is-danger" : ""}${active === i ? " is-active" : ""}`}
              onMouseEnter={() => { setActive(i); if (e.submenu) setSub(e.id); else if (sub) setSub(null); }}
              onFocus={() => setActive(i)}
              onClick={(ev) => { ev.stopPropagation(); activate(i); }}
            >
              <Glyph name={menuGlyph(e.id)} size={16} />
              <span className="ctx-label">{e.label}</span>
              {e.shortcut && <span className="ctx-short">{e.shortcut}</span>}
              {e.submenu && <span className="ctx-arrow" aria-hidden="true">▸</span>}
            </button>
            {e.disabled && e.reason && <span className="ctx-reason">{e.reason}</span>}
            {e.submenu && sub === e.id && (
              <SubMenu entries={e.submenu} onPick={(entry) => { setSub(null); close(); entry.onSelect?.(); }} onBack={() => { setSub(null); focusIdx(i); }} />
            )}
          </div>
        ),
      )}
    </div>
    </>
  );
}

function SubMenu({ entries, onPick, onBack }: { entries: MenuEntry[]; onPick: (e: Extract<MenuEntry, { sep?: false }>) => void; onBack: () => void }) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    const trigger = el?.previousElementSibling?.closest(".ctx-item-wrap")?.querySelector("button");
    if (!el || !trigger || el.closest(".ctx-sheet")) return;
    const rect = trigger.getBoundingClientRect();
    const left = rect.right + el.offsetWidth <= window.innerWidth - 8 ? rect.right : rect.left - el.offsetWidth;
    el.style.left = Math.max(8, left) + "px";
    el.style.top = Math.max(8, Math.min(rect.top, window.innerHeight - el.offsetHeight - 8)) + "px";
  }, []);
  useEffect(() => {
    ref.current?.querySelector<HTMLElement>("[role=menuitem]:not([aria-disabled=true])")?.focus({ preventScroll: true });
  }, []);
  return (
    <div ref={ref} className="ctx-menu ctx-sub" role="menu" aria-label="Submenu"
      onKeyDown={(ev) => {
        if (ev.key === "Tab") return;
        ev.stopPropagation();
        if (ev.key === "ArrowLeft" || ev.key === "Escape") { ev.preventDefault(); onBack(); return; }
        const buttons = Array.from(ev.currentTarget.querySelectorAll<HTMLButtonElement>("button"));
        const i = buttons.indexOf(document.activeElement as HTMLButtonElement);
        const next = { ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: buttons.length - 1 }[ev.key];
        if (next != null) {
          ev.preventDefault();
          buttons[(next + buttons.length) % buttons.length]?.focus();
        }
      }}>
      {entries.map((e) =>
        e.sep ? <div key={e.id} className="ctx-sep" role="separator" /> : (
          <button key={e.id} type="button" role="menuitem" tabIndex={-1} aria-disabled={e.disabled ? true : undefined}
            className={`ctx-item${e.disabled ? " is-disabled" : ""}`} title={e.disabled ? e.reason : undefined}
            onClick={(ev) => { ev.stopPropagation(); if (!e.disabled) onPick(e); }}>
            <Glyph name={menuGlyph(e.id)} size={16} />
            <span className="ctx-label">{e.label}</span>
            {e.shortcut && <span className="ctx-short">{e.shortcut}</span>}
          </button>
        ),
      )}
    </div>
  );
}
