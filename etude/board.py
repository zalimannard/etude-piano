import math
from bisect import bisect_left, bisect_right

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Rsvg", "2.0")
from gi.repository import Adw, Gtk, Rsvg

from .notation import Notation
from .options import KEYBOARDS

NAMES = ["До", "До♯", "Ре", "Ми♭", "Ми", "Фа", "Фа♯", "Соль", "Ля♭", "Ля", "Си♭", "Си"]
BLACK = {1, 3, 6, 8, 10}


def note_name(k):
    return NAMES[k % 12] + str(k // 12 - 1)


def box(c, x, y, w, h, r=0):
    if not r:
        c.rectangle(x, y, w, h)
        return
    r = min(r, w / 2, h / 2)
    c.new_sub_path()
    for cx, cy, a in (
        (x + w - r, y + r, -90),
        (x + w - r, y + h - r, 0),
        (x + r, y + h - r, 90),
        (x + r, y + r, 180),
    ):
        c.arc(cx, cy, r, math.radians(a), math.radians(a + 90))
    c.close_path()


class Board(Gtk.DrawingArea):
    def __init__(self, window):
        super().__init__(hexpand=True, vexpand=True)
        self.window = window
        self.set_content_height(178)
        self.set_draw_func(self.draw)
        self.keys = {}
        self.mouse = None
        self.sheet = None
        self.svg_key = None
        self.handle = None
        self.raster_key = self.raster = None
        self.display_error = None
        click = Gtk.GestureClick(button=1)
        click.connect("pressed", self.press)
        click.connect("released", lambda *_: self.release())
        click.connect("cancel", lambda *_: self.release())
        self.add_controller(click)
        self.set_tooltip_text("На нижней клавиатуре можно играть мышью")

    def reset(self):
        if self.sheet:
            self.sheet.reset()
        self.svg_key = self.handle = self.display_error = None
        self.raster_key = self.raster = None
        pitches = (
            [k for _, k in self.window.cards.pool]
            if self.window.cards
            else [n.key for n in self.window.part.notes]
        )
        lo = max(0, min(pitches) // 12 * 12)
        hi = min(127, max(pitches) // 12 * 12 + 11)
        if hi - lo < 24:
            lo = max(0, lo - 12)
            hi = min(127, hi + 12)
        _, first, last = KEYBOARDS[self.window.keyboard_index]
        if self.window.keyboard_index == len(KEYBOARDS) - 1:
            first = self.window.first_key
            last = first + self.window.key_count - 1
        self.range = range(lo, hi + 1) if first is None else range(first, last + 1)
        self.queue_draw()

    def press(self, gesture, n, x, y):
        self.grab_focus()
        self.release()
        for key, (a, b, w, h) in reversed(self.keys.items()):
            if a <= x < a + w and b <= y < b + h:
                self.mouse = key
                self.window.input_note("mouse", key, True)
                return

    def release(self):
        if self.mouse is not None:
            self.window.input_note("mouse", self.mouse, False)
            self.mouse = None

    def draw(self, area, c, w, h):
        if not hasattr(self, "range") or w < 2 or h < 2:
            return
        theme = Adw.StyleManager.get_default()
        dark = theme.get_dark()
        accent = theme.get_accent_color_rgba()
        self.accent = (accent.red, accent.green, accent.blue)
        self.ink = (0.87, 0.89, 0.93) if dark else (0.18, 0.19, 0.24)
        self.bg = (0.135, 0.145, 0.165) if dark else (0.985, 0.985, 0.99)
        c.set_source_rgb(*self.bg)
        c.paint()
        kh = min(h * 0.5, max(36, round(h * self.window.key_height / 100)))
        span = w * self.window.key_width / 100
        left_edge = (w - span) / 2
        self.top = h - kh
        whites = [k for k in self.range if k % 12 not in BLACK]
        left = -0.30 if self.range.start % 12 in BLACK else 0
        right = len(whites) + (0.30 if (self.range.stop - 1) % 12 in BLACK else 0)
        kw = span / (right - left)
        self.keys = {
            k: (left_edge + (i - left) * kw, self.top, kw, kh)
            for i, k in enumerate(whites)
        }
        for key in self.range:
            if key % 12 in BLACK:
                where = left_edge + (bisect_left(whites, key) - left) * kw
                self.keys[key] = (where - kw * 0.30, self.top, kw * 0.60, kh * 0.60)
        if self.window.cards or self.window.view == "score":
            self.draw_score(c, w, self.top)
        else:
            self.draw_roll(c, left_edge, span, self.top, kw)
        goal = (
            self.window.target()
            if not self.window.cards and self.window.mode not in (2, 3)
            else set()
        )
        if self.window.trial or self.window.cards:
            held = {key for _, key in self.window.sources}
        else:
            held = (
                self.window.playing_keys
                if self.window.listening
                else self.window.exercise.held
            )
        divider = (0.59, 0.61, 0.65) if dark else (0.75, 0.76, 0.79)
        white = (0.83, 0.85, 0.88) if dark else (0.97, 0.972, 0.978)
        c.set_line_width(1.0)
        for key, (x, y, ww, hh) in self.keys.items():
            black = key % 12 in BLACK
            color = (0.10, 0.115, 0.15) if black else white
            if key in held:
                color = (
                    (0.86, 0.34, 0.30)
                    if key in self.window.exercise.wrong and not self.window.listening
                    else (0.16, 0.65, 0.46)
                )
            elif key in goal:
                color = self.accent
            c.set_source_rgb(*color)
            radius = min(4, ww * 0.14)
            box(c, x + 0.5, y + 0.5, max(0.1, ww - 1), max(1, hh - 1), radius)
            c.fill_preserve()
            c.set_source_rgb(*((0.27, 0.28, 0.31) if black else divider))
            c.stroke()
            if key % 12 == 0 and ww > 16:
                self.text(
                    c,
                    note_name(key),
                    x + ww * 0.5,
                    y + hh - 9,
                    min(11, ww * 0.52),
                    (0.22, 0.23, 0.27) if key not in goal | held else (1, 1, 1),
                    True,
                )

    def text(self, c, text, x, y, size, color, center=False):
        c.select_font_face("Adwaita Sans")
        c.set_font_size(size)
        if center:
            x -= c.text_extents(text).width / 2
        c.set_source_rgb(*color)
        c.move_to(x, y)
        c.show_text(text)

    def draw_roll(self, c, left, w, h, kw):
        window = self.window
        part = window.part
        song = window.song
        tick = window.visual_tick()
        ahead = song.ppq * 6
        to_y = lambda t: h - (t - tick) * h / ahead
        c.save()
        c.rectangle(left, 0, w, h)
        c.clip()
        for key, (x, _, width, _) in self.keys.items():
            if key % 12 in BLACK:
                c.set_source_rgba(*self.ink, 0.035)
                c.rectangle(x, 0, width, h)
                c.fill()
            elif key % 12 == 0:
                c.set_source_rgba(*self.ink, 0.14)
                c.rectangle(x, 0, 1, h)
                c.fill()
        for bar in range(
            song.bar_at(tick), min(len(song.bars) - 1, song.bar_at(tick + ahead) + 1)
        ):
            a, b = song.bars[bar : bar + 2]
            meter = song.meters[max(t for t in song.meters if t <= a)]
            beat = song.ppq * 4 / meter[1]
            for i in range(math.ceil((b - a) / beat)):
                py = to_y(a + i * beat)
                c.set_source_rgba(*self.ink, 0.18 if not i else 0.075)
                c.rectangle(left, round(py), w, 1)
                c.fill()
                if not i and 0 <= py <= h:
                    self.text(c, str(bar + 1), left + 8, py - 5, 10, self.ink)
        first = bisect_left(part.starts, tick - part.longest)
        last = bisect_right(part.starts, tick + ahead)
        for n in part.notes[first:last]:
            if n.end <= tick or n.key not in self.keys:
                continue
            x, _, width, _ = self.keys[n.key]
            if n.key % 12 not in BLACK:
                width = kw * 0.61
                x += kw * 0.195
            bottom = min(h, to_y(n.start))
            top = max(-4, to_y(n.end) + 1.4)
            if bottom < 0:
                continue
            if n.start <= tick < n.end:
                c.set_source_rgb(*self.accent)
            else:
                c.set_source_rgba(
                    *((0.47, 0.36, 0.78) if n.key < 60 else self.accent), 0.55
                )
            box(c, x + 0.7, top, max(1, width - 1.4), max(3, bottom - top), 3)
            c.fill()
        c.set_source_rgb(*self.accent)
        c.rectangle(left, h - 2, w, 2)
        c.fill()
        c.restore()

    def draw_score(self, c, w, h):
        win = self.window
        try:
            if self.sheet is None:
                self.sheet = Notation()
            if win.cards:
                key = win.cards.card
                if self.svg_key != key:
                    self.svg_data = self.sheet.card(*key)
                ids = []
            else:
                tick = win.visual_tick()
                bar = win.song.bar_at(tick)
                count = (
                    max(1, min(6, int(w // 380)))
                    if w >= 760
                    else (2 if w >= 620 else 1)
                )
                offset = max(0, bar - win.block[0])
                first = min(win.block[1], win.block[0] + offset - offset % count)
                count = min(count, win.block[1] - first + 1)
                key = (win.part, first, count)
                if self.svg_key != key:
                    self.svg_data, self.ids = self.sheet.system(
                        win.song, win.part, first, count
                    )
                idx = min(
                    bisect_right(win.part.step_ticks, tick) - 1, len(win.part.steps) - 1
                )
                ids = (
                    self.ids.get(
                        win.part.steps[
                            min(win.trial.index, len(win.part.steps) - 1)
                            if win.trial
                            else max(idx, 0)
                        ].tick,
                        [],
                    )
                    if win.target()
                    else []
                )
            if self.svg_key != key:
                self.svg_key = key
                self.style_key = None
            style = (tuple(ids), self.ink, self.accent)
            if self.style_key != style:
                rgb = lambda color: (
                    "#" + "".join(f"{round(x * 255):02x}" for x in color)
                )
                css = "svg {color:" + rgb(self.ink) + ";fill:" + rgb(self.ink) + ";}"
                if ids:
                    css += (
                        ",".join("#" + ident for ident in ids)
                        + " {color:"
                        + rgb(self.accent)
                        + ";fill:"
                        + rgb(self.accent)
                        + ";}"
                    )
                # Each highlight has its own user stylesheet. Reusing the styled
                # handle can accumulate selectors for notes played earlier.
                self.handle = Rsvg.Handle.new_from_data(self.svg_data)
                self.handle.set_stylesheet(css.encode())
                self.style_key = style
            _, _, _, _, _, vb = self.handle.get_intrinsic_dimensions()
            z = min((w - 24) / vb.width, (h - 20) / vb.height, 3.2)
            if z <= 0:
                return
            width, height = vb.width * z, vb.height * z
            scale = self.get_scale_factor()
            raster_key = (key, style, width, height, scale)
            if self.raster_key != raster_key:
                # Replay SVG glyph transforms on an image surface before GTK
                # records the drawing for its GPU renderer.
                surface = cairo.ImageSurface(
                    cairo.FORMAT_ARGB32,
                    math.ceil(width * scale),
                    math.ceil(height * scale),
                )
                surface.set_device_scale(scale, scale)
                rect = Rsvg.Rectangle()
                rect.width, rect.height = width, height
                self.handle.render_document(cairo.Context(surface), rect)
                self.raster, self.raster_key = surface, raster_key
            c.set_source_surface(
                self.raster, round((w - width) / 2), round((h - height) / 2)
            )
            c.paint()
        except Exception as exc:
            self.text(c, "Не удалось показать ноты", w / 2, h / 2, 16, self.ink, True)
            if self.display_error != str(exc):
                self.display_error = str(exc)
                import logging

                logging.getLogger(__name__).exception("Cannot render score")
