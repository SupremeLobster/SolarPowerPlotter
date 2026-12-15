/** Strings from the same catalog used for the server-rendered page.
 * @type {Record<string, string>}
 */
export const t = JSON.parse(
  document.getElementById("translations")?.textContent || "{}",
);

const language = /** @type {HTMLSelectElement} */ (
  document.querySelector("#language")
);
/** Keep the preference on this HTTPS host and reload all translated content together. */
language.onchange = () => {
  document.cookie = `__Host-solarview-language=${language.value}; Path=/; Max-Age=31536000; SameSite=Lax; Secure`;
  location.reload();
};
