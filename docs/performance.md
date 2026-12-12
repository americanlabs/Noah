# Performance

Where Noah's time goes, measured on 2026-11-02, and what was changed because of it.

## How it was measured

All numbers come from the test laptop: Ubuntu 22.04 under WSL, the same models
as the device (llama3.2:3b and nomic-embed-text through ollama on an RTX 3050
with 4 GB, NLLB int8 on the CPU) and the full 4,808 passage first aid index.
**The Jetson is slower**, so read the absolute times as a lower bound and the
call counts and the before and after differences as what carries over.

- `tests/perf/bench.py` times every stage in one process (startup, search,
  safety layer, translation, whole messages with the model calls behind them,
  screen rendering on the CPU).
- `tests/perf/bench2.py MODE PREFETCH` runs one cold start case per process,
  because a load measured twice in the same process is much faster the
  second time (the libraries are already imported). Each case ran 3 times.

```bash
python3 tests/perf/bench.py /tmp/bench.json
for p in 0 1; do python3 tests/perf/bench2.py albanian $p; python3 tests/perf/bench2.py firstaid $p; done
```

## Baseline

| Stage | Time |
|---|---|
| Start: import the pipeline (index, BM25, panel) | 1.2 s |
| Search: whole hybrid search | 31 ms (BM25 13 ms, embedding 9 ms, vector query 1.3 ms) |
| Safety layer: rules on a question / scrub of an answer | 0.3 ms / 1 ms |
| Translator: first load | 5.2 to 5.9 s |
| Translation Albanian to English (a question) | 0.37 s |
| Translation English to Albanian (6 line answer) | 4.2 s |
| Screen: build a reply view / draw the chat screen | 8 to 11 ms / 17 to 20 ms |
| Screen: redraw the text box while typing | 2 to 5 ms (20 ms with 550 characters) |

Model calls per message (warm models):

| Message | Calls |
|---|---|
| General | classifier (0.1 to 0.3 s) + answer (0.3 to 5 s) |
| First aid | classifier + embedding (0.01 to 0.2 s) + answer (3 to 4 s), plus one retry when the answer is under 180 characters |
| Albanian | as above, plus translation both ways |

The model's own answer dominates every message. The places where Noah itself
added waiting time were the two loads below and the Albanian translation.

## What changed

| Change | Before | After |
|---|---|---|
| **The translator loads while Albanian is typed.** The first Albanian message after a start waited for it at ENTER. | wait at ENTER 4.1, 4.2, 5.3 s; message median 11.6 s | wait 0.0 s in all 3 runs; message median 8.8 s |
| **The embedding model is warmed while a first aid message is typed.** Ollama unloads it after 5 idle minutes, so nearly every first aid question, the one that matters most, paid the load. | embedding call 0.71, 0.76, 1.00 s; message median 5.2 s | 0.22, 0.22, 0.24 s; message median 3.4 s |
| **Answer and follow-up question are translated in one call** instead of two. Same text. | 4.49 s | 4.29 s |
| **The boot screen is painted once.** The early splash painted it, then the UI painted the identical image again. | two full screen passes | one: 1,314,144 bytes less over SPI, about 2.6 s of transfer at 4 MHz (estimated, not measured on the panel) |

Message totals vary with how long the model's answer is, so the load times
are the numbers to trust. Neither prefetch loads anything the message would
not have loaded anyway, so memory use does not change: they only start
earlier. `assistant.prefetch()` is called by the screen each time it redraws
the text box; it checks the text with the language detector and the safety
rules (well under a millisecond) and starts the load in a background thread,
at most once per 4 minutes for the embedding model. A message that arrives
while a load is still running waits for it instead of starting a second one.

## Considered and left alone

- **Keeping the embedding model loaded forever.** It would save the same load
  without depending on typing, but costs 335 MB permanently, and the Jetson
  went down to about 530 MB free in the September stress test.
- **Faster translation by beam size 1.** Probably a large gain, but it changes
  the Albanian text, so it needs a translation quality check first.
- **Translator threads or the GPU.** Depends on the Jetson's cores and its
  CTranslate2 build; needs measuring on the device.
- **A faster BM25.** 13 ms of a 3 to 5 second answer.
- **Partial refreshes for page turns.** Full repaints were chosen on purpose
  for this panel (see `noah_ui.py`, `flash_home`), and the panel cannot be
  tested from the laptop.
- **Screen rendering.** 2 to 20 ms of CPU per draw, against panel refreshes
  that take hundreds of milliseconds.
