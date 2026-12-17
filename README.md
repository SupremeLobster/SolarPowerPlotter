# Solarview 3.0.0

Solarview 3.0.0 requires a valid QNAP QTS session for every dashboard, chart, API and CSV request. All authenticated NAS users see the same read-only readings. The collector signs in to the inverter separately, even when nobody is viewing Solarview. Use a read-only inverter account and HTTPS if supported.

## Runtime

Solarview runs FastAPI on Uvicorn with one worker. Start the server with `python SolarPowerPlotterWeb.py` after setting the environment variables in the Compose example. A single process keeps one inverter polling loop and one SQLite writer. Multiple Uvicorn workers would each poll the same inverter.

The collector and QTS session checks use independent asynchronous HTTP clients. Each can wait for a device without blocking other requests. SQLite operations run in worker threads. The browser opens one authenticated Server-Sent Events (SSE) connection to `/api/live` for a rolling range or today. Completed dates and CSV downloads use `/api/history`. The collector starts with the FastAPI lifespan and stops before the database closes.

### Live updates

The collector continues to query the inverter every five seconds when available. It wakes connected dashboards after committing a reading. Each stream begins with a fresh snapshot, followed by changed points, timestamps to remove and updated summary fields. The browser reconnects on transient interruptions and closes the stream when hidden, signed out or switching ranges.

QTS access is checked when the stream opens and every 15 seconds thereafter, even when the inverter is offline. After 30 seconds without a frame, the dashboard switches to saved readings and checks the session. Completed dates keep their separate QTS check. Energy estimates still refresh about once a minute.

The reverse proxy must forward `text/event-stream` responses promptly. Disable response buffering and caching for `/api/live` and allow an idle timeout of at least 30 seconds. To verify the proxy, open the browser network panel and check that one live request stays open and receives successive events.

## Energy generated

The day, month and year cards follow the date selected in the chart, defaulting to today in Europe/Madrid. Expand a month to see daily kWh and select a day to inspect its power curve. Current periods run through the latest update. Older periods can be partial because only the last five calendar years are retained.

The inverter supplies instantaneous watts. Solarview estimates kWh by integrating consecutive readings up to 15 seconds apart, splitting intervals at local midnight. Coverage measures the fraction of elapsed time covered by those intervals, including observed zero power. A dash means there are no usable intervals. Gaps can lead to underestimates.

The authenticated `/api/energy` endpoint returns totals keyed by calendar day, month and year. The dashboard refreshes these estimates about once a minute while visible. Completed days are cached in the SQLite `daily_energy` table. Expired summaries are pruned alongside readings. The first request after upgrading may take longer while the cache fills. Previously expired readings cannot be restored by increasing the limit.

Open **Savings and CO₂e settings** to adjust the estimates. Solarview applies both rates to all generation, including exports, across the selected period. Custom rates stay in the browser. Clear a field to hide that estimate or choose **Restore defaults** to reset both.

