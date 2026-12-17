import { t } from "../i18n.ts";
import { useMemo, useRef, useState } from "react";
import { rows, sameRow, type Comment, type Row } from "../diff.ts";

const SIGN = { add: "+", del: "−", same: " ", gap: "" };

interface Commenting { comments: Comment[]; onChange: (comments: Comment[]) => void; path: string }

/** With `commenting`, a click on a line opens a field for a remark about it. */
export function Diff({ text, commenting }: { text: string; commenting?: Commenting }) {
  const found = useMemo(() => rows(text), [text]);
  const [writing, setWriting] = useState<number | null>(null);
  return (
    <div className="diff">
      {found.map((row, i) => {
        if (row.kind === "gap") return i ? <div key={i} className="gap">{row.text.startsWith("@@") ? "⋯" : row.text}</div> : null;
        const comment = commenting?.comments.find((c) => c.path === commenting.path && sameRow(c.row, row));
        const line = <><span className="number">{row.now ?? row.old}</span><span className="sign">{SIGN[row.kind]}</span><span>{row.text || " "}</span></>;
        return (
          <div key={i}>
            {commenting
              ? <button type="button" className={`line ${row.kind}`} title={t`点一下，对这一行写评论`} onClick={() => setWriting(i)}>{line}</button>
              : <div className={`line ${row.kind}`}>{line}</div>}
            {commenting && (writing === i || comment) && (
              <Remark row={row} comment={comment} commenting={commenting} writing={writing === i} onDone={() => setWriting(null)} onEdit={() => setWriting(i)} />
            )}
          </div>
        );
      })}
    </div>
  );
}

function Remark({ row, comment, commenting, writing, onDone, onEdit }: {
  row: Row; comment: Comment | undefined; commenting: Commenting; writing: boolean; onDone: () => void; onEdit: () => void;
}) {
  const field = useRef<HTMLTextAreaElement>(null);
  const { comments, onChange, path } = commenting;
  const others = comments.filter((c) => c !== comment);
  const save = () => {
    const text = field.current!.value.trim();
    onChange(text ? [...others, { path, row, text }] : others);
    onDone();
  };
  if (!writing) {
    return (
      <div className="remark">
        <button type="button" className="said" title={t`修改`} onClick={onEdit}>{comment!.text}</button>
        <button type="button" className="quiet" onClick={() => onChange(others)}>{t`删除`}</button>
      </div>
    );
  }
  return (
    <div className="remark">
      <textarea
        ref={field} autoFocus rows={2} defaultValue={comment?.text} aria-label={t`对这一行的评论`} placeholder={t`想让它怎么改？`}
        onKeyDown={(e) => {
          if (e.nativeEvent.isComposing || e.keyCode === 229) return;
          if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); save(); }
          if (e.key === "Escape") { e.stopPropagation(); onDone(); }
        }}
      />
      <div className="row">
        <button type="button" className="main" onClick={save}>{t`加上评论`}</button>
        <button type="button" className="quiet" onClick={onDone}>{t`取消`}</button>
      </div>
    </div>
  );
}

export function Count({ add, del }: { add: number; del: number }) {
  return <span className="count"><span>+{add}</span> <span>−{del}</span></span>;
}
