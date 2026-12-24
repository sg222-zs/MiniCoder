// A model service sends its text in bursts: ten characters at once, then nothing for
// 100 to 300 ms. Shown as it comes, a reply jerks. So what has arrived is shown at an
// even pace, a fraction of a second behind.
import { useEffect, useMemo, useRef, useState } from "react";

const LAG = 0.5; // seconds: longer than most of the pauses, and than it takes to write the address of a link
// Services often send a letter or two, and then nothing for a second. Until so much is there, or so many seconds have
// passed, nothing is shown: of nine recorded replies, eight stopped in sight before, for 3.7 s together, and none after.
// SETTLED is also what the last line of a turn goes by, see ThinkingStatus
export const ENOUGH = 70, SETTLED = 1;
const EASE = 0.2; // seconds until the pace has followed a change
const SLOWEST = 25; // characters a second, or the last few would take forever
const DRAW = 30; // ms between two drawings. More of them cannot be told apart, and cost as much again

// Nobody sees the address of a link, nor the line below the head of a table. Counted like words, a long one makes the text stand still
const ADDRESS = /(?<=\])\([^()\s]*(?:\)|$)|\n[ \t]*\|[ \t:|-]*(?=\n|$)/g;

/** How many characters of a Markdown text the reader sees come */
export const visible = (text: string): number => [...text.matchAll(ADDRESS)].reduce((n, m) => n - m[0].length, text.length);

/** Where in the text that many of them end. An address goes with the words before it. */
export function placeOf(count: number, text: string): number {
  for (const m of text.matchAll(ADDRESS)) {
    if (count < m.index) break;
    count += m[0].length;
  }
  return count;
}

/** at: how many visible characters are shown */
export interface Pace { at: number; speed: number }

/** Where the text has got to after `dt` seconds. over: nothing more will come, so finish soon */
export function advance({ at, speed }: Pace, length: number, dt: number, over: boolean): Pace {
  const want = Math.max(SLOWEST, (length - at) / (over ? 0.08 : LAG));
  speed = over ? Math.max(speed, want) : speed + (want - speed) * Math.min(1, dt / EASE);
  return { at: Math.min(length, at + speed * dt), speed };
}

const still = () => document.hidden || matchMedia("(prefers-reduced-motion: reduce)").matches;

/** The part of a growing text to show now. live: more of it is coming. A text that was there already is shown whole. */
export function useSmooth(text: string, live: boolean): string {
  const pace = useRef<Pace>(null!), length = useMemo(() => visible(text), [text]);
  pace.current ??= { at: live && text.length < 200 && !still() ? 0 : length, speed: 0 };
  const born = useRef(0);
  const now = useRef({ length, live });
  now.current = { length, live };
  const [shown, setShown] = useState(Math.floor(pace.current.at));
  const streamed = useRef(live); // what changes in one go, like a document in the panel, is shown in one go
  if (live) streamed.current = true;
  else if (shown >= length) streamed.current = false;
  const behind = streamed.current && shown < length;
  useEffect(() => {
    if (!behind) return;
    let last = performance.now(), frame = 0;
    born.current ||= last;
    const step = () => {
      const time = performance.now(), { length, live } = now.current;
      const early = live && pace.current.at === 0 && length < ENOUGH && time - born.current < SETTLED * 1000 && !still();
      if (early) last = time;
      else if (time - last >= DRAW || still()) {
        pace.current = still() ? { at: length, speed: 0 } : advance({ ...pace.current, at: Math.min(pace.current.at, length) }, length, (time - last) / 1000, !live);
        last = time;
        setShown(Math.floor(pace.current.at));
      }
      frame = requestAnimationFrame(step);
    };
    if (still()) step(); // a window that cannot be seen gets no frames
    else frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, [behind, behind && still() ? text : ""]);
  useEffect(() => { // so that a text that streams on begins where this one ended
    if (streamed.current || shown === length) return;
    pace.current = { at: length, speed: 0 };
    setShown(length);
  }, [text, live]);
  if (!behind) return text;
  const end = placeOf(shown, text), half = /[\uD800-\uDBFF]/.test(text[end - 1] ?? ""); // of an emoji
  return text.slice(0, half ? end - 1 : end);
}
