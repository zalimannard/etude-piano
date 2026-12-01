"""Reduce the number of simultaneous piano notes while keeping the melody's phrasing."""

import re
from collections import defaultdict
from itertools import groupby, pairwise
from statistics import median

from .song import Note, Part, Song

MELODY_NAME = re.compile(
    r"\b(melody|melodie|lead|vocals?|мелодия|мелодическая|вокал)\b", re.IGNORECASE
)
RIGHT_NAME = re.compile(r"\b(right(?: hand)?|rh|правая)\b", re.IGNORECASE)
BASS_NAME = re.compile(r"\b(bass|left(?: hand)?|lh|бас|левая)\b", re.IGNORECASE)


def melody_track(voices):
    if len(voices) == 1:
        return voices[0]

    def role(part):
        name = part.name.replace("_", " ")
        if BASS_NAME.search(name):
            return -1
        if MELODY_NAME.search(name):
            return 2
        return int(bool(RIGHT_NAME.search(name)))

    best_role = max(map(role, voices))
    pool = [p for p in voices if role(p) == best_role]
    # Ignore a short, high flourish when choosing between unlabeled tracks.
    floor = max(len(p.steps) for p in pool) / 8
    return max(
        (p for p in pool if len(p.steps) >= floor),
        key=lambda p: median(max(s.keys) for s in p.steps),
    )


def hand_boundary(part):
    # Infer a split only from widely spaced simultaneous notes. A solo melody
    # crossing middle C, including one played legato, is still a single line.
    boundaries = []
    for step in part.steps:
        keys = sorted(step.keys)
        if keys[0] < 60 <= keys[-1]:
            low, high = max(pairwise(keys), key=lambda pair: pair[1] - pair[0])
            if high - low >= 7:
                boundaries.append((low + high) / 2)
    return median(boundaries) if boundaries else None


def melody_notes(part, split):
    upper, bass = [], []
    for _, group in groupby(part.notes, key=lambda n: n.start):
        chord = list(group)
        top = max(chord, key=lambda n: (n.key, n.end))
        if split is not None:
            low = chord[0]
            if top.key < split and (not upper or upper[-1].key - top.key >= 7):
                bass.append(low)
                continue
            if low.key < split and top.key - low.key >= 7:
                bass.append(low)
        upper.append(top)
    return upper, bass


def one_at_a_time(notes):
    result = []
    for i, n in enumerate(notes):
        if i + 1 < len(notes) and n.end > notes[i + 1].start:
            n = Note(n.start, notes[i + 1].start, n.key, n.velocity)
        result.append(n)
    return result


def simple_bass(song, notes):
    bars = defaultdict(list)
    for start, group in groupby(notes, key=lambda n: n.start):
        bars[song.bar_at(start)].append(min(group, key=lambda n: (n.key, -n.end)))
    result = []
    for bar, attacks in bars.items():
        if len(attacks) <= 2:
            result.extend(attacks)
            continue
        a, b = song.bars[bar : bar + 2]
        result.append(attacks[0])
        later = next((n for n in attacks[1:] if 2 * n.start >= a + b), None)
        if later is not None:
            result.append(later)
    return one_at_a_time(result)


def simplify(song):
    lead = melody_track(song.voices)
    others = [p for p in song.voices if p is not lead]
    upper, bass = melody_notes(lead, None if others else hand_boundary(lead))
    if others:
        # Use a single bass line so that attacks from a pad or counter-melody
        # are not interleaved with it.
        labeled = [p for p in others if BASS_NAME.search(p.name.replace("_", " "))]
        backing = min(
            labeled or others, key=lambda p: median(min(s.keys) for s in p.steps)
        )
        if labeled or median(min(s.keys) for s in backing.steps) < median(
            n.key for n in upper
        ):
            bass = backing.notes
    hands = [Part("Правая рука", one_at_a_time(upper))]
    if bass:
        hands.append(Part("Левая рука", simple_bass(song, bass)))
    parts = (
        [Part("Обе руки", (n for hand in hands for n in hand.notes)), *hands]
        if bass
        else hands
    )
    tempos = dict(zip(song.tempo_ticks, song.tempos))
    return Song(
        song.title, song.ppq, parts, tempos, song.meters, song.signatures, voices=hands
    )


def shift_hands(song, right, left):
    if not right and not left:
        return song
    lead = melody_track(song.voices)
    mapped = {}
    for voice in song.voices:
        name = voice.name.replace("_", " ")
        if BASS_NAME.search(name):
            hand = left
        elif RIGHT_NAME.search(name) or MELODY_NAME.search(name):
            hand = right
        elif len(song.voices) == 1:
            hand = None
        else:
            hand = right if voice is lead else left
        for n in voice.notes:
            octaves = hand if hand is not None else (right if n.key >= 60 else left)
            pitch = n.key + 12 * octaves
            if not 0 <= pitch <= 127:
                raise ValueError("Такой сдвиг выведет ноты за пределы MIDI.")
            mapped[id(n)] = Note(n.start, n.end, pitch, n.velocity)
    parts = {
        p: Part(p.name, (mapped[id(n)] for n in p.notes))
        for p in dict.fromkeys([*song.parts, *song.voices])
    }
    return Song(
        song.title,
        song.ppq,
        [parts[p] for p in song.parts],
        dict(zip(song.tempo_ticks, song.tempos)),
        song.meters,
        song.signatures,
        voices=[parts[p] for p in song.voices],
    )
