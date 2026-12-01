"""Engrave a short moving system. The practice clock always uses the source MIDI."""

from bisect import bisect_right
from collections import defaultdict
from xml.etree import ElementTree as ET

import verovio

from .engraving_locale import engraving_numbers

XML_ID = "{http://www.w3.org/XML/1998/namespace}id"
SHARP = ["c", "c+", "d", "d+", "e", "f", "f+", "g", "g+", "a", "a+", "b"]
FLAT = ["c", "d-", "d", "e-", "e", "f", "g-", "g", "a-", "a", "b-", "b"]
MAJOR = [
    "Cb",
    "Gb",
    "Db",
    "Ab",
    "Eb",
    "Bb",
    "F",
    "C",
    "G",
    "D",
    "A",
    "E",
    "B",
    "F#",
    "C#",
]
MINOR = [
    "Ab",
    "Eb",
    "Bb",
    "F",
    "C",
    "G",
    "D",
    "A",
    "E",
    "B",
    "F#",
    "C#",
    "G#",
    "D#",
    "A#",
]
# Values are in thirty-second notes.
VALUES = [
    (48, "1", True),
    (32, "1", False),
    (24, "2", True),
    (16, "2", False),
    (12, "4", True),
    (8, "4", False),
    (6, "8", True),
    (4, "8", False),
    (3, "16", True),
    (2, "16", False),
    (1, "32", False),
]


def distribution(amount):
    for value, dur, dotted in VALUES:
        while amount >= value:
            yield {"dur": dur, **({"dots": "1"} if dotted else {})}
            amount -= value


def fifths(signature):
    names = MINOR if signature.endswith("m") else MAJOR
    tonic = signature.removesuffix("m")
    return names.index(tonic) - 7 if tonic in names else 0


