// The line between two columns, to make one of them wider. How wide they may be is
// up to the stylesheet (.sidebar, .panel), so that also holds when the window changes.
import { t } from "../i18n.ts";
import { useEffect, useState } from "react";
import { app, useApp, WIDTHS } from "../store.ts";

/** of: the column that is changed. The sidebar is on its left, the panel on its right. */
export function Divider({ of }: { of: keyof typeof WIDTHS }) {
  const width = useApp((s) => s.prefs[of]), [dragging, setDragging] = useState(false), side = of === "sidebarWidth" ? 1 : -1;
  const root = document.documentElement;
  /** what it is now, in the unit of the preference: px, or the share of the stage */
  const measure = (line: Element) => {
    const column = (side > 0 ? line.previousElementSibling : line.nextElementSibling)!, all = side > 0 ? 1 : line.parentElement!.clientWidth;
    return { column, all };
  };
  const set = (value: number) => root.style.setProperty(WIDTHS[of].knob, side > 0 ? `${value}px` : `${value * 100}%`);
  useEffect(() => { set(width); }, [width]);
  useEffect(() => {
    // the page of the browser would take the mouse, and the text would be selected
    if (dragging) root.dataset.resizing = "";
    return () => { delete root.dataset.resizing; };
  }, [dragging]);
  const start = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    e.preventDefault();
    const line = e.currentTarget, { column, all } = measure(line), from = e.clientX, before = column.getBoundingClientRect().width;
    line.setPointerCapture?.(e.pointerId);
    setDragging(true);
    // not through React: the whole page would be drawn with every step
    const move = (m: PointerEvent) => set((before + side * (m.clientX - from)) / all);
    const end = () => {
      line.removeEventListener("pointermove", move);
      line.removeEventListener("lostpointercapture", end);
      setDragging(false);
      app.setPrefs({ [of]: column.getBoundingClientRect().width / all }); // what the limits have left of it
    };
    line.addEventListener("pointermove", move);
    line.addEventListener("lostpointercapture", end);
  };
  const nudge = (line: Element, px: number) => {
    const { column, all } = measure(line);
    set((column.getBoundingClientRect().width + px) / all);
    app.setPrefs({ [of]: column.getBoundingClientRect().width / all });
  };
  return (
    <div className="divider" role="separator" aria-orientation="vertical" aria-valuenow={Math.round(side > 0 ? width : width * 100)} aria-label={side > 0 ? t`侧栏宽度` : t`右侧面板宽度`} tabIndex={0} title={t`拖动调整宽度，双击恢复默认`}
      data-dragging={dragging || undefined} onPointerDown={start} onDoubleClick={() => app.setPrefs({ [of]: WIDTHS[of].usual })}
      onKeyDown={(e) => {
        if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
        e.preventDefault();
        nudge(e.currentTarget, (e.key === "ArrowRight" ? 24 : -24) * side);
      }} />
  );
}
