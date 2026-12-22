// The browser of a conversation. Chrome runs in the host and sends pictures of the page;
// what the mouse and the keyboard do here goes back to it. The model uses the same page.
import { t } from "../i18n.ts";
import { useEffect, useMemo, useRef, useState } from "react";
import type { BrowserFrame, BrowserList, BrowserState, Listing, Picked } from "../protocol.ts";
import { app, explain, frontPage, readable, useApp } from "../store.ts";
import type { Session } from "../state.ts";
import { Dialog, Icon } from "./bits.tsx";

const AROUND = 24; // px of the page around an element, in its picture
const DESKTOP = 1280, PHONE = 390; // px that a page has in width, whatever the panel has
const SMALLEST = 0.4; // a page that does not fit is made smaller, but it should stay readable
const SIZES = [["fit", "panel", "适应面板"], ["desktop", "screen", "电脑"], ["phone", "fit", "手机"]] as const;

export function BrowserView({ session }: { session: Session }) {
  const pages = useApp((s) => s.listing.find((l) => l.session_id === session.id)?.browser) ?? null, blank = useApp((s) => s.blank);
  const front = useApp((s) => frontPage(s.listing.find((l) => l.session_id === session.id))), page = blank ? null : front;
  const allowed = useApp((s) => s.settings?.values.browser ?? true), size = useApp((s) => s.prefs.pageSize), hint = useApp((s) => s.prefs.browserHint);
  const server = useApp((s) => s.listing.find((l) => l.session_id === session.id)?.server) ?? null;
  const [typed, setTyped] = useState<string | null>(null), [problem, setProblem] = useState(""), [menu, setMenu] = useState(false);
  const [marking, setMarking] = useState(false), [log, setLog] = useState(false);
  const field = useRef<HTMLInputElement>(null);
  const go = (action: "open" | "back" | "forward" | "reload" | "stop", url?: string) => {
    setProblem("");
    app.transport.request("browser_go", { session_id: session.id, action, tab: page?.id ?? 0, ...(url && { url }) }).catch((error) => {
      // at the end of the history there is nothing to say
      if (action === "open" || action === "reload") setProblem(explain(error));
    });
  };
  useEffect(() => { setProblem(""); setMarking(false); }, [page?.id]);
  const reveal = (tab: number) => {
    void app.transport.request("browser_reveal", { session_id: session.id, tab }).catch((e) => setProblem(explain(e)));
  };
  const decide = (accept: boolean) => void app.transport.request("browser_continue", {
    session_id: session.id, approval: pages?.waiting?.approval, accept,
  }).catch((e) => setProblem(explain(e)));
  const working = session.turns.at(-1)?.items.some((i) => i.kind === "tool" && i.status === "running" && i.name.startsWith("browser_")) && session.running;
  useEffect(() => { if (!page) field.current?.focus(); else if (document.activeElement === field.current) field.current!.blur(); }, [page === null]);
  // a page made of the files of the project does not notice when they change
  const changes = useApp((s) => s.files[session.id]?.all), version = useMemo(() => JSON.stringify(changes?.map((c) => [c.path, c.diff])), [changes]), shown = useRef(version);
  useEffect(() => {
    if (shown.current !== undefined && version !== shown.current && page && readable(page.url) !== page.url && !page.loading) go("reload");
    shown.current = version;
  }, [version]);
  const control = () => void app.transport.request("browser_control", { session_id: session.id, manual: !pages?.manual }).catch((e) => setProblem(explain(e)));
  const letModel = () => void app.saveSettings({ browser: true }).catch((e) => app.toast(explain(e)));
  const item = (icon: Parameters<typeof Icon>[0]["name"], label: string, action: () => void, more: { narrow?: boolean; disabled?: boolean } = {}) => (
    <button type="button" role="menuitem" className={more.narrow ? "when-narrow" : undefined} disabled={more.disabled} onClick={() => { setMenu(false); action(); }}><Icon name={icon} /><span>{label}</span></button>
  );
  return (
    <>
      {pages && !pages.window && <Tabs id={session.id} pages={pages.tabs} shown={page?.id ?? null} />}
      {(!pages?.window || !page) && <form className="tools address" onSubmit={(e) => {
        e.preventDefault();
        const wanted = field.current!.value.trim();
        setProblem("");
        if (wanted) app.openAddress(wanted, page?.id ?? 0).catch((error) => setProblem(explain(error)));
        setTyped(null);
        field.current!.blur();
      }}>
        <button type="button" className="quiet" aria-label={t`网页后退`} disabled={!page} onClick={() => go("back")}><Icon name="back" /></button>
        <button type="button" className="quiet when-wide" aria-label={t`网页前进`} disabled={!page} onClick={() => go("forward")}><Icon name="forward" /></button>
        {page?.loading ? <button type="button" className="quiet" aria-label={t`停止加载`} onClick={() => go("stop")}><Icon name="close" /></button>
          : <button type="button" className="quiet" aria-label={t`重新加载`} disabled={!page} onClick={() => go("reload")}><Icon name="refresh" /></button>}
        <input ref={field} value={typed ?? readable(page?.url ?? "")} aria-label={t`网址`} placeholder={t`输入网址或文件路径`} spellCheck={false} autoComplete="off" title={page?.title}
          onFocus={(e) => { const { target } = e; requestAnimationFrame(() => target.select()); }} onChange={(e) => setTyped(e.target.value)} onBlur={() => setTyped(null)}
          onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); e.currentTarget.blur(); } }} />
        <button type="button" className="quiet when-wide" aria-label={t`写批注`} aria-pressed={marking} disabled={!page} title={t`点网页上的元素，写下要怎么改`} onClick={() => setMarking(!marking)}><Icon name="pin" /></button>
        <button type="button" className="quiet when-wide" aria-label={t`截图`} disabled={!page} title={t`把看到的网页截下来，放进要发的消息`} onClick={() => void app.screenshot(page!.id)}><Icon name="camera" /></button>
        {page && !pages?.waiting && allowed && <button type="button" className={pages?.manual ? "quiet" : "quiet when-wide"} onClick={control}>{pages?.manual ? t`交还 Agent` : t`接管控制`}</button>}
        <div className="menu right" onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) setMenu(false); }}>
          <button type="button" className="quiet" aria-label={t`浏览器的更多操作`} aria-haspopup="menu" aria-expanded={menu} onClick={() => setMenu(!menu)}><Icon name="more" /></button>
          {menu && (
            <div role="menu" aria-label={t`浏览器`}>
              {item("forward", t`网页前进`, () => go("forward"), { narrow: true, disabled: !page })}
              {item("pin", t`写批注`, () => setMarking(!marking), { narrow: true, disabled: !page })}
              {item("camera", t`截图`, () => void app.screenshot(page!.id), { narrow: true, disabled: !page })}
              {page && !pages?.waiting && allowed && !pages?.manual && item("hand", t`接管控制`, control, { narrow: true })}
              {!pages?.window && (
                <div className="sizes" role="radiogroup" aria-label={t`网页宽度`}>
                  {SIZES.map(([value, icon, label]) => (
                    <button key={value} type="button" role="radio" aria-checked={size === value} onClick={() => app.setPrefs({ pageSize: value })}><Icon name={icon} />{t(label)}</button>
                  ))}
                </div>
              )}
              {!allowed && item("agent", t`让模型也能用`, letModel)}
              {server && item("overview", t`服务的日志`, () => setLog(true))}
              {server?.running && item("stop", t`停止服务`, () => void app.transport.request("server_stop", { session_id: session.id }))}
              {item("undo", t`清除浏览数据`, () => void app.forgetBrowser())}
            </div>
          )}
        </div>
      </form>}
      {page?.loading && <div className="loading" role="progressbar" aria-label={t`正在加载`} />}
      {problem && <p className="status bad strip" role="alert">{problem}</p>}
      {!allowed && hint && <p className="strip"><span>{t`只有你能用这个浏览器，模型还不能。`}</span><button type="button" onClick={letModel}>{t`让模型也能用`}</button><button type="button" className="quiet" aria-label={t`不再提示`} title={t`不再提示，以后在“⋮”里打开`} onClick={() => app.setPrefs({ browserHint: false })}><Icon name="close" /></button></p>}
      {pages?.waiting?.approval ? (
        <Dialog className="confirm" aria-label={t`确认敏感操作`} onClose={() => decide(false)}>
          <strong>{t`确认敏感操作`}</strong><p>{pages.waiting.reason}</p>
          <div className="row"><button data-first onClick={() => decide(false)}>{t`取消`}</button>
            <button className="main" onClick={() => decide(true)}>{t`确认本次操作`}</button></div>
        </Dialog>
      ) : pages?.waiting ? (
        <div className="strip handoff" role="alert">
          <span><strong>{t`轮到你了：`}</strong>{pages.waiting.reason}<small>{pages.waiting.auto ? t`在下面的网页里完成，完成后会自动继续。` : t`在下面的网页里完成，然后点继续。`}</small></span>
          {pages.window && <button type="button" onClick={() => reveal(pages.waiting!.tab)}>{t`打开窗口`}</button>}
          <button type="button" className="main" onClick={() => void app.transport.request("browser_continue", { session_id: session.id }).catch((e) => app.toast(explain(e)))}>{pages.waiting.auto ? t`已经好了` : t`继续`}</button>
        </div>
      ) : working && <p className="strip working">{t`模型正在使用浏览器…`}</p>}
      {server && !server.running && <p className="strip bad">{t`本地服务已经退出：${server.command}`}<button type="button" onClick={() => setLog(true)}>{t`看日志`}</button></p>}
      {marking && page && <p className="strip">{t`点一下要改的元素，写下想法。写好的批注会跟着下一条消息发给模型。`}<button type="button" onClick={() => setMarking(false)}>{t`完成`}</button></p>}
      {page ? page.crashed ? <div className="blank"><p>{t`网页崩溃了。`}</p><button type="button" onClick={() => go("open", page.url)}>{t`重新打开`}</button></div>
        : pages?.window ? <div className="blank"><button type="button" onClick={() => reveal(page.id)}>{t`打开窗口`}</button>
          <button type="button" onClick={() => void app.transport.request("browser_close", { session_id: session.id, tab: page.id })}>{t`关闭`}</button></div>
        : !page.url && page.loading ? <div className="blank">{t`正在加载`}</div>
        : <Screen key={`${session.id} ${page.id} ${page.generation}`} id={session.id} tab={page.id} size={size} marking={marking} url={page.url} loading={page.loading} />
        : <Start id={session.id} server={server} onLog={() => setLog(true)} />}
      {log && <LogDialog title={t`服务的日志`} load={() => app.transport.request("server_log", { session_id: session.id })} onClose={() => setLog(false)} />}
      {page?.dialog && <PageDialog key={`${page.id} ${page.dialog.message}`} id={session.id} tab={page.id} dialog={page.dialog} />}
    </>
  );
}