def key_attributes(key, signature, explicit_naturals):
    # MIDI specifies pitch, but has no spelling for enharmonic notes.
    spelling = (FLAT if signature < 0 else SHARP)[key % 12]
    name = spelling[0]
    accidental = spelling[1:]
    default = (
        "+"
        if name in "fcgdaeb"[: max(0, signature)]
        else "-"
        if name in "beadgcf"[: max(0, -signature)]
        else ""
    )
    attrs = {"pname": name, "oct": str(key // 12 - 1)}
    if accidental or default or (name, key // 12) in explicit_naturals:
        attrs["accid"] = {"+": "s", "-": "f", "": "n"}[accidental]
    return attrs


class Notation:
    def __init__(self):
        with engraving_numbers():
            self.tool = verovio.toolkit()
            self.tool.setOptions(
                {
                    "breaks": "none",
                    "adjustPageWidth": True,
                    "adjustPageHeight": True,
                    "svgViewBox": True,
                    "header": "none",
                    "footer": "none",
                    "pageMarginLeft": 36,
                    "pageMarginRight": 36,
                    "pageMarginTop": 28,
                    "pageMarginBottom": 28,
                    "scale": 40,
                }
            )
        self.cache = {}

    def reset(self):
        self.cache.clear()

    def system(self, song, part, first, count):
        cache_key = (part, first, count)
        if cache_key in self.cache:
            return self.cache[cache_key]
        ids = defaultdict(list)
        doc = ET.Element(
            "mei",
            {"xmlns": "http://www.music-encoding.org/ns/mei", "meiversion": "5.0"},
        )
        head = ET.SubElement(doc, "meiHead")
        desc = ET.SubElement(head, "fileDesc")
        ET.SubElement(ET.SubElement(desc, "titleStmt"), "title").text = song.title
        ET.SubElement(desc, "pubStmt")
        body = ET.SubElement(ET.SubElement(doc, "music"), "body")
        score = ET.SubElement(ET.SubElement(body, "mdiv"), "score")
        section = None
        previous = None
        parts = part.notes
        # Find sustained notes that cross the first bar, including long bass notes.
        limit = min(first + count, len(song.bars) - 1)
        from_tick, to_tick = song.bars[first], song.bars[limit]
        first_note = bisect_right(part.starts, from_tick - part.longest)
        last_note = bisect_right(part.starts, to_tick - 1)
        candidates = [n for n in parts[first_note:last_note] if n.end > from_tick]
        pending = {}
        for bar in range(first, limit):
            start, end = song.bars[bar : bar + 2]
            signature = fifths(
                song.signatures[max(t for t in song.signatures if t <= start)]
            )
            meter = song.meters[max(t for t in song.meters if t <= start)]
            if previous != (meter, signature):
                attrs = {
                    "meter.count": str(meter[0]),
                    "meter.unit": str(meter[1]),
                    "keysig": str(abs(signature))
                    + ("s" if signature > 0 else "f" if signature < 0 else ""),
                }
                definition = ET.SubElement(
                    score if section is None else section, "scoreDef", attrs
                )
                if section is None:
                    group = ET.SubElement(
                        definition, "staffGrp", {"symbol": "brace", "bar.thru": "true"}
                    )
                    for staff, clef, line in [(1, "G", "2"), (2, "F", "4")]:
                        ET.SubElement(
                            group,
                            "staffDef",
                            {
                                "n": str(staff),
                                "lines": "5",
                                "clef.shape": clef,
                                "clef.line": line,
                            },
                        )
                    section = ET.SubElement(score, "section")
                previous = (meter, signature)
            measure = ET.SubElement(section, "measure", {"n": str(bar + 1)})
            length = max(1, round((end - start) * 8 / song.ppq))

            def grid(t, start=start, length=length):
                return min(length, max(0, round((t - start) * 8 / song.ppq)))

            links = set()
            for staff in (1, 2):
                node = ET.SubElement(measure, "staff", {"n": str(staff)})
                groups = defaultdict(dict)
                naturals = set()
                for n in candidates:
                    if not (
                        n.start < end
                        and n.end > start
                        and (n.key >= 60) == (staff == 1)
                    ):
                        continue
                    a = min(length - 1, grid(n.start))
                    b = min(length, max(a + 1, grid(n.end)))
                    # Do not lose genuine separate onsets that quantize to the same position.
                    groups[a, b].setdefault(n.key, []).append(n)
                    spelling = (FLAT if signature < 0 else SHARP)[n.key % 12]
                    if len(spelling) > 1:
                        naturals.add((spelling[0], n.key // 12))
                layers = []
                for (a, b), notes in sorted(groups.items()):
                    layer = next((v for v in layers if v[-1][1] <= a), None)
                    if layer is None:
                        layer = []
                        layers.append(layer)
                    layer.append((a, b, notes))
                if not layers:
                    ET.SubElement(ET.SubElement(node, "layer", {"n": "1"}), "mRest")
                for voice, events in enumerate(layers, 1):
                    layer = ET.SubElement(node, "layer", {"n": str(voice)})
                    cursor = 0
                    rest = "rest" if voice == 1 else "space"
                    for ei, (a, b, notes) in enumerate(events):
                        for attrs in distribution(a - cursor):
                            ET.SubElement(layer, rest, attrs)
                        for di, attrs in enumerate(distribution(b - a)):
                            chord = (
                                ET.SubElement(layer, "chord", attrs)
                                if len(notes) > 1
                                else None
                            )
                            for pitch, originals in sorted(notes.items()):
                                nid = f"n{bar}s{staff}v{voice}e{ei}d{di}p{pitch}"
                                props = key_attributes(pitch, signature, naturals)
                                props[XML_ID] = nid
                                if chord is None:
                                    props.update(attrs)
                                ET.SubElement(
                                    chord if chord is not None else layer, "note", props
                                )
                                for orig in originals:
                                    if not di and orig.start >= start:
                                        ids[orig.start].append(nid)
                                    if orig in pending:
                                        old_id, old_measure = pending[orig]
                                        links.add((old_measure, old_id, nid))
                                    pending[orig] = (nid, measure)
                        cursor = b
                    for attrs in distribution(length - cursor):
                        ET.SubElement(layer, rest, attrs)
            for owner, x, y in links:
                ET.SubElement(owner, "tie", {"startid": "#" + x, "endid": "#" + y})
        result = self.render(ET.tostring(doc, encoding="unicode")), ids
        if len(self.cache) >= 8:
            del self.cache[next(iter(self.cache))]
        self.cache[cache_key] = result
        return result

    def render(self, mei):
        with engraving_numbers():
            if not self.tool.loadData(mei):
                raise ValueError("Не удалось построить нотную запись.")
            return self.tool.renderToSVG(1).encode()

    def card(self, clef, pitch):
        line = {"G": 2, "F": 4}[clef]
        attrs = key_attributes(pitch, 0, set())
        note = ET.tostring(
            ET.Element("note", {**attrs, "dur": "4"}), encoding="unicode"
        )
        return self.render(f"""
            <mei xmlns="http://www.music-encoding.org/ns/mei" meiversion="5.0">
              <meiHead><fileDesc><titleStmt><title/></titleStmt><pubStmt/></fileDesc></meiHead>
              <music><body><mdiv><score>
                <scoreDef><staffGrp><staffDef n="1" lines="5" clef.shape="{clef}" clef.line="{line}"/></staffGrp></scoreDef>
                <section><measure n="1" metcon="false" right="invis">
                  <staff n="1"><layer n="1">{note}</layer></staff>
                </measure></section>
              </score></mdiv></body></music>
            </mei>""")
