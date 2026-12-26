import { t } from "../i18n.ts";
import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore, type ComponentProps, type ReactNode } from "react";
import type { Added } from "../files.ts";
import type { Attachment, Status } from "../protocol.ts";
import { app } from "../store.ts";
import { age, ago } from "../tools.ts";
import { Kind } from "./FileName.tsx";

const clocks = new Set<() => void>(); // one timer for all of them, and none while there are none
let clock = 0;
function everyMinute(look: () => void): () => void {
  if (!clocks.size) clock = window.setInterval(() => clocks.forEach((one) => one()), 20_000);
  clocks.add(look);
  return () => { clocks.delete(look); if (!clocks.size) clearInterval(clock); };
}

/** "2 分钟前", which goes on: it is drawn again when the words change, and only then */
export function Ago({ at }: { at: number }) {
  return useSyncExternalStore(everyMinute, () => ago(at));
}

/** The same in the short form of the sidebar, see age() */
export const useAge = (saved: string): string => useSyncExternalStore(everyMinute, () => age(saved));

const PATHS = {
  plus: "M8 3v10M3 8h10", search: "M7 12A5 5 0 1 0 7 2a5 5 0 0 0 0 10ZM10.8 10.8 14 14", close: "m4 4 8 8M12 4l-8 8",
  chevron: "m6 4 4 4-4 4", down: "m4 6 4 4 4-4", send: "M8 13V3M3.5 7.5 8 3l4.5 4.5", stop: "M4.5 4.5h7v7h-7z",
  sidebar: "M2.5 3h11v10h-11zM6 3v10", panel: "M2.5 3h11v10h-11zM10 3v10",
  settings: "M2 5h7M13 5h1M2 11h1M7 11h7M11 3.2a1.8 1.8 0 1 1 0 3.6 1.8 1.8 0 0 1 0-3.6ZM5 9.2a1.8 1.8 0 1 1 0 3.6 1.8 1.8 0 0 1 0-3.6Z",
  folder: "M2 4.5V12a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1V6a1 1 0 0 0-1-1H8L6.5 3H3a1 1 0 0 0-1 1.5Z",
  folderplus: "M2 4.500V12a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1V6a1 1 0 0 0-1-1H8L6.500 3H3a1 1 0 0 0-1 1.500ZM8 7.200v3.600M6.200 9h3.600",
  fork: "M4.500 2v12M4.500 9c0-3 2-4.500 5-4.500h2.500M10 2.500l2 2-2 2",
  branch: "M5 5v6M5 5a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3ZM5 14a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3ZM11 7a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3ZM11 7c0 2.5-6 1.5-6 4",
  comment: "M2.5 3h11v8H8l-3 2.5V11H2.5z", undo: "M5.5 3 2.5 6l3 3M2.5 6h7a4 4 0 0 1 0 8H6",
  copy: "M5.500 5.500v-3h8v8h-3M2.500 5.500h8v8h-8z", folderopen: "M2 12V4a1 1 0 0 1 1-1h3.500L8 4.500h4.500a1 1 0 0 1 1 1V7M2 12l1.800-4.300A1 1 0 0 1 4.700 7h9.100l-1.900 5.300a1 1 0 0 1-.9.700H3a1 1 0 0 1-1-1Z",
  large: "M6 2.500H2.500V6M10 2.500h3.500V6M6 13.500H2.500V10M10 13.500h3.500V10", small: "M2.500 6H6V2.500M13.500 6H10V2.500M2.500 10H6v3.500M13.500 10H10v3.500",
  quote: "M6.500 4C4 4.800 3 6.500 3 9v3h3.500V8.500H4.800M13 4c-2.500.8-3.500 2.500-3.500 5v3H13V8.500h-1.700", at: "M10.500 8a2.500 2.500 0 1 1-5 0 2.500 2.500 0 0 1 5 0Zm0 0v1a1.500 1.500 0 0 0 3 0V8A5.500 5.500 0 1 0 11 12.600",
  minimize: "M3 8h10", maximize: "M3.500 3.500h9v9h-9z", home: "M2.500 7.500 8 3l5.500 4.500M4 6.500V13h3V9.500h2V13h3V6.500", globe: "M8 14A6 6 0 1 0 8 2a6 6 0 0 0 0 12ZM2 8h12M8 2c2 1.800 2.600 4 2.600 6S10 12.200 8 14C6 12.200 5.400 10 5.400 8S6 3.800 8 2Z", more: "M8 3.200v.1M8 8v.1M8 12.800v.1",
  screen: "M2 3h12v8H2zM6 13.500h4", terminal: "M2 3h12v10H2zM4.500 6l2 2-2 2M8.500 10H11", fit: "M5 2.500h6v11H5zM7.500 11.500h1", pin: "M8 14s4.500-4.200 4.500-7.500a4.500 4.500 0 0 0-9 0C3.500 9.800 8 14 8 14ZM8 8a1.500 1.500 0 1 0 0-3 1.500 1.500 0 0 0 0 3Z", play: "M5 3v10l8-5z",
  camera: "M2 5h2.500L5.800 3h4.400l1.300 2H14v8H2zM8 11a2.300 2.300 0 1 0 0-4.600A2.300 2.300 0 0 0 8 11Z", outside: "M9 3h4v4M13 3 7.500 8.500M6.500 4H3v9h9V9.500", key: "M6 10.500a3 3 0 1 1 0-5 3 3 0 0 1 0 5ZM7.500 8H14v2.500M11.500 8v2",
  clip: "M11.500 6.500 7 11a2 2 0 0 1-2.800-2.800l5-5a3 3 0 0 1 4.300 4.300l-5.300 5.300a4 4 0 0 1-5.700-5.700L7 2.700", slash: "M2.500 3h11v10h-11zM6 11l4-6",
  pencil: "M3 13l.7-3L10.800 2.900a1.300 1.300 0 0 1 1.800 0l.5.5a1.300 1.300 0 0 1 0 1.800L6 12.300zM9.500 4.200l2.300 2.300", back: "M13.5 8h-11M7 3.5 2.5 8 7 12.5", forward: "M2.5 8h11M9 3.5 13.5 8 9 12.5", arrowdown: "M8 2.5v11M3.5 9 8 13.5 12.5 9",
  shield: "M8 1.8 13 3.6v4c0 3.1-2 5.5-5 6.6-3-1.1-5-3.5-5-6.6v-4z", shieldcheck: "M8 1.8 13 3.6v4c0 3.1-2 5.5-5 6.6-3-1.1-5-3.5-5-6.6v-4zM5.8 7.8l1.6 1.6 2.9-3",
  hand: "M5 8V4a1 1 0 0 1 2 0v3M7 7V3a1 1 0 0 1 2 0v4M9 7V4a1 1 0 0 1 2 0v5.5a4.5 4.5 0 0 1-8.4 2.2L1.8 9.500a1 1 0 0 1 1.700-1L5 10",
  plan: "M6 4h7.500M6 8h7.500M6 12h7.500M2.500 4h.5M2.500 8h.5M2.500 12h.5", bolt: "M9 1.500 3.500 9H8l-1 5.500L12.500 7H8z",
  check: "m3 8.500 3.200 3L13 4.500", eye: "M1.500 8S4 3.500 8 3.500 14.500 8 14.500 8 12 12.500 8 12.500 1.500 8 1.500 8ZM8 10a2 2 0 1 0 0-4 2 2 0 0 0 0 4Z",
  pulse: "M1.500 8h3l2-5 3 10 2-5h3", refresh: "M13.500 3v3.500H10M13.300 6.500a5.500 5.500 0 1 0 .2 3",
  cube: "M8 1.800 13.500 5v6L8 14.200 2.500 11V5zM2.500 5 8 8.200 13.500 5M8 8.200v6", book: "M3 2.500h8.500a1 1 0 0 1 1 1v10H4a1 1 0 0 1-1-1zM3 11.500h9.500",
  look: "M8 2a6 6 0 1 0 0 12zM8 2a6 6 0 0 1 0 12", changes: "M3 2.500h6l4 4v7H3zM6 9h4M8 7v4", overview: "M2.500 3h11v10h-11zM5 6h6M5 8.500h6M5 11h3",
  compact: "M8 1.500v4M5.800 3.500 8 5.700l2.200-2.200M8 14.500v-4M5.800 12.500 8 10.300l2.200 2.200M2.500 8h11",
  info: "M8 14A6 6 0 1 0 8 2a6 6 0 0 0 0 12ZM8 7.300v3.700M8 5v.1",
  box: "M2.500 5.500 8 3l5.500 2.500v5L8 13l-5.500-2.500zM8 8v5M2.500 5.500 8 8l5.500-2.500",
  bell: "M8 2a3.700 3.700 0 0 0-3.700 3.700c0 3.600-1.500 4.800-1.500 5.300h10.400c0-.500-1.500-1.700-1.500-5.300A3.700 3.700 0 0 0 8 2ZM6.700 13.200a1.400 1.400 0 0 0 2.600 0", pause: "M8 14A6 6 0 1 0 8 2a6 6 0 0 0 0 12ZM6.500 6v4M9.500 6v4",
  plug: "M6 2v3M10 2v3M4 5h8v3a4 4 0 0 1-8 0zM8 12v2.500",
  agent: "M8 7.500a2.500 2.500 0 1 0 0-5 2.500 2.500 0 0 0 0 5ZM3 13.500c.600-2.600 2.600-4 5-4s4.400 1.400 5 4",
  done: "M8 14A6 6 0 1 0 8 2a6 6 0 0 0 0 12ZM5.500 8.200l1.700 1.700 3.300-3.400", failed: "M8 14A6 6 0 1 0 8 2a6 6 0 0 0 0 12ZM6 6l4 4M10 6l-4 4",
  skipped: "M8 14A6 6 0 1 0 8 2a6 6 0 0 0 0 12ZM5.500 8h5",
};

