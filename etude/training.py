"""Timed attempts and sight-reading drills, independent of GTK and wall clocks."""

import random
from bisect import bisect_left, bisect_right
from math import ceil

from .song import Note, Part, Song


class Trial:
    def __init__(self, song, part, first_bar, last_bar, speed, rhythm=False):
        self.song = song
        self.part = part
        self.first_bar = self.restart_bar = first_bar
        self.end = song.bars[last_bar + 1]
        self.speed = speed
        self.rhythm = rhythm
        self.attempt = self.best = 0

    def begin(self, now):
        song, part, speed = self.song, self.part, self.speed
        self.start = song.bars[self.restart_bar]
        self.times = [
            (song.time(step.tick) - song.time(self.start)) / speed
            for step in part.steps
        ]
        meter = song.meters[max(t for t in song.meters if t <= self.start)]
        tempo = song.tempos[max(0, bisect_right(song.tempo_ticks, self.start) - 1)]
        self.beat = tempo / 1e6 * 4 / meter[1] / speed
        self.count_in = min(4, meter[0])
        self.attempt += 1
        self.index = bisect_left(part.step_ticks, self.start)
        self.hit = set()
        self.zero = now + self.beat * self.count_in
        self.phase = "count"
        self.reason = ""
        self.tick = self.start
        self.remaining = self.count_in
        self.beat_id = None

    def window(self):
        gaps = [0.18]
        if self.index:
            gaps.append((self.times[self.index] - self.times[self.index - 1]) * 0.48)
        if self.index + 1 < len(self.times):
            gaps.append((self.times[self.index + 1] - self.times[self.index]) * 0.48)
        return min(gaps)

    def fail(self, reason, now):
        self.phase = "miss"
        self.reason = reason
        self.restart_at = now + 1.15
        self.best = max(self.index, self.best)

    def update(self, now):
        if self.phase == "miss":
            if now >= self.restart_at:
                self.begin(now)
            return
        if self.phase == "win":
            return
        elapsed = now - self.zero
        self.tick = self.song.tick_at(self.song.time(self.start) + elapsed * self.speed)
        if elapsed < 0:
            self.tick = self.start
            self.phase = "count"
            self.remaining = ceil(-elapsed / self.beat)
            self.beat_id = ("count", self.remaining)
        else:
            self.phase = "play"
            self.remaining = 0
            bar = self.song.bar_at(self.tick)
            origin = self.song.bars[bar]
            meter = self.song.meters[max(t for t in self.song.meters if t <= origin)]
            self.beat_id = (
                bar,
                int((self.tick - origin) / (self.song.ppq * 4 / meter[1])),
            )
        if self.index < len(self.times) and self.expired(elapsed):
            self.fail("Пропущен удар" if self.rhythm else "Пропущена нота", now)

    def expired(self, elapsed):
        return elapsed > self.times[self.index] + self.window()

    def input(self, key, down, now):
        self.update(now)
        if self.phase not in ("play", "count"):
            return
        if not down:
            self.hit.discard(key)
            return
        elapsed = now - self.zero
        early = self.times[self.index] - self.window()
        if elapsed < early:
            if elapsed >= 0:
                self.fail("Слишком рано", now)
            return
        target = self.part.steps[self.index].keys
        if not self.rhythm and key not in target:
            self.fail("Другая нота", now)
            return
        self.hit.add(key)
        if self.rhythm or target <= self.hit:
            self.index += 1
            self.hit.clear()
            self.best = max(self.best, self.index)
            if self.index == len(self.times):
                self.phase = "win"
                self.tick = self.part.steps[-1].tick


