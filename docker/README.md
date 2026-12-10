# Docker installation

Install Docker with the Compose plugin. Docker Desktop users can follow the [Windows](../windows/README.md) or [macOS](../mac/README.md) instructions.

From the repository root, set the Docker host’s LAN IP and run the installer:

```sh
export DARNAHI_LAN_IP=192.168.1.50 # Replace with the host's network address.
./docker/install.sh
```

On Linux the script detects the default network address when `DARNAHI_LAN_IP` is unset. It builds the app, asks for an ADMIN password, starts Ollama, downloads both models, and starts Darnahi. Open **http://localhost:3001**.

If Docker installed through Snap cannot read a checkout on removable media, move the checkout to your home directory before running the installer.

To run the same steps manually:

```sh
cd docker
docker compose build darnahi
docker compose run --rm --no-deps darnahi --init-only
docker compose up -d
docker compose logs -f darnahi models
```

Only Darnahi’s web port `3001` is published. The `darnahi-data` volume holds the generated session key, database, records, and ClamAV definitions. The `ollama-models` volume holds the model downloads. `docker compose down` stops the stack and keeps those volumes.

Refresh malware definitions or run the synthetic harnesses after the stack starts:

```sh
docker compose exec darnahi freshclam --config-file=/app/docker/freshclam.conf --datadir=/data/clamav
docker compose exec darnahi python harnesses/medgemma2_check.py
docker compose exec darnahi python harnesses/live_ollama_check.py
```

A first-time ClamAV download can take several minutes. If the download fails, the app still starts and uploads report that the scanner is unavailable. Use the refresh command to retry. The bundled Ollama service runs in a Linux container. The native macOS installer uses Ollama on the host and can use Apple Silicon acceleration. [Ollama GPU support](https://docs.ollama.com/gpu)
