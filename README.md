# Darnahi Agentic

<img src="https://github.com/seapoe1809/Health_server/blob/main/static/favicon.png" width =150, height=150>

Darnahi Agentic is a self-hosted, phone-first health record workspace. Keep records and symptom notes, review your Chartit history, and ask Darnabot questions about your files and attachments through a local Ollama model. Built-in trackers for measurements, IBS, anxiety, and strep throat chart your entries with normal-range bands and plain-language insights, and Apple Health and Fitbit exports import into the same charts. Every account keeps its own data.

## Screenshots

The screenshots use synthetic records only.

| Home | Ask Darnabot | Records |
| --- | --- | --- |
| ![Home](screenshots/home.png) | ![Ask Darnabot answering from records with citations](screenshots/ask.png) | ![Records](screenshots/records.png) |
| **Optional modules** | **Share** | **Chartit** |
| ![Optional modules](screenshots/modules.png) | ![Share](screenshots/share.png) | ![Chartit](screenshots/chart.png) |
| **Upload** | **Specialty agents** | **Settings** |
| ![Upload](screenshots/upload.png) | ![Specialty agents](screenshots/specialties.png) | ![Settings](screenshots/settings.png) |
| **Sign in** | | |
| ![Sign in](screenshots/login.png) | | |

### On a phone

| Home | Ask | Chartit |
| --- | --- | --- |
| ![Home on a phone](screenshots/home-mobile.png) | ![Ask on a phone](screenshots/ask-mobile.png) | ![Chartit on a phone](screenshots/chart-mobile.png) |

### Health modules

| Blood pressure | Glucose | Exercise planner |
| --- | --- | --- |
| ![Blood pressure chart with normal bands](screenshots/bp-mobile.png) | ![Glucose chart with the diabetes target band](screenshots/glucose-mobile.png) | ![Darnabot weekly exercise planner](screenshots/weight-coach-mobile.png) |
| **IBS food log** | **IBS symptoms** | **Bristol stool scale** |
| ![Meals by time of day with high-FODMAP rings](screenshots/ibs-food-mobile.png) | ![Stool type chart](screenshots/ibs-symptoms-mobile.png) | ![Logging a bowel movement with Bristol icons](screenshots/ibs-add-mobile.png) |
| **FODMAP checker and exercises** | **Anxiety (SUDS)** | **GAD-7 with Darnabot** |
| ![IBS tips and calming exercises](screenshots/ibs-checker-mobile.png) | ![SUDS distress chart](screenshots/anxiety-mobile.png) | ![GAD-7 score with Darnabot guidance](screenshots/gad7-mobile.png) |
| **Anxiety tools** | **Strep throat check** | **Sore-throat diary** |
| ![Box breathing and thought helper](screenshots/anxiety-tools-mobile.png) | ![McIsaac result with Darnabot](screenshots/strep-mobile.png) | ![Temperature chart with antibiotic days](screenshots/strep-diary-mobile.png) |

### Apple Health and Fitbit

| Apple Health overview | Apple Health sleep | Workout route |
| --- | --- | --- |
| ![Key numbers with 30-day sparklines](screenshots/applehealth-mobile.png) | ![Nightly sleep stages against 7 hours](screenshots/applehealth-sleep-mobile.png) | ![Run with its GPS route shape, drawn without map tiles](screenshots/applehealth-workout-mobile.png) |
| **Fitbit steps by hour** | **Fitbit heart rate through the day** | **Fitbit sleep pattern** |
| ![Hour-by-day steps heatmap](screenshots/fitbit-activity-mobile.png) | ![Heart rate in 5-minute averages with the resting rate marked](screenshots/fitbit-heart-mobile.png) | ![Sleep-regularity timeline colored by stage](screenshots/fitbit-sleep-mobile.png) |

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
- **Optional modules** are built in and work on every platform: the Wellness tracker, Measurement tracker (weight, blood pressure, glucose), IBS tracker (food and symptom logs, FODMAP checker), Anxiety module (SUDS, GAD-7, CBT tools), Strep throat (McIsaac check and sore-throat diary), Apple Health (import the iPhone Health export.zip to chart steps, heart, sleep, and workouts, and add provider health records to Records), and Fitbit (import a Google Takeout zip for step heatmaps, sleep-regularity timelines, and heart rate through the day). Both imports run in the background inside Darnahi, with no extra containers. Each account adds the ones it wants to Home and keeps its own entries.

## Data and verification

Native installs write private data to `data/`. Set `DARNAHI_DATA_DIR` to choose a different directory. Docker uses the named `darnahi-data` volume. Back up the records directory and the instance directory together. Setup generates the session key and creates the account database on the target machine.

If native setup created a private ClamAV database, refresh its definitions with `freshclam --config-file data/clamav/freshclam.conf --datadir data/clamav`. If setup found an existing system database, continue using the operating system’s ClamAV updater.

To run the bundled synthetic MedGemma 2 and end-to-end Ollama harnesses before launch, use:

```sh
python3 setupapp.py --verify
```

On macOS, use `./mac/install.sh --verify`. The harnesses cover chat, document tagging, embeddings, record-backed answers, Chartit context, SOAP drafts, memory, PDFs, and vision. The full end-to-end harness also checks that ClamAV accepts a clean synthetic upload. Docker commands for running the harnesses separately are in the [Docker instructions](docker/README.md).



Source is distributed under [GPL-3.0](LICENSE).
