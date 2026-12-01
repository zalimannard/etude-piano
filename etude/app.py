import json
import logging
import struct
import sys
import time
from bisect import bisect_left, bisect_right
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from .arrange import shift_hands, simplify
from .board import Board, note_name
from .options import (
    APPEARANCE_CSS,
    KEYBOARDS,
    appearance_selector,
    block_menu,
    percent_control,
)
from .song import Note, Part, Practice, demo, load_song
from .sound import PEDALS, ROUTES, Input, SoundOutput
from .training import NoteCards, PracticeRun, Trial, reading_drill

APP_ID = "io.github.zalimannard.Etude"
THEMES = {
    "system": Adw.ColorScheme.DEFAULT,
    "light": Adw.ColorScheme.FORCE_LIGHT,
    "dark": Adw.ColorScheme.FORCE_DARK,
}
TIMED_MODES = (1, 2, 4)
STATE = Path(GLib.get_user_state_dir()) / "etude" / "practice.json"
# GTK hardware codes on Linux retain the physical piano layout in Russian.
PC_KEYS = {
    38: 0,
    25: 1,
    39: 2,
    26: 3,
    40: 4,
    41: 5,
    28: 6,
    42: 7,
    29: 8,
    43: 9,
    30: 10,
    44: 11,
    45: 12,
}


def icon_button(icon, tip, handler):
    b = Gtk.Button(icon_name=icon, tooltip_text=tip)
    b.connect("clicked", lambda *_: handler())
    return b


def spaced(box, left=20, top=0):
    box.set_margin_start(left)
    box.set_margin_end(left)
    box.set_margin_top(top)
    box.set_margin_bottom(top)
    return box


