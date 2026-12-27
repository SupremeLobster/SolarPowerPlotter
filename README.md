# Solarview 3.0.0

Solarview requires a local session established through OpenID Connect for every dashboard, chart, API and CSV request. All authorized users see the same read-only readings. The collector signs in to the inverter separately, even when nobody is viewing Solarview. Use a read-only inverter account and HTTPS if supported.

## Runtime

Solarview runs FastAPI on Uvicorn with one worker. Start the server with `python SolarPowerPlotterWeb.py` after setting the environment variables in the Compose example. A single process keeps one inverter polling loop and one SQLite writer. Multiple Uvicorn workers would each poll the same inverter.

The collector and OIDC sign-in flow use independent asynchronous HTTP clients. Each can wait for a device without blocking other requests. SQLite operations run in worker threads. The browser opens one authenticated Server-Sent Events (SSE) connection to `/api/live` for a rolling range or today. Completed dates and CSV downloads use `/api/history`. The collector starts with the FastAPI lifespan and stops before the database closes.

### Live updates

The collector continues to query the inverter every five seconds when available. It wakes connected dashboards after committing a reading. Each stream begins with a fresh snapshot, followed by changed points, timestamps to remove and updated summary fields. The browser reconnects on transient interruptions and closes the stream when hidden, signed out or switching ranges.

The live stream checks the local Solarview session before each update and at least every 15 seconds when idle. A back-channel revocation wakes connected streams immediately. After 30 seconds without a frame, the dashboard switches to saved readings and checks the session. Completed dates keep their separate local session check. Energy estimates still refresh about once a minute.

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

The OIDC-protected `/api/compare` endpoint returns two series of 96 quarter-hour averages in watts. Each series follows Madrid wall time. Missing intervals stay blank and the repeated autumn hour averages both occurrences. The monthly reference weights each observed day equally for each interval, excluding today and the selected date. SQLite groups one day at a time on demand. The server keeps at most 192 completed profiles in memory.

Rolling totals include today and show the number of observed days in each window. Grouped bars show monthly kWh with a dashed average across observed years. Annual curves accumulate recorded monthly totals and leave missing months blank. The annual change compares only matching past dates with observations in both years, skipping leap day. Partial readings can affect all these figures. An absent or zero baseline has no percentage.

Run `node --test test_*.mjs` to check the client calculations and cache limits.

## Code map

`SolarPowerPlotterWeb.py` starts the app, connects its components and applies the authentication middleware. The backend modules live in `solarview/`.

| File | Responsibility |
| --- | --- |
| `live.py` | Notify connected dashboards, stream chart changes and check local session expiry |
| `inverter.py` | Poll the inverter, parse power readings and retry after outages |
| `storage.py` | Manage SQLite, import legacy readings and enforce retention |
| `routes.py` | Validate request parameters and serve the read-only API |
| `energy.py` | Integrate watts over time and determine local day boundaries |
| `reports.py` | Summarize readings, cache charts and stream CSV exports |
| `oidc.py` | Verify OIDC sign-in and manage local sessions |
| `backchannel.py` | Parse and validate signed logout notifications |
| `devices.py` | Share HTTP client settings, deadlines and response size limits |
| `i18n.py` | Load translation catalogs and choose the display language |

The HTML pages live in `templates/`. In `static/`, `dashboard.js` handles refreshes and controls, `chart.js` draws the chart and handles pointer and keyboard input, and `install.js` manages installation prompts. The login page uses `login.js`.

### Appearance

Choose **System**, **Light** or **Dark** in the dashboard header. System follows device theme changes while the app is running and when it resumes. Solarview remembers the choice on this device. Existing light or dark preferences remain in effect until you select System.

### Display languages

Use the globe menu on the dashboard or Solarview’s sign-in and logout messages to choose Català or English. Solarview initially follows the browser's preferred supported language and falls back to English. A secure, host-only cookie remembers an explicit choice for one year. The identity provider controls the language of its sign-in page, and the browser controls the native date picker.

To add a language, copy `static/locales/en.json` to a new file named with its lowercase primary language code, such as `fr.json`. Translate the values, set `name` to the language's own name and `locale` to a matching regional tag, and preserve `{time}`. Keep the CSV heading to two comma-separated columns. Restart the app after updating the files, rebuilding the image for Docker. The selector discovers catalogs automatically. Run `python -m unittest` to check catalog completeness.


## Configure OpenID Connect

Solarview requires a confidential OIDC client. It works with qts-oidc and other providers that support discovery, RS256 ID tokens, UserInfo, S256 PKCE and HTTP Basic client authentication. The inverter collector still uses its own credentials.

1. Serve Solarview at its own HTTPS origin through a reverse proxy to port 5000. Keep the container port private. Disable proxy caching and exclude callback query strings, cookies and authentication headers from logs.
2. In the provider, add a confidential web application with ID `solarview`, launcher URL `https://solar.example.com/`, and exact callback `https://solar.example.com/auth/oidc/callback`. Replace the hostname with your public Solarview host. Allow the authorization code grant, query response mode, `openid profile` and only the users who should see the dashboard. All allowed users see the same readings.
3. Leave refresh tokens disabled. Solarview requests only `openid profile`. Existing deployments can remove `OIDC_REFRESH` and the provider's `offline_access` permission. Offline viewing uses the browser cache.
4. Set `OIDC_ISSUER` exactly as advertised in discovery and `OIDC_BASE_URL` to the public Solarview HTTPS origin. The server must reach the discovery document, token endpoint, JWKS and UserInfo over trusted HTTPS. If needed, mount a CA bundle and set `OIDC_CA_CERT` to its container path. The browser must reach the authorization endpoint.
5. Supply the generated client secret through `OIDC_CLIENT_SECRET`. Alternatively remove that entry from Compose, mount a read-only secret file readable by UID 10001, and set `OIDC_CLIENT_SECRET_FILE` to its container path.

