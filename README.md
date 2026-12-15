# Solarview

The dashboard is read-only and has no visitor login. Anyone who can reach port 5000 can see and download readings. Keep that port on a trusted network. The collector signs in to the inverter separately. Use an inverter account with read-only access and an HTTPS status URL if the device supports them. HTTP Basic authentication sends credentials without encryption over HTTP.

## Run with Docker Compose

Copy `compose.example.yaml` to `compose.yaml`, set its permissions with `chmod 600 compose.yaml`, and enter the inverter URL, username and password in the copy. Keep this file private and out of shared repositories. Anyone with access to the file or container environment can read the password. No separate environment or password file is required.

After the image is published, run `docker compose up -d --pull always` and open [Solarview](http://localhost:5000). To rotate the password, change it on the inverter, update `INVERTER_PASSWORD` in the Compose file, and run `docker compose up -d` again.

The app runs as UID 10001 and needs write access to the data volume. The web service stores a rolling 365 days in the `solar-data` volume. On first startup it imports eligible readings from an existing `data.pkl` in that volume. Only use trusted volumes. The original pickle file remains unchanged. Back up the volume before upgrading. Running `docker compose down -v` deletes the history.

## Build and update

Use Python 3.14 and Pipenv to refresh dependencies. Run `pipenv lock --clear` and `pipenv requirements --hash > requirements.txt` together. Review the changes, run `pipenv sync` and `pipenv run python -m unittest -v`, then build locally.

```bash
docker build --pull --no-cache -t solar-local:check .
trivy image --scanners vuln,secret solar-local:check
```

The x86-64 build script builds and pushes directly to Docker Hub. Keep the version in the build script, deploy script and Compose file in sync. Rebuild and redeploy for new OS and Python fixes.

## Install Solarview on a phone or desktop

Serve the app at the root of a dedicated HTTPS hostname with a certificate trusted by your devices. On a NAS, a reverse proxy can forward that hostname to the container's HTTP port 5000 on the private network. Keep the dashboard private. Installation does not require public internet access. Plain HTTP on a LAN IP address does not support the service worker. For local testing, use `http://localhost:5000`.

- In Chrome or Edge, open the HTTPS dashboard and choose **Install Solarview** below the chart when offered, or use the browser's install menu.
- On iPhone or iPad, open the HTTPS dashboard in Safari, choose **Share → Add to Home Screen**, enable **Open as Web App** if offered, and tap **Add**.

After the first successful online visit, the dashboard interface can reopen offline. Readings and CSV downloads still require access to the server. Solarview retries automatically.