function Tabs({ id, pages, shown }: { id: string; pages: BrowserState[]; shown: number | null }) {
  const close = (tab: number) => void app.transport.request("browser_close", { session_id: id, tab }).catch(console.warn);
  const name = (page: BrowserState) => page.title || readable(page.url).replace(/^https?:\/\//, "") || t`新标签页`;
  return (
    <div className="pages" role="tablist" aria-label={t`网页的标签页`}>
      {pages.map((page) => (
        <span key={page.id} className="tab">
          <button type="button" role="tab" aria-selected={page.id === shown} title={readable(page.url)} onAuxClick={(e) => e.button === 1 && close(page.id)}
            onClick={() => { app.set({ blank: false }); app.transport.request("browser_show", { session_id: id, tab: page.id }).catch(console.warn); }}>
            {page.loading ? <span className="spinner" /> : <Icon name="globe" />}<span>{name(page)}</span>
          </button>
          <button type="button" className="quiet" aria-label={t`关闭标签页 ${name(page)}`} onClick={() => close(page.id)}><Icon name="close" /></button>
        </span>
      ))}
      {shown === null && <span className="tab"><button type="button" role="tab" aria-selected="true">{t`新标签页`}</button><button type="button" className="quiet" aria-label={t`关闭标签页 新标签页`} onClick={() => app.set({ blank: false })}><Icon name="close" /></button></span>}
      <button type="button" className="quiet" aria-label={t`新标签页`} title={t`新标签页`} disabled={shown === null} onClick={() => app.set({ blank: true })}><Icon name="plus" /></button>
    </div>
  );
}

/** Nothing is open yet: what could be, with one click */
function Start({ id, server, onLog }: { id: string; server: Listing["server"]; onLog: () => void }) {
  const [options, setOptions] = useState<{ name: string; command: string; new: boolean }[]>([]), [starting, setStarting] = useState<string | null>(null), [problem, setProblem] = useState("");
  // after a lost connection the host may have to open the conversation first
  const ready = useApp((s) => s.connection.state === "open" && s.listing.some((l) => l.session_id === id));
  useEffect(() => {
    if (!ready) return;
    let here = true;
    app.transport.request("server_options", { session_id: id }).then((found) => { if (here) setOptions(found); }, () => {});
    return () => { here = false; };
  }, [id, ready]);
  const start = async (name: string) => {
    const agreed = options.some((o) => o.new);
    if (agreed && !(await app.confirm(t`这些命令来自项目自带的 launch.json，第一次使用或内容有变化。它们会在沙箱外运行：\n${options.map((o) => `${o.name}：${o.command}`).join("\n")}`, t`同意并启动`))) return;
    setStarting(name);
    setProblem("");
    try { await app.transport.request("server_start", { session_id: id, name, agreed }); } catch (error) { setProblem(explain(error)); }
    setStarting(null);
  };
  return (
    <div className="blank">
      <Icon name="globe" />
      {options.length > 0 && (
        <div className="starts">
          <p>{t`预览项目`}</p>
          {options.map((o) => (
            <button key={o.name} type="button" disabled={starting !== null} onClick={() => void start(o.name)}>
              {starting === o.name ? <span className="spinner" /> : <Icon name="play" />}<span>{t(o.name)}</span>
            </button>
          ))}
          <small>{t`预览服务在沙箱外运行，关闭对话时停止。`}</small>
        </div>
      )}
      {starting && <p className="working">{t`正在启动，第一次可能要久一点…`}<button type="button" className="quiet" onClick={onLog}>{t`看日志`}</button></p>}
      {problem && <p className="bad" role="alert">{problem}{server && <button type="button" className="quiet" onClick={onLog}>{t`看日志`}</button>}</p>}
      <p>{t`${options.length ? t`也可以在上方输入网址，` : t`输入网址打开网页，`}或者让模型去打开。`}<br />{t`浏览数据与日常浏览器隔离。`}</p>
    </div>
  );
}

/** What a program says, as it goes on */
export function LogDialog({ title, load: read, onClose }: { title: string; load: () => Promise<string>; onClose: () => void }) {
  const [text, setText] = useState(""), box = useRef<HTMLPreElement>(null);
  useEffect(() => {
    const load = () => read().then(setText, () => {});
    void load();
    const timer = setInterval(load, 1000);
    return () => clearInterval(timer);
  }, [title]);
  useEffect(() => { if (box.current) box.current.scrollTop = box.current.scrollHeight; }, [text]);
  return (
    <Dialog className="server-log" aria-label={title} onClose={onClose}>
      <header><h2>{title}</h2><button type="button" className="quiet" aria-label={t`关闭`} onClick={onClose}><Icon name="close" /></button></header>
      <pre ref={box}>{text || t`还没有输出。`}</pre>
    </Dialog>
  );
}

type Input = { kind: string } & Record<string, unknown>;

function Screen({ id, tab, size: mode, marking, url, loading }: { id: string; tab: number; size: "fit" | "desktop" | "phone"; marking: boolean; url: string; loading: boolean }) {
  const box = useRef<HTMLDivElement>(null), canvas = useRef<HTMLCanvasElement>(null), keys = useRef<HTMLTextAreaElement>(null);
  const scale = useRef(1), composing = useRef(false), clicked = useRef({ at: 0, x: 0, y: 0, count: 0 }), hover = useRef<Input | null>(null);
  const [list, setList] = useState<BrowserList | null>(null), [pointer, setPointer] = useState<{ x: number; y: number; n: number } | null>(null);
  const [target, setTarget] = useState<Picked | null>(null), [writing, setWriting] = useState(false), asking = useRef(false), shot = useRef<Promise<string | undefined>>(Promise.resolve(undefined)), next = useRef<{ x: number; y: number } | null>(null);
  /** the width that the page needs to show all of itself, if that is more than there is */
  const need = useRef(0), fit = useRef(() => {}), measure = useRef(() => {});
  useEffect(() => { setTarget(null); setWriting(false); }, [marking, url]);
  useEffect(() => { if (need.current) { need.current = 0; measure.current(); } }, [url]); // another page may fit
  useEffect(() => { // some pages build themselves after they have come
    if (loading || mode !== "fit") return;
    const timers = [100, 1500].map((ms) => window.setTimeout(() => fit.current(), ms));
    return () => timers.forEach(clearTimeout);
  }, [url, loading, mode]);
  /** Show what is under the mouse. One question at a time: the answer must be about the last place. */
  const point = (at: { x: number; y: number }) => {
    next.current = at;
    if (asking.current) return;
    asking.current = true;
    next.current = null;
    app.transport.request("browser_pick", { session_id: id, tab, ...at }).then(setTarget, () => {}).finally(() => {
      asking.current = false;
      if (next.current) point(next.current);
    });
  };
  /** The picture is taken now, before the page goes on, with a little of what is around the element. */
  const write = ({ x, y, width, height }: Picked) => {
    shot.current = app.transport.request("browser_picture", { session_id: id, tab, x: x - AROUND, y: y - AROUND, width: width + 2 * AROUND, height: height + 2 * AROUND }).catch(() => undefined);
    setWriting(true);
  };
  const save = async (said: string) => {
    setWriting(false);
    setTarget(null);
    if (!said.trim() || !target) return;
    const { selector, tag, text, look } = target, picture = await shot.current;
    app.edit(id, { marks: [...app.draft(id).marks, { url, selector, tag, text, look, said: said.trim(), ...(picture && { picture }) }] });
  };
  const send = (input: Input) => app.transport.send({ type: "browser_input", session_id: id, tab, ...input });

  useEffect(() => {
    const element = box.current!;
    let timer = 0, idle = 0, size = "", clicks = -1, received = 0, painted = 0;
    let base = 1, page = { width: 0, height: 0 }, odd = false; // odd: the model has given the page another size, like that of a phone
    const pause = () => {
      if (!size) return;
      size = "";
      void app.transport.request("browser_watch", { session_id: id, tab, on: false }).catch(console.warn);
    };
    const activity = () => {
      if (!size) return watch();
      clearTimeout(idle);
      idle = window.setTimeout(pause, 60000);
    };
    const watch = (): void => {
      const width = element.clientWidth, height = element.clientHeight;
      if (!width || !height || document.hidden) return pause();
      base = mode === "desktop" ? Math.min(1, width / DESKTOP) : mode === "phone" ? 1 : Math.max(SMALLEST, Math.min(1, width / (need.current || 1)));
      page = { width: mode === "phone" ? Math.min(PHONE, width) : Math.round(width / base), height: Math.round(height / base) };
      const wanted = { ...page, scale: Math.min(2, devicePixelRatio * base) };
      if (JSON.stringify(wanted) === size) return;
      size = JSON.stringify(wanted);
      activity();
      app.transport.request("browser_watch", { session_id: id, tab, on: true, ...wanted }).catch(console.warn);
    };
    measure.current = watch;
    fit.current = () => {
      if (!size || odd) return;
      const { width } = page;
      app.transport.request("browser_extent", { session_id: id, tab }).then((found) => {
        if (width !== page.width || found <= width + 8 || base <= SMALLEST) return; // it fits, or cannot be made smaller
        need.current = found;
        watch();
      }, () => {});
    };
    const show = ({ data, width, height, pointer: [x, y, n] }: BrowserFrame) => {
      const image = new Image(), frame = ++received;
      // Chrome takes the next picture only now, so they cannot pile up
      const seen = () => send({ kind: "seen" });
      image.onload = () => {
        const c = canvas.current;
        if (c && frame > painted) {
          painted = frame;
          odd = Math.abs(width - page.width) > 1 || Math.abs(height - page.height) > 1;
          scale.current = odd ? Math.min(1, element.clientWidth / width, element.clientHeight / height) : base;
          if (c.width !== image.naturalWidth || c.height !== image.naturalHeight) [c.width, c.height] = [image.naturalWidth, image.naturalHeight];
          c.style.width = `${width * scale.current}px`;
          c.style.height = `${height * scale.current}px`;
          c.getContext("2d")!.drawImage(image, 0, 0);
        }
        seen();
      };
      image.onerror = seen;
      image.src = `data:image/jpeg;base64,${data}`;
      if (clicks >= 0 && n > clicks) setPointer({ x: x * scale.current, y: y * scale.current, n });
      clicks = n;
    };
    app.onBrowser = (m) => { if (m.session_id === id && m.tab === tab) { if (m.type === "browser_frame") show(m); else setList(m); } };
    watch();
    const resized = new ResizeObserver(() => { clearTimeout(timer); timer = window.setTimeout(watch, 120); });
    resized.observe(element);
    document.addEventListener("visibilitychange", watch);
    for (const event of ["pointermove", "pointerdown", "keydown", "wheel"]) element.addEventListener(event, activity);
    return () => {
      clearTimeout(timer);
      resized.disconnect();
      clearTimeout(idle);
      document.removeEventListener("visibilitychange", watch);
      for (const event of ["pointermove", "pointerdown", "keydown", "wheel"]) element.removeEventListener(event, activity);
      app.onBrowser = () => {};
      app.transport.request("browser_watch", { session_id: id, tab, on: false }).catch(() => {});
    };
  }, [id, mode]);

  const place = (e: React.MouseEvent) => {
    const at = canvas.current!.getBoundingClientRect();
    return { x: (e.clientX - at.left) / scale.current, y: (e.clientY - at.top) / scale.current };
  };
  const modifiers = (e: React.MouseEvent | React.KeyboardEvent) => (e.altKey ? 1 : 0) + (e.ctrlKey ? 2 : 0) + (e.shiftKey ? 8 : 0);
  const BUTTONS = ["left", "middle", "right"];
  const press = (kind: "down" | "up") => (e: React.PointerEvent) => {
    e.preventDefault(); // or the hidden field would lose the focus
    if (marking) {
      if (kind === "down" && target) write(target);
      return;
    }
    if (kind === "down") {
      // these events do not count clicks, and a page wants to know the second one
      const last = clicked.current, again = e.timeStamp - last.at < 450 && Math.hypot(e.clientX - last.x, e.clientY - last.y) < 5;
      clicked.current = { at: e.timeStamp, x: e.clientX, y: e.clientY, count: again ? last.count + 1 : 1 };
      e.currentTarget.setPointerCapture?.(e.pointerId);
      setList(null);
      // the window of an input method opens beside this field
      const at = box.current!.getBoundingClientRect(), { style } = keys.current!;
      style.left = `${e.clientX - at.left}px`;
      style.top = `${e.clientY - at.top}px`;
      keys.current!.focus({ preventScroll: true });
    }
    send({ kind, ...place(e), button: BUTTONS[e.button] ?? "none", count: clicked.current.count, modifiers: modifiers(e) });
  };
  const move = (e: React.PointerEvent) => {
    if (marking) {
      if (!writing) point(place(e));
      return;
    }
    const waiting = hover.current !== null;
    hover.current = { kind: "move", ...place(e), button: e.buttons & 1 ? "left" : "none", modifiers: modifiers(e) };
    if (!waiting) requestAnimationFrame(() => { const last = hover.current; hover.current = null; if (last) send(last); });
  };
  useEffect(() => { // React listens passively, and then the panel would scroll as well
    const element = box.current!;
    let frame = 0, dx = 0, dy = 0, x = 0, y = 0;
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? element.clientHeight : 1;
      const at = canvas.current!.getBoundingClientRect();
      x = (e.clientX - at.left) / scale.current;
      y = (e.clientY - at.top) / scale.current;
      dx += e.deltaX * unit;
      dy += e.deltaY * unit;
      if (!frame) frame = requestAnimationFrame(() => {
        send({ kind: "wheel", x, y, dx, dy });
        frame = dx = dy = 0;
      });
    };
    element.addEventListener("wheel", wheel, { passive: false });
    return () => { element.removeEventListener("wheel", wheel); cancelAnimationFrame(frame); };
  }, [id]);

  const key = (e: React.KeyboardEvent, up: boolean) => {
    e.stopPropagation(); // not for the shortcuts of this window
    if (e.nativeEvent.isComposing || e.keyCode === 229 || composing.current) return;
    const command = e.ctrlKey, letter = e.key.toLowerCase();
    if (command && letter === "v") return; // comes as a paste
    if (command && (letter === "c" || letter === "x")) {
      if (up) return;
      e.preventDefault();
      app.transport.request("browser_copy", { session_id: id, tab }).then(async (text) => {
        if (!text) return;
        await navigator.clipboard.writeText(text);
        if (letter === "x") send({ kind: "key", key: "x", code: "KeyX", number: 88, modifiers: 2 });
      }).catch(() => app.toast(t`没能复制。`));
      return;
    }
    e.preventDefault();
    send({ kind: "key", key: e.key, code: e.code, number: e.keyCode, modifiers: modifiers(e), ...(up && { up }) });
  };
  return (
    <div className="screen" ref={box} data-marking={marking || undefined}>
      <div className="paper">
        <canvas ref={canvas} aria-label={t`网页`} role="img" onPointerDown={press("down")} onPointerUp={press("up")} onPointerMove={move} onContextMenu={(e) => e.preventDefault()} />
        {marking && target && (
          <div className="target" style={{ left: target.x * scale.current, top: target.y * scale.current, width: target.width * scale.current, height: target.height * scale.current }}><span>{target.tag}</span></div>
        )}
        {writing && target && <Remark onSave={(said) => void save(said)} onCancel={() => setWriting(false)} place={{
          left: Math.max(8, Math.min(target.x * scale.current, (box.current?.clientWidth ?? 300) - 288)),
          top: Math.max(8, Math.min((target.y + target.height) * scale.current + 8, (box.current?.clientHeight ?? 300) - 130)),
        }} />}
        {pointer && <span key={pointer.n} className="pointer" style={{ left: pointer.x, top: pointer.y }} onAnimationEnd={() => setPointer(null)} />}
        {list && (
          <div className="options" role="listbox" aria-label={t`选项`} style={{ left: list.x * scale.current, top: list.y * scale.current, minWidth: list.width * scale.current }}>
            {list.options.map((o, i) => (
              <button key={i} type="button" role="option" aria-selected={i === list.index} disabled={o.disabled}
                onClick={() => { send({ kind: "choose", index: i }); setList(null); keys.current!.focus({ preventScroll: true }); }}>{o.label || " "}</button>
            ))}
          </div>
        )}
      </div>
      <textarea
        ref={keys} className="keys" aria-label={t`在网页里输入`} spellCheck={false} autoComplete="off" onKeyDown={(e) => key(e, false)} onKeyUp={(e) => key(e, true)}
        onCompositionStart={() => { composing.current = true; }}
        onCompositionEnd={(e) => {
          composing.current = false;
          if (e.data) send({ kind: "text", text: e.data });
          e.currentTarget.value = "";
        }}
        onInput={(e) => { // what came without a key, like a character from a palette
          if (composing.current || (e.nativeEvent as InputEvent).isComposing || (e.nativeEvent as InputEvent).inputType === "insertFromComposition") return;
          if (e.currentTarget.value) send({ kind: "text", text: e.currentTarget.value });
          e.currentTarget.value = "";
        }}
        onPaste={(e) => { e.preventDefault(); e.stopPropagation(); const text = e.clipboardData.getData("text/plain"); if (text) send({ kind: "text", text }); }}
      />
    </div>
  );
}

