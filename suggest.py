"""Story suggestions from Claude for one segment of the chronicle.

Builds the context from what the dashboard already holds (the save's segments and the user's own
notes) and asks for three candidate story lines. Nothing is saved here: the page shows the
candidates and the user picks, edits or ignores them.
"""
import datetime as dt
import json

try:
    import anthropic
except ImportError:          # the rest of the dashboard works without it
    anthropic = None

DEFAULT_MODEL = "claude-opus-5-6"
BEFORE_SEGMENTS = 45         # earlier segments involving the same people
AFTER_SEGMENTS = 10          # what already happened next (old shows only)
AROUND_DAYS = 45             # other written stories in the weeks before, for the wider picture
AROUND_NOTES = 40

SYSTEM = """You help a wrestling booker keep the chronicle of their Total Extreme Wrestling save: a long-running \
game in which they book a wrestling company their own way, so its history differs from real life. The game records what happened on every show (who was in each match or \
angle, who won, the rating). The booker writes the story behind those segments by hand, in short notes. When they \
have no idea for a segment, they ask you for one.

You get one target segment, the rest of its show, the recent history of the people involved, the stories written \
around that time, and, when the segment is in the past, what happened to those people afterwards.

Suggest three different story lines for the target segment. Each is the note the booker could save as is.

What makes a suggestion useful:
- It explains why this segment happened or what it changed: a motive, a grudge, a turn, a challenge, a consequence. \
The result itself is already on screen, so do not just restate it.
- It grows out of what is already written. Pick up open threads between these people (a recent loss, an \
interference, a title chase, a stable) before inventing new ones.
- It never contradicts the data: winners, participants, titles, dates, and the finish when one is given. An angle's \
description from the game is a fact too.
- When later events are listed, they already happened. Lead toward them or stay neutral; do not set up things that \
they rule out.
- It is written the way the booker writes: read their notes in the context and match their language, tense, length \
and plainness. They write one to three plain sentences, with full ring names, and no hype.
- The three options take different directions (for example: continue an existing feud, start something new, a \
character beat), so the booker has a real choice.

If the booker gave a direction or a draft, all three options follow it.

For each option also give "why": a few words naming the thread it builds on, for the booker's eyes only."""

