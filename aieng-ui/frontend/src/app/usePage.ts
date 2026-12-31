import { useEffect, useState } from "react";

/** A page over the workbench that opens at an address such as #convert, so a link can lead straight to it.
 *  `#compare=ID` opens it on something stored. */
export function usePage(address: string, onClosed: () => void) {
  const [hash, setHash] = useState(window.location.hash);
  const [name, id] = hash.split("=");

  useEffect(() => {
    const follow = () => setHash(window.location.hash);
    window.addEventListener("hashchange", follow);
    window.addEventListener("popstate", follow);
    return () => {
      window.removeEventListener("hashchange", follow);
      window.removeEventListener("popstate", follow);
    };
  }, []);

  function close() {
    window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search);
    setHash("");
    onClosed();
  }

  return { open: name === address, id, close };
}
