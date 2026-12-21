// Colors for code, without a parser: it knows comments, strings, numbers and keywords, which
// is what the eye looks for. For each language there is one regular expression that finds the
// next of these; everything in between stays plain. It can be wrong in rare places (a quote in
// a regular expression), never in what the text says: the pieces put together are the text.

export type Color = "comment" | "string" | "number" | "word" | null;
export type Piece = [Color, string];

/** Longer texts stay plain: so many pieces would make the page slow */
export const MAX = 150_000;

const words = (text: string) => text.trim().split(/\s+/).join("|");

const END = "(?![^])"; // of the text: with the flag m, $ is the end of a line
// no (?<=...) in here: older WebKits would refuse the whole page because of it
const SLASHES = String.raw`\/\/.*|\/\*[^]*?(?:\*\/|${END})`, HASH = String.raw`#.*`;
const DOUBLE = String.raw`"(?:\\.|[^"\\\n])*"`, SINGLE = String.raw`'(?:\\.|[^'\\\n])*'`, BACK = "`(?:\\\\[^]|[^`\\\\])*(?:`|\\\\?" + END + ")"; // to the end if it is open, or each try would look that far again
const CHAR = String.raw`'(?:\\[^\n]{1,8}?|[^'\\\n])'`; // not a lifetime of Rust

interface Language { comment?: string; string: string; words: string; anyCase?: boolean }

const JS: Language = {
  comment: SLASHES, string: `${DOUBLE}|${SINGLE}|${BACK}`,
  words: words(`as async await break case catch class const continue debugger default delete do else enum export extends false finally for from function
    get if implements import in instanceof interface let new null of private protected public readonly return satisfies set static super switch this throw
    true try type typeof undefined var void while yield`),
};
const PYTHON: Language = {
  comment: HASH, string: `[rbfuRBFU]{0,2}(?:"""[^]*?(?:"""|${END})|'''[^]*?(?:'''|${END})|${DOUBLE}|${SINGLE})`,
  words: words(`and as assert async await break case class continue def del elif else except False finally for from global if import in is lambda match None
    nonlocal not or pass raise return self True try while with yield`),
};
const C: Language = {
  comment: SLASHES, string: `${DOUBLE}|${CHAR}`,
  words: words(`abstract auto base bool boolean break byte case catch char class const constexpr continue default defer delete do double else enum extends extern
    false final finally float for foreach fun func go goto if implements import in include define inline instanceof int interface internal let long map namespace new
    nil null nullptr object operator out override package private protected public range readonly record return sealed select short signed sizeof static string
    struct super switch template this throw throws true try type typedef typename uint union unsigned using val var virtual void volatile when where while`),
};
const RUST: Language = {
  comment: SLASHES, string: `b?${DOUBLE}|${CHAR}`,
  words: words(`as async await bool break const continue crate dyn else enum extern false fn for i32 i64 if impl in let loop match mod move mut pub ref return self
    Self static str String struct super trait true type u8 u32 u64 unsafe use usize where while`),
};
const SHELL: Language = {
  comment: String.raw`(?:^|[ \t;])#.*`, string: String.raw`"(?:\\[^]|[^"\\])*(?:"|\\?${END})|'[^']*'`,
  words: words("case cd do done echo elif else esac exit export fi for function if in local read return set source then unset until while"),
};
const POWERSHELL: Language = {
  comment: String.raw`#.*|<#[^]*?(?:#>|${END})`, string: String.raw`"(?:` + "`." + String.raw`|[^"\n])*"|'[^'\n]*'`, anyCase: true,
  words: words("begin break catch class continue data do dynamicparam else elseif end enum exit filter finally for foreach from function if in param process return switch throw trap try until using while"),
};
const BATCH: Language = {
  comment: String.raw`^(?:\s*(?:rem\b|::)).*`, string: DOUBLE, anyCase: true,
  words: words("call cd cls copy del dir echo else endlocal errorlevel exist for goto if in md mkdir move not off on pause popd pushd rd rem rmdir set setlocal shift start title type"),
};
const DATA: Language = { comment: String.raw`(?:^|[ \t])#.*`, string: `${DOUBLE}|${SINGLE}`, words: words("true false null yes no on off") };
const JSON_LANG: Language = { comment: SLASHES, string: `${DOUBLE}|${SINGLE}`, words: words("true false null") };
const MARKDOWN_LANG: Language = { comment: String.raw`^#{1,6}\s.*`, string: BACK, words: String.raw`\*\*[^*\n]+\*\*|__[^_\n]+__` };
const DIFF_LANG: Language = { comment: String.raw`^(?:diff\s|index\s|---|\+\+\+|@@.*@@).*`, string: String.raw`^\+.*`, words: String.raw`^-.*` };
const SQL: Language = {
  comment: String.raw`--.*|\/\*[^]*?(?:\*\/|${END})`, string: SINGLE, anyCase: true,
  words: words(`add all alter and as asc begin between by case commit count create default delete desc distinct drop else end exists foreign from group having in
    index inner insert into is join key left like limit not null on or order outer primary references right rollback select set sum table then union unique
    update values view when where with`),
};
const CSS: Language = { comment: String.raw`\/\*[^]*?(?:\*\/|${END})`, string: `${DOUBLE}|${SINGLE}`, words: String.raw`@[\w-]+|!important|--[\w-]+` };
const HTML: Language = { comment: String.raw`<!--[^]*?(?:-->|${END})`, string: String.raw`=\s*(?:"[^"]*"|'[^']*')`, words: String.raw`<\/?[a-zA-Z][\w:-]*|\/?>` };
const RUBY: Language = {
  comment: HASH, string: `${DOUBLE}|${SINGLE}`,
  words: words("and begin break case class def do else elsif end ensure false for if in module next nil not or raise require rescue return self super then true unless until when while yield"),
};