class PracticeRun(Trial):
    # The score at the end uses a narrower band than the playable interval.
    ON_TIME = 0.120
    GRACE = 0.200

    def __init__(self, song, part, first_bar, last_bar, speed, rewind_bars):
        super().__init__(song, part, first_bar, last_bar, speed)
        self.rewind_bars = rewind_bars
        self.down = set()
        self.wait_for_release = False
        self.durations = [{} for _ in part.steps]
        for n in part.notes:
            slot = self.durations[bisect_left(part.step_ticks, n.start)]
            length = (song.time(n.end) - song.time(n.start)) / speed
            slot[n.key] = max(slot.get(n.key, 0), length)
        self.deviations = {}
        self.completed_steps = set()

    def begin(self, now, first_step=None):
        super().begin(now)
        if first_step is not None:
            self.index = first_step
        self.phase = "ready"
        self.tick = self.part.steps[self.index].tick
        self.beat_id = None
        self.pending_offsets = {}

    def update(self, now):
        if self.phase != "ready":
            super().update(max(now, self.zero) if self.phase == "play" else now)

    def fail(self, reason, now):
        bar = self.song.bar_at(self.part.steps[self.index].tick)
        self.restart_bar = max(self.restart_bar, bar - self.rewind_bars)
        self.begin(now)
        self.reason = reason
        self.wait_for_release = bool(self.down)

    def release(self, key):
        self.down.discard(key)
        if not self.down:
            self.wait_for_release = False

    def expired(self, elapsed):
        offset = elapsed - self.times[self.index]
        next_gap = (
            self.times[self.index + 1] - self.times[self.index]
            if self.index + 1 < len(self.times)
            else float("inf")
        )
        return any(
            offset > min(duration, next_gap) + self.GRACE
            for key, duration in self.durations[self.index].items()
            if key not in self.hit
        )

    def input(self, key, down, now):
        attempt = self.attempt
        if down:
            self.down.add(key)
        else:
            self.release(key)
        self.update(now)
        if not down or self.wait_for_release or self.attempt != attempt:
            return
        if self.phase not in ("ready", "play") or key in self.hit:
            return
        target = self.part.steps[self.index].keys
        anchor = self.phase == "ready"
        if key not in target:
            self.fail("Другая нота", now)
            return
        if anchor:
            self.reason = ""
            self.zero = now - self.times[self.index]
            self.phase = "play"
        offset = now - self.zero - self.times[self.index]
        if self.index:
            gap = self.times[self.index] - self.times[self.index - 1]
            if offset < -min(self.GRACE, gap / 2):
                return
        self.hit.add(key)
        self.pending_offsets[key] = None if anchor else abs(offset)
        if target != self.hit:
            return
        for pitch, deviation in self.pending_offsets.items():
            ident = (self.index, pitch)
            if deviation is None:
                self.deviations.pop(ident, None)
            else:
                self.deviations[ident] = deviation
        self.completed_steps.add(self.index)
        self.hit.clear()
        self.pending_offsets.clear()
        self.index += 1
        if self.index == len(self.times):
            self.tick = self.part.steps[-1].tick
            self.phase = "win"

    def result(self):
        played = sum(len(self.part.steps[i].keys) for i in self.completed_steps)
        lines = [f"Сыграно нот — {played}", f"Возвратов — {self.attempt - 1}"]
        errors = self.deviations.values()
        if errors:
            hits = sum(e <= self.ON_TIME for e in errors)
            lines += [
                f"В пределах ±120 мс — {hits} из {len(errors)}",
                f"Среднее отклонение — {round(1000 * sum(errors) / len(errors))} мс",
            ]
        return "\n".join(lines)


def reading_drill(rng=None):
    rng = rng or random.SystemRandom()
    parts = []
    pool = [k for k in range(43, 80) if k % 12 in (0, 2, 4, 5, 7, 9, 11)]
    for name, keys in [
        ("Оба ключа", pool),
        ("Скрипичный ключ", [k for k in pool if k >= 60]),
        ("Басовый ключ", [k for k in pool if k < 60]),
    ]:
        notes = []
        for i in range(12):
            pitch = rng.choice([k for k in keys if not notes or k != notes[-1].key])
            notes.append(Note(i * 480, (i + 1) * 480, pitch, 80))
        parts.append(Part(name, notes))
    return Song("Чтение с листа", 480, parts)


class NoteCards:
    CLEFS = ("Оба ключа", "Скрипичный ключ", "Басовый ключ")

    def __init__(self, selection=0, rng=None):
        self.rng = rng or random.SystemRandom()
        self.pool = [
            (clef, pitch)
            for i, (clef, keys) in enumerate(
                (("G", range(60, 82)), ("F", range(41, 61))), 1
            )
            if selection in (0, i)
            for pitch in keys
            if pitch % 12 in (0, 2, 4, 5, 7, 9, 11)
        ]
        self.queue = []
        self.correct = self.answered = 0
        self.missed = self.revealed = False
        self.card = None
        self.advance()

    def advance(self):
        if len(self.queue) < 3:
            batch = self.pool.copy()
            self.rng.shuffle(batch)
            last = self.queue[-1] if self.queue else self.card
            if batch[0] == last:
                batch[0], batch[-1] = batch[-1], batch[0]
            self.queue.extend(batch)
        if self.missed or self.revealed:
            self.queue = [card for card in self.queue if card != self.card]
            self.queue.insert(2, self.card)
        self.card = self.queue.pop(0)
        self.missed = self.revealed = False

    def strike(self, key):
        if key != self.card[1]:
            self.missed = True
            return
        self.correct += int(not self.missed and not self.revealed)
        self.answered += 1
        self.advance()
