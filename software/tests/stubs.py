"""Hardware stand-ins for testing Noah while noah-ui owns the real panel.

Importing this module first replaces Jetson.GPIO (LEDs) with a no-op and the
eink module with FakeEPD, which keeps the controller's image buffer and the
visible screen in numpy and saves the screen as a PNG on request. It enforces
the real driver's load-area rules, so a misaligned partial update fails here
the same way it would on the panel."""
import importlib.util, os, sys, tempfile, threading, types

# Tests never touch the device's real conversation history: a throwaway file
# unless the test picked one itself.
os.environ.setdefault("NOAH_HISTORY_DB", os.path.join(
    tempfile.mkdtemp(prefix="noah-test-history-"), "history.db"))
# Nor the device's model choice (models.py): a throwaway settings file too.
os.environ.setdefault("NOAH_SETTINGS", os.path.join(
    tempfile.mkdtemp(prefix="noah-test-settings-"), "settings.json"))
# Nor the device's PDF library (library.py): a throwaway folder.
os.environ.setdefault("NOAH_LIBRARY_DIR", tempfile.mkdtemp(prefix="noah-test-library-"))
# Nor its model install staging folder (modelimport.py).
os.environ.setdefault("NOAH_IMPORT_DIR", tempfile.mkdtemp(prefix="noah-test-import-"))

import numpy as np
from PIL import Image

TEST_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TEST_DIR)                     # the code under test (software/) first,
sys.path.insert(1, "/home/aldo")                 # then the deployed modules, for a
                                                 # copy holding only the changed files
_EINK = os.path.join(TEST_DIR, "eink.py")
if not os.path.exists(_EINK):
    _EINK = "/home/aldo/eink.py"
_spec = importlib.util.spec_from_file_location("eink_real", _EINK)
eink_real = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(eink_real)              # imports spidev/gpiod, touches nothing
W, H = eink_real.W, eink_real.H


class FakeEPD:
    _wrap = eink_real.EInk._wrap

    def __init__(self, *a, **kw):
        self.lock = threading.RLock()
        self.buf = np.full((H, W), 255, np.uint8)
        self.screen = self.buf.copy()
        self.refreshes = 0
        self.log = []                            # (mode, x, y, w, h) per display
        self.shots = 0

    def _load(self, img, x=0, y=0, addr=None):
        h, w = img.shape
        if w % 2 or x % 4 or x < 0 or y < 0 or x + w > W or y + h > H:
            raise ValueError("bad load area x=%d y=%d w=%d h=%d" % (x, y, w, h))
        self.buf[y:y + h, x:x + w] = img

    def _display(self, mode, x=0, y=0, w=W, h=H, tmo=20.0, addr=None):
        self.screen[y:y + h, x:x + w] = self.buf[y:y + h, x:x + w]
        self.log.append((mode, x, y, w, h))
        return 0.1

    def show(self, img, mode=1):
        self._load(img)
        self.refreshes += 1
        return self._display(mode)

    def load_page(self, img, slot=0):
        pass

    def show_slot(self, slot=0, mode=1):
        return 0.0

    def clear(self):
        pass

    def deep_clean(self):
        pass

    def close(self):
        pass

    def snap(self, out_dir, name):
        self.shots += 1
        path = os.path.join(out_dir, "%02d_%s.png" % (self.shots, name))
        Image.fromarray(self.screen).save(path)
        return path


fake_eink = types.ModuleType("eink")
for _k in ("W", "H", "MODE_INIT", "MODE_DU", "MODE_GC16", "MODE_A2"):
    setattr(fake_eink, _k, getattr(eink_real, _k))
fake_eink.EInk = FakeEPD
sys.modules["eink"] = fake_eink

_gpio = types.ModuleType("Jetson.GPIO")
_gpio.BOARD, _gpio.OUT, _gpio.HIGH, _gpio.LOW = 10, 0, 1, 0
for _f in ("setmode", "setup", "output", "cleanup"):
    setattr(_gpio, _f, lambda *a, **k: None)
_jetson = types.ModuleType("Jetson")
_jetson.GPIO = _gpio
sys.modules["Jetson"], sys.modules["Jetson.GPIO"] = _jetson, _gpio
