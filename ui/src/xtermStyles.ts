// xterm.js writes its colours and sizes into <style> elements. The page allows no inline styles
// (style-src 'self', see desktop/tauri.conf.json), so a browser would ignore them. Here such an
// element keeps its text in a stylesheet built in script instead, which that rule does not
// concern. Only while a terminal is being opened: nothing else on the page makes <style> elements.

const made = new Map<HTMLStyleElement, CSSStyleSheet>();

function adopt(element: HTMLStyleElement): HTMLStyleElement {
  const sheet = new CSSStyleSheet();
  made.set(element, sheet);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  Object.defineProperty(element, "textContent", {
    get: () => [...sheet.cssRules].map((r) => r.cssText).join("\n"),
    set: (text: string | null) => sheet.replaceSync(text ?? ""),
  });
  return element;
}

/** Run `open`, the call of xterm that makes its style elements, with them redirected. */
export function withStyles<T>(open: () => T): T {
  const create = document.createElement;
  document.createElement = function (this: Document, name: string, options?: ElementCreationOptions) {
    const element = create.call(this, name, options);
    return name.toLowerCase() === "style" ? adopt(element as HTMLStyleElement) : element;
  } as typeof document.createElement;
  try {
    return open();
  } finally {
    document.createElement = create;
  }
}

/** When a terminal goes away, so do its sheets: those of elements no longer in the page. */
export function forgetStyles(): void {
  const gone = [...made].filter(([element]) => !element.isConnected).map(([element, sheet]) => (made.delete(element), sheet));
  if (gone.length) document.adoptedStyleSheets = document.adoptedStyleSheets.filter((s) => !gone.includes(s));
}