export type IconName = keyof typeof PATHS;

export function Icon({ name }: { name: IconName }) {
  return (
    <svg className="icon" viewBox="0 0 16 16" aria-hidden="true"><path d={PATHS[name]} /></svg>
  );
}

const STATUS: Record<Status, string> = { starting: "启动中", running: "运行中", waiting: "等你确认", idle: "空闲", stopped: "已退出" };

export function Dot({ status, unread }: { status: Status; unread?: boolean }) {
  const label = unread ? t`有新结果` : t(STATUS[status]);
  return <span className="dot" data-status={unread ? "unread" : status} role="img" aria-label={label} title={label} />;
}

/** Copies a text, and says so for a moment. */
export function useCopied(): [copied: boolean, copy: (text: string) => Promise<void>] {
  const [copied, setCopied] = useState(false);
  return [copied, async (text) => {
    await navigator.clipboard.writeText(text);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  }];
}

/** Shown as a modal. `onClose` also runs for Escape. `data-first` marks what gets the focus. */
export function Dialog({ onClose, children, ...props }: ComponentProps<"dialog"> & { onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (ref.current!.open) return;
    ref.current!.showModal(); // focuses the first button, whatever React's autoFocus has done before
    ref.current!.querySelector<HTMLElement>("[data-first]")?.focus();
  }, []);
  return (
    <dialog ref={ref} {...props} onCancel={(e) => { if (e.target === e.currentTarget) { e.preventDefault(); onClose(); } }}>{children}</dialog>
  );
}

