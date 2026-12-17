// The two ways to reach the host: a browser has a WebSocket to minicoder-web, the
// desktop window has the Rust shell, which holds the pipe to minicoder-host. The
// rest of the page uses only what is declared here, so it is the same for both,
// and a test can put something else in its place.
import type { Language } from "./i18n.ts";
import { Channel, invoke, isTauri } from "@tauri-apps/api/core";
import type { Attachment, Command, HostMessage, Method, Methods, ProviderForm, SavedProvider, Settings } from "./protocol.ts";

export type Connection =
  | { state: "connecting" | "open" | "lost" | "refused" | "no-token" }
  | { state: "ended"; code: number | null; stderr: string };

/** A file that was dropped on the window. The shell keeps its path to itself. */
export interface Dropped { id: number; name: string; size: number }

export type ShellEvent =
  | { type: "drag"; over: boolean }
  | { type: "dropped"; files: Dropped[] }
  | { type: "show_session"; session_id: string }
  | { type: "show_project"; path: string };

export interface Handlers {
  message(message: Exclude<HostMessage, { type: "response" }>): void;
  connection(connection: Connection): void;
  shell(event: ShellEvent): void;
}

/** What only the desktop window can do. See desktop/src/main.rs */
export interface Shell {
  pickFolder(): Promise<{ path: string; contains_home: boolean } | null>;
  /** like the requests of these names, but the key also goes into the keychain */
  saveProvider(provider: ProviderForm, key: string | undefined, activate: boolean): Promise<SavedProvider>;
  removeProvider(id: string): Promise<Settings & { busy: number }>;
  attachDropped(session_id: string, id: number): Promise<Attachment>;
  readDropped(id: number): Promise<ArrayBuffer>;
  notify(title: string, body: string, session_id: string): void;
  openLink(url: string): void;
  reveal(path: string): void;
  /** how many conversations a closed window would interrupt */
  setBusy(count: number): void;
  /** for its own dialogs */
  setLanguage(language: Language): void;
  restart(): void;
  /** the bar of the page takes the place of the title bar, except on macOS */
  window(action: "minimize" | "maximize" | "close" | "drag"): void;
}

export abstract class Transport {
  readonly shell: Shell | null = null;
  protected handlers!: Handlers;
  #requests = 0;
  #pending = new Map<number, { resolve: (value: never) => void; reject: (error: Error) => void }>();

  start(handlers: Handlers): void {
    this.handlers = handlers;
    this.connect();
  }

  protected abstract connect(): void;
  protected abstract write(message: object): boolean;
  abstract upload(session_id: string, name: string, blob: Blob): Promise<Attachment>;
  /** as a data: URL */
  abstract picture(session_id: string, file: string): Promise<string>;

  /** false: there is no connection */
  send(command: Command): boolean {
    return this.write(command);
  }

  request<M extends Method>(method: M, args: Methods[M][0]): Promise<Methods[M][1]> {
    return new Promise((resolve, reject) => {
      const id = ++this.#requests;
      if (!this.write({ type: "request", id, method, ...args })) return reject(new Error("not connected"));
      this.#pending.set(id, { resolve, reject });
    });
  }

  protected receive(message: HostMessage): void {
    if (message.type !== "response") return this.handlers.message(message);
    const waiting = this.#pending.get(message.id);
    this.#pending.delete(message.id);
    if (message.error !== undefined) waiting?.reject(new Error(message.error));
    else waiting?.resolve(message.result as never);
  }

  /** Nobody will answer any more. */
  protected disconnected(): void {
    const pending = [...this.#pending.values()];
    this.#pending.clear();
    for (const { reject } of pending) reject(new Error("not connected"));
  }
}

export class BrowserTransport extends Transport {
  #socket: WebSocket | null = null;
  #retries = 0;

  protected connect(): void {
    // a new address pasted into this tab changes only the hash, without a reload
    window.addEventListener("hashchange", () => location.hash.includes("token=") && this.#open());
    this.#open();
  }

  #token(): string {
    const found = location.hash.match(/token=([\w-]+)/);
    if (found) {
      // kept for this tab only, and out of the address bar and the history
      sessionStorage.setItem("token", found[1]!);
      history.replaceState(null, "", location.pathname);
    }
    return sessionStorage.getItem("token") ?? "";
  }

