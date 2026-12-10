# Darnahi Agentic

<img src="https://github.com/seapoe1809/Health_server/blob/main/static/favicon.png" width =150, height=150>

Darnahi Agentic is a self-hosted health record workspace. Keep records and symptom notes, review your Chartit history, and ask Darnabot questions about your files and attachments through a local Ollama model. The Wellness tracker and specialty agents run inside the main app.

## Install and run

Choose an installation method. First-time setup asks you to choose a password for **ADMIN**. Use Settings to create separate accounts for other people.

| System | Start here |
| --- | --- |
| Linux, native | Run `python3 setupapp.py` from this repository. Use Python 3.10 or newer. |
| macOS, native | Install Homebrew, then run `./mac/install.sh`. See the [macOS instructions](mac/README.md). |
| Windows | Start Docker Desktop in Linux container mode, then run `./windows/install.ps1` in PowerShell. See the [Windows instructions](windows/README.md). |
| Docker | Run `./docker/install.sh` on Linux, or follow the [Docker instructions](docker/README.md) for manual setup. |

The native installer creates `.venv`, installs the Python requirements, prepares the local data directory, downloads the two Ollama models when needed, and starts Darnahi. On Debian and Ubuntu it offers to install missing Poppler, Tesseract, and ClamAV packages with APT. On macOS it uses Homebrew. On other Linux distributions, install those tools with your package manager before running setup. For a missing Linux Ollama installation, setup offers to run the official installer. A working internet connection is needed for the initial dependency, model, and malware-definition downloads.

Open **http://localhost:3001** and sign in as **ADMIN**. To connect another device on the same network, scan the QR on Sign in or Settings. Set `DARNAHI_LAN_IP` before launching if the computer has more than one network interface. Use `DARNAHI_BIND=127.0.0.1` for a host-only native installation.

Run the same installation command again to start the app after stopping it. The installer reuses the account database, downloaded models, and Python environment. On a native installation, press Ctrl+C to stop the foreground server.

## Ollama models

Native setup installs or starts Ollama and pulls the two models below. To manage Ollama yourself, download it, start the application or `ollama serve`, and run these commands. [Ollama downloads](https://ollama.com/download)

```sh
ollama pull medgemma2:latest
ollama pull embeddinggemma-2:latest
ollama list
```

- **MedGemma 2** handles questions, images, summaries, tags, SOAP drafts, and conversation compaction. [MedGemma 2](https://ollama.com/library/medgemma2)
- **EmbeddingGemma 2** builds the vector search index for uploaded records. [EmbeddingGemma 2](https://ollama.com/library/embeddinggemma-2)

The Compose stack downloads the same models into a persistent Ollama volume. Downloads total several gigabytes. Inference speed depends on the host’s hardware. For a native installation with a separately managed Ollama service, run `python3 setupapp.py --skip-models`. The app defaults to `127.0.0.1:11434`. Use `DARNAHI_OLLAMA_HOST` and `DARNAHI_OLLAMA_PORT` only for an Ollama service you control.

## Use the app

- **Records** stores uploads and analyzes them locally. **Analyze existing files** adds a summary, document date, type, and tags. Uploaded documents are scanned with ClamAV. Poppler extracts PDF text, and Tesseract reads text in images and scanned pages.
- **Share records** creates a ZIP encrypted with your chosen password. When you select PDFs, the archive includes a merged PDF with an index that links to each document. The public Gradio link expires after one completed download or 15 minutes. Send the password separately. If the relay is unavailable, download the encrypted ZIP on your device. [Gradio share links](https://www.gradio.app/guides/understanding-gradio-share-links)
- **Ask** accepts PDFs and pictures and keeps compact conversation memory in the local account session. Use **Clear conversation** to remove that session’s attachments and memory.
- **Log a symptom** drafts an editable SOAP note with a tentative assessment and plan for informational use.
- **Optional modules** includes the built-in Wellness tracker on every platform. Four separate legacy modules are bundled for native Linux installations with Docker. Their standalone interfaces bind to the Linux host’s loopback address.

## Data and verification

Native installs write private data to `data/`. Set `DARNAHI_DATA_DIR` to choose a different directory. Docker uses the named `darnahi-data` volume. Back up the records directory and the instance directory together. Setup generates the session key and creates the account database on the target machine.

If native setup created a private ClamAV database, refresh its definitions with `freshclam --config-file data/clamav/freshclam.conf --datadir data/clamav`. If setup found an existing system database, continue using the operating system’s ClamAV updater.

To run the bundled synthetic MedGemma 2 and end-to-end Ollama harnesses before launch, use:

```sh
python3 setupapp.py --verify
```

On macOS, use `./mac/install.sh --verify`. The harnesses cover chat, document tagging, embeddings, record-backed answers, Chartit context, SOAP drafts, memory, PDFs, and vision. The full end-to-end harness also checks that ClamAV accepts a clean synthetic upload. Docker commands for running the harnesses separately are in the [Docker instructions](docker/README.md).

Source is distributed under [GPL-3.0](LICENSE).
