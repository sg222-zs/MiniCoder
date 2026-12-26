// How the page reaches the host: through the Rust shell of the desktop window,
// which holds the pipe to pocket-harness-host. The rest of the page uses only what is
// declared here, so that a test can put something else in its place.
import type { Language } from "./i18n.ts";
import { Channel, invoke } from "@tauri-apps/api/core";
import type { Attachment, Command, FoundPlugins, FoundSkills, HostMessage, Method, Methods, ProviderForm, SavedProvider, Settings } from "./protocol.ts";

export type Connection =
  | { state: "connecting" | "open" }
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
  /** known: it is a project already, and is opened. Otherwise createProject() makes it one */
  pickFolder(): Promise<{ path: string; contains_home: boolean; known: boolean; git?: boolean } | null>;
  /** the folder that pickFolder() found last */
  createProject(name: string, memory: boolean): Promise<{ path: string; contains_home: boolean }>;
  /** the skills in a folder that the user picks, to read before they are installed. null: none was picked */
  pickSkills(): Promise<FoundSkills | null>;
  pickPlugins(): Promise<FoundPlugins | null>;
  /** like the requests of these names, but the key also goes into the keychain */
  saveProvider(provider: ProviderForm, key: string | undefined, activate: boolean): Promise<SavedProvider>;
  removeProvider(id: string): Promise<Settings & { busy: number }>;
  attachDropped(session_id: string, id: number): Promise<Attachment>;
  readDropped(id: number): Promise<ArrayBuffer>;
  /** urgent: also in the task bar, until the window is opened. Fails if the system does not take it, see desktop/src/notify.rs */
  notify(title: string, body: string, session_id: string, urgent: boolean): Promise<void>;
  openLink(url: string): void;
  reveal(path: string): void;
  /** a terminal in the panel, in the folder where the conversation works (U13, desktop/src/pty.rs).
   * output: raw bytes of the shell, null once it has ended */
  openTerminal(session_id: string, cols: number, rows: number, output: (bytes: Uint8Array | null) => void): Promise<{ id: number; shell: string; cwd: string }>;
  writeTerminal(id: number, data: string): void;
  resizeTerminal(id: number, cols: number, rows: number): void;
  closeTerminal(id: number): void;
  /** how many conversations a closed window would interrupt */
  setBusy(count: number): void;
  /** for its own dialogs */
  setLanguage(language: Language): void;
  restart(): void;
  /** the bar of the page takes the place of the title bar */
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

/** What the shell sends: lines of the host as they are, and messages of its own. */
type FromShell = { host: string } | { shell: ShellEvent } | { ended: { code: number | null; stderr: string } };

export class DesktopTransport extends Transport {
  #open = false;
  #sent: Promise<void> = Promise.resolve();

  override readonly shell: Shell = {
    pickFolder: () => invoke("pick_folder"),
    createProject: (name, memory) => invoke("create_project", { name, memory }),
    pickSkills: () => invoke("pick_skills"),
    pickPlugins: () => invoke("pick_plugins"),
    saveProvider: (provider, key, activate) => invoke("save_provider", { provider, key: key ?? null, activate }),
    removeProvider: (id) => invoke("remove_provider", { id }),
    attachDropped: (sessionId, id) => invoke("attach_dropped", { sessionId, id }),
    readDropped: (id) => invoke("read_dropped", { id }),
    notify: (title, body, sessionId, urgent) => invoke("notify", { title, body, sessionId, urgent }),
    openLink: (url) => void invoke("open_link", { url }).catch(console.warn),
    reveal: (path) => void invoke("reveal", { path }).catch(console.warn),
    openTerminal: (sessionId, cols, rows, output) => {
      const channel = new Channel<ArrayBuffer>((bytes) => output(bytes.byteLength ? new Uint8Array(bytes) : null));
      return invoke("terminal_open", { sessionId, cols, rows, output: channel });
    },
    writeTerminal: (id, data) => void invoke("terminal_write", { id, data }).catch(console.warn),
    resizeTerminal: (id, cols, rows) => void invoke("terminal_resize", { id, cols, rows }).catch(console.warn),
    closeTerminal: (id) => void invoke("terminal_close", { id }).catch(console.warn),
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

export const makeTransport = (): Transport => new DesktopTransport();
