import { useEffect, useState } from "react";

/** A page over the workbench that opens at an address such as #convert, so a link can lead straight to it. */
export function usePage(address: string, onClosed: () => void) {
  const [open, setOpen] = useState(window.location.hash === address);

  useEffect(() => {
    const follow = () => setOpen(window.location.hash === address);
    window.addEventListener("hashchange", follow);
    window.addEventListener("popstate", follow);
    return () => {
      window.removeEventListener("hashchange", follow);
      window.removeEventListener("popstate", follow);
    };
  }, [address]);

  function close() {
    window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search);
    setOpen(false);
    onClosed();
  }

  return { open, close };
}
