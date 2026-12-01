"""Receive performance events and play them through FluidSynth or an ALSA MIDI output."""

import ctypes as C
import re
from ctypes.util import find_library
from pathlib import Path

import rtmidi


PEDALS = (64, 66, 67)
ROUTES = {
    "auto": "Автоматически",
    "computer": "Только компьютер",
    "instrument": "Только пианино",
    "both": "Компьютер и пианино",
}


def is_instrument_port(name):
    client = name.split(":", 1)[0]
    return client not in (
        "Midi Through",
        "Этюд",
        "Этюд · выход",
        "System",
    ) and not client.startswith("PipeWire-")


class Input:
    def __init__(self):
        self.port = None
        self.name = None
        self.error = ""

    def scan(self):
        if not Path("/dev/snd/seq").exists():
            self.close()
            self.error = "Системный вход ALSA MIDI недоступен."
            return []
        try:
            if self.port is None:
                self.port = rtmidi.MidiIn(rtapi=rtmidi.API_LINUX_ALSA, name="Этюд")
                self.port.ignore_types(sysex=True, timing=True, active_sense=True)
            names = self.port.get_ports()
            self.error = ""
            return [n for n in names if is_instrument_port(n)]
        except (RuntimeError, rtmidi.RtMidiError) as e:
            self.close()
            self.error = str(e)
            return []

    def choose(self, name):
        if self.port is None:
            return False
        self.port.close_port()
        self.name = None
        if name is None:
            return True
        try:
            idx = self.port.get_ports().index(name)
            self.port.open_port(idx, "Пианино")
            self.name = name
            return True
        except (ValueError, RuntimeError, rtmidi.RtMidiError) as e:
            self.error = str(e)
            return False

    def read(self):
        if not self.name:
            return
        try:
            for _ in range(512):
                item = self.port.get_message()
                if not item:
                    break
                msg = item[0]
                if len(msg) >= 3:
                    kind = msg[0] & 0xF0
                    if kind in (0x80, 0x90):
                        yield "note", msg[0] & 15, msg[1], msg[2] if kind == 0x90 else 0
                    elif kind == 0xB0 and msg[1] in PEDALS:
                        yield "pedal", msg[0] & 15, msg[1], msg[2]
                    elif kind == 0xB0 and msg[1] in (120, 121, 123):
                        yield "reset", msg[0] & 15, msg[1], 0
        except (RuntimeError, rtmidi.RtMidiError):
            self.close()

    def close(self):
        if self.port is not None:
            self.port.close_port()
        self.port = self.name = None

    @staticmethod
    def identity(name):
        return re.sub(r"\s+\d+:\d+$", "", name)

    @staticmethod
    def label(name):
        return Input.identity(name).split(":", 1)[-1].strip()