function Remark({ place, onSave, onCancel }: { place: { left: number; top: number }; onSave: (text: string) => void; onCancel: () => void }) {
  const [text, setText] = useState("");
  return (
    <form className="noting" style={place} onSubmit={(e) => { e.preventDefault(); onSave(text); }}>
      <textarea autoFocus rows={2} value={text} aria-label={t`对这个元素的批注`} placeholder={t`想让它怎么改？`} onChange={(e) => setText(e.target.value)} onKeyDown={(e) => {
        if (e.nativeEvent.isComposing || e.keyCode === 229) return;
        if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); onSave(text); }
        if (e.key === "Escape") { e.stopPropagation(); onCancel(); }
      }} />
      <div className="row"><span className="space" /><button type="button" className="quiet" onClick={onCancel}>{t`取消`}</button><button type="submit" className="main" disabled={!text.trim()}>{t`加上批注`}</button></div>
    </form>
  );
}

function PageDialog({ id, tab, dialog }: { id: string; tab: number; dialog: { type: string; message: string; default: string } }) {
  const [text, setText] = useState(dialog.default);
  const answer = (accept: boolean) => void app.transport.request("browser_dialog", { session_id: id, tab, accept, text }).catch(console.warn);
  return (
    <Dialog className="confirm" aria-label={t`网页的提示`} onClose={() => answer(false)}>
      <form onSubmit={(e) => { e.preventDefault(); answer(true); }}>
        <small>{t`网页说：`}</small>
        <p>{dialog.message}</p>
        {dialog.type === "prompt" && <input data-first value={text} aria-label={t`回答`} onChange={(e) => setText(e.target.value)} />}
        <div className="row">
          <span className="space" />
          {dialog.type !== "alert" && <button type="button" onClick={() => answer(false)}>{t`取消`}</button>}
          <button type="submit" className="main">{t`确定`}</button>
        </div>
      </form>
    </Dialog>
  );
}
