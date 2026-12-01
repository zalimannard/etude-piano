"""Standard MIDI files, measured time and chord-by-chord practice."""

import math
from bisect import bisect_right
from collections import defaultdict, deque
from dataclasses import dataclass
from fractions import Fraction
from itertools import groupby
from pathlib import Path

import mido


@dataclass(frozen=True)
class Note:
    start: int
    end: int
    key: int
    velocity: int


@dataclass(frozen=True)
class Step:
    tick: int
    keys: frozenset


class Part:
    def __init__(self, name, notes):
        self.name = name
        self.notes = sorted(notes, key=lambda n: (n.start, n.key, n.end))
        self.steps = [
            Step(t, frozenset(n.key for n in group))
            for t, group in groupby(self.notes, key=lambda n: n.start)
        ]
        self.starts = [n.start for n in self.notes]
        self.longest = max(n.end - n.start for n in self.notes)
        self.step_ticks = [s.tick for s in self.steps]
        self.end = max(n.end for n in self.notes)


class BarLines:
    """Index rounded bar positions without allocating an entry for every silent bar."""

    def __init__(self, ticks_per_quarter, meters, end):
        changes = sorted(t for t in meters if t < end)
        self.starts = []
        self.segments = []
        total = 0
        for i, start in enumerate(changes):
            beats, unit = meters[start]
            duration = max(1, Fraction(beats * ticks_per_quarter * 4, unit))
            stop = changes[i + 1] if i + 1 < len(changes) else end
            count = math.ceil(Fraction(stop - start) / duration)
            self.starts.append(total)
            self.segments.append((start, duration))
            total += count
        self.count = total
        self.end = round(start + count * duration)

    def __len__(self):
        return self.count + 1

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self[j] for j in range(*i.indices(len(self)))]
        if i < 0:
            i += len(self)
        if i == self.count:
            return self.end
        if not 0 <= i < self.count:
            raise IndexError(i)
        segment = bisect_right(self.starts, i) - 1
        start, duration = self.segments[segment]
        return round(start + (i - self.starts[segment]) * duration)


class Song:
    def __init__(
        self,
        title,
        ppq,
        parts,
        tempos=None,
        meters=None,
        signatures=None,
        *,
        voices=None,
    ):
        self.title, self.ppq, self.parts = title, ppq, parts
        self.voices = voices if voices is not None else parts[:1]
        self.meters = {0: (4, 4), **(meters or {})}
        self.signatures = {0: "C", **(signatures or {})}
        timings = {0: 500000, **(tempos or {})}
        self.tempo_ticks = sorted(timings)
        self.tempos = [timings[t] for t in self.tempo_ticks]
        self.seconds = [0.0]
        for i, t in enumerate(self.tempo_ticks[1:]):
            self.seconds.append(
                self.seconds[-1]
                + (t - self.tempo_ticks[i]) * self.tempos[i] / (ppq * 1e6)
            )
        self.bars = BarLines(ppq, self.meters, max(p.end for p in parts))

    def time(self, tick):
        i = bisect_right(self.tempo_ticks, tick) - 1
        return self.seconds[i] + (tick - self.tempo_ticks[i]) * self.tempos[i] / (
            self.ppq * 1e6
        )

    def tick_at(self, seconds):
        i = max(0, bisect_right(self.seconds, seconds) - 1)
        return (
            self.tempo_ticks[i]
            + (seconds - self.seconds[i]) * self.ppq * 1e6 / self.tempos[i]
        )

    def bar_at(self, tick):
        return min(len(self.bars) - 2, max(0, bisect_right(self.bars, tick) - 1))


