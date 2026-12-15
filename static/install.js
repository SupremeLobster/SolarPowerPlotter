// The browser decides when to offer installation.
if (window.isSecureContext && "serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch((error) => {
    console.warn("Solarview service worker unavailable", error);
  });

  const standalone =
    matchMedia("(display-mode: standalone)").matches ||
    /** @type {Navigator & {standalone?: boolean}} */ (navigator).standalone;
  if (!standalone) {
    const install = /** @type {HTMLButtonElement} */ (
      document.querySelector("#install")
    );
    const instructions = /** @type {HTMLElement} */ (
      document.querySelector("#ios-install")
    );
    const ios =
      /iPhone|iPad|iPod/.test(navigator.userAgent) ||
      (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    instructions.hidden = !ios;

    /** Save the browser prompt for an explicit click on Install. */
    window.addEventListener("beforeinstallprompt", (event) => {
      event.preventDefault();
      instructions.hidden = true;
      install.hidden = false;
      /** Consume the one-use install prompt. */
      install.onclick = () => {
        install.hidden = true;
        install.onclick = null;
        /** @type {Event & {prompt: () => Promise<unknown>}} */ (
          event
        ).prompt();
      };
    });
    /** Remove the offer after installation from any browser control. */
    window.addEventListener("appinstalled", () => {
      install.hidden = true;
      install.onclick = null;
    });
  }
}