/** A picture in a window of its own over everything else. It first fits; the wheel and the buttons make it larger and smaller, dragging moves it. */
export function Viewer({ src, name }: { src: string; name: string }) {
  const [scale, setScale] = useState<number | null>(null), close = () => app.set({ viewing: null }); // null: it fits
  const stage = useRef<HTMLDivElement>(null), img = useRef<HTMLImageElement>(null), held = useRef<{ x: number; y: number } | null>(null);
  const [now, setNow] = useState(1); // its scale on the screen
  const still = useRef<{ x: number; y: number; at: [number, number] } | null>(null); // the point of the picture that stays where it is
  const zoom = (to: (now: number) => number, x?: number, y?: number) => {
    const box = img.current!.getBoundingClientRect(), room = stage.current!.getBoundingClientRect();
    x ??= room.left + room.width / 2;
    y ??= room.top + room.height / 2;
    const from = box.width / (img.current!.naturalWidth || box.width || 1) || 1;
    still.current = { x: (x - box.left) / (box.width || 1), y: (y - box.top) / (box.height || 1), at: [x, y] };
    setScale(Math.min(8, Math.max(0.1, to(from))));
  };
  useLayoutEffect(() => {
    const box = img.current!.getBoundingClientRect(), point = still.current;
    if (scale !== null && point) {
      stage.current!.scrollLeft += box.left + point.x * box.width - point.at[0];
      stage.current!.scrollTop += box.top + point.y * box.height - point.at[1];
    }
    setNow(scale ?? (box.width / (img.current!.naturalWidth || box.width || 1) || 1));
  }, [scale]);
  useEffect(() => {
    const turned = (e: WheelEvent) => {
      e.preventDefault(); // React listens passively, and then the page could scroll
      zoom((s) => s * Math.exp(-Math.sign(e.deltaY) * Math.min(Math.abs(e.deltaY), 100) / 500), e.clientX, e.clientY);
    };
    stage.current!.addEventListener("wheel", turned, { passive: false });
    return () => stage.current?.removeEventListener("wheel", turned);
  }, []);
  const size = scale === null ? undefined : { width: (img.current!.naturalWidth || 300) * scale };
  return (
    <Dialog className="viewer" aria-label={name || t`图片`} onClose={close} onClick={(e) => { if (e.target === e.currentTarget || (scale === null && e.target === stage.current)) close(); }}
      onKeyDown={(e) => {
        if (e.key === "+" || e.key === "=") zoom((s) => s * 1.25);
        else if (e.key === "-") zoom((s) => s / 1.25);
        else if (e.key === "0") setScale(null);
      }}>
      <header>
        <span>{name}</span>
        <button type="button" className="quiet" aria-label={t`缩小`} title={t`缩小`} onClick={() => zoom((s) => s / 1.25)}><Icon name="minimize" /></button>
        <button type="button" className="quiet percent" title={t`原始大小`} onClick={() => zoom(() => 1)}>{Math.round(now * 100)}%</button>
        <button type="button" className="quiet" aria-label={t`放大`} title={t`放大`} onClick={() => zoom((s) => s * 1.25)}><Icon name="plus" /></button>
        <button type="button" className="quiet" aria-pressed={scale === null} onClick={() => setScale(null)}>{t`适合窗口`}</button>
        <button type="button" className="quiet" data-first aria-label={t`关闭`} title={t`关闭`} onClick={close}><Icon name="close" /></button>
      </header>
      <div ref={stage} className="stage" onDoubleClick={(e) => (scale === null ? zoom(() => (now < 0.95 ? 1 : 2), e.clientX, e.clientY) : setScale(null))}
        onPointerDown={(e) => { if (e.button === 0 && scale !== null) { held.current = { x: e.clientX, y: e.clientY }; e.currentTarget.setPointerCapture?.(e.pointerId); } }}
        onPointerMove={(e) => {
          if (!held.current) return;
          e.currentTarget.scrollLeft -= e.clientX - held.current.x;
          e.currentTarget.scrollTop -= e.clientY - held.current.y;
          held.current = { x: e.clientX, y: e.clientY };
        }}
        onPointerUp={() => { held.current = null; }} onPointerCancel={() => { held.current = null; }}>
        <img ref={img} src={src} alt={name} draggable={false} className={scale === null ? "" : "sized"} style={size}
          onLoad={() => { const box = img.current!; if (scale === null) setNow(box.getBoundingClientRect().width / (box.naturalWidth || 1) || 1); }} />
      </div>
    </Dialog>
  );
}

