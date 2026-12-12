"""Line icons for the Settings screen, drawn here (no files, no fonts): each on a
24 x 24 grid, 4 times too large, then made smaller so the lines are smooth."""
import math

from PIL import Image, ImageDraw

_cache: dict = {}
STROKE = 1.9                             # line width on the 24 grid


class _Pen:
    def __init__(self, px):
        self.k = px * 4 / 24
        self.im = Image.new("L", (px * 4, px * 4), 0)
        self.d = ImageDraw.Draw(self.im)

    def _w(self, w):
        return max(1, round((w or STROKE) * self.k))

    def line(self, *pts, w=None):
        p = [(x * self.k, y * self.k) for x, y in pts]
        self.d.line(p, fill=255, width=self._w(w), joint="curve")
        r = self._w(w) / 2                       # round ends
        for x, y in (p[0], p[-1]):
            self.d.ellipse((x - r, y - r, x + r, y + r), fill=255)

    def circle(self, x, y, r, w=None, fill=False):
        o = 0 if fill else self._w(w) / 2
        box = [(x - r) * self.k - o, (y - r) * self.k - o, (x + r) * self.k + o, (y + r) * self.k + o]
        self.d.ellipse(box, fill=255 if fill else None, outline=255, width=self._w(w))

    def box(self, x0, y0, x1, y1, r=2):
        o = self._w(None) / 2
        self.d.rounded_rectangle([x0 * self.k - o, y0 * self.k - o, x1 * self.k + o, y1 * self.k + o],
                                 radius=r * self.k, outline=255, width=self._w(None))

    def arc(self, x, y, r, a0, a1):
        self.line(*[(x + r * math.cos(math.radians(a)), y + r * math.sin(math.radians(a)))
                    for a in range(int(a0), int(a1) + 1, 6)])


def _general(p):                         # a gear
    pts = []
    for i in range(8):
        a = math.radians(45 * i)
        for r, da in ((7.1, -17), (9.6, -10), (9.6, 10), (7.1, 17)):
            b = a + math.radians(da)
            pts.append((12 + r * math.cos(b), 12 + r * math.sin(b)))
    p.line(*pts, pts[0])
    p.circle(12, 12, 3)


def _models(p):                          # a brain, half of it circuits
    p.line((12, 4.5), (12, 19.5))
    p.arc(9, 6.2, 3, 170, 350)
    p.arc(6.4, 9.2, 3, 110, 260)
    p.arc(6.2, 14, 3.2, 90, 250)
    p.arc(9, 17.6, 3, 20, 175)
    p.line((12, 8), (16, 8), (17.6, 6.4))
    p.line((12, 12), (18.4, 12))
    p.line((12, 16), (16, 16), (17.6, 17.6))
    for x, y in ((18.7, 5.3), (20, 12), (18.7, 18.7)):
        p.circle(x, y, 1.2)


def _library(p):                         # books on a shelf
    p.line((4, 4), (4, 20))
    p.line((8.5, 8), (8.5, 20))
    p.line((13, 6), (13, 20))
    p.line((16.5, 6), (20.5, 20))


def _display(p):                         # a screen
    p.box(3, 4, 21, 16)
    p.line((12, 16), (12, 20))
    p.line((8, 20), (16, 20))


def _power(p):                           # a battery with a bolt
    p.line((7, 17), (4, 17), (2.6, 15.6), (2.6, 8.4), (4, 7), (6, 7))
    p.line((15, 7), (17, 7), (18.4, 8.4), (18.4, 15.6), (17, 17), (14.5, 17))
    p.line((21.5, 11), (21.5, 13))
    p.line((11.2, 7), (8.2, 12), (12.6, 12), (9.6, 17))


def _privacy(p):                         # a drive
    p.line((2.5, 12.5), (21.5, 12.5))
    p.line((6, 5), (18, 5), (21.5, 12.5), (21.5, 17.5), (20, 19), (4, 19), (2.5, 17.5), (2.5, 12.5), (6, 5))
    p.circle(6.6, 15.8, 0.9, fill=True)
    p.circle(10.4, 15.8, 0.9, fill=True)


def _about(p):                           # an i in a circle
    p.circle(12, 12, 9)
    p.line((12, 11), (12, 16.2))
    p.circle(12, 7.8, 1.1, fill=True)


def _open(p):                            # >
    p.line((9, 5), (16, 12), (9, 19), w=2.3)


def _off(p):                           # an empty box
    p.box(4, 4, 20, 20, r=3)


def _on(p):                            # a ticked box
    p.box(4, 4, 20, 20, r=3)
    p.line((8, 12.2), (11, 15.2), (16.2, 8.8), w=2.5)


def _battery(p):                         # a battery, its level filled by battery()
    p.box(2, 7, 18.5, 17)
    p.line((21.8, 11), (21.8, 13))


_DRAW = {"general": _general, "models": _models, "library": _library, "display": _display, "power": _power,
         "privacy": _privacy, "about": _about, "open": _open, "on": _on, "off": _off, "battery": _battery}


def mask(name, px):
    """The icon as a mask (255 = ink), px wide and high."""
    if (name, px) not in _cache:
        p = _Pen(px)
        _DRAW[name](p)
        _cache[name, px] = p.im.resize((px, px), Image.LANCZOS)
    return _cache[name, px]


def draw(im, name, x, y, px, ink=0):
    im.paste(ink, (int(x), int(y)), mask(name, px))


def battery(im, x, y, px, percent):
    """A battery filled to its real level."""
    draw(im, "battery", x, y, px)
    k = px / 24
    full = 13.5 * max(0, min(100, percent)) / 100
    ImageDraw.Draw(im).rectangle((x + 3.6 * k, y + 8.7 * k, x + (3.6 + full) * k, y + 15.4 * k), fill=0)