SCHEMA = {
    "type": "object",
    "properties": {
        "suggestions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"text": {"type": "string"}, "why": {"type": "string"}},
                "required": ["text", "why"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["suggestions"],
    "additionalProperties": False,
}


class SuggestError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def _line(show, seg, people, notes_by_seg, finishes):
    kind = "match" if seg.get("m") else "angle"
    bits = [kind]
    if seg.get("rating") is not None:
        bits.append(f"rating {seg['rating']}")
    fin = finishes.get(str(seg["id"])) or {}
    how = ", ".join(x for x in (fin.get("way"), fin.get("finish")) if x)
    if how:
        bits.append(f"finish: {how}")
    if seg.get("note"):
        bits.append(seg["note"])
    names = ", ".join(people.get(str(p), people.get(p, "")) for p in seg.get("people", []))
    out = f"[{show['date']} · {show['name']}] {seg['text']} ({'; '.join(bits)})"
    if not seg.get("m") and names:
        out += f" With: {names}."
    for n in notes_by_seg.get(seg["id"], []):
        out += f"\n    Booker's note: {n}"
    return out


def build_context(chron, story, seg_uid, direction=""):
    """Returns (prompt text, target description). Raises SuggestError if the segment is unknown."""
    people = chron["people"]
    shows = sorted(chron["shows"], key=lambda s: (s["date"], s["id"]))
    flat = [(sh, g) for sh in shows for g in sh["segs"]]          # chronological
    idx = next((i for i, (_, g) in enumerate(flat) if g["id"] == seg_uid), None)
    if idx is None:
        raise SuggestError("That segment is not in the save any more.", 404)
    show, seg = flat[idx]
    who = set(seg.get("people", []))

    notes_by_seg, show_notes = {}, {}
    for n in sorted(story["notes"], key=lambda n: (n.get("date", ""), n.get("order", 0))):
        if n.get("segUid") is not None:
            notes_by_seg.setdefault(n["segUid"], []).append(n["text"])
        elif n.get("cardUid") is not None:
            show_notes.setdefault(n["cardUid"], []).append(n["text"])
    finishes = story.get("segments", {})
    line = lambda sh, g: _line(sh, g, people, notes_by_seg, finishes)

    before = [(sh, g) for sh, g in flat[:idx] if sh["id"] != show["id"] and who & set(g.get("people", []))]
    before = before[-BEFORE_SEGMENTS:]
    after = [(sh, g) for sh, g in flat[idx + 1:] if sh["id"] != show["id"] and who & set(g.get("people", []))]
    after = after[:AFTER_SEGMENTS]

    used = {g["id"] for _, g in before} | {g["id"] for g in show["segs"]}
    day = dt.date.fromisoformat(show["date"])
    start = (day - dt.timedelta(days=AROUND_DAYS)).isoformat()
    around = [(sh, g) for sh, g in flat[:idx]
              if sh["date"] >= start and g["id"] not in used and g["id"] in notes_by_seg][-AROUND_NOTES:]

    year = show["date"][:4]
    year_notes = [n for n in story.get("yearNotes", []) if str(n.get("year")) in (year, str(int(year) - 1))]

    parts = []
    if year_notes:
        parts.append("BACKGROUND WRITTEN BY THE BOOKER\n" + "\n\n".join(
            f"{n.get('year')} · {n.get('title', '')}\n{n.get('text', '')}" for n in year_notes))
    if around:
        parts.append(f"OTHER STORIES IN THE {AROUND_DAYS} DAYS BEFORE (other people, for the wider picture)\n"
                     + "\n".join(line(sh, g) for sh, g in around))
    if before:
        parts.append("EARLIER SEGMENTS INVOLVING THE SAME PEOPLE (oldest first)\n"
                     + "\n".join(line(sh, g) for sh, g in before))
    else:
        parts.append("EARLIER SEGMENTS INVOLVING THE SAME PEOPLE\nNone in the save: this is their first appearance.")
    this_show = [f"{show['name']}, {show['date']}" + (" (weekly TV)" if show.get("tv") else " (event)")]
    for n in show_notes.get(show["id"], []):
        this_show.append(f"  Booker's note about the show: {n}")
    for g in show["segs"]:
        this_show.append(("  >>> TARGET >>> " if g["id"] == seg_uid else "  ") + line(show, g))
    parts.append("THE SHOW, IN RUNNING ORDER\n" + "\n".join(this_show))
    if after:
        parts.append("WHAT HAPPENED TO THESE PEOPLE AFTERWARDS (already played, do not contradict)\n"
                     + "\n".join(line(sh, g) for sh, g in after))
    else:
        parts.append("WHAT HAPPENED AFTERWARDS\nNothing yet: this is the latest these people have appeared, "
                     "so the story is open.")

    existing = notes_by_seg.get(seg_uid, [])
    ask = ["THE TARGET SEGMENT\n" + line(show, seg)]
    if existing:
        ask.append("The booker already wrote the note shown on it. Offer alternatives or richer versions, "
                   "keeping every fact it states.")
    if direction.strip():
        ask.append("The booker's direction or draft for this note:\n" + direction.strip())
    ask.append("Give three story lines for the target segment.")
    parts.append("\n\n".join(ask))
    return "\n\n\n".join(parts)


_client = None


def _get_client():
    global _client
    if anthropic is None:
        raise SuggestError("The Claude library is not installed. Run: python -m pip install anthropic", 503)
    if _client is None:
        try:
            _client = anthropic.Anthropic(timeout=180.0)
        except Exception as e:      # no credentials found at construction
            raise SuggestError("Claude is not connected: no sign-in or API key was found. See \"Story suggestions from Claude\" in the README, then restart the dashboard.", 503)
    return _client


def suggest(chron, story, seg_uid, direction="", cfg=None):
    cfg = cfg or {}
    prompt = build_context(chron, story, seg_uid, direction)
    client = _get_client()
    try:
        # A refusal by the main model is retried server-side on a fallback model.
        resp = client.beta.messages.create(
            model=cfg.get("model", DEFAULT_MODEL),
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=SYSTEM,
            messages=[{"role": "user", "content": prompt}],
            output_config={"effort": cfg.get("effort", "medium"),
                           "format": {"type": "json_schema", "schema": SCHEMA}},
        )
    except anthropic.AuthenticationError:
        raise SuggestError("Claude is not connected: no valid sign-in or API key was found. "
                           "See the README, then restart the dashboard.", 503)
    except anthropic.PermissionDeniedError as e:
        raise SuggestError(f"Claude refused the request for this account: {e.message}", 503)
    except anthropic.RateLimitError:
        raise SuggestError("Claude is rate limited right now. Try again in a minute.", 429)
    except anthropic.APIStatusError as e:
        raise SuggestError(f"Claude returned an error ({e.status_code}): {e.message}")
    except anthropic.APIConnectionError:
        raise SuggestError("Could not reach Claude. Check the internet connection.")
    except TypeError as e:          # no credentials can surface here on some SDK versions
        raise SuggestError("Claude is not connected: no sign-in or API key was found. See \"Story suggestions from Claude\" in the README, then restart the dashboard.", 503)

    if resp.stop_reason != "end_turn":
        raise SuggestError(f"Claude gave no usable answer ({resp.stop_reason}). Try again.")
    try:
        text = next(b.text for b in reversed(resp.content) if b.type == "text")
        items = json.loads(text)["suggestions"]
    except (StopIteration, ValueError, KeyError):
        raise SuggestError("Claude's answer could not be read. Try again.")
    u = resp.usage
    return {"suggestions": [{"text": s["text"].strip(), "why": s.get("why", "").strip()} for s in items if s.get("text")][:3],
            "model": resp.model,
            "tokens": {"in": (u.input_tokens or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0)
                             + (getattr(u, "cache_creation_input_tokens", 0) or 0),
                       "out": u.output_tokens or 0}}
