# Darnahi Agentic

<img src="https://github.com/seapoe1809/Health_server/blob/main/static/favicon.png" width="150" height="150" alt="Darnahi logo">

Darnahi Agentic is a self-hosted, phone-first health record workspace. Keep your records and symptom notes on your own computer, ask Darnabot questions about them through a local Ollama model, track your health with built-in modules, and share encrypted copies when you need to. Every account keeps its own data.

**Contents:** [Records](#records) · [Ask Darnabot](#ask-darnabot) · [How answers use your records (RAG)](#how-answers-use-your-records-rag) · [Notes](#notes-and-symptom-log) · [Chartit](#chartit) · [Specialty agents](#specialty-agents) · [Health modules](#health-modules) · [Share](#share-records) · [Settings](#accounts-and-settings) · [Install](#install-and-run) · [Models](#ollama-models) · [Data and backups](#data-and-backups) · [Checks](#checks)

All screenshots use synthetic records.

| Home | On a phone | Dark mode |
| --- | --- | --- |
| ![Home on a computer](screenshots/home.png) | ![Home on a phone](screenshots/home-mobile.png) | ![Home in dark mode](screenshots/dark-mobile.png) |

## Records

| Your records | What Darnahi found in a file | Search inside handwriting |
| --- | --- | --- |
| ![Records with summaries, dates and topics](screenshots/records-mobile.png) | ![A lab report with its summary and topics](screenshots/record-view-mobile.png) | ![Searching amoxicillin finds a handwritten prescription](screenshots/record-search-mobile.png) |
| **Add files** | **Handwritten prescription** | **On a computer** |
| ![Adding files or a whole folder](screenshots/upload-mobile.png) | ![Summary above a photo of a handwritten prescription](screenshots/handwriting-mobile.png) | ![Records on a computer](screenshots/records.png) |

- **Add almost any record:** PDFs (text or scanned), phone photos, handwritten notes, C-CDA XML, FHIR JSON, CSV logs, text reports, and DICOM images. Add one file, several, or a whole folder.
- **Virus check:** ClamAV checks every upload before it is saved.
- **Read on your server:** Poppler extracts PDF text, Tesseract reads scans, and MedGemma 2 helps with handwriting. Each file gets a short summary, a document date, a type, and topics. Summaries are written by AI, so check the original.
- **Search inside files:** search finds words in PDFs, scans, handwriting, and your notes.
- **Read new files:** picks up files that have not been read yet, such as ones you copied into the folder yourself.
- **Delete a file** from its page. This also removes everything Darnahi read from it and any link to it in Chartit or the Wellness tracker. Darnahi asks first, because it cannot be undone.
- **Limits:** 25 MB per file and 128 MB per upload.

## Ask Darnabot

| An answer with its sources | Allergy and medicine check | A question about a photo |
| --- | --- | --- |
| ![A1c results with their dates and sources](screenshots/ask-lab-mobile.png) | ![Darnabot flags amoxicillin against a penicillin allergy](screenshots/ask-safety-mobile.png) | ![Darnabot reads an attached prescription photo](screenshots/ask-photo-mobile.png) |
| **Shortcuts** | **On a computer** | |
| ![Ask page with Chartit shortcuts](screenshots/ask-mobile.png) | ![Ask on a computer](screenshots/ask.png) | |

- **Ask about your records:** for example, "What was my last A1c?" The answer links to the files it used. Other files it checked are listed separately.
- **Allergy and medicine check:** ask whether your allergies conflict with your medicines. A fixed rule, not the AI model, compares Chartit and every file Darnahi has read. It covers common drug families only, so check any result with a clinician or pharmacist.
- **Attach a PDF or picture** to ask about it without adding it to your records.
- **Shortcuts** show your medications, medical history, allergies, chart summary, and immunizations.
- **Follow-up questions** work because Darnabot keeps a compact memory of the conversation. **Clear conversation** removes its questions, attachments, and memory.
- **Private by default:** questions are answered on your server. OpenAI Codex is off unless the server owner configures it and you turn it on, and it is only for general questions.

Darnabot can be wrong. It is for information only and does not replace medical advice.

## How answers use your records (RAG)

| An answer with the files behind it |
| --- |
| ![An A1c answer with the files it used and the other files checked](screenshots/rag-sources-mobile.png) |

Darnabot uses retrieval-augmented generation (RAG): it finds the relevant parts of your files first, then answers from those parts only.

1. **Read.** Text is extracted from each file and split into overlapping passages of about 140 words. Table rows in C-CDA files stay together, so a result keeps its date.
2. **Index.** EmbeddingGemma 2 turns each passage into a vector, stored in the local database.
3. **Find.** Your question is matched by keyword and by meaning. The two rankings are combined, and up to five passages are kept. Short passages leave their unused space to longer ones.
4. **Answer.** MedGemma 2 gets only those passages, each with its document date, and must cite them. If it gives no valid citation, or the model is unavailable, you see the matching excerpts instead.
5. **Check.** Each source links to the file. If that file changed after it was cited, Darnahi tells you.

Lookups run in a separate local process that can only read the signed-in account's records.

## Notes and symptom log

| Write a note | Darnabot's draft |
| --- | --- |
| ![Writing a symptom note](screenshots/note-mobile.png) | ![Reviewing a SOAP draft before saving](screenshots/note-draft-mobile.png) |

- Log symptoms, measurements, or questions for your next visit, with a date, time, and category.
- **Draft with Darnabot** turns your words into a visit-style (SOAP) note with a tentative assessment and plan. It can include your history and medications from Chartit.
- Nothing is saved until you review it. You can edit or delete a note at any time.

## Chartit

| On a phone | On a computer |
| --- | --- |
| ![Chartit on a phone](screenshots/chart-mobile.png) | ![Chartit on a computer](screenshots/chart.png) |

- Keep your date of birth, medications, and medical, surgical, and other history in one place, with PDFs or pictures attached.
- Darnabot, note drafts, and the Wellness tracker use what you enter here.
- **Edit chart** also lets you remove a medication or an attached file. A removed attachment stays in Records.
- If the chart changed on another device while you were editing, Darnahi asks you to review it instead of overwriting it.

## Specialty agents

| A visit summary | The agents |
| --- | --- |
| ![IBS agent's draft for a visit](screenshots/specialty-mobile.png) | ![Specialty agents list](screenshots/specialties.png) |

- Agents for **IBS**, **mental health**, and **immunization** gather your entries and draft a summary for your visit.
- Each agent is off until you enable it, and reads only one kind of entry. The IBS agent, for example, sees only notes in the IBS category.
- Agent packages are signed, and Darnahi checks the signature.

## Health modules

Open **Optional modules** and add the ones you want to Home. They are built in, need no extra containers, and keep each account's entries separate.

![Optional modules](screenshots/modules.png)

### Wellness tracker

| Score and recommendations |
| --- |
| ![Wellness score and recommended topics](screenshots/wellness-mobile.png) |

Log vaccinations and screenings, and link a report. Recommendations follow Ontario guidelines and use the age and sex in Chartit.

### Measurement tracker

| Blood pressure | Glucose | Exercise planner |
| --- | --- | --- |
| ![Blood pressure chart with normal bands](screenshots/bp-mobile.png) | ![Glucose chart with the diabetes target band](screenshots/glucose-mobile.png) | ![Darnabot weekly exercise planner](screenshots/weight-coach-mobile.png) |

Chart weight, blood pressure, and glucose against normal ranges, with plain-language insights. Plan a week of exercise with Darnabot, or check a food's glycemic index.

### IBS tracker

| Food log | Symptoms |
| --- | --- |
| ![Meals by time of day with high-FODMAP rings](screenshots/ibs-food-mobile.png) | ![Stool type chart](screenshots/ibs-symptoms-mobile.png) |
| **Bristol stool scale** | **FODMAP food checker** |
| ![Logging a bowel movement with Bristol icons](screenshots/ibs-add-mobile.png) | ![Darnabot checks garlic bread and hummus against the FODMAP list](screenshots/ibs-checker-mobile.png) |

Log meals and symptoms, see which foods come before symptoms, check foods against a FODMAP list, and try one-minute calming exercises.

### Anxiety

| Distress (SUDS) | GAD-7 with Darnabot | Tools |
| --- | --- | --- |
| ![SUDS distress chart](screenshots/anxiety-mobile.png) | ![GAD-7 score with Darnabot guidance](screenshots/gad7-mobile.png) | ![Box breathing and thought helper](screenshots/anxiety-tools-mobile.png) |

Track distress, check in with GAD-7, and use breathing, grounding, and CBT tools. Thoughts of self-harm bring up crisis help (988).

### Strep throat

| McIsaac check | Sore-throat diary |
| --- | --- |
| ![McIsaac result with Darnabot](screenshots/strep-mobile.png) | ![Temperature chart with antibiotic days](screenshots/strep-diary-mobile.png) |

Check the chance of strep, learn the warning signs, and track temperature, tests, and antibiotic days.

### Apple Health

| Overview | Sleep | Workout route |
| --- | --- | --- |
| ![Key numbers with 30-day sparklines](screenshots/applehealth-mobile.png) | ![Nightly sleep stages against 7 hours](screenshots/applehealth-sleep-mobile.png) | ![Run with its GPS route shape, drawn without map tiles](screenshots/applehealth-workout-mobile.png) |

Import the iPhone Health `export.zip` to chart steps, heart, sleep, and workouts. Provider health records in the export can be added to Records.

### Fitbit

| Steps by hour | Heart rate through the day | Sleep pattern |
| --- | --- | --- |
| ![Hour-by-day steps heatmap](screenshots/fitbit-activity-mobile.png) | ![Heart rate in 5-minute averages with the resting rate marked](screenshots/fitbit-heart-mobile.png) | ![Sleep-regularity timeline colored by stage](screenshots/fitbit-sleep-mobile.png) |

Import a Google Takeout zip for step heatmaps, sleep patterns, and heart rate. Both imports run in the background, and the uploaded zip is deleted afterwards.

## Share records

| Choose records | Review and set a password |
| --- | --- |
| ![Choosing records to share](screenshots/share.png) | ![Reviewing a share](screenshots/share-review-mobile.png) |

- Creates a ZIP encrypted with AES and a password you choose. If you select PDFs, it adds a merged PDF with a linked index.
- The public [Gradio link](https://www.gradio.app/guides/understanding-gradio-share-links) stops working after one completed download or 15 minutes. If the link service is unavailable, download the ZIP on your device instead.
- Send the password separately. The recipient may need an app that opens AES-encrypted ZIP files.

## Accounts and settings

| On a phone | On a computer | Sign in |
| --- | --- | --- |
| ![Settings on a phone](screenshots/settings-mobile.png) | ![Settings on a computer](screenshots/settings.png) | ![Sign in](screenshots/login.png) |

- **ADMIN** creates separate accounts for other people. Accounts cannot see each other's records.
- Usernames ignore capital letters. Changing a password signs out your other devices.
- Choose light, dark, or system appearance, and scan the QR code to connect a phone on the same network.
- **Back up your data** downloads your files, notes, Chartit, and tracker entries as one ZIP, and **Restore a backup** puts them back. See [Data and backups](#data-and-backups).
- AI model choices are under **Advanced: Darnabot's AI**. Most people can leave them alone.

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

## Data and backups

### Download a backup

| Backup in Settings | Delete a file |
| --- | --- |
| ![Download backup, with an optional password](screenshots/backup-mobile.png) | ![Delete file button under a report](screenshots/record-delete-mobile.png) |

**Settings > Back up your data** (or **Back up** on the Records page) downloads one ZIP for your account:

- your original files, exactly as you added them
- your notes as text files, and Chartit as text and JSON
- tracker entries as CSV files that open in any spreadsheet app, including imported Apple Health and Fitbit data

You can protect the ZIP with a password. Darnahi cannot recover that password. Passwords, Darnabot conversations, and AI summaries are not included.

### Restore a backup

<img src="screenshots/restore-mobile.png" alt="Restore a backup in Settings" width="360">

**Settings > Restore a backup** puts a backup ZIP back into the account you are signed in to. It works on the same server or a new one.

- Restoring only adds what is missing. Files and entries you already have are not changed or added twice, so it is safe to restore the same ZIP again.
- If you already have a different file with the same name, yours is kept and the message names it.
- Your current Chartit is kept unless you tick **Replace my current Chartit**. A copy of the old one is then saved in your account files.
- Apple Health and Fitbit data is restored only when the account has none, because daily totals from two imports cannot be mixed.
- Every file goes through the virus scanner, and the whole ZIP is checked first. If anything is damaged or blocked, nothing is restored.

Darnahi then reads the restored records again, so search and Darnabot answers catch up over a few minutes. The ZIP can be up to 8 GB.

### Back up the whole server

Native installs write private data to `data/`. Set `DARNAHI_DATA_DIR` to choose a different directory. Docker uses the named `darnahi-data` volume. Back up the records directory and the instance directory together. Setup generates the session key and creates the account database on the target machine.

If native setup created a private ClamAV database, refresh its definitions with `freshclam --config-file data/clamav/freshclam.conf --datadir data/clamav`. If setup found an existing system database, continue using the operating system’s ClamAV updater.

## Checks

To run the bundled synthetic Ollama checks before launch:

```sh
python3 setupapp.py --verify
```

On macOS, use `./mac/install.sh --verify`. The harnesses cover chat, document tagging, embeddings, record-backed answers, Chartit context, SOAP drafts, memory, PDFs, and vision. The full end-to-end harness also checks that ClamAV accepts a clean synthetic upload. Docker commands for running the harnesses separately are in the [Docker instructions](docker/README.md).

### macOS and Windows installers

`.github/workflows/install.yml` runs `mac/install.sh` and `windows/install.ps1` on fresh GitHub machines, answers their questions, and then uses the app: sign-in, every module, a virus-checked upload, search, backup, delete, and restore. It leaves out the AI models, and on Windows it uses Docker Engine in WSL 2 in place of Docker Desktop. You can start it from the **Actions** tab. `harnesses/install_check.py` does the work and refuses to run where Darnahi already holds data.

### Full app check with synthetic records

`harnesses/e2e_check.py` starts a throwaway copy of the app on port 3101 with temporary folders, never your `data/`. It uploads the synthetic records in `harnesses/samples` (lab PDF, scanned PDF, C-CDA XML, FHIR JSON, handwritten phone photos, CSV, text report and DICOM). It then checks analysis, handwriting, search, cited answers, the allergy check, notes, Chartit, specialty agents, every health module, encrypted sharing, and account isolation. It also checks each page at phone size, in dark mode, and with large text. It deletes everything it created.

```sh
.venv/bin/pip install -r requirements-dev.txt   # Playwright, for the phone layout checks
.venv/bin/python harnesses/e2e_check.py --live-share

# Or run both halves at once, which finishes sooner:
.venv/bin/python harnesses/e2e_check.py --part records --port 3101 --report-dir /tmp/check-records &
.venv/bin/python harnesses/e2e_check.py --part modules --port 3102 --report-dir /tmp/check-modules & wait
```

`harnesses/cron/run_daily.sh` runs the same check from cron (`0 6 * * *`). It starts the app first if it is off, and keeps reports in `harnesses/reports/` for 14 days.

`harnesses/screenshots.py OUTPUT_DIR` retakes every screenshot in the README from the same synthetic files and made-up tracker entries.

## License

Source is distributed under [GPL-3.0](LICENSE).
