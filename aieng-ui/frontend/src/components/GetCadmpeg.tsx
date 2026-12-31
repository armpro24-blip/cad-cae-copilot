import { CommandChip } from "./CommandChip";

type Props = { url?: string; version?: string; folder?: string; onRetry(): void };

/** How to add the program that reads native CAD files. It is found without a restart. */
export function GetCadmpeg({ url, version, folder, onRetry }: Props) {
  return (
    <div className="wb-convert-result">
      <h3>One more program is needed</h3>
      <p>Native CAD files are read by cadmpeg, a free separate program.</p>
      <ol>
        <li><a href={url} target="_blank" rel="noreferrer">{`Download cadmpeg ${version}`}</a></li>
        <li><span>Unpack it into this folder:</span><CommandChip command={folder ?? ""} title="Copy" /></li>
      </ol>
      <button type="button" className="wb-button" onClick={onRetry}>Try again</button>
      <p>Without it, save the part as STEP in your CAD program.</p>
    </div>
  );
}