- **€0.086/kWh** is the rounded effective saving from [Girona City Council’s solar example](https://web.girona.cat/oficinaperlasostenibilitat/energia-fotovoltaica). It estimates €300 saved on 3,500 kWh generated, with 40% used directly and 60% exported for compensation. Your contract and usage may differ.
- **258 g CO₂e/kWh** uses the [Catalan climate office’s 2025 general grid factor](https://canviclimatic.gencat.cat/ca/detalls/Article/Factor-de-emision-de-la-energia-electrica). This accounting factor excludes certified renewable electricity and serves as a proxy for avoided emissions. Actual displaced emissions vary by hour.

Daily averages use recorded days in the selected month. The year selector controls the best day, monthly average and heatmap. Averages include partial periods and measured zeros. The dashboard compares the selected month with both the previous month and the same month a year earlier. Expand any month in the breakdown to see its year-over-year change and both kWh totals. For the current month, comparisons use matching elapsed whole days in both months and require data on each day. Earlier months compare recorded calendar totals. A zero baseline yields no percentage. Select a colored day to inspect its chart.

The heatmap uses one continuous orange scale across all retained years. The darkest shade starts at the nearest-rank 95th percentile of past days with at least 95% coverage. With fewer than 20 qualifying days this equals the maximum. If the percentile is zero, the scale uses the highest qualifying value, falling back to the highest observed value when no qualifying day has produced energy. Today and partial days remain visible. Measured zeros are gray and missing days are outlined.

The browser applies a gamma of 0.8 to the capped production ratio before mixing colors in OKLCH. The legend shows the current upper bound. Individual day labels retain their measured kWh even above that bound.

## Analytics

Open **Analytics** to compare daily power curves. Choose a starting date and the previous day, the same date last year (28 February for leap day), a custom date or the historical average for that calendar month. Tap, hover or use the arrow keys to inspect each chart.

The QTS-protected `/api/compare` endpoint returns two series of 96 quarter-hour averages in watts. Each series follows Madrid wall time. Missing intervals stay blank and the repeated autumn hour averages both occurrences. The monthly reference weights each observed day equally for each interval, excluding today and the selected date. SQLite groups one day at a time on demand. The server keeps at most 192 completed profiles in memory.

Rolling totals include today and show the number of observed days in each window. Grouped bars show monthly kWh with a dashed average across observed years. Annual curves accumulate recorded monthly totals and leave missing months blank. The annual change compares only matching past dates with observations in both years, skipping leap day. Partial readings can affect all these figures. An absent or zero baseline has no percentage.

Run `node --test test_*.mjs` to check the client calculations and cache limits.

## Code map

`SolarPowerPlotterWeb.py` starts the app, connects its components and applies the authentication middleware. The backend modules live in `solarview/`.

| File | Responsibility |
| --- | --- |
| `live.py` | Notify connected dashboards, stream chart changes and revalidate QTS sessions |
| `inverter.py` | Poll the inverter, parse power readings and retry after outages |
| `storage.py` | Manage SQLite, import legacy readings and enforce retention |
| `routes.py` | Validate request parameters and serve the read-only API |
| `energy.py` | Integrate watts over time and determine local day boundaries |
| `reports.py` | Summarize readings, cache charts and stream CSV exports |
| `qts.py` | Verify NAS sessions and handle login and logout |
| `devices.py` | Share HTTP client settings, deadlines and response size limits |
| `i18n.py` | Load translation catalogs and choose the display language |

The HTML pages live in `templates/`. In `static/`, `dashboard.js` handles refreshes and controls, `chart.js` draws the chart and handles pointer and keyboard input, and `install.js` manages installation prompts. The login page uses `login.js`.

### Appearance

Choose **System**, **Light** or **Dark** in the dashboard header. System follows device theme changes while the app is running and when it resumes. Solarview remembers the choice on this device. Existing light or dark preferences remain in effect until you select System.

### Display languages

Use the globe menu on the dashboard or Solarview’s sign-in and logout messages to choose Català or English. Solarview initially follows the browser's preferred supported language and falls back to English. A secure, host-only cookie remembers an explicit choice for one year. QTS controls the language inside its login frame, and the browser controls the native date picker.

To add a language, copy `static/locales/en.json` to a new file named with its lowercase primary language code, such as `fr.json`. Translate the values, set `name` to the language's own name and `locale` to a matching regional tag, and preserve `{time}`. Keep the CSV heading to two comma-separated columns. Restart the app after updating the files, rebuilding the image for Docker. The selector discovers catalogs automatically. Run `python -m unittest` to check catalog completeness.


## Configure QTS authentication

1. Serve Solarview at an HTTPS origin such as `https://solar.example.com` through a reverse proxy to the container's port 5000. Use a trusted certificate. Keep the container port private and disable proxy caching.
2. On the same hostname, route HTTPS port 9443 to QTS system administration. Set `QNAP_URL` to `https://solar.example.com:9443` in the local Compose file. Replace the example hostname in both places. Preserve cookies, including the root-scoped `NAS_SID`. Do not log cookie headers or authentication request bodies.
3. In [QTS system administration settings](https://docs.qnap.com/operating-system/qts/5.2.x/en-us/configuring-system-administration-settings-F6C72493.html), add the exact Solarview origin to the iframe **Allowed Websites** list. Leave protection enabled for other websites. If the frame is blocked, use **Open QTS in another tab**, sign in, and return to Solarview.
4. The container must reach the QTS origin over HTTPS. If the public hostname cannot be reached internally, set `QNAP_API_URL` to a separate trusted HTTPS origin for QTS. Set `QNAP_CA_CERT` to the mounted path of a CA bundle if needed. The API endpoint must work without redirects.

Solarview uses the [Koffan-qts login pattern](https://github.com/SupremeLobster/Koffan-qts/tree/qnap-qts-auth). The NAS handles passwords and MFA. Solarview posts the browser's session ID to QTS at `/cgi-bin/authLogin.cgi` for verification. A missing, invalid or unverifiable session cannot access readings. The QTS cookie must be available to both ports. Only run trusted applications on this hostname. Exposing QTS also exposes NAS administration, so limit network access to trusted devices or a VPN.

Use **Log out** in the dashboard header to end the shared QTS session. Solarview verifies revocation before confirming logout. A remembered QTS account may sign in automatically when you explicitly choose **Sign in with QTS** again. Active charts recheck on each refresh and historical views check every 15 seconds. Previously downloaded files remain on the device.

### Verify on the NAS

Open a private browser window. Before login, the dashboard should open the QTS sign-in screen and `/api/history` should return 401. Sign in, verify the chart loads and reload without a second prompt. Sign out in QTS and confirm the dashboard returns to login and downloads are denied.

## Run with Docker Compose

Copy `compose.example.yaml` to `compose.yaml`, set its permissions with `chmod 600 compose.yaml`, and set the QTS origin and enter the inverter URL, username and password in the copy. Keep this file private and out of shared repositories. Anyone with access to the file or container environment can read the password. No separate environment or password file is required.

After the image is published, run `docker compose up -d --pull always` and open the HTTPS dashboard address configured above. To rotate the password, change it on the inverter, update `INVERTER_PASSWORD` in the Compose file, and run `docker compose up -d` again.

The app runs as UID 10001 and needs write access to the data volume. The web service stores a rolling five years of readings in the `solar-data` volume. On first startup it imports eligible readings from an existing `data.pkl` in that volume. Only use trusted volumes. The original pickle file remains unchanged. Back up the volume before upgrading. Running `docker compose down -v` deletes the history.

## Build and update

Use Python 3.14 and Pipenv to refresh dependencies. Run `pipenv lock --clear` and `pipenv requirements --hash > requirements.txt` together. Review the changes, run `pipenv sync --dev` and `pipenv run python -m unittest -v`, then build locally. Pillow is used only by the icon tests and stays out of the runtime image.

```bash
docker build --pull --no-cache -t solar-local:check .
trivy image --scanners vuln,secret solar-local:check
```

The x86-64 build script builds and pushes directly to Docker Hub. Keep the version in the build script, deploy script and Compose file in sync. Rebuild and redeploy for new OS and Python fixes.

## Install Solarview on a phone or desktop

Serve the app at the root of a dedicated HTTPS hostname with a certificate trusted by your devices. On a NAS, a reverse proxy can forward that hostname to the container's HTTP port 5000 on the private network. Keep the dashboard private. Installation does not require public internet access. Plain HTTP on a LAN IP address does not support the service worker. For testing, use two HTTPS origins on the same hostname with different ports.

- In Chrome or Edge, open the HTTPS dashboard and choose **Install Solarview** below the chart when offered, or use the browser's install menu.
- On iPhone or iPad, open the HTTPS dashboard in Safari, choose **Share → Add to Home Screen**, enable **Open as Web App** if offered, and tap **Add**.

### Offline use

Open the dashboard online once over HTTPS to save its interface and readings in that browser profile. Solarview keeps the latest energy summary, one sampled chart per viewed rolling range and up to seven recently viewed calendar days and seven daily comparisons. Unvisited ranges, CSV exports and language changes require a connection. Browser storage can be evicted or cleared. Run `node --test test_offline.mjs` with Node 22.12+ to check snapshot retention.

Anyone with access to that browser profile can see saved generation data while disconnected, even after the NAS session expires. Use a trusted device. The service worker only falls back to the saved dashboard when navigation fails. Login, QTS responses, live streams and exports are never served from the cache.

Solarview checks QTS when connectivity returns and retries every 15 seconds while the offline dashboard is visible. A rejected session clears saved readings and opens login. A connection failure keeps the app in offline mode. Logging out clears readings locally right away. If disconnected, reconnect and retry logout to revoke the NAS session.
