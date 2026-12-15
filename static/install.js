// The browser decides when to offer installation.
if (window.isSecureContext && "serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch((error) => {
    console.warn("Solarview service worker unavailable", error);
  });

  const standalone =
    matchMedia("(display-mode: standalone)").matches || navigator.standalone;
  if (!standalone) {
    const install = document.querySelector("#install");
    const ios =
      /iPhone|iPad|iPod/.test(navigator.userAgent) ||
      (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    document.querySelector("#ios-install").hidden = !ios;

    window.addEventListener("beforeinstallprompt", (event) => {
      event.preventDefault();
      document.querySelector("#ios-install").hidden = true;
      install.hidden = false;
      install.onclick = () => {
        install.hidden = true;
        install.onclick = null;
        event.prompt();
      };
    });
    window.addEventListener("appinstalled", () => {
      install.hidden = true;
      install.onclick = null;
    });
  }
}
