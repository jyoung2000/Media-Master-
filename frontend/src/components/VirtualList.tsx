import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";

/** Fixed-height windowing (UI_SPEC §5: lists are virtualized): only the rows in view, plus a
 * small overscan, are in the DOM. Calls onNearEnd when the end of the loaded rows is close,
 * so the next server page loads. */
export function VirtualList(props: {
  count: number;
  rowHeight: number;
  render: (index: number) => ReactNode;
  onNearEnd?: () => void;
  activeIndex?: number;
}) {
  const { count, rowHeight, render, onNearEnd, activeIndex = -1 } = props;
  const ref = useRef<HTMLDivElement>(null);
  const [scroll, setScroll] = useState(0);
  const [height, setHeight] = useState(600);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setHeight(el.clientHeight || 600));
    ro.observe(el);
    setHeight(el.clientHeight || 600);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    const el = ref.current;
    if (!el || activeIndex < 0) return;
    const top = activeIndex * rowHeight;
    if (top < el.scrollTop) el.scrollTop = top;
    else if (top + rowHeight > el.scrollTop + el.clientHeight) el.scrollTop = top + rowHeight - el.clientHeight;
  }, [activeIndex, rowHeight]);

  const overscan = 6;
  const start = Math.max(0, Math.floor(scroll / rowHeight) - overscan);
  const end = Math.min(count, Math.ceil((scroll + height) / rowHeight) + overscan);

  useEffect(() => {
    if (onNearEnd && end >= count - overscan) onNearEnd();
  }, [end, count, onNearEnd]);

  const items = [];
  for (let i = start; i < end; i++) {
    items.push(
      <div key={i} className="vrow" style={{ top: i * rowHeight, height: rowHeight }}>
        {render(i)}
      </div>,
    );
  }
  return (
    <div className="vlist" ref={ref} onScroll={(e) => setScroll(e.currentTarget.scrollTop)}>
      <div className="vspace" style={{ height: count * rowHeight }}>{items}</div>
    </div>
  );
}