  #open(): void {
    const token = this.#token();
    if (!token) return this.handlers.connection({ state: "no-token" });
    this.#socket?.close();
    const ws = this.#socket = new WebSocket(`ws://${location.host}/ws`);
    ws.onopen = () => ws.send(JSON.stringify({ token }));
    ws.onmessage = ({ data }) => {
      if (this.#socket !== ws) return;
      const message = JSON.parse(data) as HostMessage;
      if (message.type === "connected") {
        this.#retries = 0;
        this.handlers.connection({ state: "open" });
      }
      this.receive(message);
    };
    ws.onclose = ({ code }) => {
      if (this.#socket !== ws) return;
      this.#socket = null;
      this.disconnected();
      if (code === 4401) return this.handlers.connection({ state: "refused" });
      this.handlers.connection({ state: this.#retries > 1 ? "lost" : "connecting" });
      setTimeout(() => this.#socket ?? this.#open(), Math.min(500 * 2 ** this.#retries++, 8000));
    };
  }

  protected write(message: object): boolean {
    if (this.#socket?.readyState !== WebSocket.OPEN) return false;
    this.#socket.send(JSON.stringify(message));
    return true;
  }

  async #fetch(path: string, init: RequestInit = {}): Promise<Response> {
    // the request needs the token, so a picture cannot simply be the src of an <img>
    const response = await fetch(path, { ...init, headers: { Authorization: `Bearer ${this.#token()}`, ...init.headers } });
    if (!response.ok) throw new Error(response.status === 413 ? "too large" : response.status === 415 ? "not a picture" : `${response.status}`);
    return response;
  }

  async upload(session_id: string, name: string, blob: Blob): Promise<Attachment> {
    const path = `/api/uploads?session_id=${encodeURIComponent(session_id)}`;
    return (await this.#fetch(path, { method: "POST", body: blob, headers: { "X-File-Name": encodeURIComponent(name) } })).json();
  }

  async picture(session_id: string, file: string): Promise<string> {
    return dataURL(await (await this.#fetch(`/api/uploads/${file}?session_id=${encodeURIComponent(session_id)}`)).blob());
  }
}

/** What the shell sends: lines of the host as they are, and messages of its own. */
type FromShell = { host: string } | { shell: ShellEvent } | { ended: { code: number | null; stderr: string } };

export class DesktopTransport extends Transport {
  #open = false;
  #sent: Promise<void> = Promise.resolve();

  override readonly shell: Shell = {
    pickFolder: () => invoke("pick_folder"),
    saveProvider: (provider, key, activate) => invoke("save_provider", { provider, key: key ?? null, activate }),
    removeProvider: (id) => invoke("remove_provider", { id }),
    attachDropped: (sessionId, id) => invoke("attach_dropped", { sessionId, id }),
    readDropped: (id) => invoke("read_dropped", { id }),
    notify: (title, body, sessionId) => void invoke("notify", { title, body, sessionId }).catch(console.warn),
    openLink: (url) => void invoke("open_link", { url }).catch(console.warn),
    reveal: (path) => void invoke("reveal", { path }).catch(console.warn),
    setLanguage: (language) => void invoke("set_language", { language }).catch(console.warn),
    setBusy: (count) => void invoke("set_busy", { count }).catch(console.warn),
    restart: () => this.connect(),
    window: (action) => void invoke("window_action", { action }).catch(console.warn),
  };

  protected connect(): void {
    this.handlers.connection({ state: "connecting" });
    const channel = new Channel<FromShell>((message) => {
      if ("host" in message) {
        const parsed = JSON.parse(message.host) as HostMessage;
        if (parsed.type === "connected") {
          this.#open = true;
          this.handlers.connection({ state: "open" });
        }
        this.receive(parsed);
      } else if ("shell" in message) this.handlers.shell(message.shell);
      else {
        this.#open = false;
        this.disconnected();
        this.handlers.connection({ state: "ended", ...message.ended });
      }
    });
    // starts the host, if it does not run yet
    invoke("connect", { channel }).catch((error) => this.handlers.connection({ state: "ended", code: null, stderr: String(error) }));
  }

  protected write(message: object): boolean {
    if (!this.#open) return false;
    // one after the other: the shell handles calls on several threads
    this.#sent = this.#sent.then(() => invoke<void>("send", { line: JSON.stringify(message) })).catch(console.warn);
    return true;
  }

  async upload(session_id: string, name: string, blob: Blob): Promise<Attachment> {
    const url = await dataURL(blob);
    return this.request("upload", { session_id, name, data: url.slice(url.indexOf(",") + 1) });
  }

  async picture(session_id: string, file: string): Promise<string> {
    const { type, data } = await this.request("picture", { session_id, file });
    return `data:${type};base64,${data}`;
  }
}

function dataURL(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.onerror = () => reject(reader.error ?? new Error("cannot read it"));
    reader.readAsDataURL(blob);
  });
}

export const makeTransport = (): Transport => (isTauri() ? new DesktopTransport() : new BrowserTransport());