class Piano:
    def __init__(self):
        self.lib = self.settings = self.synth = self.driver = None
        self.error = None

    def start(self, audio=True):
        if self.synth:
            return True
        if self.error:
            return False
        try:
            font = next(
                (
                    p
                    for p in (
                        Path("/usr/share/soundfonts/FluidR3_GM.sf2"),
                        Path("/usr/share/soundfonts/default.sf2"),
                        Path("/usr/share/sounds/sf2/FluidR3_GM.sf2"),
                    )
                    if p.is_file()
                ),
                None,
            )
            if not font:
                raise RuntimeError("Для прослушивания нужен звуковой банк FluidR3 GM.")
            self.lib = C.CDLL(find_library("fluidsynth") or "libfluidsynth.so.3")
            ptr, string, integer = C.c_void_p, C.c_char_p, C.c_int
            for name, result, args in (
                ("new_fluid_settings", ptr, []),
                ("delete_fluid_settings", None, [ptr]),
                ("fluid_settings_setstr", integer, [ptr, string, string]),
                ("new_fluid_synth", ptr, [ptr]),
                ("delete_fluid_synth", None, [ptr]),
                ("fluid_synth_sfload", integer, [ptr, string, integer]),
                ("new_fluid_audio_driver", ptr, [ptr, ptr]),
                ("delete_fluid_audio_driver", None, [ptr]),
                ("fluid_synth_cc", integer, [ptr, integer, integer, integer]),
                ("fluid_synth_noteon", integer, [ptr, integer, integer, integer]),
                ("fluid_synth_noteoff", integer, [ptr, integer, integer]),
                ("fluid_synth_all_sounds_off", integer, [ptr, integer]),
            ):
                fn = getattr(self.lib, name)
                fn.argtypes, fn.restype = args, result
            self.settings = self.lib.new_fluid_settings()
            if not self.settings:
                raise RuntimeError("Не удалось создать синтезатор.")
            self.lib.fluid_settings_setstr(
                self.settings, b"audio.driver", b"pulseaudio"
            )
            self.synth = self.lib.new_fluid_synth(self.settings)
            if (
                not self.synth
                or self.lib.fluid_synth_sfload(self.synth, bytes(font), 1) < 0
            ):
                raise RuntimeError("Не удалось открыть звуковой банк.")
            if audio:
                self.driver = self.lib.new_fluid_audio_driver(self.settings, self.synth)
                if not self.driver:
                    raise RuntimeError(
                        "Не удалось открыть аудиовыход. Проверь устройство вывода звука."
                    )
            return True
        except (OSError, RuntimeError) as e:
            self.error = str(e)
            self.close()
            return False

    def note(self, key, velocity):
        if self.synth:
            if velocity:
                self.lib.fluid_synth_noteon(self.synth, 0, key, velocity)
            else:
                self.lib.fluid_synth_noteoff(self.synth, 0, key)

    def pedal(self, control, value):
        if self.synth:
            self.lib.fluid_synth_cc(self.synth, 0, control, value)

    def click(self):
        if self.synth:
            self.lib.fluid_synth_noteon(self.synth, 9, 76, 82)

    def hush(self):
        if self.synth:
            self.lib.fluid_synth_all_sounds_off(self.synth, 0)
            self.lib.fluid_synth_all_sounds_off(self.synth, 9)

    def close(self):
        if self.driver:
            self.lib.delete_fluid_audio_driver(self.driver)
        if self.synth:
            self.lib.delete_fluid_synth(self.synth)
        if self.settings:
            self.lib.delete_fluid_settings(self.settings)
        self.driver = self.synth = self.settings = None


class SoundOutput:
    def __init__(self, mode="auto"):
        self.mode = mode
        self.local = Piano()
        self.out = self.name = None
        self.error = ""
        self.pedals = {}

    @property
    def external(self):
        return self.mode in ("instrument", "both")

    def ports(self):
        if not self.external or not Path("/dev/snd/seq").exists():
            return []
        try:
            if self.out is None:
                self.out = rtmidi.MidiOut(
                    rtapi=rtmidi.API_LINUX_ALSA, name="Этюд · выход"
                )
            return [n for n in self.out.get_ports() if is_instrument_port(n)]
        except (RuntimeError, rtmidi.RtMidiError):
            self.disconnect()
            return []

    def choose(self, wanted, names):
        if wanted == self.name:
            return
        self.disconnect()
        if wanted and self.out and wanted in names:
            try:
                self.out.open_port(self.out.get_ports().index(wanted), "Звук пианино")
                self.name = wanted
            except (ValueError, RuntimeError, rtmidi.RtMidiError):
                self.name = None

    def send(self, message):
        if self.name:
            try:
                self.out.send_message(message)
            except (RuntimeError, rtmidi.RtMidiError):
                self.name = None
                self.disconnect()

    def start(self):
        if self.mode != "instrument":
            was_running = bool(self.local.synth)
            if self.local.start():
                if not was_running:
                    for cc, value in self.pedals.items():
                        self.local.pedal(cc, value)
                return True
            self.error = self.local.error
        if self.external and self.name:
            return True
        if self.mode == "instrument":
            self.error = "Выбери подключённое пианино в меню MIDI-выхода."
        return False

    def note(self, key, velocity):
        if self.mode != "instrument":
            self.local.note(key, velocity)
        if self.external:
            self.send([0x90 if velocity else 0x80, key, velocity])

    def pedal(self, control, value):
        if self.pedals.get(control, 0) == value:
            return
        self.pedals[control] = value
        if self.mode != "instrument":
            self.local.pedal(control, value)
        if self.external:
            self.send([0xB0, control, value])

    def click(self):
        if self.mode != "instrument":
            self.local.click()
        if self.external:
            self.send([0x99, 76, 80])
            self.send([0x89, 76, 0])

    def hush(self):
        for cc in PEDALS:
            self.pedal(cc, 0)
        self.local.hush()
        if self.external:
            self.send([0xB0, 120, 0])
            self.send([0xB9, 120, 0])

    def disconnect(self):
        if self.name:
            self.hush()
        if self.out:
            try:
                self.out.close_port()
            except (RuntimeError, rtmidi.RtMidiError):
                pass
        self.name = None

    def close(self):
        self.disconnect()
        self.out = None
        self.local.close()
