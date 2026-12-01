import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

KEYBOARDS = [
    ("88 · Ля0 — До8", 21, 108),
    ("76 · Ми1 — Соль7", 28, 103),
    ("61 · До2 — До7", 36, 96),
    ("49 · До2 — До6", 36, 84),
    ("37 · До3 — До6", 48, 84),
    ("25 · До4 — До6", 60, 84),
    ("По партии", None, None),
    ("Свой диапазон", None, None),
]


def block_menu(window):
    button = Gtk.MenuButton(tooltip_text="Выбрать такты для репетиции")
    pop = Gtk.Popover()
    fields = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=8,
        margin_top=12,
        margin_bottom=12,
        margin_start=12,
        margin_end=12,
    )
    fields.append(Gtk.Label(label="Фрагмент", xalign=0, css_classes=["heading"]))
    spins = []
    for title in ("Первый такт", "Последний такт"):
        row = Gtk.Box(spacing=12)
        row.append(Gtk.Label(label=title, xalign=0, hexpand=True))
        spin = Gtk.SpinButton.new_with_range(1, 2, 1)
        spin.set_numeric(True)
        row.append(spin)
        fields.append(row)
        spins.append(spin)

    recovery = Gtk.Box(spacing=10)
    recovery.append(Gtk.Label(label="Возврат после ошибки", xalign=0, hexpand=True))
    depth = Gtk.DropDown.new_from_strings(["На 2 такта", "На 3 такта"])
    depth.set_selected(window.rewind_bars - 2)
    depth.update_property([Gtk.AccessibleProperty.LABEL], ["Возврат после ошибки"])

    def change_depth(widget, *_):
        window.rewind_bars = widget.get_selected() + 2
        window.refresh()
        window.save_state()

    depth.connect("notify::selected", change_depth)
    recovery.append(depth)
    fields.append(recovery)

    def sync(*_):
        recovery.set_visible(window.mode == 4)
        depth.set_sensitive(window.trial is None)
        maximum = window.song.bar_at(window.song.parts[window.part_index].end - 1) + 1
        for spin, value in zip(spins, window.block):
            spin.set_range(1, maximum)
            spin.set_value(value + 1)

    pop.connect("show", sync)
    apply = Gtk.Button(label="Применить", css_classes=["suggested-action"])

    def apply_range(*_):
        for spin in spins:
            spin.update()
        if window.set_block(*(s.get_value_as_int() - 1 for s in spins)):
            pop.popdown()

    apply.connect("clicked", apply_range)
    fields.append(apply)
    all_bars = Gtk.Button(label="Вся партия", css_classes=["flat"])

    def reset(*_):
        window.set_block(
            0, window.song.bar_at(window.song.parts[window.part_index].end - 1)
        )
        pop.popdown()

    all_bars.connect("clicked", reset)
    fields.append(all_bars)
    pop.set_child(fields)
    button.set_popover(pop)
    return button


def percent_control(fields, title, low, high, value, on_change):
    row = Gtk.Box(spacing=8)
    row.append(Gtk.Label(label=title, xalign=0, hexpand=True))
    reading = Gtk.Label(label=f"{value} %", css_classes=["dim-label"])
    row.append(reading)
    fields.append(row)
    scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, low, high, 1)
    scale.set_value(value)
    scale.update_property([Gtk.AccessibleProperty.LABEL], [title])

    def changed(widget):
        percent = round(widget.get_value())
        reading.set_label(f"{percent} %")
        on_change(percent)

    scale.connect("value-changed", changed)
    fields.append(scale)
    return scale


def appearance_selector(active, on_change):
    row = Gtk.Box(
        homogeneous=True,
        spacing=8,
        hexpand=True,
        margin_top=6,
        margin_bottom=6,
        margin_start=12,
        margin_end=12,
        css_classes=["etude-appearance"],
    )
    first = None

    def select(widget, name):
        if widget.get_active():
            on_change(name)

    for name, title, align in (
        ("system", "Как в системе", Gtk.Align.START),
        ("light", "Светлая тема", Gtk.Align.CENTER),
        ("dark", "Тёмная тема", Gtk.Align.END),
    ):
        button = Gtk.CheckButton(tooltip_text=title, halign=align, css_classes=[name])
        button.update_property([Gtk.AccessibleProperty.LABEL], [title])
        if first:
            button.set_group(first)
        else:
            first = button
        button.set_active(name == active)
        button.connect("toggled", select, name)
        row.append(button)
    return row


APPEARANCE_CSS = """
.etude-appearance checkbutton {
    min-width: 44px;
    min-height: 44px;
    padding: 0;
    border-radius: 9999px;
    box-shadow: inset 0 0 0 1px alpha(@window_fg_color, 0.24);
}

.etude-appearance checkbutton.system {
    background-image: linear-gradient(135deg, #fafafa 50%, #242424 50%);
}

.etude-appearance checkbutton.light {
    background-color: #fafafa;
}

.etude-appearance checkbutton.dark {
    background-color: #242424;
}

.etude-appearance checkbutton:checked {
    box-shadow: inset 0 0 0 2px @accent_color;
}

.etude-appearance radio {
    min-width: 12px;
    min-height: 12px;
    padding: 2px;
    border: none;
    border-radius: 9999px;
    background: none;
    box-shadow: none;
    -gtk-icon-source: none;
}

.etude-appearance checkbutton:dir(ltr) radio {
    transform: translate(27px, 14px);
}

.etude-appearance checkbutton:dir(rtl) radio {
    transform: translate(-27px, 14px);
}

.etude-appearance radio:checked {
    -gtk-icon-source: -gtk-icontheme("object-select-symbolic");
    background-color: @accent_bg_color;
    color: @accent_fg_color;
}
"""
