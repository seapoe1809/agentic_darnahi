# macOS installation

Install [Homebrew](https://brew.sh/) and open Terminal in the repository directory. Run:

```sh
./mac/install.sh
```

The script installs Python 3.12 if needed and starts the common installer. Accept the prompt to install missing system tools and Ollama, then choose the **ADMIN** password. The installer pulls MedGemma 2 and EmbeddingGemma 2 and starts Darnahi on **http://localhost:3001**.

**Intel Macs:** use Docker. Homebrew no longer has ready-made ClamAV packages for Intel, so the script would build it from source, which can take hours.

For the Docker alternative, install [Docker Desktop for Mac](https://docs.docker.com/desktop/setup/install/mac-install/), set `DARNAHI_LAN_IP` to your Mac’s LAN address, and follow the [manual Compose steps](../docker/README.md).