const LANGUAGES: Record<string, Language> = {
  js: JS, mjs: JS, cjs: JS, jsx: JS, ts: JS, tsx: JS, javascript: JS, typescript: JS, vue: HTML, svelte: HTML,
  json: JSON_LANG, jsonc: JSON_LANG, py: PYTHON, pyi: PYTHON, python: PYTHON,
  c: C, h: C, cc: C, cpp: C, hpp: C, "c++": C, cs: C, java: C, kt: C, kotlin: C, swift: C, go: { ...C, string: `${DOUBLE}|${CHAR}|${BACK}` }, php: C, dart: C,
  rs: RUST, rust: RUST, sh: SHELL, bash: SHELL, zsh: SHELL, shell: SHELL, console: SHELL, dockerfile: SHELL, makefile: SHELL,
  ps1: POWERSHELL, psm1: POWERSHELL, psd1: POWERSHELL, pwsh: POWERSHELL, powershell: POWERSHELL, bat: BATCH, cmd: BATCH, batch: BATCH,
  yml: DATA, yaml: DATA, toml: DATA, ini: DATA, cfg: DATA, conf: DATA, sql: SQL, css: CSS, scss: CSS, less: CSS,
  html: HTML, htm: HTML, xml: HTML, svg: HTML, rb: RUBY, ruby: RUBY, md: MARKDOWN_LANG, markdown: MARKDOWN_LANG, diff: DIFF_LANG, patch: DIFF_LANG,
};

const compiled = new Map<Language, RegExp>();

function finder(language: Language): RegExp {
  let found = compiled.get(language);
  if (!found) {
    const plain = /^[\w|]+$/.test(language.words); // words as such, and not a pattern
    found = new RegExp([
      `(${language.comment ?? "(?!)"})`, `(${language.string})`, plain ? `\\b(${language.words})\\b` : `(${language.words})`,
      // a name with digits in it is eaten as a whole, or its end would be taken for a number
      String.raw`([A-Za-z_$][\w$]*)`, String.raw`((?:0[xX][\da-fA-F_]+|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?)[a-zA-Z%]*)`,
    ].join("|"), language.anyCase ? "gim" : "gm");
    compiled.set(language, found);
  }
  return found;
}

/** name: of a language, like "python", or of a file, like "src/app.py" */
export function highlight(text: string, name: string): Piece[] {
  const last = name.split(/[\\/]/).pop()!.toLowerCase(), language = LANGUAGES[last.split(".").pop()!];
  if (!language || text.length > MAX) return [[null, text]];
  const pieces: Piece[] = [];
  let plain = 0;
  for (const m of text.matchAll(finder(language))) {
    const color: Color = m[1] ? "comment" : m[2] ? "string" : m[3] ? "word" : m[5] ? "number" : null;
    if (!color || !m[0]) continue;
    if (m.index > plain) pieces.push([null, text.slice(plain, m.index)]);
    pieces.push([color, m[0]]);
    plain = m.index + m[0].length;
  }
  if (plain < text.length) pieces.push([null, text.slice(plain)]);
  return pieces;
}