def read_state():
    try:
        s = json.loads(STATE.read_text())
        return s if isinstance(s, dict) else {}
    except (OSError, ValueError):
        return {}


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(
            application=app, title="Этюд", default_width=950, default_height=650
        )
        self.settings = read_state()

        def bounded(key, default, low, high):
            value = self.settings.get(key)
            return max(low, min(high, value)) if type(value) is int else default

        self.key_height = bounded("key_height", 23, 10, 48)
        self.key_width = bounded("key_width", 100, 50, 100)
        self.rewind_bars = bounded("rewind_bars", 2, 2, 3)
        self.theme = self.settings.get("theme", "system")
        if not isinstance(self.theme, str) or self.theme not in THEMES:
            self.theme = "system"
        Adw.StyleManager.get_default().set_color_scheme(THEMES[self.theme])
        saved_recent = self.settings.get("recent", [self.settings.get("path")])
        self.recent = (
            [v for v in saved_recent if isinstance(v, str) and Path(v).is_absolute()][
                :8
            ]
            if isinstance(saved_recent, list)
            else []
        )
        self.original_song = self.easy_song = None
        self.easy = False
        self.closed = False
        self.loader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="midi-file")
        self.request = 0
        self.pending = None
        self.path = None
        self.input = Input()
        route = self.settings.get("sound_route")
        self.piano = SoundOutput(
            route if isinstance(route, str) and route in ROUTES else "auto"
        )
        self.output_preference = self.settings.get("output_port", "auto")
        if not isinstance(self.output_preference, str):
            self.output_preference = "auto"
        self.live_pedals = {}
        stored_octaves = self.settings.get("hand_octaves", {})
        self.hand_octaves = (
            {
                k: tuple(v)
                for k, v in stored_octaves.items()
                if isinstance(v, list)
                and len(v) == 2
                and all(type(n) is int and -2 <= n <= 2 for n in v)
            }
            if isinstance(stored_octaves, dict)
            else {}
        )
        self.syncing_octaves = False
        self.mode = 0
        self.trial = None
        self.saved_piece = None
        self.cards = None
        self.muted_attempt = 0
        self.block = (0, 0)
        self.last_beat = None
        self.quiz_misses = 0
        self.keyboard_index = self.settings.get("keyboard", 0)
        if self.keyboard_index not in range(len(KEYBOARDS)):
            self.keyboard_index = 0
        saved_first = self.settings.get("first_key", 48)
        self.first_key = (
            max(0, min(116, saved_first)) if isinstance(saved_first, int) else 48
        )
        saved_count = self.settings.get("key_count", 37)
        self.key_count = (
            max(12, min(128 - self.first_key, saved_count))
            if isinstance(saved_count, int)
            else min(37, 128 - self.first_key)
        )
        self.device_preference = self.settings.get("input", "auto")
        if not isinstance(self.device_preference, str):
            self.device_preference = "auto"
        self.sources = {}
        self.pc_notes = {}
        self.octave = 4
        self.listening = False
        self.playing_keys = set()
        self.view = self.settings.get("view", "roll")
        self.updating = False
        self.next_scan = 0
        self.song = demo()
        self.part_index = 1
        self.part = self.song.parts[1]
        self.exercise = Practice(self.part)

        self.toast = Adw.ToastOverlay()
        self.set_content(self.toast)
        toolbar = Adw.ToolbarView()
        self.toast.set_child(toolbar)
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)
        self.open_button = Adw.SplitButton(
            icon_name="document-open-symbolic",
            tooltip_text="Открыть MIDI-файл (Ctrl+O)",
        )
        self.open_button.set_dropdown_tooltip("Открыть недавнее")
        self.open_button.connect("clicked", lambda *_: self.open_dialog())
        self.recent_menu = Gio.Menu()
        self.open_button.set_menu_model(self.recent_menu)
        self.refresh_recent()
        header.pack_start(self.open_button)
        self.tabs = Gtk.Box()
        self.tabs.add_css_class("linked")
        self.roll_tab = Gtk.ToggleButton(label="Дорожка")
        self.score_tab = Gtk.ToggleButton(label="Ноты")
        self.score_tab.set_group(self.roll_tab)
        for tab, mode in ((self.roll_tab, "roll"), (self.score_tab, "score")):
            tab.connect("toggled", self.switch_view, mode)
            self.tabs.append(tab)
        header.set_title_widget(self.tabs)
        menu = Gio.Menu()
        appearance = Gio.MenuItem.new(None, None)
        appearance.set_attribute_value("custom", GLib.Variant("s", "appearance"))
        menu.append_item(appearance)
        menu.append("Открыть учебный этюд", "win.demo")
        menu.append("Как играть", "win.help")
        options = Gtk.MenuButton(
            icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Меню"
        )
        self.options = options
        options.get_popover().add_child(
            appearance_selector(self.theme, self.change_theme), "appearance"
        )
        header.pack_end(options)
        self.midi_menu = Gtk.MenuButton(
            icon_name="input-keyboard-symbolic",
            tooltip_text="Экранная клавиатура и вход MIDI",
        )
        header.pack_end(self.midi_menu)
        self.make_device_menu()

        content = spaced(
            Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12), 20, 14
        )
        toolbar.set_content(content)
        title_row = Gtk.Box(spacing=8)
        text = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER
        )
        self.title_label = Gtk.Label(xalign=0, ellipsize=3)
        self.title_label.add_css_class("title-2")
        self.position = Gtk.Label(xalign=0)
        self.position.add_css_class("dim-label")
        text.append(self.title_label)
        text.append(self.position)
        title_row.append(text)
        self.parts_model = Gtk.StringList.new([])
        self.part_menu = Gtk.DropDown(
            model=self.parts_model,
            valign=Gtk.Align.CENTER,
            tooltip_text="Партия для репетиции",
        )
        self.part_menu.connect("notify::selected", self.select_part)
        title_row.append(self.part_menu)
        self.card_clef = Gtk.DropDown.new_from_strings(NoteCards.CLEFS)
        self.card_clef.set_tooltip_text("Ключ для нотных карточек")
        self.card_clef.set_visible(False)
        self.card_clef.connect("notify::selected", self.change_card_clef)
        title_row.append(self.card_clef)
        content.append(title_row)
        practice_row = Gtk.Box(spacing=6)
        self.modes = Gtk.DropDown.new_from_strings(
            ["Разбор", "Испытание", "Ритм", "Чтение нот", "Практика", "Нотные карточки"]
        )
        self.modes.set_tooltip_text("Режим репетиции")
        self.modes.connect("notify::selected", self.select_mode)
        practice_row.append(self.modes)
        self.block_button = block_menu(self)
        practice_row.append(self.block_button)
        self.click_track = Gtk.ToggleButton(
            icon_name="alarm-symbolic", tooltip_text="Метроном"
        )
        self.click_track.set_active(True)
        practice_row.append(self.click_track)
        self.difficulty = Gtk.DropDown.new_from_strings(["Оригинал", "Легко"])
        self.difficulty.set_tooltip_text("Сложность аранжировки")
        self.difficulty.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Сложность аранжировки"]
        )
        self.difficulty.connect("notify::selected", self.change_difficulty)
        practice_row.append(self.difficulty)
        self.card_hint = Gtk.Button(label="Показать ответ")
        self.card_hint.set_visible(False)
        self.card_hint.connect("clicked", self.reveal_card)
        practice_row.append(self.card_hint)
        content.append(practice_row)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        card.add_css_class("card")
        card.set_overflow(Gtk.Overflow.HIDDEN)
        self.board = Board(self)
        self.board.set_focusable(True)
        self.board.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Партия и экранная клавиатура"]
        )
        card.append(self.board)
        content.append(card)
        status = Gtk.Box(spacing=8)
        self.cue = Gtk.Label(xalign=0, ellipsize=3, hexpand=True)
        self.cue.add_css_class("heading")
        self.input_status = Gtk.Label(xalign=1, ellipsize=3)
        self.input_status.add_css_class("dim-label")
        status.append(self.cue)
        status.append(self.input_status)
        content.append(status)
        self.seekbar = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 1)
        self.seekbar.set_draw_value(False)
        self.seekbar.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Позиция в партии"]
        )
        self.seekbar.connect("value-changed", self.scrub)
        content.append(self.seekbar)
        transport = self.transport = Gtk.Box(spacing=6)
        self.prev = icon_button(
            "go-previous-symbolic",
            "Предыдущий шаг",
            lambda: self.go(self.exercise.index - 1),
        )
        self.next = icon_button(
            "go-next-symbolic",
            "Следующий шаг",
            lambda: self.go(self.exercise.index + 1),
        )
        restart = icon_button(
            "media-skip-backward-symbolic", "С начала", lambda: self.go(0)
        )
        for b in (restart, self.prev, self.next):
            transport.append(b)
        transport.append(Gtk.Box(hexpand=True))
        self.speed = Gtk.DropDown.new_from_strings(
            ["50 %", "75 %", "100 %", "125 %", "150 %"]
        )
        self.speed.set_tooltip_text("Темп воспроизведения и испытания")
        self.speed.set_selected(2)
        self.speed.connect("notify::selected", self.change_speed)
        transport.append(self.speed)
        self.listen = Gtk.Button()
        self.listen.add_css_class("suggested-action")
        self.listen.connect("clicked", lambda *_: self.toggle_listen())
        self.listen.set_child(
            Adw.ButtonContent(
                icon_name="media-playback-start-symbolic", label="Послушать"
            )
        )
        transport.append(self.listen)
        content.append(transport)
        for name, handler in (
            ("open", self.open_dialog),
            ("demo", self.open_demo),
            ("help", self.help),
        ):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda a, v, fn=handler: fn())
            self.add_action(a)
        recent_action = Gio.SimpleAction.new("recent", GLib.VariantType.new("s"))
        recent_action.connect(
            "activate",
            lambda _, path: self.open_file(Gio.File.new_for_path(path.get_string())),
        )
        self.add_action(recent_action)
        easy_action = Gio.SimpleAction.new("easy", None)
        easy_action.connect("activate", lambda *_: self.difficulty.set_selected(1))
        self.add_action(easy_action)
        app.set_accels_for_action("win.open", ["<Primary>o"])
        app.set_accels_for_action("win.help", ["F1"])
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.key_down)
        keys.connect("key-released", self.key_up)
        self.board.add_controller(keys)
        self.board.connect("notify::has-focus", self.focus_changed)
        drop = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
        drop.connect("drop", self.on_drop)
        self.add_controller(drop)
        self.connect("close-request", self.close_window)
        (self.score_tab if self.view == "score" else self.roll_tab).set_active(True)
        self.set_song(self.song, None, 1)
        Adw.StyleManager.get_default().connect_object(
            "notify::dark", lambda board, *_: board.queue_draw(), self.board
        )
        Adw.StyleManager.get_default().connect_object(
            "notify::accent-color", lambda board, *_: board.queue_draw(), self.board
        )
        self.timer = GLib.timeout_add(16, self.frame)
        self.board.grab_focus()

    def change_theme(self, theme):
        self.theme = theme
        Adw.StyleManager.get_default().set_color_scheme(THEMES[theme])
        self.save_state()

    def refresh_recent(self):
        self.recent_menu.remove_all()
        items = Gio.Menu()
        if not self.recent:
            items.append("Пока нет открытых файлов", "win.no-recent")
        for path in self.recent:
            file = Path(path)
            label = (
                file.name
                if sum(Path(p).name == file.name for p in self.recent) == 1
                else path
            )
            item = Gio.MenuItem.new(label.replace("_", "__"), None)
            item.set_action_and_target_value("win.recent", GLib.Variant("s", path))
            items.append_item(item)
        self.recent_menu.append_section("Открыть недавнее", items)

    def set_dimension(self, name, value):
        setattr(self, name, value)
        self.board.queue_draw()
        self.save_state()

    def make_device_menu(self):
        pop = Gtk.Popover()
        fields = spaced(
            Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9), 12, 12
        )
        fields.append(Gtk.Label(label="Вход MIDI", xalign=0, css_classes=["heading"]))
        self.device_model = Gtk.StringList.new(
            ["Автовыбор", "Только экранная клавиатура"]
        )
        self.devices = Gtk.DropDown(model=self.device_model)
        self.devices.connect("notify::selected", self.device_changed)
        fields.append(self.devices)
        self.device_hint = Gtk.Label(wrap=True, xalign=0, max_width_chars=32)
        self.device_hint.add_css_class("dim-label")
        fields.append(self.device_hint)
        fields.append(Gtk.Separator())
        fields.append(
            Gtk.Label(label="Где звучит пианино", xalign=0, css_classes=["heading"])
        )
        self.routes = Gtk.DropDown.new_from_strings(list(ROUTES.values()))
        self.routes.set_selected(list(ROUTES).index(self.piano.mode))
        self.routes.connect("notify::selected", self.change_route)
        fields.append(self.routes)
        self.output_model = Gtk.StringList.new(["Автовыбор MIDI-выхода"])
        self.outputs = Gtk.DropDown(
            model=self.output_model, tooltip_text="MIDI-выход пианино"
        )
        self.outputs.connect("notify::selected", self.change_output)
        fields.append(self.outputs)
        self.route_hint = Gtk.Label(
            xalign=0, wrap=True, max_width_chars=32, css_classes=["dim-label"]
        )
        fields.append(self.route_hint)
        self.pedal_label = Gtk.Label(xalign=0, css_classes=["dim-label"])
        fields.append(self.pedal_label)
        self.update_pedal_label()
        self.octave_menu = Gtk.Expander(label="Октавы партий")
        octaves = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=6)
        self.octave_spins = []
        for hand in ("Правая рука", "Левая рука"):
            row = Gtk.Box(spacing=8)
            row.append(Gtk.Label(label=hand, xalign=0, hexpand=True))
            spin = Gtk.SpinButton.new_with_range(-2, 2, 1)
            spin.set_numeric(True)
            spin.update_property([Gtk.AccessibleProperty.LABEL], [hand])
            spin.connect("value-changed", self.change_octaves)
            self.octave_spins.append(spin)
            row.append(spin)
            octaves.append(row)
        self.octave_menu.set_child(octaves)
        fields.append(self.octave_menu)
        fields.append(Gtk.Separator())
        fields.append(
            Gtk.Label(label="Показывать клавиши", xalign=0, css_classes=["heading"])
        )
        self.keyboard_choice = Gtk.DropDown.new_from_strings([k[0] for k in KEYBOARDS])
        self.keyboard_choice.set_selected(self.keyboard_index)
        self.keyboard_choice.connect("notify::selected", self.change_keyboard)
        fields.append(self.keyboard_choice)
        self.custom_keys = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        for label, widget_name, upper, value in [
            ("Первая клавиша", "first_spin", 116, self.first_key),
            ("Количество", "count_spin", 128 - self.first_key, self.key_count),
        ]:
            row = Gtk.Box(spacing=8)
            row.append(Gtk.Label(label=label, xalign=0, hexpand=True))
            spin = Gtk.SpinButton.new_with_range(
                0 if widget_name == "first_spin" else 12, upper, 1
            )
            spin.set_value(value)
            spin.set_numeric(True)
            row.append(spin)
            self.custom_keys.append(row)
            setattr(self, widget_name, spin)
        self.custom_hint = Gtk.Label(xalign=0, css_classes=["dim-label"])
        self.custom_hint.set_text(
            note_name(self.first_key)
            + " — "
            + note_name(self.first_key + self.key_count - 1)
        )
        self.custom_keys.append(self.custom_hint)
        self.first_spin.connect("value-changed", self.custom_range)
        self.count_spin.connect("value-changed", self.custom_range)
        self.custom_keys.set_visible(self.keyboard_index == len(KEYBOARDS) - 1)
        fields.append(self.custom_keys)
        self.height_scale = percent_control(
            fields,
            "Высота клавиш",
            10,
            48,
            self.key_height,
            lambda v: self.set_dimension("key_height", v),
        )
        self.width_scale = percent_control(
            fields,
            "Ширина клавиатуры",
            50,
            100,
            self.key_width,
            lambda v: self.set_dimension("key_width", v),
        )
        scroller = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            propagate_natural_height=True,
            max_content_height=500,
        )
        scroller.set_child(fields)
        pop.set_child(scroller)
        self.midi_menu.set_popover(pop)

    def change_route(self, selector, *_):
        self.stop_listen()
        self.clear_source()
        self.piano.disconnect()
        self.piano.mode = list(ROUTES)[selector.get_selected()]
        self.warned_sound = False
        self.scan(force=True)
        self.save_state()

    def change_output(self, selector, *_):
        if not self.updating:
            index = selector.get_selected()
            if index < len(self.output_choices):
                self.stop_listen()
                self.clear_source()
                self.output_preference = self.output_choices[index]
                self.scan(force=True)
                self.save_state()

    def scan_output(self):
        names = self.piano.ports()
        pref = self.output_preference
        choices = ["auto", *names]
        if pref != "auto" and pref not in names:
            pref = next(
                (n for n in names if Input.identity(n) == Input.identity(pref)), pref
            )
            self.output_preference = pref
            if pref not in names:
                choices.append(pref)
        if getattr(self, "output_choices", None) != choices:
            self.output_choices = choices
            self.updating = True
            labels = ["Автовыбор MIDI-выхода", *(Input.label(n) for n in names)]
            if pref not in ["auto", *names]:
                labels.append(Input.label(pref) + " · отключено")
            self.output_model.splice(0, self.output_model.get_n_items(), labels)
            self.outputs.set_selected(choices.index(pref))
            self.updating = False
        wanted = self.input.name if pref == "auto" else pref
        self.piano.choose(wanted if wanted in names else None, names)
        self.outputs.set_visible(self.piano.external)
        hint = "Включи Local Control на пианино. Его клавиши звучат на инструменте, экранные клавиши и прослушивание — на компьютере."
        if self.piano.mode != "auto":
            hint = "На Casio CDP-S160 выключи Local Control: удерживай FUNCTION и нажми Ля6. Для игры без приложения включи его тем же сочетанием."
            if self.piano.external and not self.piano.name:
                hint = "MIDI-выход пианино не подключён. " + hint
        self.route_hint.set_text(hint)

    def update_pedal_label(self):
        held = any(
            cc == 64 and value >= 64 for (_, cc), value in self.live_pedals.items()
        )
        self.pedal_label.set_text(
            "Педаль сустейна нажата" if held else "Педаль сустейна отпущена"
        )

    def midi_pedal(self, channel, control, value):
        self.live_pedals[channel, control] = value
        if self.piano.mode != "auto" and not self.listening:
            self.piano.pedal(control, self.pedal_level(control))
        self.update_pedal_label()

    def pedal_level(self, control):
        return max(
            (v for (_, cc), v in self.live_pedals.items() if cc == control), default=0
        )

    def sync_octaves(self, shifts):
        self.syncing_octaves = True
        for spin, value in zip(self.octave_spins, shifts):
            spin.set_value(value)
        self.syncing_octaves = False

    def change_octaves(self, *_):
        if self.syncing_octaves or self.mode in (3, 5):
            return
        base = self.easy_song if self.easy else self.original_song
        shifts = tuple(spin.get_value_as_int() for spin in self.octave_spins)
        key = self.path or "demo"
        before = self.hand_octaves.get(key, (0, 0))
        tick = self.visual_tick()
        try:
            changed = shift_hands(base, *shifts)
        except ValueError as exc:
            self.sync_octaves(before)
            self.notify(str(exc))
            return
        self.hand_octaves[key] = shifts
        self.show_song(changed, self.path, self.part_index, block=self.block)
        self.go(min(len(self.part.steps) - 1, bisect_left(self.part.step_ticks, tick)))
        self.save_state()

    def arranged_song(self, base, path):
        key = path or "demo"
        shifts = self.hand_octaves.get(key, (0, 0)) if self.mode != 3 else (0, 0)
        try:
            song = shift_hands(base, *shifts)
        except ValueError as exc:
            self.notify(str(exc))
            shifts = self.hand_octaves[key] = (0, 0)
            song = base
        self.sync_octaves(shifts)
        return song

    def custom_range(self, *_):
        self.first_key = self.first_spin.get_value_as_int()
        self.count_spin.set_range(12, 128 - self.first_key)
        self.key_count = self.count_spin.get_value_as_int()
        self.custom_hint.set_text(
            note_name(self.first_key)
            + " — "
            + note_name(self.first_key + self.key_count - 1)
        )
        self.board.reset()
        self.refresh()

    def change_keyboard(self, widget, _):
        self.keyboard_index = widget.get_selected()
        self.custom_keys.set_visible(self.keyboard_index == len(KEYBOARDS) - 1)
        self.board.reset()
        self.refresh()

    def select_mode(self, widget, _):
        new = widget.get_selected()
        if new == self.mode:
            return
        self.cancel_trial()
        self.stop_listen()
        previous = self.mode
        if previous == 5:
            self.clear_source()
            self.cards = None
        self.mode = new
        if new == 3:
            self.saved_piece = (
                self.original_song,
                self.path,
                self.part_index,
                self.exercise.index,
                self.block,
                self.view,
                self.easy,
            )
            self.score_tab.set_active(True)
            self.quiz_misses = 0
            self.set_song(reading_drill(), None, 0)
        elif previous == 3 and self.saved_piece:
            song, path, idx, step, block, view, easy = self.saved_piece
            self.saved_piece = None
            self.set_song(song, path, idx, step, block, easy=easy)
            (self.score_tab if view == "score" else self.roll_tab).set_active(True)
        is_cards = new == 5
        if is_cards:
            self.clear_source()
            self.cards = NoteCards(self.card_clef.get_selected())
            self.title_label.set_text("Узнай ноту на стане")
            self.set_title("Нотные карточки — Этюд")
        elif previous == 5:
            self.title_label.set_text(self.song.title)
            self.set_title(f"{self.song.title} — Этюд")
        self.octave_menu.set_sensitive(new not in (3, 5))
        self.card_clef.set_visible(is_cards)
        self.card_hint.set_visible(is_cards)
        self.part_menu.set_visible(not is_cards and len(self.song.parts) > 1)
        self.tabs.set_visible(not is_cards)
        self.transport.set_visible(not is_cards)
        self.seekbar.set_visible(not is_cards)
        self.tabs.set_sensitive(new != 3)
        if is_cards or previous == 5:
            self.board.reset()
        self.board.grab_focus()
        self.refresh()

    def change_card_clef(self, widget, *_):
        if self.cards:
            self.clear_source()
            self.cards = NoteCards(widget.get_selected())
            self.board.reset()
            self.refresh()
            self.board.grab_focus()

    def reveal_card(self, *_):
        self.cards.revealed = True
        self.refresh()
        self.board.grab_focus()

    def set_block(self, first, last):
        if first > last:
            self.notify("Последний такт должен идти после первого или совпадать с ним.")
            return False
        full = self.song.parts[self.part_index]
        lo, hi = self.song.bars[first], self.song.bars[last + 1]
        if bisect_left(full.step_ticks, lo) == bisect_left(full.step_ticks, hi):
            self.notify("В этих тактах выбранной партии нет вступлений.")
            return False
        self.block = (first, last)
        self.use_part(self.part_index, 0)
        return True

    def cancel_trial(self):
        if self.trial:
            self.trial = None
            self.piano.hush()
            self.exercise.clear_keys()
            self.last_beat = None

    def start_trial(self, from_key=False):
        if not from_key:
            self.clear_source()
        if self.click_track.get_active() and not self.piano.start():
            self.notify(self.piano.error)
            self.click_track.set_active(False)
        self.last_beat = None
        if self.mode == 4:
            self.muted_attempt = 0
            self.trial = PracticeRun(
                self.song, self.part, *self.block, self.ratio(), self.rewind_bars
            )
            step = self.exercise.index if self.exercise.target else 0
            self.trial.begin(time.monotonic(), first_step=step)
        else:
            self.trial = Trial(
                self.song, self.part, *self.block, self.ratio(), rhythm=self.mode == 2
            )
            self.trial.begin(time.monotonic())
        self.board.grab_focus()
        self.refresh()

    def notify(self, msg):
        self.toast.add_toast(Adw.Toast.new(msg))

    def open_dialog(self):
        f = Gtk.FileFilter()
        f.set_name("MIDI-файлы")
        f.add_suffix("mid")
        f.add_suffix("midi")
        f.add_mime_type("audio/midi")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(f)
        dialog = Gtk.FileDialog(
            title="Открыть MIDI-файл", filters=filters, default_filter=f
        )

        def done(obj, result):
            try:
                file = obj.open_finish(result)
                if file:
                    self.open_file(file)
            except GLib.Error as err:
                if not err.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                    self.notify("Не удалось открыть файл")

        dialog.open(self, None, done)

    def on_drop(self, target, file, x, y):
        self.open_file(file)
        return True

    def open_file(self, file, resume=False):
        path = file.get_path()
        if not path:
            self.notify("Сохрани MIDI-файл на компьютере и открой его ещё раз.")
            return
        self.request += 1
        token = self.request
        if self.pending:
            self.pending.cancel()
        job = self.loader.submit(load_song, path)
        self.pending = job

        def ready(future):
            if self.closed or token != self.request:
                return False
            try:
                song = future.result()
            except (
                OSError,
                EOFError,
                ValueError,
                KeyError,
                IndexError,
                struct.error,
            ) as e:
                logging.getLogger(__name__).info("MIDI import: %s", e)
                msg = (
                    str(e)
                    if isinstance(e, ValueError)
                    and str(e).startswith(("В ", "У ", "Временная"))
                    else "Файл не удалось прочитать. Проверь, что это обычный MIDI-файл."
                )
                self.notify(msg)
                return False
            idx = self.settings.get("part", 0) if resume else 0
            step = self.settings.get("step", 0) if resume else 0
            if self.mode in (3, 5):
                self.modes.set_selected(0)
            self.set_song(
                song,
                path,
                idx,
                step,
                self.settings.get("block") if resume else None,
                easy=(
                    self.settings.get("easy") is True
                    and self.settings.get("path") == path
                ),
            )
            self.recent = [path, *(p for p in self.recent if p != path)][:8]
            self.refresh_recent()
            self.save_state()
            return False

        job.add_done_callback(lambda future: GLib.idle_add(ready, future))

    def open_demo(self):
        self.request += 1
        if self.mode in (3, 5):
            self.modes.set_selected(0)
        self.set_song(demo(), None, 1)

    def set_song(self, song, path, part_index, step=0, block=None, easy=False):
        self.original_song = song
        self.easy_song = simplify(song) if easy else None
        self.easy = easy
        self.difficulty.set_selected(int(easy))
        self.show_song(
            self.arranged_song(self.easy_song if easy else song, path),
            path,
            part_index,
            step,
            block,
        )

    def change_difficulty(self, widget, *_):
        easy = bool(widget.get_selected())
        if self.easy == easy or self.mode == 3:
            return
        tick = self.visual_tick()
        full_block = self.block == (
            0,
            self.song.bar_at(self.song.parts[self.part_index].end - 1),
        )
        block = None if full_block else self.block
        if easy and self.easy_song is None:
            self.easy_song = simplify(self.original_song)
        self.easy = easy
        song = self.easy_song if easy else self.original_song
        self.show_song(self.arranged_song(song, self.path), self.path, 0, block=block)
        self.go(min(len(self.part.steps) - 1, bisect_left(self.part.step_ticks, tick)))
        self.save_state()

    def show_song(self, song, path, part_index, step=0, block=None):
        self.cancel_trial()
        self.stop_listen()
        self.clear_source()
        self.song, self.path = song, path
        self.title_label.set_text(song.title)
        self.set_title(f"{song.title} — Этюд")
        self.updating = True
        self.parts_model.splice(
            0, self.parts_model.get_n_items(), [p.name for p in song.parts]
        )
        idx = (
            part_index
            if isinstance(part_index, int) and 0 <= part_index < len(song.parts)
            else 0
        )
        self.part_menu.set_selected(idx)
        self.part_menu.set_visible(len(song.parts) > 1)
        self.updating = False
        end = song.bar_at(song.parts[idx].end - 1)
        self.block = (0, end)
        if (
            isinstance(block, (list, tuple))
            and len(block) == 2
            and all(isinstance(v, int) for v in block)
            and 0 <= block[0] <= block[1] <= end
        ):
            self.block = tuple(block)
        self.use_part(idx, step if isinstance(step, int) else 0)

    def select_part(self, widget, _):
        if not self.updating:
            idx = widget.get_selected()
            if idx < len(self.song.parts):
                tick = self.visual_tick()
                base = self.song.parts[idx]
                end = self.song.bar_at(base.end - 1)
                if (
                    self.block
                    == (0, self.song.bar_at(self.song.parts[self.part_index].end - 1))
                    or self.block[0] > end
                ):
                    self.block = (0, end)
                else:
                    self.block = (self.block[0], min(end, self.block[1]))
                self.use_part(idx, 0)
                self.go(
                    min(
                        len(self.part.steps) - 1,
                        bisect_left(self.part.step_ticks, tick),
                    )
                )
                self.board.grab_focus()

    def use_part(self, idx, step):
        self.cancel_trial()
        self.stop_listen()
        self.clear_source()
        self.part_index = idx
        self.part = self.song.parts[idx]
        last = self.song.bar_at(self.part.end - 1)
        if self.block != (0, last):
            a, b = self.song.bars[self.block[0]], self.song.bars[self.block[1] + 1]
            subset = [
                Note(n.start, min(n.end, b), n.key, n.velocity)
                for n in self.part.notes
                if a <= n.start < b
            ]
            if subset:
                self.part = Part(self.part.name, subset)
            else:
                self.block = (0, last)
                self.notify(
                    "В этом фрагменте нет нот выбранной партии. Открыта вся партия."
                )
        self.block_button.set_label(
            f"Такты {self.block[0] + 1}–{self.block[1] + 1}"
            if self.block[0] != self.block[1]
            else f"Такт {self.block[0] + 1}"
        )
        self.exercise = Practice(self.part)
        self.exercise.seek(step)
        self.board.reset()
        self.updating = True
        self.seekbar.set_range(0, len(self.part.steps))
        self.updating = False
        self.refresh()

    def switch_view(self, button, mode):
        if button.get_active():
            self.view = mode
            if hasattr(self, "board"):
                self.board.queue_draw()
                self.board.grab_focus()

    def go(self, step):
        if self.cards:
            return
        self.cancel_trial()
        self.stop_listen()
        self.exercise.seek(step)
        self.refresh()
        self.board.grab_focus()

    def scrub(self, bar):
        if not self.updating:
            self.go(round(bar.get_value()))

    def visual_tick(self):
        if self.trial:
            return self.trial.tick
        if self.listening:
            return self.play_tick
        if self.exercise.target:
            return self.part.steps[self.exercise.index].tick
        return self.part.end

    def target(self):
        if self.mode == 4 and self.trial:
            if self.trial.phase in ("miss", "win"):
                return set()
            return self.part.steps[self.trial.index].keys - self.trial.hit
        if self.trial:
            return (
                self.part.steps[self.trial.index].keys
                if self.trial.index < len(self.part.steps)
                else set()
            )
        return self.playing_keys if self.listening else self.exercise.target

    def refresh(self):
        if self.cards:
            self.position.set_label(
                f"С первого раза — {self.cards.correct} из {self.cards.answered}"
            )
            self.block_button.set_visible(False)
            self.click_track.set_visible(False)
            self.difficulty.set_visible(False)
            if self.cards.revealed:
                cue = "Сыграй " + note_name(self.cards.card[1])
            elif self.cards.missed:
                cue = "Другая клавиша · попробуй ещё раз"
            else:
                cue = "Сыграй ноту на стане"
            if self.cards.card[1] not in self.board.range:
                cue += " · вне видимого диапазона"
            self.card_hint.set_sensitive(not self.cards.revealed)
            self.cue.set_label(cue)
            self.cue.set_tooltip_text(cue)
            self.board.queue_draw()
            return
        steps = self.part.steps
        i = (
            min(len(steps), bisect_right(self.part.step_ticks, self.visual_tick()))
            if self.listening
            else min(self.exercise.index + 1, len(steps))
        )
        tr = self.trial
        if tr:
            i = min(len(steps), tr.index + 1)
        bar = (
            self.song.bar_at(max(self.song.bars[self.block[0]], self.visual_tick())) + 1
        )
        self.position.set_label(
            f"Такт {min(bar, self.block[1] + 1)} из {self.song.bar_at(self.song.parts[self.part_index].end - 1) + 1}  ·  Шаг {i} из {len(steps)}"
        )
        if tr:
            if tr.phase == "ready":
                names = " + ".join(note_name(k) for k in sorted(self.target()))
                if tr.reason:
                    if self.muted_attempt != tr.attempt:
                        self.piano.hush()
                        self.muted_attempt = tr.attempt
                    instruction = (
                        "отпусти клавиши" if tr.wait_for_release else f"сыграй {names}"
                    )
                    text = f"{tr.reason} · повтор с такта {tr.restart_bar + 1} · {instruction}"
                else:
                    text = f"Начни, когда будешь готов · {names}"
            elif tr.phase == "count":
                text = f"Вступай через {tr.remaining}"
            elif tr.phase == "miss":
                text = f"{tr.reason} · повтор с такта {tr.restart_bar + 1}"
            elif tr.phase == "win":
                text = f"Фрагмент пройден · попыток: {tr.attempt}"
            else:
                text = f"Попытка {tr.attempt}  ·  {tr.index} из {len(steps)}"
        elif self.listening:
            text = "Прослушивание"
        elif self.mode == 3:
            text = (
                (
                    "Сыграй выделенную ноту"
                    if not self.exercise.wrong
                    else "Другая нота · попробуй ещё раз"
                )
                if self.exercise.target
                else f"12 нот прочитано · ошибок: {self.quiz_misses}"
            )
        elif self.mode == 4:
            names = " + ".join(note_name(k) for k in sorted(self.target()))
            text = (
                f"Сыграй {names}, чтобы начать"
                if names
                else "Нажми «Начать», чтобы повторить"
            )
        elif self.mode in TIMED_MODES:
            text = (
                "Сыграй фрагмент в темпе"
                if self.mode == 1
                else "Отстучи ритм любой клавишей"
            )
        elif not self.exercise.target:
            text = "Партия пройдена"
        else:
            text = "Сыграй  " + "  +  ".join(
                note_name(k) for k in sorted(self.exercise.target)
            )
        if self.mode in TIMED_MODES:
            label = (
                "Ещё раз"
                if tr and tr.phase == "win"
                else "Остановить"
                if tr
                else "Начать"
            )
        elif self.mode == 3:
            label = "Новые ноты"
        else:
            label = "Остановить" if self.listening else "Послушать"
        icon = (
            "media-playback-stop-symbolic"
            if self.listening or (tr and tr.phase != "win")
            else "view-refresh-symbolic"
            if self.mode == 3
            else "media-playback-start-symbolic"
        )
        self.listen.get_child().set_label(label)
        self.listen.get_child().set_icon_name(icon)
        self.click_track.set_visible(self.mode in TIMED_MODES)
        self.click_track.set_sensitive(not tr)
        self.block_button.set_visible(self.mode != 3)
        self.difficulty.set_visible(self.mode != 3)
        self.speed.set_visible(self.mode != 3)
        self.speed.set_sensitive(not tr)
        self.seekbar.set_sensitive(not tr)
        if self.mode not in (2, 3) and any(
            k not in self.board.range for k in self.target()
        ):
            text += " · за пределами клавиатуры"
        self.cue.set_label(text)
        self.cue.set_tooltip_text(text)
        self.prev.set_sensitive(not tr and self.exercise.index > 0)
        self.next.set_sensitive(not tr and bool(self.exercise.target))
        self.updating = True
        self.seekbar.set_value(
            max(0, i - 1) if self.listening or tr else self.exercise.index
        )
        self.updating = False
        self.board.queue_draw()

    def clear_source(self, source=None):
        for origin, key in list(self.sources):
            if (
                source is None
                or origin == source
                or (source == "midi" and str(origin).startswith("midi:"))
            ):
                self.input_note(origin, key, False, clearing=True)
        if source == "midi":
            self.live_pedals.clear()
            self.update_pedal_label()
            self.piano.hush()
        if source is None:
            self.exercise.clear_keys()
            self.piano.hush()
        if source in (None, "pc"):
            self.pc_notes.clear()

    def input_note(self, origin, key, down, clearing=False, velocity=82):
        if (
            self.mode == 4
            and not self.trial
            and down
            and not clearing
            and key in self.exercise.target
        ):
            self.start_trial(from_key=True)
        ident = origin, key
        was = any(k == key for _, k in self.sources)

        def plays_here(pressed_by):
            return self.piano.mode != "auto" or not str(pressed_by).startswith("midi")

        was_audible = any(k == key and plays_here(src) for src, k in self.sources)
        if down and ident not in self.sources:
            self.sources[ident] = True
        elif not down and ident in self.sources:
            del self.sources[ident]
        else:
            return
        if self.listening:
            return
        sounding = any(k == key for _, k in self.sources)
        audible = any(k == key and plays_here(src) for src, k in self.sources)
        if was_audible != audible:
            waiting = self.mode == 4 and self.trial and self.trial.wait_for_release
            if down and not waiting:
                if self.piano.start():
                    if self.piano.mode != "auto":
                        for cc in PEDALS:
                            self.piano.pedal(cc, self.pedal_level(cc))
                    self.piano.note(key, velocity)
                elif not getattr(self, "warned_sound", False):
                    self.warned_sound = True
                    self.notify(self.piano.error)
            else:
                self.piano.note(key, 0)
        now = sounding
        if clearing:
            if not now:
                if isinstance(self.trial, PracticeRun):
                    self.trial.release(key)
                self.exercise.held.discard(key)
                self.exercise.struck.discard(key)
                self.exercise.wrong.discard(key)
        elif self.cards:
            if down and not was:
                if key != self.cards.card[1]:
                    self.exercise.wrong.add(key)
                self.cards.strike(key)
                self.refresh()
            elif not sounding:
                self.exercise.wrong.discard(key)
        elif was != now and self.trial:
            phase = self.trial.phase
            self.trial.input(key, now, time.monotonic())
            self.refresh()
            if self.mode == 4 and phase != "win" and self.trial.phase == "win":
                result = Adw.AlertDialog(
                    heading="Фрагмент пройден", body=self.trial.result()
                )
                result.add_response("ok", "Готово")
                result.present(self)
        elif was != now and self.mode in TIMED_MODES:
            if now:
                self.exercise.held.add(key)
            else:
                self.exercise.held.discard(key)
        elif was != now and self.mode == 3:
            if now and self.exercise.target and key not in self.exercise.target:
                self.quiz_misses += 1
            self.exercise.input(key, now)
            self.refresh()
        elif was != now and self.exercise.input(key, now):
            self.refresh()
        self.board.queue_draw()

    def key_down(self, ctrl, val, code, state):
        if state & (
            Gdk.ModifierType.CONTROL_MASK
            | Gdk.ModifierType.ALT_MASK
            | Gdk.ModifierType.SUPER_MASK
        ):
            return False
        if code in PC_KEYS:
            if code not in self.pc_notes:
                key = 12 * (self.octave + 1) + PC_KEYS[code]
                self.pc_notes[code] = key
                self.input_note("pc", key, True)
            return True
        if val == Gdk.KEY_space:
            if self.mode == 2 and self.trial and self.trial.phase != "win":
                if code not in self.pc_notes:
                    self.pc_notes[code] = 60
                    self.input_note("pc", 60, True)
            else:
                self.toggle_listen()
            return True
        if val in (Gdk.KEY_Left, Gdk.KEY_Right):
            self.go(self.exercise.index + (1 if val == Gdk.KEY_Right else -1))
            return True
        if code in (52, 53):
            self.octave = max(0, min(8, self.octave + (1 if code == 53 else -1)))
            self.notify(f"Клавиатура компьютера · {note_name(12 * (self.octave + 1))}")
            return True
        return False

    def key_up(self, ctrl, val, code, state):
        if code in self.pc_notes:
            self.input_note("pc", self.pc_notes.pop(code), False)

    def focus_changed(self, board, _):
        if not board.has_focus():
            self.clear_source("pc")

    def device_changed(self, widget, _):
        if self.updating:
            return
        i = widget.get_selected()
        if i >= len(self.device_choices):
            return
        self.device_preference = self.device_choices[i]
        self.scan(force=True)
        self.board.grab_focus()

    def scan(self, force=False):
        names = self.input.scan()
        pref = self.device_preference
        # ALSA can assign a different client number after a USB reconnect.
        if pref not in ("auto", "screen") and pref not in names:
            matches = [n for n in names if Input.identity(n) == Input.identity(pref)]
            if len(matches) == 1:
                self.device_preference = pref = matches[0]
        choices = ["auto", "screen"] + names
        if pref not in choices:
            choices.append(pref)
        if force or getattr(self, "device_choices", None) != choices:
            self.device_choices = choices
            labels = ["Автовыбор", "Только экранная клавиатура"] + [
                Input.label(n) for n in names
            ]
            if pref not in ["auto", "screen", *names]:
                labels.append(Input.label(pref) + " · отключено")
            self.updating = True
            self.device_model.splice(0, self.device_model.get_n_items(), labels)
            self.devices.set_selected(choices.index(pref))
            self.updating = False
        wanted = (
            (self.input.name if self.input.name in names else next(iter(names), None))
            if pref == "auto"
            else (pref if pref in names else None)
        )
        if wanted != self.input.name or (
            getattr(self, "last_input", None) and not self.input.name
        ):
            self.clear_source("midi")
            self.input.choose(wanted)
        self.last_input = self.input.name
        self.scan_output()
        label = (
            Input.label(self.input.name) if self.input.name else "Экранная клавиатура"
        )
        self.input_status.set_text(label)
        self.midi_menu.set_tooltip_text("Вход MIDI · " + label)
        self.device_hint.set_text(
            "Пианино подключено"
            if self.input.name
            else (
                "Ввод с пианино выключен"
                if pref == "screen"
                else "Подключи пианино по USB-MIDI. Список обновится автоматически."
            )
        )

    def ratio(self):
        return (0.5, 0.75, 1, 1.25, 1.5)[self.speed.get_selected()]

    def change_speed(self, *_):
        if self.listening:
            now = time.monotonic()
            self.play_time += (now - self.play_clock) * self.play_ratio
            self.play_clock = now
            self.play_ratio = self.ratio()

    def toggle_listen(self):
        if self.cards:
            return
        if self.mode == 3:
            self.quiz_misses = 0
            self.set_song(reading_drill(), None, self.part_index)
            self.board.grab_focus()
            return
        if self.mode in TIMED_MODES:
            if self.trial and self.trial.phase != "win":
                self.cancel_trial()
                self.refresh()
            else:
                self.start_trial()
            return
        if self.listening:
            self.stop_listen()
            self.refresh()
            return
        self.clear_source()
        if not self.piano.start():
            self.notify(self.piano.error)
            return
        tick = self.visual_tick() if self.exercise.target else self.part.steps[0].tick
        events = []
        for n in self.part.notes:
            if n.end > tick:
                events.append((max(tick, n.start), 1, n.key, n.velocity))
                events.append((n.end, 0, n.key, 0))
        self.events = sorted(events)
        self.play_pos = 0
        self.counts = Counter()
        self.play_ratio = self.ratio()
        self.play_time = self.song.time(tick)
        self.play_clock = time.monotonic()
        self.play_tick = tick
        self.listening = True
        self.listen.get_child().set_label("Остановить")
        self.listen.get_child().set_icon_name("media-playback-stop-symbolic")
        self.refresh()

    def stop_listen(self):
        if not self.listening:
            return
        self.listening = False
        self.playing_keys.clear()
        self.piano.hush()
        self.exercise.clear_keys()
        self.listen.get_child().set_label("Послушать")
        self.listen.get_child().set_icon_name("media-playback-start-symbolic")

    def frame(self):
        now = time.monotonic()
        if now >= self.next_scan:
            self.next_scan = now + 2
            self.scan()
        for kind, channel, number, value in self.input.read():
            if kind == "pedal":
                self.midi_pedal(channel, number, value)
            elif kind == "reset":
                for cc in PEDALS:
                    self.midi_pedal(channel, cc, 0)
                if number != 121:
                    self.clear_source(f"midi:{channel}")
            else:
                self.input_note(f"midi:{channel}", number, bool(value), velocity=value)
        if self.trial:
            self.trial.update(now)
            stamp = (self.trial.attempt, self.trial.beat_id)
            if (
                self.trial.phase in ("count", "play")
                and self.last_beat != stamp
                and self.trial.beat_id is not None
            ):
                self.last_beat = stamp
                if self.click_track.get_active():
                    self.piano.click()
            self.refresh()
        if self.listening:
            self.play_tick = self.song.tick_at(
                self.play_time + (now - self.play_clock) * self.play_ratio
            )
            while (
                self.play_pos < len(self.events)
                and self.events[self.play_pos][0] <= self.play_tick
            ):
                _, on, k, vel = self.events[self.play_pos]
                self.play_pos += 1
                self.counts[k] += 1 if on else -1
                if on:
                    self.piano.note(k, vel)
                    self.playing_keys.add(k)
                elif self.counts[k] <= 0:
                    self.piano.note(k, 0)
                    self.playing_keys.discard(k)
            if self.play_pos == len(self.events):
                self.stop_listen()
            self.refresh()
        return GLib.SOURCE_CONTINUE

    def help(self):
        dialog = Adw.AlertDialog(
            heading="Как играть",
            body="Открой MIDI-файл и выбери партию. Сыграй подсвеченные клавиши вместе: правильная нота или аккорд переводят упражнение на следующий шаг.\n\n"
            "Пианино подключается через MIDI. Без него щёлкай по клавишам или нажимай A S D F G H J K. Чёрные клавиши — W E T Y U, смена октавы — Z и X.\n\n"
            "В испытании сыграй выбранные такты без ошибок после отсчёта. Режим «Ритм» принимает любую ноту или пробел. В режиме «Чтение нот» подсказки на клавишах скрыты. Количество видимых клавиш меняется в меню пианино.\n\n"
            "В «Практике» время начинается с первого нажатия. Сыграй каждую подсвеченную ноту, пока она звучит. Короткое нажатие тоже засчитывается. Пропущенная или неверная нота возвращает на два или три такта. В конце появится статистика ритма. Глубину повтора можно выбрать в меню тактов. Вариант «Легко» сохраняет ритм мелодии и оставляет до двух басовых нот на такт. Чтобы играть медленнее, выбери 50 % или 75 % в меню темпа. Можно играть каждой рукой отдельно.\n\n"
            "В «Нотных карточках» на стане видна одна нота. Сыграй её на пианино. Карточка с ошибкой или подсказкой вернётся через две другие.\n\n"
            "В меню с клавиатурой выбери октаву каждой руки и где слышать игру. Педаль сустейна продлевает звучание отпущенных клавиш. При повторной ошибке в том же фрагменте начало повтора сохраняется.\n\n"
            "Стрелки перемещают по партии, пробел включает прослушивание. Переключатель «Ноты» показывает нотную запись, построенную из MIDI.",
        )
        dialog.add_response("ok", "Закрыть")
        dialog.present(self)

    def close_window(self, *_):
        self.cancel_trial()
        self.closed = True
        GLib.source_remove(self.timer)
        self.stop_listen()
        self.piano.close()
        self.input.close()
        self.loader.shutdown(wait=False, cancel_futures=True)
        self.save_state()
        return False

    def save_state(self):
        try:
            STATE.parent.mkdir(parents=True, exist_ok=True)
            if self.mode == 3 and self.saved_piece:
                _, path, part, step, block, view, easy = self.saved_piece
            else:
                easy = self.easy
                path, part, step, block, view = (
                    self.path,
                    self.part_index,
                    self.exercise.index,
                    self.block,
                    self.view,
                )
            data = {
                "view": view,
                "theme": self.theme,
                "sound_route": self.piano.mode,
                "output_port": self.output_preference,
                "hand_octaves": self.hand_octaves,
                "key_width": self.key_width,
                "key_height": self.key_height,
                "rewind_bars": self.rewind_bars,
                "recent": self.recent,
                "easy": easy,
                "input": self.device_preference,
                "path": path,
                "part": part,
                "step": step,
                "block": block,
                "keyboard": self.keyboard_index,
                "first_key": self.first_key,
                "key_count": self.key_count,
            }
            tmp = STATE.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False))
            tmp.replace(STATE)
            self.settings = data
        except OSError:
            logging.getLogger(__name__).warning("Cannot save practice position")


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)

    def do_startup(self):
        Adw.Application.do_startup(self)
        self.provider = Gtk.CssProvider()
        self.provider.load_from_string(APPEARANCE_CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(),
            self.provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def window(self):
        win = self.get_active_window()
        if not win:
            win = Window(self)
        win.present()
        return win

    def do_activate(self):
        existing = self.get_active_window()
        w = self.window()
        if not existing:
            path = w.settings.get("path")
            if isinstance(path, str) and Path(path).is_file():
                w.open_file(Gio.File.new_for_path(path), resume=True)
            elif not path:
                w.set_song(
                    w.original_song,
                    None,
                    w.settings.get("part", 1),
                    w.settings.get("step", 0),
                    w.settings.get("block"),
                    easy=w.settings.get("easy") is True,
                )

    def do_open(self, files, n_files, hint):
        if files:
            self.window().open_file(files[0])


def main():
    GLib.set_application_name("Этюд")
    GLib.set_prgname(APP_ID)
    return App().run(sys.argv)
