/** Bind the history picker to the date limits supplied by the server.
 * @param {() => void} onSelect Reload history after a day is chosen.
 */
export function createCalendar(onSelect) {
  const trigger = /** @type {HTMLButtonElement} */ (
    document.querySelector(".calendar")
  );
  const dialog = /** @type {HTMLDialogElement} */ (
    document.querySelector("#date-picker")
  );
  const grid = /** @type {HTMLElement} */ (dialog.querySelector("#days"));
  const heading = /** @type {HTMLElement} */ (dialog.querySelector("#month"));
  const previous = /** @type {HTMLButtonElement} */ (
    dialog.querySelector("#previous-month")
  );
  const next = /** @type {HTMLButtonElement} */ (
    dialog.querySelector("#next-month")
  );
  // Treat Madrid date strings as calendar labels without shifting them to the viewer's zone.
  const monthLabel = new Intl.DateTimeFormat("en-GB", {
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  });
  const dayLabel = new Intl.DateTimeFormat("en-GB", {
    dateStyle: "full",
    timeZone: "UTC",
  });
  let first = "",
    today = "",
    value = "",
    cursor = "";

  /** Commit an available date and return focus to the calendar button. @param {string} iso */
  function choose(iso) {
    if (iso < first || iso > today) return;
    value = iso;
    trigger.classList.add("active");
    trigger.title = dayLabel.format(new Date(value));
    dialog.close();
    onSelect();
  }

  /** Render the month containing the focused date. @param {string} iso */
  function render(iso) {
    cursor = iso < first ? first : iso > today ? today : iso;
    const date = new Date(cursor);
    const month = cursor.slice(0, 7);
    heading.textContent = monthLabel.format(date);
    previous.disabled = month === first.slice(0, 7);
    next.disabled = month === today.slice(0, 7);
    grid.replaceChildren();
    date.setUTCDate(1);
    const offset = (date.getUTCDay() + 6) % 7;
    for (let i = 0; i < offset; i++)
      grid.append(document.createElement("span"));
    do {
      const key = date.toISOString().slice(0, 10);
      const button = document.createElement("button");
      button.textContent = String(date.getUTCDate());
      button.disabled = key < first || key > today;
      button.tabIndex = key === cursor ? 0 : -1;
      button.setAttribute("aria-label", dayLabel.format(date));
      button.setAttribute("aria-pressed", String(key === value));
      if (key === today) button.setAttribute("aria-current", "date");
      button.onclick = () => choose(key);
      grid.append(button);
      date.setUTCDate(date.getUTCDate() + 1);
    } while (date.getUTCDate() !== 1);
    const target = grid.querySelector('button[tabindex="0"]');
    if (target instanceof HTMLButtonElement) target.focus();
  }

  /** Keep the day number when possible, clamping to the last day of shorter months.
   * @param {number} delta Months to move.
   */
  function moveMonth(delta) {
    const date = new Date(cursor);
    const day = date.getUTCDate();
    date.setUTCMonth(date.getUTCMonth() + delta + 1, 0);
    date.setUTCDate(Math.min(day, date.getUTCDate()));
    render(date.toISOString().slice(0, 10));
  }

  trigger.onclick = () => {
    dialog.showModal();
    render(value || today);
  };
  previous.onclick = () => moveMonth(-1);
  next.onclick = () => moveMonth(1);
  dialog
    .querySelector("#today")
    ?.addEventListener("click", () => choose(today));
  dialog
    .querySelector("#cancel-date")
    ?.addEventListener("click", () => dialog.close());
  /** Dismiss backdrop clicks without treating gaps between dates as selections. */
  dialog.onclick = (event) => {
    if (event.target !== dialog) return;
    const { left, right, top, bottom } = dialog.getBoundingClientRect();
    if (
      event.clientX < left ||
      event.clientX > right ||
      event.clientY < top ||
      event.clientY > bottom
    )
      dialog.close();
  };
  /** Move by day, week or month without committing a selection. */
  grid.onkeydown = (event) => {
    const delta = new Map([
      ["ArrowLeft", -1],
      ["ArrowRight", 1],
      ["ArrowUp", -7],
      ["ArrowDown", 7],
    ]).get(event.key);
    if (delta !== undefined) {
      const date = new Date(cursor);
      date.setUTCDate(date.getUTCDate() + delta);
      render(date.toISOString().slice(0, 10));
    } else if (event.key === "PageUp" || event.key === "PageDown") {
      moveMonth(event.key === "PageUp" ? -1 : 1);
    } else return;
    event.preventDefault();
  };

  return {
    /** Current calendar date, or an empty string for a rolling range. */
    get value() {
      return value;
    },
    /** Restore rolling-range mode. */
    clear() {
      value = "";
      trigger.title = "Browse a day";
      trigger.classList.remove("active");
    },
    /** Enable dates within the server's inclusive history window.
     * @param {string} earliest First retained date.
     * @param {string} latest Today's date in Madrid.
     */
    setBounds(earliest, latest) {
      if (first === earliest && today === latest) return;
      first = earliest;
      today = latest;
      trigger.disabled = false;
      if (dialog.open) render(cursor);
    },
  };
}
