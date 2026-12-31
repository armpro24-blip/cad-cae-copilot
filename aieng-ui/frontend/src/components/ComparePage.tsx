import { useEffect, useRef, useState } from "react";
import { ArrowDownUp, Copy, X } from "lucide-react";

import { api, type Comparison } from "../api";
import { asText, byAge, cautions, COMPARE_ACCEPT, overall, sentence } from "../app/comparison";
import { usePage } from "../app/usePage";
import { GetCadmpeg } from "./GetCadmpeg";
import { DifferenceView, NEW_COLOUR, OLD_COLOUR } from "./viewer/DifferenceView";

type Pair = [File | null, File | null];
const SIDES = ["Old file", "New file"];
const FIRST = 12;

export function ComparePage({ handed, onClosed }: { handed: File[]; onClosed(): void }) {
  const { open, close } = usePage("#compare", onClosed);
  return open ? <CompareDialog handed={handed} onClose={close} /> : null;
}

function CompareDialog({ handed, onClose }: { handed: File[]; onClose(): void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [files, setFiles] = useState<Pair>(() => [handed[0] ?? null, handed[1] ?? null]);
  const [answer, setAnswer] = useState<Comparison | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [over, setOver] = useState(false);
  const [old, next] = files;

  useEffect(() => { dialog.current?.showModal(); }, []);

  useEffect(() => {
    setAnswer(null);
    if (!old || !next) return;
    const call = new AbortController();
    api.compareFiles(old, next, call.signal).then(
      (result) => { if (!call.signal.aborted) setAnswer(result); },
      (err) => { if (!call.signal.aborted) setAnswer({ status: "error", message: err instanceof Error ? err.message : String(err) }); },
    );
    return () => call.abort();
  }, [old, next, attempt]);

  /** Two files fill both places. One file fills the place it was given to, or else the empty one. */
  function take(chosen: File[], side?: number) {
    if (chosen.length > 1) return setFiles(byAge(chosen.slice(0, 2)) as Pair);
    if (!chosen.length) return;
    const place = side ?? (files[0] && !files[1] ? 1 : files[0] ? -1 : 0);
    // With both places taken, the usual next step is a newer revision.
    if (place < 0) return setFiles([files[0], chosen[0]]);
    setFiles(files.map((file, i) => (i === place ? chosen[0] : file)) as Pair);
  }

  const done = answer?.status === "completed";
  return (
    <dialog
      ref={dialog}
      className={`wb-convert wb-diff${over ? " is-over" : ""}${done ? " has-result" : ""}`}
      aria-labelledby="compare-title"
      onClose={onClose}
      onDragOver={(event) => { event.preventDefault(); setOver(true); }}
      onDragLeave={(event) => { if (!event.currentTarget.contains(event.relatedTarget as Node)) setOver(false); }}
      onDrop={(event) => {
        event.preventDefault();
        setOver(false);
        const side = (event.target as Element).closest<HTMLElement>("[data-side]")?.dataset.side;
        take([...event.dataTransfer.files], side === undefined ? undefined : Number(side));
      }}
    >
      <div className="wb-convert-body">
        <h2 id="compare-title">Compare two versions of a part</h2>
        <div className="wb-diff-files">
          {files.map((file, side) => (
            <label key={SIDES[side]} data-side={side} className={file ? "wb-convert-file" : "wb-convert-file is-empty"}>
              <input
                type="file"
                multiple
                aria-label={SIDES[side]}
                accept={COMPARE_ACCEPT}
                onChange={(event) => { take([...(event.target.files ?? [])], side); event.target.value = ""; }}
              />
              {file
                ? <><strong className="wb-ellipsis" data-i18n-skip title={file.name}>{file.name}</strong><span>{SIDES[side]}</span></>
                : <><strong>{SIDES[side]}</strong><span>STEP or native CAD part</span></>}
            </label>
          ))}
          {old && next && (
            <button type="button" className="wb-icon-button" aria-label="Swap old and new" title="Swap old and new" onClick={() => setFiles([next, old])}>
              <ArrowDownUp aria-hidden />
            </button>
          )}
        </div>
        <div aria-live="polite">
          {old && next && !answer && <p>Comparing…</p>}
          {answer && !done && <Refused answer={answer} names={[old!.name, next!.name]} onRetry={() => setAttempt(attempt + 1)} />}
        </div>
        {done && <Result key={`${attempt}`} answer={answer} names={[old!.name, next!.name]} />}
      </div>
      <button type="button" className="wb-icon-button wb-convert-close" aria-label="Close" title="Close" onClick={() => dialog.current?.close()}>
        <X aria-hidden />
      </button>
    </dialog>
  );
}

const REASONS: Record<string, string> = {
  file_type: "This file type is not read. Save the part as STEP.",
  not_step: "This is not a readable STEP file.",
  empty: "This file holds no geometry.",
  not_usable: "This CAD file could not be read reliably. Save the part as STEP in your CAD program.",
  not_converted: "This CAD file could not be read reliably. Save the part as STEP in your CAD program.",
  too_long: "The comparison took too long and was stopped. Compare single parts instead of the whole assembly.",
  stopped: "The comparison stopped on damaged geometry. Save both files as STEP again.",
};

function Refused({ answer, names, onRetry }: { answer: Comparison; names: string[]; onRetry(): void }) {
  if (answer.code === "cadmpeg_missing") return <GetCadmpeg {...answer} onRetry={onRetry} />;
  return (
    <div className="wb-convert-result" role="alert">
      <h3>The files were not compared</h3>
      {answer.side && <p data-i18n-skip>{names[answer.side === "old" ? 0 : 1]}</p>}
      <p>{REASONS[answer.code ?? ""] ?? answer.message}</p>
    </div>
  );
}

function Result({ answer, names }: { answer: Comparison; names: string[] }) {
  const [picked, setPicked] = useState<number | null>(null);
  const [all, setAll] = useState(false);
  const [copied, setCopied] = useState(false);
  const changes = answer.changes ?? [];
  const shown = all ? changes : changes.slice(0, FIRST);
  const has = (side: "new" | "gone") => changes.some((change) => change[side]);

  return (
    <>
      <DifferenceView same={answer.same ?? ""} edges={answer.edges ?? ""} changes={changes} picked={picked} />
      <div className="wb-convert-result">
        {cautions(answer).map((text) => <p key={text} className="wb-note is-warn">{text}</p>)}
        {!changes.length && !answer.unexplained && <h3>No difference in shape</h3>}
        {overall(answer).length > 0 && <ul className="wb-diff-overall">{overall(answer).map((line) => <li key={line}>{line}</li>)}</ul>}
        {changes.length > 0 && (
          <>
            <ul className="wb-diff-list" aria-label="Changes">
              {shown.map((change, number) => (
                <li key={number}>
                  <button type="button" aria-pressed={picked === number} onClick={() => setPicked(picked === number ? null : number)}>
                    <span>{sentence(change)}</span>
                    {change.count > 1 && <small>{`${change.count}×`}</small>}
                  </button>
                </li>
              ))}
            </ul>
            {!all && changes.length > FIRST && (
              <button type="button" className="wb-link" onClick={() => setAll(true)}>{`Show ${changes.length - FIRST} more`}</button>
            )}
            <p className="wb-diff-key">
              {has("new") && <span><i style={{ background: NEW_COLOUR }} aria-hidden /><span>New</span></span>}
              {has("gone") && <span><i style={{ background: OLD_COLOUR }} aria-hidden /><span>Gone</span></span>}
              <button
                type="button"
                className="wb-link"
                onClick={() => void navigator.clipboard.writeText(asText(answer, names)).then(() => setCopied(true))}
              >
                <Copy aria-hidden />
                <span>{copied ? "Copied" : "Copy list"}</span>
              </button>
            </p>
          </>
        )}
        {answer.placed && (
          <p className="wb-hint">
            {answer.placed.turned
              ? "The new file has another orientation. It was turned onto the old one first."
              : `The new file lies elsewhere. It was moved back by ${answer.placed.shift_mm.map((v) => v.toLocaleString("en", { maximumSignificantDigits: 5 })).join(", ")} mm first.`}
          </p>
        )}
        <p className="wb-hint">{`Only the shape is compared, down to ${answer.tolerance_mm} mm. Names, colours, materials and drawing tolerances are not.`}</p>
      </div>
    </>
  );
}