/** A picture that a click opens in the Viewer, or Enter */
export function Zoomable({ src, name, ...props }: ComponentProps<"img"> & { src: string; name: string }) {
  const show = () => app.set({ viewing: { src, name } });
  return <img {...props} src={src} alt={name} title={t`点击放大查看`} tabIndex={0} onClick={show} onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); show(); } }} />;
}

/** A button with a menu above or below it. Arrow keys move, Escape closes. */
export function useMenu(open: boolean, close: () => void) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const outside = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) close(); };
    document.addEventListener("mousedown", outside);
    (ref.current?.querySelector<HTMLElement>("[data-first]") ?? ref.current?.querySelector<HTMLElement>("[aria-checked=true]") ?? ref.current?.querySelector<HTMLElement>("[role^=menuitem]"))?.focus();
    ref.current?.querySelector("[aria-checked=true]")?.scrollIntoView?.({ block: "nearest" }); // not in jsdom
    return () => document.removeEventListener("mousedown", outside);
  }, [open]);
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (!open) return;
    const items = [...ref.current!.querySelectorAll<HTMLElement>("[role^=menuitem]")], at = items.indexOf(document.activeElement as HTMLElement);
    if (e.key === "Escape") {
      e.stopPropagation();
      close();
      ref.current!.querySelector("button")?.focus();
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      items.at((at + (e.key === "ArrowDown" ? 1 : -1)) % items.length)?.focus();
    }
  };
  return { ref, onKeyDown };
}

