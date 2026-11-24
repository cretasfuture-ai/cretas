"""Request-local masking and independent verification of the serialized payload."""
import json
from collections import defaultdict
from dataclasses import dataclass
from uuid import uuid4

from .entity_scan import typed_literals, unit_spans
from .normalization import canonical, latin_name_boundary, with_offsets


@dataclass(frozen=True)
class WireText:
    text: str
    safe: tuple[tuple[int, int], ...] = ()
    edits: tuple[tuple[int, int, int, int], ...] = ()
    aliases: tuple[tuple[int, int, int, int], ...] = ()

    def span(self, start, end):
        exact = [(x, y) for a, b, x, y in self.aliases if (a, b) == (start, end)]
        if exact:
            return min(a for a, _ in exact), max(b for _, b in exact)

        def offset(pos, right):
            shift = 0
            for a, b, x, y in self.edits:
                if pos <= a:
                    return pos + shift
                if pos < b:
                    return y if right else x
                shift = y - b
            return pos + shift

        return offset(start, False), offset(end, True)

    def slice(self, start, end):
        safe = tuple((max(a, start) - start, min(b, end) - start)
                     for a, b in self.safe if a < end and b > start)
        return WireText(self.text[start:end], safe)


def fixed(text):
    return WireText(text, ((0, len(text)),))


@dataclass(frozen=True)
class Position:
    value: int


def compose(template, pieces):
    chunks = template.split("{}")
    if len(chunks) != len(pieces) + 1:
        raise ValueError("invalid choice template")
    text, safe = chunks[0], [(0, len(chunks[0]))]
    for piece, tail in zip(pieces, chunks[1:]):
        start = len(text)
        safe.extend((start + a, start + b) for a, b in piece.safe)
        text += piece.text
        safe.append((len(text), len(text) + len(tail)))
        text += tail
    return WireText(text, tuple(safe))


class RedactionError(ValueError):
    pass


class Mask:
    def __init__(self, secrets, locale):
        self.locale = locale
        self.tokens = {}
        self.text_keys = defaultdict(set)
        self.typed_keys = defaultdict(set)
        alphabet = str.maketrans("0123456789abcdef", "abcdefghijklmnop")
        self.prefix = uuid4().hex.translate(alphabet)
        for raw in secrets:
            if raw and raw not in self.tokens:
                index = format(len(self.tokens), "x").translate(alphabet)
                token = f"⟦{self.prefix}-{index}⟧"
                self.tokens[raw] = token
                self.text_keys[canonical(raw)].add(raw)
                for a, b, key in typed_literals(raw, locale, aliases=True):
                    if a == 0 and b == len(raw):
                        self.typed_keys[key].add(raw)

    def apply(self, text, *, exact=False, boundaries=()):
        if exact and text in self.tokens:
            return fixed(self.tokens[text])
        normalized = with_offsets(text)
        # Substring replacement enumerates all overlapping spans. The verifier
        # scans from each output position against the canonical value set.
        spans = defaultdict(set)
        typed = tuple(typed_literals(text, self.locale))
        units = unit_spans(text, typed)
        boundaries = set(boundaries) | {a for a, _, _ in typed}
        for key, names in self.text_keys.items():
            start = normalized.text.find(key)
            while start >= 0:
                end = start + len(key)
                a, b = normalized.original(start, end)
                if (a, b) not in units and latin_name_boundary(text, a, b, boundaries):
                    spans[a, b].update(names)
                start = normalized.text.find(key, start + 1)
        for a, b, value in typed:
            names = self.typed_keys.get(value, ())
            if names:
                spans[a, b].update(names)
        # A question can contain genuinely overlapping names. Place each alias
        # inside the replacement span and preserve its own output coordinates.
        clusters = []
        for (a, b), names in sorted(spans.items()):
            if clusters and a < clusters[-1][1]:
                x, y, old = clusters[-1]
                clusters[-1] = (x, max(y, b), old | names)
            else:
                clusters.append((a, b, set(names)))
        result, edits, safe, aliases, pos = "", [], [], [], 0
        for a, b, names in clusters:
            result += self._escape(text[pos:a])
            start = len(result)
            selected = {text[a:b]} if text[a:b] in names and all(
                canonical(raw) == canonical(text[a:b]) for raw in names
            ) else names
            for i, raw in enumerate(sorted(selected)):
                if i:
                    result += " "
                token_start = len(result)
                result += self.tokens[raw]
                aliases.extend((lo, hi, token_start, len(result)) for (lo, hi), matching in spans.items()
                               if a <= lo and hi <= b and raw in matching)
            safe.append((start, len(result)))
            edits.append((a, b, start, len(result)))
            pos = b
        result += self._escape(text[pos:])
        projection = WireText(result, tuple(safe), tuple(edits), tuple(aliases))
        safe.extend(projection.span(a, b) for a, b in units
                    if not any(a < y and x < b for x, y in spans))
        return WireText(result, tuple(sorted(safe)), tuple(edits), tuple(aliases))

    @staticmethod
    def _escape(text):
        return text.translate(str.maketrans({"⟦": "〔", "⟧": "〕"}))

    def _contains(self, text):
        normalized = with_offsets(text)
        keys = self.text_keys
        lengths = {len(s) for s in keys}
        typed = tuple(typed_literals(text, self.locale, aliases=True))
        boundaries = {a for a, _, _ in typed}
        if self.typed_keys.keys() & {value for _, _, value in typed}:
            return True
        return any(
            normalized.text[start:start + length] in keys
            and latin_name_boundary(text, *normalized.original(start, start + length), boundaries)
            for start in range(len(normalized.text)) for length in lengths
            if start + length <= len(normalized.text)
        )

    def encode(self, payload):
        """Read back the complete JSON, checking each untrusted text range.

        Dict keys at this layer are fixed by the wire schema. Dynamic maps are
        converted to lists of key/value pairs by the caller.
        """
        exemptions = {}

        def plain(value, path=()):
            if isinstance(value, WireText):
                exemptions[path] = value.safe
                return value.text
            if isinstance(value, Position):
                exemptions[path] = None
                return value.value
            if isinstance(value, dict):
                return {key: plain(item, (*path, key)) for key, item in value.items()}
            if isinstance(value, (tuple, list)):
                return [plain(item, (*path, i)) for i, item in enumerate(value)]
            return value

        def inspect(value, path=()):
            if isinstance(value, dict):
                for key, item in value.items():
                    inspect(item, (*path, key))
            elif isinstance(value, list):
                for i, item in enumerate(value):
                    inspect(item, (*path, i))
            elif isinstance(value, str):
                start = 0
                for a, b in exemptions.get(path, ()):
                    if self._contains(value[start:a]):
                        raise RedactionError("protected values remain")
                    start = b
                if self._contains(value[start:]):
                    raise RedactionError("protected values remain")
            elif type(value) in {int, float} and path not in exemptions:
                if self._contains(str(value)):
                    raise RedactionError("protected values remain")

        serialized = json.dumps(plain(payload), ensure_ascii=False)
        inspect(json.loads(serialized))
        return serialized
