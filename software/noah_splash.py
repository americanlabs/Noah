#!/usr/bin/env python3
"""Noah boot splash. Paint the loading screen on the e-ink panel as EARLY in
boot as possible, then release the panel so noah_ui.py can take over.

Runs from noah-splash.service: a tiny, early, oneshot unit that runs
beside noah-ui.service (which waits for the panel through SPLASH_LOCK). It imports ONLY the panel driver (spidev/gpiod/numpy/PIL,
~0.2s), never `assistant` (chroma + BM25 + LLM warm-up, the ~20s that used to
pass before anything appeared). The e-ink holds the painted image with no
refresh, so 'Starting Noah / One moment' stays on screen through the heavy
noah_ui startup until flash_home() reveals the typing screen.

KEEP THE RENDER IN SYNC with noah_ui.py: boot_image() / _boot_band_im().
The words are in the interface language chosen in Settings (i18n.py), and
bigger with the text size "Extra large" (noah_ui.UI_SCALE); both are read
straight from the settings file: no models or settings import here.
"""
import fcntl, json, os, sys, time
SPLASH_FLAG = "/run/noah-splash-drawn"   # read (and removed) by noah_ui.show_boot
SPLASH_LOCK = "/run/noah-splash.lock"    # held while this has the panel (assistant.py waits)
try:                                     # before the slow imports, so it is held first
    _lock = open(SPLASH_LOCK, "w")
    fcntl.flock(_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except OSError:
    _lock = None                         # type: ignore[assignment]

sys.path.insert(0, "/home/aldo/.local/lib/python3.10/site-packages")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # its own folder first: /home/aldo on
                                         # Noah; the copy under test when a test imports it

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from eink import EInk, W, H, MODE_DU
import i18n

FD = "/usr/share/fonts/truetype/dejavu/"
F_TITLE = ImageFont.truetype(FD + "DejaVuSans-Bold.ttf", 120)
BOOT_BAND_Y, BOOT_BAND_H = 780, 120

LOGO = None
try:
    LOGO = (Image.open("/home/aldo/noah_logo.png").convert("L")
            .resize((680, 125), Image.LANCZOS))
except Exception:
    pass


def _setting(key):
    """A value of the settings file as it is there, None when it cannot be read."""
    try:
        with open(os.environ.get("NOAH_SETTINGS") or "/home/aldo/noah-settings/settings.json",
                  encoding="utf-8") as f:
            return json.load(f).get(key)
    except (OSError, ValueError, AttributeError):
        return None


def _language():
    """The language of the screens, from the settings file as noah_ui reads it
    (settings.py): anything missing, damaged or unknown is the default."""
    code = _setting("language")
    return code if isinstance(code, str) and code in i18n.codes() else i18n.DEFAULT


def _fonts():
    """(text, small text): 40 and 30 px, or 1.2 times that with Extra large."""
    big = _setting("text_size") == "xlarge"
    return tuple(ImageFont.truetype(FD + "DejaVuSans.ttf", px) for px in ((48, 36) if big else (40, 30)))


def _np(im):
    a = np.frombuffer(im.tobytes(), dtype=np.uint8).reshape(im.size[1], im.size[0])
    return np.where(a > 160, 255, 0).astype(np.uint8)


def _center(d, text, font, y):
    d.text(((W - d.textlength(text, font=font)) // 2, y), text, font=font, fill=0)


def _brand(d, im, f_sub, f_hint):
    if LOGO is not None:
        im.paste(LOGO, ((W - LOGO.width) // 2, 160))
    else:
        _center(d, "Noah", F_TITLE, 170)
    _center(d, "by American Labs", f_sub, 315)
    t = "american.al"
    d.text((W - d.textlength(t, font=f_hint) - 118, H - 150), t, font=f_hint, fill=0)


def _boot_band_im(k):
    im = Image.new("L", (W, BOOT_BAND_H), 255)
    d = ImageDraw.Draw(im)
    r, gap = 16, 90
    cx0 = (W - gap * 2) // 2
    cy = BOOT_BAND_H // 2
    for i in range(3):
        x = cx0 + i * gap
        box = (x - r, cy - r, x + r, cy + r)
        if i < k:
            d.ellipse(box, fill=0)
        else:
            d.ellipse(box, outline=0, width=3)
    return im


def boot_image(k=0):
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    f_sub, f_hint = _fonts()
    _brand(d, im, f_sub, f_hint)
    d.line((150, 440, W - 150, 440), fill=0, width=4)
    with i18n.speaking(_language()):
        _center(d, i18n.t("boot.starting", sep="  ·  "), f_sub, 500)
        _center(d, i18n.t("boot.moment", sep="  ·  "), f_sub, 600)
    im.paste(_boot_band_im(k), (0, BOOT_BAND_Y))
    return _np(im)


def main():
    # We start VERY early in boot (before the snapd/docker CPU storm), so the
    # /dev nodes or the panel controller may not be ready for a beat. Retry the
    # init briefly instead of giving up, so the screen still appears fast.
    # monotonic, not the wall clock: it jumps when the time is set early in
    # boot, and 2 s of waiting then counted as 12 (found 2026-11-30: no splash)
    t0 = time.monotonic()
    epd = None
    last = None
    while time.monotonic() - t0 < 12.0:               # soft bound: an in-flight init may overrun it
        try:
            epd = EInk()
            break
        except Exception as e:
            if last is None:                     # log the first transient once
                print("[noah-splash] waiting for panel (%r)" % e, flush=True)
            last = e
            time.sleep(0.4)
    if epd is None:
        print("[noah-splash] panel not ready: %s" % last, flush=True)
        return
    try:
        epd.show(boot_image(0), MODE_DU)
        print("[noah-splash] loading screen painted (%.1fs)" % (time.monotonic() - t0), flush=True)
        try:                           # tell noah_ui the screen already shows the
            open(SPLASH_FLAG, "w").write("1")   # loading image, so it skips its own
        except OSError:                # identical full-screen repaint
            pass
    except Exception as e:
        print("[noah-splash] paint failed: %s" % e, flush=True)
    finally:
        try:
            epd.close()                # release SPI + GPIO for noah_ui; image persists
        except Exception:
            pass


if __name__ == "__main__":
    main()
