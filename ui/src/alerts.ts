// What happened in conversations that the user is not looking at: for the bell in the bar, for a banner in the window,
// and, if the window is not in front, for a notification of the system.
import { t } from "./i18n.ts";
import type { Listing } from "./protocol.ts";
import { verb } from "./tools.ts";

export type AlertKind = "asks" | "done" | "failed" | "stopped";
/** title: that of the conversation. text: what it wants, or how its answer begins */
export interface Alert { key: number; session: string; kind: AlertKind; heading: string; title: string; text: string; at: number; read: boolean }

const KEPT = 40;

/** What this change of a conversation says, or null. old: as it was listed before */
export function news(old: Listing, now: Listing): Pick<Alert, "kind" | "heading" | "text"> | null {
  if (now.status === "waiting" && old.status !== "waiting") {
    const { name = "", about = "" } = now.asks ?? {};
    return name === "ask_user" ? { kind: "asks", heading: t`有问题要问你`, text: about } : { kind: "asks", heading: t`需要你确认`, text: name && `${verb(name)} ${about}`.trim() };
  }
  if (now.finished <= old.finished) return null;
  const { status = "done", text = "" } = now.last ?? {}, task = now.task?.status;
  if (status === "interrupted") return null; // by the user
  if (status === "error") return { kind: "failed", heading: t`出错了`, text };
  if (status !== "done") return { kind: "stopped", heading: t`停下来了`, text };
  return { kind: "done", text, heading: task === "attention" ? t`需要处理` : task === "review" ? t`可验收` : task === "verified" ? t`已验收` : t`完成了` };
}

export const withAlert = (alerts: Alert[], one: Alert): Alert[] => [one, ...alerts.filter((a) => a.session !== one.session || a.read)].slice(0, KEPT); // of what is new only the latest

export function storedAlerts(): Alert[] {
  try {
    const stored = JSON.parse(localStorage.getItem("alerts") ?? "[]");
    return Array.isArray(stored) ? stored.filter((a) => typeof a?.session === "string" && typeof a.at === "number") : [];
  } catch {
    return [];
  }
}

export function storeAlerts(alerts: Alert[]): void {
  try {
    localStorage.setItem("alerts", JSON.stringify(alerts));
  } catch { /* no room: the list begins anew with the next start */ }
}