The [authorization code flow](https://openid.net/specs/openid-connect-core-1_0.html#CodeFlowAuth) uses [PKCE](https://www.rfc-editor.org/rfc/rfc9700.html#section-2.1.1), single-use state, a nonce and a fixed callback. Solarview verifies the ID token and checks that UserInfo returns the same subject during sign-in. It then discards the provider tokens. Only an opaque handle is sent to the browser as a secure, HTTP-only host cookie.

Solarview stores the verified subject, the optional provider session ID and a fixed 12-hour deadline in memory. Requests, downloads, live streams and online reconnection check this local session. Provider token expiry and provider outages leave existing sessions active. New sign-ins require the provider. Restart Solarview to invalidate all sessions immediately.

Sign-in attempts expire after five minutes. The session and sign-in stores each hold up to 256 entries. **Log out** ends this browser's Solarview session and clears saved readings. The provider and other applications remain signed in, so signing in again may skip the password prompt.

### Back-channel logout

Register `https://solar.example.com/auth/oidc/backchannel-logout` with your own hostname in the provider's **Back-channel logout URI** field. In qts-oidc file mode the setting is `backchannel`. Keep the sign-in callback unchanged. Enable session-specific logout so the provider supplies `sid` in ID tokens. Sign in again after registering. The provider must be able to POST directly over trusted HTTPS without a browser login challenge or redirects. Keep request bodies out of logs.

Solarview implements [OpenID Connect Back-Channel Logout 1.0](https://openid.net/specs/openid-connect-backchannel-1_0.html). The endpoint authenticates the signed logout token independently of cookies. A session ID revokes matching sessions only. If the provider sends both session ID and subject, both must match. A subject alone revokes all Solarview sessions for that identity. Duplicate deliveries are acknowledged without applying the logout again. The replay cache holds up to 1,024 IDs for at most five minutes.

Provider logout and revocation take effect when the signed notification arrives. **Provider policy matters.** qts-oidc can also send this event when a NAS binding times out. The standard event has no required reason field. To preserve Solarview sessions across natural expiry, configure or modify the provider to send logout events only for the intended revocations. Offline browsers retain cached readings until they reconnect and discover the revocation.

### Migration from direct QTS

Remove `QNAP_URL`, `QNAP_API_URL` and `QNAP_CA_CERT` from the Solarview container. The old port 9443 proxy and iframe permission are no longer needed by Solarview. Keep the existing data volume and inverter credentials. Install the updated image and reload the app online before testing offline access.

Open a private window. Before login, the dashboard should show the sign-in link and `/api/history` should return 401. Sign in, verify live readings and reload. With back-channel logout registered, end the device session at qts-oidc. Verify that Solarview returns to sign-in and refuses downloads while a different device session stays active.

## Run with Docker Compose

Copy `compose.example.yaml` to `compose.yaml`, set its permissions with `chmod 600 compose.yaml`, and enter the issuer, application origin, client ID and inverter settings. Supply `OIDC_CLIENT_SECRET` as a Compose variable in the environment or a private `.env` file next to Compose. In Container Station, supply the variable through the deployment settings or replace the placeholder in the private copy. Keep credentials and local files out of source control.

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

Serve the app at the root of a dedicated HTTPS hostname with a certificate trusted by your devices. On a NAS, a reverse proxy can forward that hostname to the container's HTTP port 5000 on the private network. Keep the dashboard private. Installation does not require public internet access. Plain HTTP on a LAN IP address does not support the service worker.

- In Chrome or Edge, open the HTTPS dashboard and choose **Install Solarview** below the chart when offered, or use the browser's install menu.
- On iPhone or iPad, open the HTTPS dashboard in Safari, choose **Share → Add to Home Screen**, enable **Open as Web App** if offered, and tap **Add**.

### Offline use

Open the dashboard online once over HTTPS to save its interface and readings in that browser profile. Solarview keeps the latest energy summary, one sampled chart per viewed rolling range and up to seven recently viewed calendar days and seven daily comparisons. Unvisited ranges, CSV exports and language changes require a connection. Browser storage can be evicted or cleared. Run `node --test test_offline.mjs` with Node 22.12+ to check snapshot retention.

Anyone with access to that browser profile can see saved generation data while disconnected, even after the local session expires. Use a trusted device. The service worker only falls back to the saved dashboard when navigation fails. Login, OIDC responses, live streams and exports are never served from the cache.

Solarview checks the local session when connectivity returns and retries every 15 seconds while the offline dashboard is visible. A rejected session clears saved readings and opens login. A connection failure keeps the app in offline mode. Logging out clears readings locally right away. If disconnected, reconnect and retry logout to end the Solarview session.
