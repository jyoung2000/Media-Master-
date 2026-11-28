import { useCallback, useEffect, useMemo, useRef, useState } from "react";

/** One "Save changes" for every card on the Settings page (UI_SPEC §4). Each card registers
 * whether it has unsaved changes and how to save them. */
export interface CardReg {
  set: (id: string, dirty: boolean, save: () => Promise<unknown>) => void;
  drop: (id: string) => void;
}

export function useSaveRegistry() {
  const cards = useRef(new Map<string, { dirty: boolean; save: () => Promise<unknown> }>());
  const [version, setVersion] = useState(0);
  const [state, setState] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const [error, setError] = useState<string | null>(null);

  const reg: CardReg = useMemo(
    () => ({
      set: (id, dirty, save) => {
        const prev = cards.current.get(id);
        cards.current.set(id, { dirty, save });
        if (!prev || prev.dirty !== dirty) {
          setVersion((v) => v + 1);
          if (dirty) setState("idle");
        }
      },
      drop: (id) => {
        cards.current.delete(id);
        setVersion((v) => v + 1);
      },
    }),
    [],
  );

  const dirty = useMemo(
    () => [...cards.current.values()].some((c) => c.dirty),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [version],
  );

  const saveAll = useCallback(async (): Promise<boolean> => {
    setState("saving");
    setError(null);
    try {
      for (const c of cards.current.values()) if (c.dirty) await c.save();
      setState("saved");
      return true;
    } catch (e) {
      setError((e as Error).message);
      setState("error");
      return false;
    }
  }, []);

  const note =
    state === "saving" ? "Saving…" : state === "error" ? error ?? "Could not save." :
    dirty ? "You have unsaved changes" : state === "saved" ? "All changes saved" : "No changes yet";
  return { reg, dirty, saveAll, saving: state === "saving", note, failed: state === "error" };
}

/** Register a card's dirty flag and save function with the page registry. */
export function useCard(reg: CardReg | undefined, id: string, dirty: boolean, save: () => Promise<unknown>) {
  const saveRef = useRef(save);
  saveRef.current = save;
  useEffect(() => {
    reg?.set(id, dirty, () => saveRef.current());
  }, [reg, id, dirty]);
  useEffect(() => () => reg?.drop(id), [reg, id]);
}
