import { useEffect, useRef, useState } from "react";
import { Download, X } from "lucide-react";

import { api, type Conversion, type ConversionChoice, type ConversionTarget } from "../api";
import { GetCadmpeg } from "./GetCadmpeg";
import type { Handed } from "../app/useFileIntake";
import { ACCEPT, facts, TARGETS, targetsFor } from "../app/conversion";
import { usePage } from "../app/usePage";

type ConvertPageProps = {
  /** A file that was dropped or chosen elsewhere in the workbench. */
  handed: Handed | null;
  onClosed(): void;
  onOpen(file: File, result: Conversion): void;
};

/** Opens at #convert, so a link can lead straight to it. */
export function ConvertPage({ handed, onClosed, onOpen }: ConvertPageProps) {
  const { open, close } = usePage("#convert", onClosed);
  return open ? <ConvertDialog handed={handed} onClose={close} onOpen={(file, result) => { close(); onOpen(file, result); }} /> : null;
}

type Answer = { target: ConversionTarget; result: Conversion };

function ConvertDialog({ handed, onClose, onOpen }: Pick<ConvertPageProps, "handed" | "onOpen"> & { onClose(): void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const running = useRef<AbortController | null>(null);
  const [file, setFile] = useState<File | null>(handed?.file ?? null);
  const [working, setWorking] = useState<ConversionTarget | null>(null);
  const [answer, setAnswer] = useState<Answer | null>(handed?.result ? { target: "step", result: handed.result } : null);
  const [over, setOver] = useState(false);

  useEffect(() => {
    dialog.current?.showModal();
    return () => running.current?.abort();
  }, []);

  function choose(next: File | undefined) {
    if (!next) return;
    running.current?.abort();
    setWorking(null);
    setAnswer(null);
    setFile(next);
  }

  async function convert(target: ConversionTarget, choice: ConversionChoice = {}) {
    if (!file) return;
    const call = new AbortController();
    running.current?.abort();
    running.current = call;
    setWorking(target);
    setAnswer(null);
    let result: Conversion;
    try {
      result = await api.convertFile(file, target, choice, call.signal);
    } catch (err) {
      result = { status: "error", message: err instanceof Error ? err.message : String(err) };
    }
    if (call.signal.aborted) return;
    setWorking(null);
    setAnswer({ target, result });
  }

  const targets = file ? targetsFor(file.name) : [];

  return (
    <dialog
      ref={dialog}
      className={over ? "wb-convert is-over" : "wb-convert"}
      aria-labelledby="convert-title"
      onClose={onClose}
      onDragOver={(event) => { event.preventDefault(); setOver(true); }}
      onDragLeave={(event) => { if (!event.currentTarget.contains(event.relatedTarget as Node)) setOver(false); }}
      onDrop={(event) => { event.preventDefault(); setOver(false); choose(event.dataTransfer.files[0]); }}
    >
      <div className="wb-convert-body">
        <h2 id="convert-title">Convert a file for other software</h2>
        <label className={file ? "wb-convert-file" : "wb-convert-file is-empty"}>
          <input
            type="file"
            aria-label="File to convert"
            // Creo's numbered names match no filter, so "all files" stays one click away in the file window.
            accept={ACCEPT}
            onChange={(event) => { choose(event.target.files?.[0]); event.target.value = ""; }}
          />
          {file ? (
            <>
              <strong className="wb-ellipsis" data-i18n-skip title={file.name}>{file.name}</strong>
              <span>Choose another file</span>
            </>
          ) : (
            <>
              <strong>Drop a file here or choose one</strong>
              <span>CAD part: SOLIDWORKS, Inventor, NX, CATIA, Fusion, FreeCAD, Creo, IGES or BREP</span>
              <span>Analysis: Abaqus, CalculiX, Nastran or Ansys</span>
            </>
          )}
        </label>

        {typeof targets === "string" ? <p role="alert">{targets}</p> : targets.length > 0 && (
          <div className="wb-convert-targets" role="group" aria-label="Convert to">
            <span>Convert to</span>
            {targets.map((target) => (
              <button
                key={target}
                type="button"
                className={answer ? "wb-button" : "wb-button is-primary"}
                aria-pressed={(working ?? answer?.target) === target}
                disabled={working !== null}
                onClick={() => void convert(target)}
              >
                {TARGETS[target]}
              </button>
            ))}
          </div>
        )}
        {!answer && targets.includes("freecad") && (
          <p className="wb-hint">FreeCAD gets a simple plate with dimensions you can change. A flat pattern is a DXF of a bent sheet. Other CAD programs open STEP files directly.</p>
        )}

        <div aria-live="polite">
          {working && <p>Converting and checking…</p>}
          {answer && <Result {...answer} onChoice={(choice) => void convert(answer.target, choice)} onOpen={() => file && onOpen(file, answer.result)} />}
        </div>
      </div>
      <button type="button" className="wb-icon-button wb-convert-close" aria-label="Close" title="Close" onClick={() => dialog.current?.close()}>
        <X aria-hidden />
      </button>
    </dialog>
  );
}

function Lines({ title, items, warn }: { title: string; items?: string[]; warn?: boolean }) {
  if (!items?.length) return null;
  return (
    <section className={warn ? "wb-note is-warn" : undefined}>
      <h3>{title}</h3>
      <ul>{items.map((item) => <li key={item}>{item}</li>)}</ul>
    </section>
  );
}

function More({ title, items }: { title: string; items?: string[] }) {
  if (!items?.length) return null;
  return (
    <details className="wb-more">
      <summary>{title}</summary>
      <ul>{items.map((item) => <li key={item}>{item}</li>)}</ul>
    </details>
  );
}

/** How far a bend stretches depends on the machine, so the workshop knows this number. */
function KFactor({ used, onChange }: { used: number; onChange(value: number): void }) {
  const [text, setText] = useState(String(used));
  const value = Number(text);
  return (
    <form className="wb-convert-cases" onSubmit={(event) => { event.preventDefault(); onChange(value); }}>
      <label className="wb-convert-cases">
        <span>K factor of your workshop</span>
        <input type="number" min={0} max={1} step="any" required value={text} onChange={(event) => setText(event.target.value)} />
      </label>
      <button type="submit" className="wb-button" disabled={!text || value === used}>Redraw</button>
    </form>
  );
}

function Result({ target, result, onChoice, onOpen }: Answer & { onChoice(choice: ConversionChoice): void; onOpen(): void }) {
  // The case that was chosen has to survive the question about content that is left out.
  const [fileCase] = useState(result.file_case);

  if (result.code === "choose_case") {
    return (
      <div className="wb-convert-result">
        <h3>Which load case do you need?</h3>
        <div className="wb-convert-cases">
          {result.cases?.map(({ id, title }) => (
            <button key={id} type="button" className="wb-button" onClick={() => onChoice({ fileCase: id })}>
              {title ? <span data-i18n-skip>{id}: {title}</span> : id}
            </button>
          ))}
        </div>
      </div>
    );
  }
  if (result.code === "not_read") {
    return (
      <div className="wb-convert-result">
        <Lines title="These parts of the file cannot be carried over" items={result.not_read} warn />
        <button type="button" className="wb-button" onClick={() => onChoice({ fileCase, accepted: result.not_read })}>
          Leave them out and convert
        </button>
      </div>
    );
  }
  if (result.code === "cadmpeg_missing") {
    return <GetCadmpeg {...result} onRetry={() => onChoice({})} />;
  }
  if (result.status !== "completed" || !result.download) {
    return (
      <div className="wb-convert-result" role="alert">
        <h3>The file was not converted</h3>
        {result.problems
          ? <><Lines title="Other programs could not rely on the result" items={result.problems} warn /><p>Save the part as STEP in your CAD program.</p></>
          : <p>{result.message}</p>}
      </div>
    );
  }
  const made = result.target ?? target;
  return (
    <div className="wb-convert-result">
      <div className="wb-convert-cases">
        <a className="wb-button is-primary" href={api.conversionUrl(result.download)} download>
          <Download aria-hidden />
          <span>Download</span>
        </a>
        {target === "step" && <button type="button" className="wb-button" onClick={onOpen}>Open in the workbench</button>}
      </div>
      <Lines title="Look at these" items={result.warnings} warn />
      <dl>
        {facts(result).map(({ label, value }) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
      </dl>
      {result.sheet?.bends ? <KFactor used={result.sheet.k_factor} onChange={(kFactor) => onChoice({ kFactor })} /> : null}
      <Lines title="Left out" items={[...(result.not_read ?? []), ...(result.not_carried ?? [])]} />
      <More title="Where loads and supports act" items={result.surface_checks} />
      <More title="Good to know" items={result.notes} />
      <p className="wb-hint">
        {made === "freecad" ? "The file was opened and checked in FreeCAD."
          : made === "flat" ? "Cut and bend one part before a series."
          : `The file was checked here. It has not been opened in ${made === "step" ? "another CAD program" : TARGETS[made]}.`}
      </p>
    </div>
  );
}
