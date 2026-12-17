import { memo, useMemo } from "react";
import { highlight } from "../highlight.ts";

/** Code with colors. name: of the language or the file */
export const Colored = memo(({ text, name }: { text: string; name: string }) => {
  const pieces = useMemo(() => highlight(text, name), [text, name]);
  return <>{pieces.map(([color, piece], i) => (color ? <span key={i} data-color={color}>{piece}</span> : piece))}</>;
});
