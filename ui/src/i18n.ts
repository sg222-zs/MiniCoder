// The language of the interface. Chinese is written where it is shown, marked with t:
//
//     t`还有 ${n} 个文件`   ->   looked up in en.ts as "还有 {0} 个文件"   ->   "{0} more files"
//
// So the code can be read without a list of names, and a text that has no translation yet
// is still shown. test/i18n.test.ts finds those.
import { EN, HOST } from "./en.ts";

export type Language = "zh" | "en";
let language: Language = "zh";

/** Takes effect with the next drawing: Window is drawn anew when the preference changes. */
export function setLanguage(to: Language): void {
  language = to;
}
export const isEnglish = () => language === "en";

/** Also for a text that stands in a table: t(label) */
export function t(text: TemplateStringsArray | string, ...values: unknown[]): string {
  const key = typeof text === "string" ? text : text.reduce((all, part, i) => `${all}{${i - 1}}${part}`);
  const said = language === "en" ? EN[key] ?? key : key;
  // {0}: a value, left out if there is none. {0|file|files}: one word or the other, by the number
  return said.replace(/\{(\d+)(?:\|([^|}]*)\|([^}]*))?\}/g, (_, at, one, many) => {
    const value = values[Number(at)];
    if (one !== undefined) return Number(value) === 1 ? one : many;
    return value === null || value === undefined || value === false ? "" : String(value);
  });
}

/** What the host says about model services is Chinese, and some of it has a reason inside. */
export function fromHost(text: string): string {
  if (language === "zh") return text;
  for (const [said, meaning] of Object.entries(HOST)) {
    const found = text.match(new RegExp(`^${said.replace(/[.*+?^$()[\]\\|]/g, "\\$&").replace(/\{\d+\}/g, "(.*)")}$`, "s"));
    if (found) return meaning.replace(/\{(\d+)\}/g, (_, at) => found[Number(at) + 1] ?? "");
  }
  return text;
}
