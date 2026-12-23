// A model service sends its text in bursts: ten characters at once, then nothing for
// 100 to 300 ms. Shown as it comes, a reply jerks. So what has arrived is shown at an
// even pace, a fraction of a second behind.
import { useEffect, useRef, useState } from "react";

const LAG = 0.35; // seconds: longer than most of the pauses
const EASE = 0.2; // seconds until the pace has followed a change
const SLOWEST = 25; // characters a second, or the last few would take forever
const DRAW = 30; // ms between two drawings. More of them cannot be told apart, and cost as much again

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
  const pace = useRef<Pace>(null!);
  pace.current ??= { at: live && text.length < 200 && !still() ? 0 : text.length, speed: 0 };
  const now = useRef({ text, live });
  now.current = { text, live };
  const [shown, setShown] = useState(Math.floor(pace.current.at));
  const streamed = useRef(live); // what changes in one go, like a document in the panel, is shown in one go
  if (live) streamed.current = true;
  else if (shown >= text.length) streamed.current = false;
  const behind = streamed.current && shown < text.length;
  useEffect(() => {
    if (!behind) return;
    let last = performance.now(), frame = 0;
    const step = () => {
      const time = performance.now(), { text, live } = now.current;
      if (time - last >= DRAW || still()) {
        pace.current = still() ? { at: text.length, speed: 0 } : advance({ ...pace.current, at: Math.min(pace.current.at, text.length) }, text.length, (time - last) / 1000, !live);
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
    if (streamed.current || shown === text.length) return;
    pace.current = { at: text.length, speed: 0 };
    setShown(text.length);
  }, [text, live]);
  if (!behind) return text;
  const half = /[\uD800-\uDBFF]/.test(text[shown - 1] ?? ""); // of an emoji
  return text.slice(0, half ? shown - 1 : shown);
}
