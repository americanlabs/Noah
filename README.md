# Noah

**Offline AI assistant, built by American Labs.** [noahtech.ai](https://noahtech.ai)

![Noah, an offline AI assistant, on a campervan table with mountains through the window](3d-models/renders/noah-road.webp)

Noah is an AI assistant that runs on its own small computer, with no internet and no cloud. You type a question on the keyboard, the answer shows up on the screen, and you can carry on the conversation from there. The model, your questions, and its answers all stay on the device. I built it so you can use an AI assistant anywhere, keep it private, and not depend on a connection or an account.

It is a general assistant, so you can ask it everyday questions, have things explained, get help with small bits of code, write and brainstorm, or just talk. It answers from what the model already knows, so it has no live information like news or weather, and like any language model it can be wrong. It tries to be honest when it is not sure.

## Features

- **Runs fully offline.** Everything happens on the device. No internet, no cloud, no account.
- **Local AI conversations.** A llama3.2:3b model runs on the device through [ollama](https://ollama.com). Noah remembers the last few exchanges, so a short reply like "and in 5 hours?" follows on from what you just asked.
- **Your own PDFs.** Import PDFs from a USB stick or a folder, turn them on for a conversation, and Noah answers from them and names the file and page. It reads them on the device, handles damaged, locked, huge and scanned files with a clear message, and treats their text as reference, never as instructions.
- **Choose the model.** Every model installed in ollama shows up on the Models screen with its size and details, and you switch with a number. Noah checks the new model really loads before using it, keeps the old one if it does not, and remembers your choice after a restart. It never downloads anything.
- **New models from a USB stick.** Bring a GGUF model file (or a copied ollama models folder) on a stick, and Noah shows what it is and whether it fits, checks its checksum, and installs it through ollama, with no internet. Nothing on the stick is ever run.
- **Asks when it needs to.** If your request is missing something that would really change the answer, Noah asks one short question first and keeps it on screen above the text box. Clear requests get a straight answer. In an emergency it gives the urgent steps first and only then asks.
- **Conversation history, on the device.** Every conversation is saved on Noah itself, with the model and the documents it used. Type `/h` to see them, newest first, open one to read it again, and just type to pick it up where you left off: what was said before, its model and its documents all come back. If its model was removed, Noah offers the closest one you have. You can rename or delete any of them, and a deleted conversation is erased, not just hidden. Noah keeps the newest 50.
- **Private by design.** Your questions and the answers never leave the hardware.
- **Albanian and English.** It notices the language you used and replies in the same one, with translation done locally.
- **E-ink screen.** Easy on the eyes, and it keeps the last image even with the power off.
- **Physical keyboard and power button.** Type on a pocket keyboard. A short press sleeps the device, and a long press powers it off.
- **Boots straight into the assistant.** Power it on and it comes up ready to type.
- **Optional first aid help.** If you ask a real medical question, it can answer from a small library of trusted first aid references and run that answer through a safety layer. This is off unless you set it up, and it does not change what Noah is for.

## See it work

Two short videos, recorded from Noah's real screen program and the real local model on a simulated panel. Click a picture to watch.

| Follow-up questions | Conversation history |
|---|---|
| [![Noah asks one short question when a missing detail would change the steps](docs/videos/noah-follow-up-questions.webp)](docs/videos/noah-follow-up-questions.mp4) | [![The History list on Noah's screen, newest conversation first](docs/videos/noah-conversation-history.webp)](docs/videos/noah-conversation-history.mp4) |
| Noah asks when a detail matters, then remembers the answer for the next steps. | Every conversation is saved on the device. Open one, continue it, or delete it. |

## Using it

Every screen has a text box at the bottom with a cursor. Type and press ENTER to send. The controls work on a keyboard that only has letters, ENTER and BACKSPACE.

| Key | What it does |
|---|---|
| ENTER | Send what is in the box |
| ENTER, with the box empty | Next page of a long answer |
| BACKSPACE, with the box empty | Previous page |
| `/re` then ENTER | Start a new conversation (the old one stays in History) |
| `/h` then ENTER | Open History, your saved conversations |
| `/m` then ENTER | Open Models, then a number and ENTER to switch (this starts a new conversation); `/u` there installs a model from a USB stick |
| `/l` then ENTER | Open the Library: a number turns a document on or off for this conversation, `/i` imports PDFs from the inbox or a USB stick |

In History:

| Type | What it does |
|---|---|
| a number, then ENTER | Open that conversation to read it |
| anything, then ENTER, in an open conversation | Continue it, with its context |
| `/r 3 Trip notes` | Rename conversation 3 (in an open one, just `/r Trip notes`) |
| `/d 3` | Delete conversation 3, after you answer `yes` (`/d all` deletes everything) |
| ESC or `/b` | Go back |

If the keyboard has them, the left and right arrows move the cursor, up and down (or PgUp and PgDn) turn pages and pick a conversation in the History list, ESC clears the box, Ctrl+N starts a new conversation, Ctrl+H opens History, F3 opens Models, F4 opens the Library, F2 renames and F1 shows every shortcut on the screen. If an answer fails, what you typed stays in the box so you can press ENTER to try again. After a crash or a restart, the conversation and the text you were typing come back. After a reboot Noah starts a fresh conversation, and the earlier ones wait in History.

## Hardware

- **NVIDIA Jetson Orin Nano 8 GB** (JetPack 6.x, Ubuntu 22.04). It runs the model and everything else.
- **7.8 inch IT8951 e-ink panel** at 1872 by 1404.
- **Bluetooth pocket keyboard** (a BlackBerry Q10 in this build).
- **A power button and two status LEDs.**
- **USB-C power**, with room in the design for a battery and a small solar panel.

The full parts list is in [hardware/BOM.md](hardware/BOM.md), the wiring is in [hardware/wiring.md](hardware/wiring.md), and a printable enclosure is in [3d-models/](3d-models/).

## Software architecture

The pieces are small, and each one does a single job. `noah_ui.py` runs the screen and the keyboard. It hands your question to `assistant.py`, which is the pipeline. Most questions go straight to the local model through ollama. If you wrote in Albanian, `translator.py` translates the question to English for the model and the answer back to Albanian. Only clearly medical questions take an extra step through `retrieval.py` and `safety.py`, which is the optional first aid part. The answer returns to `noah_ui.py`, which draws it on the e-ink panel through the `eink.py` driver. Every answered exchange is also saved by `history.py`, in a small SQLite file on the device, so a conversation can be read again or continued later. `models.py` decides which installed model answers, and switches between them. `calc.py` answers plain sums and unit conversions exactly, without the model. `library.py` keeps your PDFs and finds the passages that help with a question.

```mermaid
flowchart TD
    KB["Bluetooth keyboard"] --> UI["noah_ui.py (e-ink interface)"]
    UI --> ASST["assistant.py (pipeline)"]
    ASST --> LLM["the chosen local model via ollama"]
    MODELS["models.py (Models screen)"] -.->|picks| LLM
    ASST -.->|documents turned on| LIB["library.py (your PDFs)"]
    ASST -->|Albanian| TR["translator.py (NLLB-200)"]
    ASST -.->|medical questions only| MED["retrieval.py + safety.py (optional first aid)"]
    ASST --> HIST["history.py (saved conversations)"]
    ASST --> UI
    UI --> EINK["eink.py (IT8951 e-ink panel)"]
```

There is a longer write-up in [docs/architecture.md](docs/architecture.md).

## Repository structure

```text
Noah/
├── README.md
├── LICENSE
├── software/            # all the device code
│   ├── noah_ui.py       # e-ink interface, keyboard, power button
│   ├── assistant.py     # the pipeline: model, translation, optional retrieval
│   ├── history.py       # saved conversations (one SQLite file on the device)
│   ├── models.py        # which installed model answers, and switching
│   ├── modelimport.py   # installing a model from a USB stick, offline
│   ├── workspace.py     # a conversation's model and knowledge, brought back on resuming
│   ├── library.py       # your PDF library: import, index, search
│   ├── eink.py          # IT8951 e-ink driver
│   ├── calc.py          # sums and unit conversions by code
│   ├── translator.py    # Albanian and English translation (NLLB-200)
│   ├── retrieval.py     # optional first aid retrieval
│   ├── safety.py        # optional first aid safety layer
│   ├── ingest.py        # builds the optional first aid index
│   ├── noah_splash.py   # early boot splash screen
│   ├── recovery_strips.py # e-ink screen recovery tool
│   ├── assets/          # logo art (SVG and PNG)
│   ├── system/          # systemd units and logind config
│   ├── eval/            # evaluation scripts and question sets
│   ├── tests/           # pipeline, screen and conversation tests (no panel needed)
│   ├── tools/           # controller diagnostics
│   └── README.md        # full software setup guide
├── hardware/
│   ├── BOM.md           # bill of materials
│   ├── wiring.md        # wiring guide
│   └── assembly.md      # assembly notes
├── 3d-models/           # printable enclosure and the Blender source
│   └── README.md
├── first-aid-library/   # what the optional first aid library holds
└── docs/
    ├── architecture.md
    ├── safety-system.md # the optional first aid safety layer
    └── videos/          # the two demo videos and their pictures
```

## Quick start

You need the hardware listed above, then the software on the Jetson.

1. Print the enclosure. See [3d-models/README.md](3d-models/README.md).
2. Buy the parts. See [hardware/BOM.md](hardware/BOM.md).
3. Wire the panel, button, and LEDs. See [hardware/wiring.md](hardware/wiring.md).
4. Flash JetPack, then install the software.

Once JetPack is on the Jetson, the core software install is:

```bash
# system packages and Python libraries
sudo apt update && sudo apt install -y python3-pip busybox librsvg2-bin
pip3 install chromadb requests pillow numpy rank_bm25 langdetect \
             ctranslate2 transformers sentencepiece Jetson.GPIO spidev pypdf cryptography

# the local model runtime
curl -fsSL https://ollama.com/install.sh | sh
ollama pull llama3.2:3b
ollama pull nomic-embed-text
```

After that you enable the systemd services so Noah starts on boot. The exact commands, along with the Albanian translation model and the optional first aid library, are in [software/README.md](software/README.md). Noah runs without either of those two extras.

## Development

All the code is in [software/](software/), and it is plain Python. The two files worth starting with are `assistant.py`, the pipeline that turns a question into an answer, and `noah_ui.py`, the screen and keyboard loop.

- To change how Noah answers, edit the prompts and routing in `assistant.py`.
- To change what the screens look like, edit `noah_ui.py`.
- The safety layer tests itself. Run `python3 safety.py` and it should print `ALL PASS`.
- There is an eval harness in [software/eval/](software/eval/) for running batches of questions.
- [software/tests/](software/tests/) has tests that stand in for the panel and LEDs, so they run on the Jetson while Noah itself keeps running: `pipeline_test.py` for conversations and follow-up questions, `ui_test.py` for the screens and typing (it saves each screen as a PNG), `history_test.py`, `history_ui_test.py` and `history_quality_test.py` for saved conversations, `models_test.py` for the model manager, `modelimport_test.py` for installing models from USB, `integration_test.py` for all of them together, `library_test.py` for the PDF library, and `eval/` for a scored conversation eval.

Most of the code expects to run on the Jetson with the panel attached. `safety.py` and the eval scripts are the parts you can run on an ordinary computer.

## Limitations

- The model is small, with 3 billion parameters. It is quick and useful on this hardware, but it is not as capable as a large cloud model, so expect the odd mistake.
- There is no internet, so it cannot look anything up, and its knowledge stops at a training cutoff.
- The e-ink screen is black and white and refreshes at its own pace, so long answers are split across pages.
- Albanian answers go through machine translation, which is usually fine but sometimes awkward.
- Noah keeps the last four exchanges as context, also when you continue a saved conversation, so it may not recall something from much earlier in a long one. The small model sometimes asks a question it did not need, or answers with an assumption where a question would have been better.
- Noah was tuned and tested on llama3.2:3b. Another model may answer worse, and the first aid safety rules apply to every model, but only llama3.2:3b went through the full eval.
- Scanned PDFs (pictures of pages) cannot be read, because there is no offline text recognition. A small model can also misread a document, or, despite the protections, be misled by text written to trick it, so check what matters.
- Saved conversations are not encrypted. The file is readable only by Noah's own user account, but anyone who can log in to the device can read it, so delete what you would not want kept.
- This is a personal project on one specific hardware build, not a finished product. Some of it is rough.

## The first aid feature

Noah began as a first aid device, and that part still exists as an optional feature. If you install the reference library, medical questions are answered from trusted first aid sources and checked against a set of safety rules. It is a safeguard for medical questions, not the point of the project, and it stays off until you set it up. It is also not a medical device and has not been reviewed by anyone qualified, so treat it as a backup for when nothing better is available. The details are in [docs/safety-system.md](docs/safety-system.md), and [first-aid-library/](first-aid-library/README.md) shows what the library holds, book by book, with sample passages.

## Prototype

The image at the top shows the sleek design. Before that, Noah ran on the DIY prototype below.

![Noah DIY Prototype](3d-models/renders/noah_prototype.webp)

## License

The code and 3D models are under the [MIT license](LICENSE). The Noah name and logo belong to American Labs.

## About

Noah is a project by [American Labs](https://american.al). The idea is simple: an AI assistant you actually own, running on its own hardware, with nothing leaving the device. You can find more at [noahtech.ai](https://noahtech.ai).
