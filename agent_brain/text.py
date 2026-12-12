"""Text normalisation shared by the index, the recall engine and the trainer."""
import re
import unicodedata

STOPWORDS = frozenset("""
a about above after again against all also am an and any anything anyway are around as ask asked at away back
be because been before being below between both but by can cant check could did didnt do does doing done dont
down during each else ever every few for forget forgot forgotten from further get gets getting give go goes going
gonna got had has have having he hello her here hers herself hey hi him himself his how i if im in into is isnt
it its itself ive just know last let lets like look make me mine more most much must my myself need next no nor
not now of off oh ok okay on once one only or other our ours out over own please put really recall remind
remember right said same say see she should so some something soon still stuff such sure tell than thank thanks
that thats the their theirs them then there these they thing things think this those through thru to told too
try under until up upon us usually very want was way we well were what whats when where which while who whom
whose why will with without would yeah yes yet you your yours yourself
""".split())

BROAD_TAGS = frozenset(
    "misc general note notes info stuff home life personal family routine decision todo important "
    "update chat other owner me bot".split()
)

_KEEP = re.compile(r"[^a-z0-9'\- ]+")
_WS = re.compile(r"\s+")


def tok(text):
    """Conservative token estimate (about 4 characters per token, rounded up)."""
    return (len(text) + 3) // 4


def fold(text):
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    return _WS.sub(" ", _KEEP.sub(" ", text)).strip()


def clean_word(word):
    word = word.strip("'-")
    if word.endswith("'s"):
        word = word[:-2]
    return word.replace("'", "").strip("-")


def words(text):
    """Lowercase, accent-folded, possessive-stripped words."""
    return [w for w in (clean_word(x) for x in fold(text).split()) if w]


def singular(word):
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        if word.endswith("ies") and len(word) > 4:
            return word[:-3] + "y"
        return word[:-1]
    return word


def stem(word):
    word = singular(word)
    for suffix in ("ing", "ed", "ly", "er"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def is_number(word):
    return word.replace(",", "").replace(".", "").isdigit()


def query_terms(ws, stop=STOPWORDS):
    out, seen = [], set()
    for w in ws:
        if len(w) < 2 or w in stop or w in seen:
            continue
        seen.add(w)
        out.append(w)
    return out
