const SETUP_URL = "https://github.com/armpro24-blip/cad-cae-copilot/blob/main/INSTALL.md";

/** Where to go when no agent is connected yet; the workbench cannot do it itself. */
export function ConnectAgentLink() {
  return <a className="wb-link" href={SETUP_URL} target="_blank" rel="noreferrer">How to connect an agent</a>;
}