def load_song(path):
    midi = mido.MidiFile(path)
    if midi.type == 2:
        raise ValueError(
            "У этого MIDI-файла независимые последовательности. Экспортируй пьесу в MIDI типа 0 или 1."
        )
    if midi.ticks_per_beat <= 0:
        raise ValueError("Временная шкала SMPTE пока не поддерживается.")
    tempos, meters, signatures = {}, {}, {}
    parts = []
    for track in midi.tracks:
        tick = 0
        sounding = defaultdict(deque)
        notes = defaultdict(list)
        for msg in track:
            tick += msg.time
            if msg.type == "set_tempo" and msg.tempo > 0:
                tempos[tick] = msg.tempo
            elif (
                msg.type == "time_signature"
                and msg.numerator
                and 0 < msg.denominator <= 128
            ):
                meters[tick] = (msg.numerator, msg.denominator)
            elif msg.type == "key_signature":
                signatures[tick] = msg.key
            elif msg.type in ("note_on", "note_off") and msg.channel != 9:
                active = sounding[msg.channel, msg.note]
                if msg.type == "note_on" and msg.velocity:
                    active.append((tick, msg.velocity))
                elif active:
                    start, vol = active.popleft()
                    notes[msg.channel].append(
                        Note(start, max(start + 1, tick), msg.note, vol)
                    )
        for (channel, key), active in sounding.items():
            for start, vol in active:
                notes[channel].append(
                    Note(
                        start,
                        max(start + midi.ticks_per_beat // 4, tick, start + 1),
                        key,
                        vol,
                    )
                )
        for channel, items in sorted(notes.items()):
            name = track.name.strip()
            if name:
                try:
                    name = name.encode("latin1").decode("utf-8")
                except UnicodeError:
                    pass
            else:
                name = f"Партия {len(parts) + 1}"
            if len(notes) > 1:
                name += f" · канал {channel + 1}"
            parts.append(Part(name, items))
    if not parts:
        raise ValueError("В файле нет мелодических нот для пианино.")
    voices = list(parts)
    if len(parts) > 1:
        parts.insert(0, Part("Все партии", (n for p in parts for n in p.notes)))
    elif any(n.key < 60 for n in parts[0].notes) and any(
        n.key >= 60 for n in parts[0].notes
    ):
        notes = parts[0].notes
        parts.extend(
            [
                Part("Верхний регистр · от До4", (n for n in notes if n.key >= 60)),
                Part("Нижний регистр · до Си3", (n for n in notes if n.key < 60)),
            ]
        )
    return Song(
        Path(path).stem,
        midi.ticks_per_beat,
        parts,
        tempos,
        meters,
        signatures,
        voices=voices,
    )


def demo():
    # An original two-hand study in C major.
    ppq = 480
    melody = [60, 64, 67, 72, 71, 67, 65, 62, 64, 67, 69, 65, 67, 62, 60]
    upper = [
        Note(i * ppq, (i + (2 if i == 14 else 1)) * ppq, k, 85)
        for i, k in enumerate(melody)
    ]
    lower = [
        Note(i * ppq, (i + 2) * ppq, k, 65)
        for i, k in zip(range(0, 16, 2), [48, 55, 43, 50, 45, 53, 43, 48])
    ]
    voices = [Part("Правая рука", upper), Part("Левая рука", lower)]
    return Song(
        "Этюд до мажор",
        ppq,
        [
            Part("Обе руки", upper + lower),
            *voices,
        ],
        {0: 750000},
        voices=voices,
    )


class Practice:
    def __init__(self, part):
        self.part = part
        self.held = set()
        self.seek(0)

    def seek(self, index):
        self.index = max(0, min(index, len(self.part.steps)))
        self.struck = set()
        self.wrong = set()

    @property
    def target(self):
        return (
            self.part.steps[self.index].keys
            if self.index < len(self.part.steps)
            else frozenset()
        )

    def input(self, key, down):
        if not down:
            self.held.discard(key)
            self.struck.discard(key)
            self.wrong.discard(key)
        elif key not in self.held:
            self.held.add(key)
            if key in self.target:
                self.struck.add(key)
            else:
                self.wrong.add(key)
        if self.target and self.target <= self.struck and not self.wrong:
            self.seek(self.index + 1)
            return True
        return False

    def clear_keys(self):
        self.held.clear()
        self.struck.clear()
        self.wrong.clear()
