const message = /** @type {HTMLElement} */ (
  document.querySelector('[role="status"]')
);
const help = /** @type {HTMLElement} */ (document.querySelector("main"));
const action = document.querySelector("button");

/** Reveal recovery instructions and announce the error. @param {string} text */
function problem(text) {
  message.textContent = text;
  help.hidden = false;
}

if (action) {
  /** Submit the server-provided session action once, allowing retries after failure. */
  action.onclick = async () => {
    action.disabled = true;
    const name = action.dataset.action;
    if (name !== "logout" && name !== "resume") {
      problem("Unknown action. Reload to try again.");
      return;
    }
    try {
      const result = await fetch("/auth/qts/" + name, {
        method: "POST",
        headers: { "X-Solarview-Action": name },
        redirect: "error",
        signal: AbortSignal.timeout(20000),
      });
      if (!result.ok) throw Error();
      location.replace("/login");
    } catch {
      problem("Unable to reach QTS. Please retry.");
      action.disabled = false;
    }
  };
} else {
  const frame = /** @type {HTMLIFrameElement} */ (
    document.querySelector("iframe")
  );
  const qts = new URL(
    /** @type {HTMLAnchorElement} */ (document.querySelector("a")).href,
  );
  if (
    location.hostname !== qts.hostname ||
    location.protocol !== qts.protocol ||
    location.origin === qts.origin
  ) {
    problem(
      "Open Solarview on HTTPS using the same hostname as QTS on a different port.",
    );
  } else {
    /** @type {number | undefined} */
    let timer;
    let checking = false;
    let failed = false;
    /** Keep recovery instructions visible if the embedded login fails. */
    frame.onerror = () => {
      failed = true;
      problem("The QTS sign-in page could not load.");
    };
    frame.src = qts.href;
    frame.hidden = false;
    const deadline = Date.now() + 15 * 60 * 1000;
    /** Poll for a verified session while visible, stopping after the login deadline. */
    async function check() {
      if (checking || document.hidden) return;
      clearTimeout(timer);
      if (Date.now() > deadline) {
        problem("Login timed out. Reload to try again.");
        return;
      }
      checking = true;
      try {
        const result = await fetch("/auth/qts/status", {
          cache: "no-store",
          redirect: "error",
          signal: AbortSignal.timeout(8000),
        });
        if (result.ok && (await result.json()).authenticated === true) {
          location.replace("/");
          return;
        }
        if (result.status !== 401) problem("QTS unavailable. Retrying…");
        else if (!failed) help.hidden = true;
      } catch {
        problem("Could not check the QTS session. Retrying…");
      }
      checking = false;
      timer = setTimeout(check, 3000);
    }
    window.addEventListener("focus", check);
    document.addEventListener("visibilitychange", check);
    check();
  }
}
