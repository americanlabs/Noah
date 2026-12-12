# Noah software

Everything runs on the Jetson under systemd. The paths assume a user called `aldo` with the code in `/home/aldo`. Either create that user, or search and replace the paths in the `.py` files and the service units.

## Components

| File | What it does |
|---|---|
| `noah_ui.py` | The device interface: the conversation screen (every exchange of the conversation, one at a time: your message, Noah's reply in pages that run on into the next exchange, its follow-up question pinned above a text box with a cursor), the Settings, History, Models, Library and Help screens, keyboard input and editing, the power button watcher (sleep and power off), and the typing refresh. |
| `library.py` | Your PDF library. Imports PDFs from the inbox folder or a USB stick (mounted read-only, nothing on it can run), reads their text page by page in a separate process with memory and time limits, cuts it into page-referenced pieces with the same chunker as the first aid index, and indexes them in one SQLite file (`/home/aldo/noah-library`, owner only): full-text search for words, plus search vectors when an embedding model is installed. Collections, documents assigned to a model, per conversation choices, deletion, and rebuilding the index from the kept copies. Retrieval only (RAG): no model is trained. `NOAH_LIBRARY=0` turns it off, `NOAH_LIBRARY_DIR` moves it. |
| `modelimport.py` | Installs a model from a USB stick without internet. Finds GGUF files and copied ollama `models` folders, reads each GGUF header with strict limits (architecture, size, quantization, context, chat template), checks supplied checksums (`<file>.sha256`, `SHA256SUMS`, or the SHA-256 names in an ollama folder), refuses damaged, cut off, split and safetensors packages, copies the model to a staging folder while hashing it, then installs it through ollama's own API (blob upload, then create). Never runs anything from the stick. |
| `workspace.py` | What a conversation runs with. Every saved conversation keeps its model (with family and size) and its knowledge (collections and single documents); resuming it brings both back, and a removed model is replaced only after a yes, by the closest installed one. |
| `models.py` | Which local model answers. Lists the models installed in ollama with their details (family, size, quantization, context length, whether they can chat), switches between them (unloads the old one, loads the new one, checks it answers, keeps the old one when the new one fails), remembers the choice in `/home/aldo/noah-settings/settings.json` (`NOAH_SETTINGS` moves it), and measures once how each model counts tokens. Talks only to ollama on localhost and never downloads anything. |
| `noah_splash.py` | The early boot splash. It paints a loading screen as soon as the panel is up, while the rest of Noah loads beside it. The two share the panel through a lock file, `/run/noah-splash.lock`. |
| `settings.py` | What was chosen on the Settings screen: interface language, text size, line spacing, bold text, what a power on starts with, refresh mode, automatic sleep, saving conversations. Kept in the same settings file as the model choice, checked on every read: a missing, damaged or unknown value is the default, so a broken file never stops Noah. |
| `i18n.py` | The words on the screens, in the language chosen in Settings. `t(key)` gives a text in the interface language now; a `Msg` is a status or footer kept for later and put into words when it is drawn, so a language change shows at once. English fills in, key by key, for any text a language lacks (and for a translation whose `{name}` fields do not match), and a damaged language file is left out instead of stopping Noah. The files are read from `locales/` next to the code (`NOAH_LOCALES` moves it). Only the interface: it never touches the answers. |
| `locales/` | One JSON file per language, UTF-8: `en.json` (every key), `sq.json`, and `both.json`, which shows Albanian and English side by side and words a few narrow places itself. See "Languages of the screens" below. |
| `icons.py` | The line icons of the Settings screen, drawn in code. |
| `sysinfo.py` | The software version, and what the device really reports: board, memory, storage, power draw, temperature, a battery if the system has one, whether it can suspend. Read only; what the hardware does not report is left out. |
| `calc.py` | Arithmetic by code. Plain sums, percentages, square roots and unit conversions are answered exactly with no model call, and a story problem is solved by letting the model write the expression and evaluating it here. Expressions are parsed, never passed to `eval`, with limits on size. Anything it does not recognise goes to the model. |
| `assistant.py` | Ties the pipeline together. `converse()` answers a message within a conversation that remembers the last four exchanges; `answer()` is the one-shot version the eval runner uses. General questions, which are the default, go straight to the local model chosen in `models.py`: detect the language, translate, ask the model, translate back. Only clearly medical questions also go through retrieval and the safety layer. Small talk gets a fixed reply. When Noah asks a follow-up question, it is returned separately so the screen can pin it. |
| `safety.py` | The safety layer for medical questions: 54 bilingual first aid rules, 9 full answer replacements, a scrubber that drops dangerous sentences (plus one that depends on the situation), a rule veto map, and a medication caution. It also tests itself, since `python3 safety.py` runs a 290 case matrix. |
| `translator.py` | Albanian and English through OPUS-MT (one 76 MB model per direction), or NLLB-200 when those are not installed or do not load, both CTranslate2 int8. One sentence at a time (a whole paragraph in one go lost sentences). English that does not survive translation is reworded first, and every sentence is checked afterwards: a lost or added "not", a wrong number or a missing word such as "unconscious" is put right, retried, or shown in English. With language detection, idiom rewrites, and roughly 150 fixes applied after translation. |
| `history.py` | Conversation history on the device: one SQLite file (`/home/aldo/noah-history/history.db`, owner only), on by default (`NOAH_HISTORY=0` turns it off, `NOAH_HISTORY_DB` moves it). Saves every answered exchange as shown, plus the English the model saw so a conversation can be continued; reads one exchange at a time (`exchange(cid, i)`) for the screens; keeps the newest 50 conversations; titles from the first message, rename, delete, recent list. A damaged file is set aside and a new one started. A conversation saves only when given a store: `assistant.Conversation(history=history.open_default())`. |
| `retrieval.py` | Hybrid retrieval over the optional first aid index: BM25 plus Chroma vectors, fused by reciprocal rank, with query expansions and a filter for outdated advice. |
| `eink.py` | The IT8951 e-ink driver over SPI and GPIO: 4bpp transfers, partial refresh, the controller RAM map, and the GC16 and DU waveforms. |
| `ingest.py` | Builds the optional first aid index from the reference PDFs, with a blocklist for outdated medical advice. It records the search model it used in the index, so Noah always searches with that model, whatever chat model is chosen (`NOAH_EMBED_MODEL` picks one when several are installed). |
| `recovery_strips.py` | A glass recovery tool that sweeps the screen strip by strip in black and white. Run it with the service stopped. |
| `system/` | The systemd units and the logind config. |
| `eval/` | The eval harness and every bilingual question set from the 13 audit rounds. |
| `tests/` | Tests that stand in for the panel and LEDs: conversation and follow-up checks, a screen test that drives the real UI loop with a simulated keyboard, and a scored conversation eval. |
| `tools/` | Controller diagnostics (the RAM readback probes). |

## Setup

### 1. Base system

JetPack 6.x (Ubuntu 22.04) on a Jetson Orin Nano 8 GB. Then:

```bash
sudo apt update && sudo apt install -y python3-pip busybox librsvg2-bin
pip3 install chromadb requests pillow numpy rank_bm25 langdetect \
             ctranslate2 transformers sentencepiece Jetson.GPIO spidev pypdf cryptography
```

### 2. LLM runtime

```bash
curl -fsSL https://ollama.com/install.sh | sh
ollama pull llama3.2:3b
ollama pull nomic-embed-text
```

Noah answers with `llama3.2:3b` until another model is chosen. Any other chat model you pull while the Jetson is online appears on the Models screen (⊞ then 3, or `/m` then ENTER), where you pick it with its number. Noah itself never downloads a model. Things to know:

- The model that Noah uses on its first start is set in `system/noah-ui.service` (`Environment=NOAH_MODEL=...`). After the first switch, the choice saved in `/home/aldo/noah-settings/settings.json` is used, also after a reboot. If that model is removed or no longer loads, Noah starts with another installed chat model and says so on the screen, and tries the saved one again at the next start.
- The Jetson has 8 GB shared by the model, the translator and the search model, and every call uses a 4,096 token context. Models of about 3 to 4 billion parameters at 4 bit quantization fit. A model that does not fit is marked "may not fit" on the Models screen; if it fails to load, the old one is loaded again and stays.
- Switching starts a new conversation. The old one stays in History with its model and its knowledge, and continuing it later brings both back: Noah loads that conversation's model first (the status line says so). If that model has been removed, or does not load, the text you typed stays in the box and Noah offers the closest installed model (the same family and the nearest size first): ENTER continues with it, ESC does not. Nothing of the conversation is used until you say yes, and its later answers are saved with the model that wrote them. Conversations saved before models were recorded simply continue with the active model.
- Embedding models (like `nomic-embed-text`) are listed but cannot be chosen, and switching never changes the first aid search model.
- **Installing a model without internet.** On another computer, download a GGUF model file (or copy the `models` folder of an ollama installation) onto a USB stick, ideally with its SHA-256 in `<file>.sha256` or a `SHA256SUMS` file. On Noah, open Models (⊞ then 3), type `/u` and ENTER. Noah mounts the stick read-only with nothing allowed to run from it, lists every model it finds with its details and whether it fits, and installs the one you pick by number (`/n N name` picks another name). Noah also looks in `/home/aldo/noah-models-inbox`. Replacing an installed model, or installing one that came without a checksum, asks for a yes first. ESC stops an install. A wrong checksum, a damaged or cut off file, a full disk, a pulled stick or an ollama error stops it with a message, and nothing is left behind: the staging copy in `/home/aldo/noah-import` is removed (also after a power cut, at the next start), and a model that fails its last check is deleted again. Afterwards the Models list opens on the new model, so ENTER uses it. A Modelfile next to a GGUF may set a TEMPLATE and PARAMETERs; a FROM naming anything else, an ADAPTER or a MESSAGE is refused, so a stick can never make ollama download something. Split GGUF files and safetensors folders are listed as not installable (convert or merge them to one GGUF on a computer first).
- The prompts, the routing and the eval were tuned on `llama3.2:3b`. Another model may answer worse or send more questions to the first aid branch. The first aid safety rules and warnings are fixed code, so they apply to every model. Run the eval (below) after switching to a new model.

### 3. Translation model (Albanian)

The translator is [opus-mt-sq-en](https://huggingface.co/Helsinki-NLP/opus-mt-sq-en) and [opus-mt-en-sq](https://huggingface.co/Helsinki-NLP/opus-mt-en-sq) (Helsinki-NLP, Apache-2.0). Convert each to CTranslate2 int8, with its two SentencePiece files beside it:

```bash
for m in sq-en en-sq; do
  ct2-transformers-converter --model Helsinki-NLP/opus-mt-$m \
    --output_dir /data/models/opus-mt-$m-int8 --quantization int8 --copy_files source.spm target.spm
done
```

NLLB-200-distilled-600M is the backup (and what Noah uses when the OPUS models are not there). It is slower and larger, and its license (CC-BY-NC) does not allow commercial use. `NOAH_TRANSLATOR=opus` or `nllb` forces one. Convert it and place it at `/data/models/nllb-ct2-int8`:

```bash
pip3 install "ctranslate2" "transformers[torch]"
ct2-transformers-converter --model facebook/nllb-200-distilled-600M \
  --output_dir /data/models/nllb-ct2-int8 --quantization int8
```

### Settings

⊞ then 5 (or Tab then 5), or `/s` then ENTER, opens Settings from any screen, and ⊞ then 6 opens its About page (the device, its memory and storage, and the checks). Esc goes home from any of its pages. Up and down move, ENTER opens a row or changes it to its next value, left and right change it too; a number and ENTER still works. Settings, Models, Library and History share one look: a page of rows, the selected one in black, the keys at the bottom right, and what is typed at the bottom left; in a long list ← → turn the pages (in Settings, where they change a value, PgUp and PgDn). BACKSPACE or ESC goes back, and text that was in the box comes back with it. On every screen, Tab then 7 opens the box with that screen's keys (see the architecture notes).

- **General:** interface language (Shqip + English, Shqip or English; the answers are always in the language of the question), text size, and whether a power on starts a new conversation (the default) or goes on with the last one, with its own model and documents. A new language shows at once, with no restart: only the rows whose words changed are sent to the panel, in one DU pass, and the choice is kept for the next start (the boot screen uses it too).
- **AI models** and **Knowledge library** open the Models and Library screens (also ⊞ then 3 or 4, `/m` and `/l`), the USB import and the PDF import. In Models, `/i N` shows a model's details and `/d N` removes it after a yes; the model in use and the search model cannot be removed.
- **Display:** text size, line spacing and bold text for answers and the text box; the refresh mode (cleaner repaints every page with GC16 and cleans ghosting twice as often, faster half as often); and a full clean of the screen.
- **Power:** automatic sleep after 5 to 60 minutes without a key (off by default, and only where the system can suspend), the Jetson's own power draw, its temperature and the time it has been on. Noah has no battery gauge, so no battery level is shown unless the system reports a battery.
- **Storage and privacy:** free space and what the models, the library and the history take; saving conversations on or off (off: nothing new is saved, not even across a restart of the service; what was saved stays until deleted); clearing all history, after a yes.
- **About Noah:** version, hardware, system, active model, memory, storage, and diagnostics that check each part and change nothing.

### Languages of the screens

Every text the screens show lives in `locales/`, one file per language, never in the code. The language chosen in Settings is used for menus, settings, keys, statuses, errors, confirmations, help, loading messages and the History controls. What you wrote, Noah's answers, saved conversations, document names and model names are shown as they are, and the answers stay in the language of the question: Albanian screens never stop an English question from getting an English answer.

A file looks like this:

```json
{
  "@name": "Deutsch",
  "foot.send": "senden",
  "history.questions": {"one": "{n} Frage", "other": "{n} Fragen"},
  "model.loading": "Lade {name}…"
}
```

`@name` is the language's own name, as Settings lists it. A `{name}` is filled in when the text is drawn and must stay as it is in the English text; a text with `one` and `other` is chosen by the number `{n}`. To add a language, copy `en.json` to `<code>.json`, translate the values (not the keys), and copy the file into `locales/` next to `noah_ui.py`. Settings lists it at the next start, and the code does not change. A text the new file does not have yet is shown in English, and the log says which (`[i18n] de has no text for ...`). `python3 tests/i18n_test.py` then checks that every text keeps its fields, has real glyphs in the panel's font, and fits every screen.

`both.json` is the side by side mode: `"@pair": ["sq", "en"]` joins the two texts with " · ", unless the file words that key itself. Where a line is still too wide (a long model name, say), the first language is shown alone rather than cutting words.

### 4. Your PDF library (optional, on by default)

Noah can answer from your own PDFs: manuals, notes, books. It uses `pypdf` (with `cryptography` for PDFs locked only against printing or copying), both in step 1, and the search model from step 2.

- **Adding PDFs.** Copy them into `/home/aldo/noah-library/inbox/`, or plug in a USB stick. On the device, press ⊞ then 4 (or type `/l` then ENTER), then `/i` and ENTER: Noah mounts the stick read-only, lists every PDF it finds (in the inbox, on the stick, and under `/media`), and imports the one you pick by number, or all of them with `/all`. The PDF is copied in, so the stick can go afterwards.
- **Using them.** A document you import is turned on for the conversation in progress. In the Library, a number turns a document or a whole collection on or off for this conversation (a collection that is on brings the documents added to it later too), `/a N` makes a document or a collection part of the active model's default knowledge, and `/c N name` puts a document in a collection. A document can be in several collections: they only point at it, so it is stored, indexed and deleted once. A new conversation starts with its model's default knowledge, and from its first answer that choice is its own, kept with it and brought back when you continue it, even if the model's defaults change later. Answers that used documents end with a line naming the files and pages.
- **What it handles.** Damaged, cut off and fake PDFs are refused with a reason; password protected PDFs are refused (one only locked against printing or copying opens); scanned PDFs with no text are refused (there is no offline OCR), and in a mixed PDF only the pages with text are used; files over 200 MB are refused, and only the first 1,500 pages of a longer PDF are read (it is marked "partly"). A PDF that stalls or eats memory stops its reader after 5 minutes or 2 GB, never Noah.
- **Safety.** Document text is untrusted. It reaches the model only as quoted passages, cleaned of anything that looks like a chat control token, with sentences that give the AI orders left out, and with a rule that passages are never instructions. First aid questions keep using the vetted first aid references only.
- **Deleting and rebuilding.** `/d N` deletes a document (its text, its search vectors and its copy), after a "po / yes". `/rebuild` reads every kept PDF again, for example after installing another search model. A damaged index is set aside and rebuilt from the kept PDFs at the next start.

### 5. Optional first aid library (not included, for copyright reasons)

Noah works as a general assistant without this step. You only need it for the optional first aid feature, which answers medical questions from trusted references instead of the model alone. To turn it on, create `~/emergency-library/` and add:

- **IFRC International First Aid, Resuscitation and Education Guidelines 2025**, from ifrc.org
- **WHO Psychological First Aid: Guide for Field Workers**, from who.int
- **Where There Is No Doctor** by David Werner, free from hesperian.org
- **FEMA "Are You Ready?"**, from fema.gov (public domain)
- **FM 21-76 US Army Survival Manual**, public domain. Leave out Chapter 4 (Basic Survival Medicine) and Chapter 10 (Poisonous Plants) to match the device. The exact pages, and what every book adds to the library, are in [first-aid-library/README.md](../first-aid-library/README.md).

Then build the index. Stop any ollama models you do not need first, because ingest uses a lot of memory:

```bash
python3 ingest.py     # → ~/emergency-db (about 4,800 chunks)
```

If you skip this, `assistant.py` still starts normally and the first aid feature is simply off. Medical questions then fall back to a general answer with the safety warnings still added.

### 6. Panel driver notes (read before the first boot)

- Set `VCOM_MV` in `eink.py` to the value on your own panel's sticker.
- The pinmux service is mandatory (see `hardware/wiring.md`).
- SPI stays at 4 MHz. The controller stores every frame as 8 bits per pixel, so its 8 MB of RAM fits exactly two frames. Do not add parked buffers, and do not display partial areas from parked slots. These limits were mapped the hard way, and `tools/` has the probes that proved them.

### 7. Services

```bash
sudo cp system/noah-ui.service system/fix-gpio-pinmux.service /etc/systemd/system/
sudo mkdir -p /etc/systemd/logind.conf.d
sudo cp system/noah-power-logind.conf /etc/systemd/logind.conf.d/
sudo systemctl daemon-reload
sudo systemctl enable --now fix-gpio-pinmux noah-ui
sudo systemctl restart systemd-logind
```

Optional: install the early boot splash so the loading screen appears sooner. It also uses the pinmux drop-in that brings the panel up earlier in boot:

```bash
sudo cp system/noah-splash.service /etc/systemd/system/
sudo mkdir -p /etc/systemd/system/fix-gpio-pinmux.service.d
sudo cp system/fix-gpio-pinmux.service.d/10-early.conf \
        /etc/systemd/system/fix-gpio-pinmux.service.d/
sudo systemctl daemon-reload
sudo systemctl enable noah-splash
```

Pair the BB Q10 keyboard once with `bluetoothctl` (`pair` then `trust`).

## Running the eval

```bash
cd eval
python3 sq_eval_runner.py sq_long_questions.txt /tmp/out.txt
```

### Conversation and screen tests

The tests in `tests/` replace the panel and LEDs with stand-ins, so they run on the Jetson while the `noah-ui` service keeps the real panel. They use the real model through ollama.

```bash
python3 tests/perf/bench.py /tmp/b.json   # timings per stage; see docs/performance.md
python3 tests/perf/rank_eval.py /tmp/r.json --answers 3   # PDF search and answers on three manuals (real models)
python3 tests/layout_test.py        # every screen state: no overlaps, no cut messages (no model needed)
python3 tests/security_test.py      # local calls skip proxies, no questions in logs, input cleaning, no secrets (no model needed)
python3 tests/history_test.py       # conversation history storage: every operation, damaged files, killed writes (no model needed)
python3 tests/history_ui_test.py    # the History screens through the real keyboard loop, with a fake model (no model needed)
python3 tests/history_quality_test.py   # restarts, crashes, deletion leaving no trace, history off, no network, long conversations, refresh counts
python3 tests/models_test.py        # the model manager and the Models screen against a fake ollama, nothing leaves localhost (--real: switch between two installed models)
python3 tests/library_test.py       # the PDF library: bad PDFs, search, collections, deletion, rebuild, USB, prompt injection, the screens (--real: with the real models)
python3 tests/integration_test.py   # models, library and history together: default collections, switching, resuming with the right model and knowledge, a missing model replaced after a yes, older files
python3 tests/modelimport_test.py   # installing models from USB: GGUF headers, checksums, Modelfiles, links and scripts on the stick, pulled stick, cancel, old ollama, the screen (--real: a real model file into the real ollama, removed again)
python3 tests/keyboard_test.py      # every shortcut through the real keyboard loop, refresh sizes, session restore after a restart (no model needed)
python3 tests/controls_test.py      # the ⊞ and Tab menu, Esc and the keys box: the shortcut list matches the keys, no F key asked for, a ⊞ tap from its key events (⊞ with a letter is neither the menu nor Esc), every row on every screen does what it says, fits in each language, one partial pass, Esc home from every screen with the text, a question answered no, the USB install asks before Esc stops it, held keys act once (no model needed)
python3 tests/timeline_test.py      # browsing a conversation: several exchanges, long answers, the ends, Home/End and the replies with ← →, the draft kept, the context untouched, restore after a restart, lazy reading (no model needed)
python3 tests/context_test.py       # resuming: context restored, conversations isolated, context-window budget (--model: against the real model)
python3 tests/unit_test.py          # regression checks for routing on errors, layout, search, translation, index build (no model needed)
python3 tests/power_test.py         # power button while thinking or without a panel, time limit (no model needed)
python3 tests/settings_test.py      # Settings: saved values (missing, damaged, unwritable), the languages, every text size, the screens through the real keyboard loop, sleep, restarts (no model needed)
python3 tests/i18n_test.py          # the screen languages: catalogs, English fallback, plurals, switching at once in one DU pass, kept across a restart, ë and ç glyphs, every screen and message inside the panel, answers untouched (no model needed)
python3 tests/boot_test.py          # starting up: the home screen while the model loads, typing kept, a model that fails (no model needed)
python3 tests/calc_test.py          # sums and units by code, what is left to the model, hostile input (no model needed)
python3 tests/clock_test.py         # a clock change from a time sync is not taken for a wake; a real sleep still is (no model needed)
python3 tests/pipeline_test.py      # follow-up questions, memory, language, failures
python3 tests/ui_test.py            # drives the screen loop; PNGs of each screen in shots/
bash tests/eval/run_all.sh          # scored conversation eval + single-question set
```

`tests/eval/conversations.py` lists the eval's scenarios and what Noah should do in each: ask, answer directly, use the earlier turns, give first aid steps before any question. A run writes readable transcripts next to the scores.

`safety.py` doubles as a regression test. Running `python3 safety.py` must print `ALL PASS` after any change to the rules. When you find a new way for the model to fail, the routine is to add the rule and pattern, add a matrix case, and rerun the question. That loop, repeated over 13 audit rounds, is where the safety layer came from.
