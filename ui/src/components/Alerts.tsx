// The bell with what happened elsewhere, and the banners that tell of it as it happens.
import { useEffect, useState } from "react";
import type { Alert, AlertKind } from "../alerts.ts";
import { t } from "../i18n.ts";
import { app, useApp } from "../store.ts";
import { ago } from "../tools.ts";
import { Icon, useMenu, type IconName } from "./bits.tsx";

const ICONS: Record<AlertKind, IconName> = { asks: "hand", done: "done", failed: "failed", stopped: "pause" };
const STAYS = 8000; // ms. One that asks stays until it is settled

function About({ alert: { kind, heading, title, text } }: { alert: Alert }) {
  return (
    <>
      <span className="alert-mark" data-kind={kind}><Icon name={ICONS[kind]} /></span>
      <span className="alert-text"><strong>{title}</strong><small><b>{heading}</b>{text && ` · ${text}`}</small></span>
    </>
  );
}

export function Bell() {
  const alerts = useApp((s) => s.alerts), [open, setOpen] = useState(false);
  const { ref, onKeyDown } = useMenu(open, () => setOpen(false));
  const unread = alerts.filter((a) => !a.read), asks = unread.some((a) => a.kind === "asks");
  const label = unread.length ? t`通知，${unread.length} 条没看` : t`通知`;
  return (
    <div className="menu bell" ref={ref} onKeyDown={onKeyDown}>
      <button type="button" className="quiet" aria-label={label} title={open ? undefined : label} aria-haspopup="menu" aria-expanded={open} onClick={() => { setOpen(!open); app.set({ banners: [] }); }}>
        <Icon name="bell" />{unread.length > 0 && <span className="unread-count" data-asks={asks || undefined}>{unread.length > 9 ? "9+" : unread.length}</span>}
      </button>
      {open && (
        <div role="menu" aria-label={t`通知`} className="alerts">
          <header>
            <h3>{t`通知`}</h3>
            {unread.length > 0 && <button type="button" className="quiet" onClick={() => app.readAlerts()}>{t`全部看过了`}</button>}
            {alerts.length > 0 && <button type="button" className="quiet" onClick={() => app.clearAlerts()}>{t`清空`}</button>}
            <button type="button" className="quiet" aria-label={t`通知设置`} title={t`通知设置`} onClick={() => { setOpen(false); app.openSettings("notify"); }}><Icon name="settings" /></button>
          </header>
          {alerts.length ? (
            <div className="list">
              {alerts.map((a) => (
                <button key={a.key} type="button" role="menuitem" data-read={a.read || undefined} onClick={() => { setOpen(false); app.openAlert(a); }}>
                  <About alert={a} /><time>{ago(a.at)}</time>
                </button>
              ))}
            </div>
          ) : <p className="nothing">{t`别的对话做完了，或者在等你决定，会记在这里。`}</p>}
        </div>
      )}
    </div>
  );
}

export function Banners() {
  const alerts = useApp((s) => s.alerts), shown = useApp((s) => s.banners);
  return (
    <div className="banners" role="region" aria-label={t`新通知`} aria-live="polite">
      {alerts.filter((a) => shown.includes(a.key)).slice(0, 3).map((a) => <Banner key={a.key} alert={a} />)}
    </div>
  );
}

function Banner({ alert }: { alert: Alert }) {
  const [held, setHeld] = useState(false), close = () => app.closeBanner(alert.key);
  useEffect(() => {
    if (held || alert.kind === "asks") return;
    const timer = setTimeout(close, STAYS);
    return () => clearTimeout(timer);
  }, [held, alert.kind]);
  return (
    <div className="banner" data-kind={alert.kind} onMouseEnter={() => setHeld(true)} onMouseLeave={() => setHeld(false)}>
      <button type="button" className="open" onClick={() => app.openAlert(alert)}><About alert={alert} /></button>
      <button type="button" className="quiet" aria-label={t`关闭`} title={t`关闭，铃铛里还能找到`} onClick={close}><Icon name="close" /></button>
    </div>
  );
}
