import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

import mido

from etude.notation import Notation
from etude.song import Note, Part, Practice, Song, demo, load_song


class MusicTest(unittest.TestCase):
    def test_chord_and_repeated_pitch(self):
        part = Part(
            "test", [Note(0, 480, 60, 80), Note(0, 480, 64, 80), Note(480, 960, 60, 80)]
        )
        play = Practice(part)
        self.assertFalse(play.input(60, True))
        self.assertTrue(play.input(64, True))
        self.assertFalse(play.input(60, True))
        play.input(60, False)
        self.assertTrue(play.input(60, True))
        self.assertFalse(play.target)

    def test_wrong_note_and_early_release(self):
        play = Practice(demo().parts[0])
        for k, down in [(48, True), (48, False), (60, True), (61, True), (48, True)]:
            self.assertFalse(play.input(k, down))
        self.assertTrue(play.input(61, False))

    def test_timing_and_import(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "song.mid"
            m = mido.MidiFile(type=1, ticks_per_beat=480)
            clock = m.add_track()
            clock.append(mido.MetaMessage("time_signature", numerator=3, denominator=4))
            clock.append(mido.MetaMessage("set_tempo", tempo=1000000, time=480))
            tr = m.add_track("Keys")
            for ch in [0, 1, 9]:
                tr.append(mido.Message("note_on", channel=ch, note=60 + ch))
            for ch in [0, 1, 9]:
                tr.append(
                    mido.Message(
                        "note_on",
                        channel=ch,
                        note=60 + ch,
                        velocity=0,
                        time=960 if ch == 0 else 0,
                    )
                )
            m.save(f)
            s = load_song(f)
            self.assertEqual(len(s.parts), 3)
            self.assertEqual(s.parts[0].steps[0].keys, {60, 61})
            self.assertAlmostEqual(s.time(960), 1.5)
            self.assertAlmostEqual(s.tick_at(1.5), 960)
            self.assertEqual(s.bars[:2], [0, 1440])

    def test_engraving_chords_ties_rests_and_accidentals(self):
        parts = [
            Part(
                "test",
                [Note(0, 2440, 49, 80), Note(240, 480, 64, 80), Note(240, 480, 67, 80)],
            )
        ]
        s = Song("test", 480, parts)
        svg, ids = Notation().system(s, parts[0], 0, 2)
        e = ET.fromstring(svg)
        classes = {x.get("class") for x in e.iter()}
        self.assertTrue({"chord", "tie", "rest", "accid"} <= classes)
        self.assertEqual(len(ids[240]), 2)
        present = {x.get("id") for x in e.iter()}
        self.assertTrue(set(ids[0] + ids[240]) <= present)


class EngravingLocaleTest(unittest.TestCase):
    def test_comma_locale_renders_identical_glyph_positions(self):
        import locale
        from threading import Thread

        from etude.engraving_locale import engraving_numbers

        def coordinates():
            song = demo()
            svg, _ = Notation().system(song, song.parts[0], 0, 2)
            doc = ET.fromstring(svg)
            transforms = [node.get("transform") for node in doc.findall(".//{*}use")]
            self.assertTrue(len(transforms) > 10)
            return doc.get("viewBox"), transforms

        prev = locale.setlocale(locale.LC_NUMERIC)
        try:
            locale.setlocale(locale.LC_NUMERIC, "C")
            reference = coordinates()
            for loc in ("ru_RU.UTF-8", "de_DE.UTF-8", "fr_FR.UTF-8"):
                try:
                    locale.setlocale(locale.LC_NUMERIC, loc)
                    break
                except locale.Error:
                    pass
            else:
                self.skipTest("Requires a locale with a comma decimal separator")
            self.assertEqual(locale.localeconv()["decimal_point"], ",")
            self.assertEqual(coordinates(), reference)
            other = []
            with self.assertRaises(RuntimeError), engraving_numbers():
                th = Thread(
                    target=lambda: other.append(locale.localeconv()["decimal_point"])
                )
                th.start()
                th.join()
                raise RuntimeError("engraving interrupted")
            self.assertEqual(other, [","])
            self.assertEqual(locale.localeconv()["decimal_point"], ",")
        finally:
            locale.setlocale(locale.LC_NUMERIC, prev)


class TrainingTest(unittest.TestCase):
    def make_trial(self, rhythm=False):
        from etude.training import Trial

        s = demo()
        tr = Trial(s, s.parts[0], 0, 3, 1, rhythm)
        tr.begin(0)
        return tr

    def test_strict_chords_retries_and_countdown(self):
        tr = self.make_trial()
        tr.input(60, True, 0)
        self.assertEqual(tr.index, 0)
        t = tr.zero
        tr.input(60, True, t)
        tr.input(48, True, t + 0.04)
        self.assertEqual(tr.index, 1)
        tr.input(62, True, t + 0.75)
        self.assertEqual(tr.phase, "miss")
        tr.update(t + 2)
        self.assertEqual((tr.attempt, tr.index, tr.phase), (2, 0, "count"))

    def test_rhythm_completion_and_tempo(self):
        tr = self.make_trial(True)
        for t in tr.times:
            tr.input(31, True, tr.zero + t)
        self.assertEqual(tr.phase, "win")
        tr = self.make_trial(True)
        tr.update(tr.zero + 0.3)
        self.assertEqual(tr.phase, "miss")

    def test_reading_two_clefs_and_keyboard_sizes(self):
        import random

        from etude.options import KEYBOARDS
        from etude.training import reading_drill

        s = reading_drill(random.Random(53))
        self.assertEqual(len(s.parts[0].steps), 12)
        self.assertTrue(all(n.key < 60 for n in s.parts[2].notes))
        self.assertEqual((KEYBOARDS[0][1], KEYBOARDS[0][2]), (21, 108))


class ReductionTest(unittest.TestCase):
    def test_chord_reduction_preserves_pickup_timing_and_bass_rests(self):
        from etude.arrange import simplify

        lead = Part(
            "piano",
            [
                Note(0, 70, 72, 80),
                Note(80, 480, 74, 80),
                Note(480, 960, 79, 80),
                Note(480, 960, 72, 80),
            ],
        )
        backing = Part("bass", [Note(0, 240, 40, 70), Note(480, 960, 44, 70)])
        all_notes = Part("all", lead.notes + backing.notes)
        song = Song(
            "test", 480, [all_notes, lead, backing], {0: 400000}, voices=[lead, backing]
        )
        snapshot = list(song.parts[0].notes)
        easy = simplify(song)
        self.assertEqual(song.parts[0].notes, snapshot)
        self.assertEqual(easy.parts[1].notes, [lead.notes[i] for i in (0, 1, 3)])
        self.assertEqual(easy.parts[2].notes, backing.notes)
        self.assertTrue(all(len(s.keys) <= 2 for s in easy.parts[0].steps))
        self.assertEqual(easy.tempos, [400000])

    def test_single_low_melody_has_no_invented_bass(self):
        from etude.arrange import simplify

        notes = [Note(i * 480, (i + 1) * 480, 45 + i, 70) for i in range(3)]
        easy = simplify(Song("solo", 480, [Part("solo", notes)]))
        self.assertEqual(len(easy.parts), 1)
        self.assertEqual(easy.parts[0].notes, notes)

    def test_swing_triplets_and_climbing_octaves(self):
        from etude.arrange import simplify

        onsets = [0, 288, 480, 768, 1920, 2240, 2560, 2880, 3200, 3520]
        pitches = [62, 64, 67, 65, 81, 84, 88, 96, 100, 108]
        lead = Part("Melody", [Note(t, t + 60, k, 84) for t, k in zip(onsets, pitches)])
        high = Part("Bells", [Note(t, t + 400, 103, 84) for t in onsets])
        s = Song(
            "test", 480, [lead, high], {0: 400000, 1920: 300000}, voices=[lead, high]
        )
        easy = simplify(s)
        self.assertEqual(easy.voices[0].notes, lead.notes)
        self.assertEqual(len(easy.voices), 1)
        self.assertEqual([easy.time(t) for t in onsets], [s.time(t) for t in onsets])

    def test_single_track_sustained_melody_over_bass(self):
        from etude.arrange import simplify

        notes = [
            Note(0, 800, 72, 90),
            Note(0, 170, 45, 70),
            Note(200, 400, 48, 65),
            Note(720, 960, 71, 90),
            Note(960, 1620, 69, 90),
            Note(1100, 1300, 47, 70),
        ]
        easy = simplify(Song("test", 480, [Part("Piano", notes)]))
        self.assertEqual(
            [(n.start, n.end, n.key) for n in easy.voices[0].notes],
            [(0, 720, 72), (720, 960, 71), (960, 1620, 69)],
        )
        self.assertEqual(
            [(n.start, n.key) for n in easy.voices[1].notes], [(0, 45), (1100, 47)]
        )

    def test_recovery_includes_failed_bar_and_continues_to_end(self):
        from etude.training import PracticeRun

        s = Song(
            "bars",
            480,
            [Part("both", [Note(i * 1920, i * 1920 + 480, 60, 80) for i in range(10)])],
            {0: 500000, 4 * 1920: 750000},
        )
        # The selected fragment starts at bar 3.
        block = Part("cut", s.parts[0].notes[2:])
        for depth in (2, 3):
            tr = PracticeRun(s, block, 2, 9, 1, rewind_bars=depth)
            tr.begin(0)
            tr.input(60, True, 27)
            for i in range(1, 5):
                tr.input(60, True, tr.zero + tr.times[i])
            failed_at = tr.zero + tr.times[5]
            tr.input(61, True, failed_at)
            self.assertEqual(tr.restart_bar, 7 - depth)
            tr.input(60, False, failed_at + 0.1)
            tr.input(61, False, failed_at + 0.2)
            tr.update(failed_at + 2)
            self.assertEqual(tr.index, 5 - depth)
            self.assertEqual(tr.beat, 0.75)
            tr.input(60, True, failed_at + 8)
            for t in tr.times[tr.index :]:
                tr.input(60, True, tr.zero + t)
            self.assertEqual(tr.phase, "win")
            tr = PracticeRun(s, block, 2, 9, 1, rewind_bars=depth)
            tr.begin(0)
            tr.input(60, True, 10)
            tr.update(tr.zero + tr.times[1] + 1)
            self.assertEqual((tr.phase, tr.restart_bar), ("ready", 2))


class GuidedTimingTest(unittest.TestCase):
    def run_for(self, notes):
        from etude.training import PracticeRun

        s = Song("timing", 480, [Part("both", notes)], {0: 500000})
        run = PracticeRun(s, s.parts[0], 0, len(s.bars) - 2, 1, rewind_bars=2)
        run.begin(0)
        return run

    def test_wait_for_pickup_and_count_short_sequential_chord_strikes(self):
        run = self.run_for(
            [
                Note(480, 600, 60, 80),
                Note(480, 700, 64, 80),
                Note(960, 1440, 60, 80),
                Note(1920, 2160, 65, 80),
            ]
        )
        run.update(30)
        self.assertEqual((run.phase, run.index, run.tick), ("ready", 0, 480))
        run.input(60, True, 30)
        run.input(60, False, 30.01)
        run.input(64, True, 30.20)
        self.assertEqual(run.index, 1)
        run.input(60, True, 30.82)  # 320ms late, still in the sounding note
        run.input(60, False, 30.83)
        run.input(65, True, 31.42)  # 80ms early
        self.assertEqual(run.phase, "win")
        self.assertIn("1 из 3", run.result())
        self.assertIn("Сыграно нот — 4", run.result())
        self.assertIn("200 мс", run.result())

    def test_missing_one_chord_key_rewinds_and_waits_for_new_first_press(self):
        run = self.run_for(
            [Note(0, 240, 54, 80), Note(480, 600, 62, 80), Note(480, 1440, 67, 80)]
        )
        run.input(54, True, 5)
        run.input(67, True, 5.55)
        run.input(67, False, 5.56)
        run.update(5.85)
        self.assertEqual((run.phase, run.reason), ("ready", "Пропущена нота"))
        run.input(54, False, 6)
        run.update(100)
        run.update(120)
        self.assertEqual(run.phase, "ready")
        run.input(54, True, 120)
        run.input(62, True, 120.5)
        run.input(67, True, 120.52)
        self.assertEqual(run.phase, "win")
        self.assertIn("Сыграно нот — 3", run.result())
        self.assertIn("Возвратов — 1", run.result())

    def test_too_early_repeated_pitch_is_not_credited(self):
        run = self.run_for([Note(0, 480, 60, 80), Note(960, 1440, 60, 80)])
        run.input(60, True, 0)
        run.input(60, False, 0.01)
        run.input(60, True, 0.1)
        self.assertEqual(run.index, 1)
        run.update(1.71)
        self.assertEqual((run.phase, run.reason), ("ready", "Пропущена нота"))


class RehearsalChangesTest(unittest.TestCase):
    def test_errors_do_not_walk_backwards_and_tail_of_chord_cannot_restart(self):
        from etude.training import PracticeRun

        s = Song(
            "bars",
            480,
            [
                Part(
                    "keys",
                    [Note(1920 * i, 1920 * i + 240, 60 + i, 70) for i in range(13)],
                )
            ],
        )
        for depth in (2, 3):
            run = PracticeRun(s, s.parts[0], 0, 12, 1, depth)
            run.begin(1, first_step=8)
            run.input(68, True, 10)
            run.input(68, False, 10.05)
            run.input(99, True, 12)
            start = 9 - depth
            self.assertEqual(
                (run.restart_bar, run.index, run.phase, run.tick),
                (start, start, "ready", start * 1920),
            )
            run.input(60 + start, True, 12.01)
            self.assertEqual(run.index, start)
            run.input(99, False, 12.1)
            run.input(60 + start, False, 12.2)
            for _ in range(3):
                run.input(60 + start, True, 22)
                run.input(60 + start, False, 22.01)
                run.update(25)
                self.assertEqual(
                    (run.index, run.restart_bar, run.phase), (start, start, "ready")
                )
                run.update(80)
                self.assertEqual(run.tick, start * 1920)
            for i in range(start, 12):
                now = 100 + 2 * (i - start)
                run.input(60 + i, True, now)
                run.input(60 + i, False, now + 0.03)
            run.input(99, True, 100 + 2 * (12 - start))
            self.assertEqual(run.restart_bar, 12 - depth)

    def test_note_cards_keep_wrong_answer_and_repeat_after_two(self):
        import random
        from etude.training import NoteCards

        deck = NoteCards(2, random.Random(2))
        first = deck.card
        deck.strike(99)
        self.assertEqual(deck.card, first)
        for _ in range(3):
            deck.strike(deck.card[1])
        self.assertEqual((deck.card, deck.correct, deck.answered), (first, 2, 3))
        self.assertTrue(all(clef == "F" for clef, _ in deck.pool))
        engraver = Notation()
        for clef, pitch in (("G", 60), ("F", 60), ("F", 41), ("G", 81)):
            doc = ET.fromstring(engraver.card(clef, pitch))
            classes = [n.get("class") for n in doc.iter()]
            self.assertEqual(classes.count("note"), 1)
            self.assertEqual(classes.count("staff"), 1)
            self.assertEqual(classes.count("clef"), 1)

    def test_octaves_preserve_hand_and_timing(self):
        from etude.arrange import shift_hands

        s = demo()
        new = shift_hands(s, 1, -1)
        for old, changed, offset in zip(s.voices, new.voices, (12, -12)):
            self.assertEqual(
                [(n.start, n.end, n.key + offset) for n in old.notes],
                [(n.start, n.end, n.key) for n in changed.notes],
            )
        self.assertEqual(new.parts[0].steps[0].keys, {36, 72})
        self.assertIs(shift_hands(s, 0, 0), s)
        with self.assertRaises(ValueError):
            shift_hands(
                Song("high", 480, [Part("test", [Note(0, 480, 127, 99)])]), 1, 0
            )

    def test_octave_shift_respects_named_solo_hand_across_middle_c(self):
        from etude.arrange import shift_hands

        for name, result in [
            ("Правая рука", [62, 82]),
            ("Left hand", [38, 58]),
            ("Piano", [38, 82]),
        ]:
            notes = [
                Note(i * 480, i * 480 + 400, pitch, 91)
                for i, pitch in enumerate((50, 70))
            ]
            s = Song("Solo", 480, [Part(name, notes)])
            self.assertEqual(
                [n.key for n in shift_hands(s, 1, -1).parts[0].notes], result
            )

    def test_midi_velocity_pedal_and_channel(self):
        from unittest.mock import Mock
        from etude.sound import Input, is_instrument_port

        receiver = Input()
        receiver.name = "Test"
        receiver.port = Mock()
        messages = [
            [0x93, 65, 112],
            [0xB3, 64, 90],
            [0x83, 65, 67],
            [0x93, 70, 0],
            [0xB3, 7, 100],
            [0xB3, 121, 0],
        ]
        receiver.port.get_message.side_effect = [(m, 0) for m in messages] + [None]
        self.assertEqual(
            list(receiver.read()),
            [
                ("note", 3, 65, 112),
                ("pedal", 3, 64, 90),
                ("note", 3, 65, 0),
                ("note", 3, 70, 0),
                ("reset", 3, 121, 0),
            ],
        )
        self.assertFalse(is_instrument_port("Этюд · выход:Звук пианино 123:0"))
        self.assertTrue(is_instrument_port("CASIO USB-MIDI:CASIO USB-MIDI MIDI 1 32:0"))

    def test_pedal_before_synth_start_and_reset(self):
        from unittest.mock import Mock
        from etude.sound import SoundOutput

        sound = SoundOutput("both")
        sound.name, sound.out = "Piano", Mock()
        sound.local = Mock(synth=None)
        sound.pedal(64, 127)
        sound.local.pedal.reset_mock()
        sound.start()
        sound.local.pedal.assert_called_once_with(64, 127)
        sound.pedal(64, 127)
        sound.hush()
        self.assertEqual(
            [args[0][0] for args in sound.out.send_message.call_args_list],
            [
                [0xB0, 64, 127],
                [0xB0, 64, 0],
                [0xB0, 120, 0],
                [0xB9, 120, 0],
            ],
        )
