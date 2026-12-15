const frame = document.querySelector("iframe");
const message = document.querySelector('[role="status"]');
const qts = new URL(document.querySelector("a").href);
const initial = message.textContent;

if (
  location.hostname !== qts.hostname ||
  location.protocol !== qts.protocol ||
  location.origin === qts.origin
) {
  message.textContent =
    "Open Solarview on HTTPS using the same hostname as QTS on a different port.";
} else {
  frame.src = qts.href;
  frame.hidden = false;
  let timer;
  let checking = false;
  const deadline = Date.now() + 15 * 60 * 1000;
  async function check() {
    if (checking || document.hidden) return;
    clearTimeout(timer);
    if (Date.now() > deadline) {
      message.textContent = "Login timed out. Reload to try again.";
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
      message.textContent =
        result.status === 401 ? initial : "QTS unavailable. Retrying…";
    } catch {
      message.textContent = "Could not check the QTS session. Retrying…";
    }
    checking = false;
    timer = setTimeout(check, 3000);
  }
  window.addEventListener("focus", check);
  document.addEventListener("visibilitychange", check);
  check();
}