const READ = {
  all: ["已读全文", "全文已随消息交给模型"], part: ["已读开头", "文件较长：模型拿到了开头，其余部分会自己查找"],
  failed: ["读不出来", "没能读出内容，模型知道这一点"],
} as const;

export function Files({ session, files }: { session: string; files: Attachment[] }) {
  if (!files.length) return null;
  return (
    <div className="files">
      {files.map((file) => (file.kind === "image" ? <Picture key={file.id} session={session} file={file} /> : <Chip key={file.id} file={file} />))}
    </div>
  );
}

function Chip({ file: { name, read } }: { file: Attachment }) {
  return <FileCard name={name} note={read && t(READ[read][0])} hint={read && t(READ[read][1])} />;
}

const extension = (name: string) => /[^.]\.([A-Za-z0-9]{1,5})$/.exec(name)?.[1] ?? "";
const size = (bytes: number) => (bytes < 1024 ? `${bytes} B` : bytes < 1 << 20 ? `${Math.round(bytes / 1024)} KB` : `${(bytes / (1 << 20)).toFixed(1)} MB`);

/** A file that goes with a message, as a page with its name and its kind. The kind is said once, below the name; the title has it all */
function FileCard({ name, note, hint, children }: { name: string; note?: string; hint?: string; children?: ReactNode }) {
  const kind = extension(name), stem = kind ? name.slice(0, -kind.length - 1) : name;
  return (
    <span className="file" title={hint ? `${name}\n${hint}` : name}>
      <Kind path={name} />
      <span className="about"><strong>{stem}</strong><small>{[kind.toUpperCase() || t`文件`, note].filter(Boolean).join(" · ")}</small></span>
      {children}
    </span>
  );
}

/** The same before it is sent. A picture is shown as itself */
export function AddedFile({ file, onRemove }: { file: Added; onRemove?: () => void }) {
  const remove = onRemove && <button type="button" className="remove" aria-label={t`移除 ${file.name}`} title={t`移除 ${file.name}`} onClick={onRemove}><Icon name="close" /></button>;
  if (file.preview) return <span className="thumb" title={file.name}><Zoomable src={file.preview} name={file.name} />{remove}</span>;
  return <FileCard name={file.name} note={file.size === undefined ? undefined : size(file.size)}>{remove}</FileCard>;
}

const pictures = new Map<string, Promise<string>>(); // the latest last. Each is up to some MB of text
const KEPT_PICTURES = 40;

function picture(session: string, id: string): Promise<string> {
  const key = `${session}/${id}`, found = pictures.get(key) ?? app.transport.picture(session, id);
  pictures.delete(key);
  pictures.set(key, found);
  if (pictures.size > KEPT_PICTURES) pictures.delete(pictures.keys().next().value!);
  return found;
}

function Picture({ session, file }: { session: string; file: Attachment }) {
  const img = useRef<HTMLImageElement>(null), button = useRef<HTMLButtonElement>(null), key = `${session}/${file.id}`;
  useEffect(() => {
    let here = true;
    picture(session, file.id).then((url) => { if (here && img.current) img.current.src = url; }, () => {
      pictures.delete(key);
      if (here && button.current) button.current.dataset.missing = "";
    });
    return () => { here = false; };
  }, [key]);
  const show = () => { if (img.current?.src) app.set({ viewing: { src: img.current.src, name: file.name } }); };
  return (
    <button ref={button} type="button" className="picture" title={t`点击放大查看`} onClick={show}>
      <img ref={img} alt={file.name} /><span>{file.name}</span>
    </button>
  );
}

/** A picture of the project or of the conversation, by its path. null: there is none, undefined: not here yet */
export function usePicture(path: string): string | null | undefined {
  const [url, setUrl] = useState<string | null | undefined>(undefined);
  useEffect(() => {
    let here = true;
    app.transport.request("show_picture", { session_id: app.state.view, path }).then((found) => { if (here) setUrl(found); }, () => { if (here) setUrl(null); });
    return () => { here = false; };
  }, [path]);
  return url;
}

/** Its content is built when it is first opened: a long conversation has thousands of results. */
export function Fold({ summary, children, className, open = false }: { summary: ReactNode; children: () => ReactNode; className: string; open?: boolean }) {
  const [opened, setOpened] = useState(open);
  return (
    <details className={className} open={open} onToggle={(e) => e.currentTarget.open && setOpened(true)}>
      <summary>{summary}</summary>
      {(opened || open) && children()}
    </details>
  );
}
