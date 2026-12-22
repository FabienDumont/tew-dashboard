"""Importer for yearly booking notes (.txt): ties each line to a segment of the save.

Usage: python import_notes.py <notes.txt> <draft.json>
Writes a draft (notes, finishes, year notes) plus a review list on stdout. Nothing is merged into
data/chronicle.json by this script.
"""
import collections, datetime as dt, difflib, json, os, re, sys, tempfile, unicodedata
import pyodbc

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))
SNAP = os.path.join(tempfile.gettempdir(), "tew-dashboard", "snapshot.mdb")
MONTHS = {m: i + 1 for i, m in enumerate(
    "January February March April May June July August September October November December".split())}
STOP = set("""the a an and of to in at by with for his her he she they it is are was will be who what on over
wwf title titles match clean defeated defeats defeat beat beats won win wins retain retained retains went
double dq feud began starts start begins between new world tag team heavyweight intercontinental junior
that this their him them as from into after since meaning says say not no can t s again against vs""".split())
FIN = r"(?: (clean|cleanly|by cheating|with a tainted win|with cheap tactics|by dq|by count out))?"
TITLE = r"(?: (?:to|and) (?:retain(?:ed|s)?|wins?) the (?:vacant |reactivated )?(?:wwf )?[\w' .]+? ?(?:titles?|tile|championships?))?"
RESULT = re.compile(r"^(.+?) (?:defeated|defeats|beat|beats) ([^,;:]+?)" + FIN + TITLE + r"$", re.I)
PROSE = re.compile(r"\b(by|with|after|when|who|to|then|thanks|while|because|but|in|on|from|as|ending|meaning|via|using)\b", re.I)


def norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9 ]+", " ", s)


def toks(s):
    return [t for t in norm(s).split() if t not in STOP and len(t) > 1]


def finish_of(text):
    t = text.lower()
    if "tainted" in t:
        return "Tainted"
    if "cheating" in t or "cheap" in t or re.search(r"\bcheats?\b", t) or "handful of t" in t:
        return "Cheating"
    if re.search(r"\bclean(ly)?\b", t):
        return "Clean"
    return None


def redundant(text):
    """True when the line only restates a result the save already holds."""
    t = text.strip().rstrip(".").strip()
    if "." in t.replace("Mr.", "Mr").replace("Sgt.", "Sgt").replace("Jr.", "Jr").replace("Inc.", "Inc").replace("R.", "R"):
        return False
    m = RESULT.match(t)
    return (bool(m) and not PROSE.search(m.group(2)) and not PROSE.search(m.group(1))
            and len(m.group(1).split()) <= 9)


def main(src, out):
    cn = pyodbc.connect(r"DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};DBQ=" + SNAP + ";PWD="
                        + CONFIG["password"] + ";ReadOnly=1", autocommit=True)
    cur = cn.cursor()
    fid = cur.execute("SELECT UID FROM tblFed WHERE User_Controlled<>0").fetchone()[0]
    names = collections.defaultdict(set)
    for uid, name, short in cur.execute("SELECT UID, Name, Shortname FROM tblWorker").fetchall():
        names[uid].update(x for x in (name, short) if x)
    for uid, name in cur.execute("SELECT WorkerUID, Name FROM tblContract WHERE FedUID=?", fid).fetchall():
        names[uid].add(name)
    teams = cur.execute("SELECT Name, Worker1, Worker2 FROM tblTeam").fetchall()
    cards = collections.defaultdict(list)
    for c in cur.execute("SELECT UID, CardName, PastCardWhen, TV FROM tblPastCard WHERE Fed=? ORDER BY UID", fid).fetchall():
        cards[c.PastCardWhen.date()].append(c)
    segs_by_card = collections.defaultdict(list)
    for s in cur.execute("SELECT UID, CardUID, LogEntry, Extra_Notes, Victor, Match_Type FROM tblMatchLog WHERE Fed=? ORDER BY UID", fid).fetchall():
        segs_by_card[s.CardUID].append(s)
    people = collections.defaultdict(list)
    for m, w in cur.execute("""SELECT c.MatchLogUID, c.Worker FROM tblMatchLogCompetitor AS c INNER JOIN tblMatchLog AS m
                               ON c.MatchLogUID=m.UID WHERE m.Fed=?""", fid).fetchall():
        people[m].append(w)

    text = open(src, encoding="utf-8").read()
    shows, loose = [], []
    for block in re.split(r"\n\s*\n", text):
        lines = [l.strip() for l in block.strip().split("\n") if l.strip()]
        if not lines:
            continue
        m = re.match(r"^(.*?),\s*(\d{1,2})(?:st|nd|rd|th)? (\w+) (\d{4})\s*:?\s*$", lines[0])
        if m and m.group(3) in MONTHS:
            shows.append((m.group(1), dt.date(int(m.group(4)), MONTHS[m.group(3)], int(m.group(2))), lines[1:]))
        else:
            loose.append(lines)

    notes, finishes, review, stats, dropped = [], {}, [], collections.Counter(), []
    def sim(show, card):
        return difflib.SequenceMatcher(None, norm(show).replace("wwf", "").strip(),
                                       norm(card.CardName).replace("wwf", "").strip()).ratio()

    for show, when, lines in shows:
        written = when
        if max([sim(show, c) for c in cards.get(when, [])] or [0]) < 0.6:
            # no show of that name on the written date: look for it by name within three weeks
            near = [(sim(show, c), -abs((d - when).days), d) for d, cs in cards.items()
                    if abs((d - when).days) <= 21 for c in cs if not c.TV]   # events only: weekly TV repeats
            best = max(near) if near else (0, 0, when)
            if best[0] >= 0.6:
                when = best[2]
                review.append(f"DATE  {show}: written {written}, in the save {when}")
        day = sorted(cards.get(when, []), key=lambda c: -sim(show, c))
        if not day:
            review.append(f"NO SHOW IN SAVE  {when} {show} ({len(lines)} lines)")
        segs = []
        for ci, c in enumerate(day):
            for s in segs_by_card[c.UID]:
                bag = collections.Counter(toks(s.LogEntry + " " + (s.Extra_Notes or "")))
                for p in people[s.UID]:
                    for nm in names.get(p, ()):
                        bag.update(set(toks(nm)))
                for t in teams:
                    if t.Worker1 in people[s.UID] and t.Worker2 in people[s.UID]:
                        bag.update(set(toks(t.Name)))
                segs.append({"uid": s.UID, "card": c.UID, "text": s.LogEntry, "extra": s.Extra_Notes or "",
                             "bag": bag, "primary": ci == 0, "m": not (s.Victor == -1 and not s.Match_Type)})
        df = collections.Counter(t for s in segs for t in set(s["bag"]))
        used = collections.Counter()
        for order, line in enumerate(lines):
            lt = set(toks(line)) & set(df)   # only words that some segment of the day knows about
            is_result = bool(re.search(r"\b(defeat(ed|s)?|beats?|went to a|wins? the|won)\b", line, re.I))
            ranked = []
            for s in segs:
                sc = sum(1.0 / df[t] for t in lt if t in s["bag"]) / max(len(lt), 1) * len(lt & set(s["bag"]))
                sc *= (1.15 if s["primary"] else 1.0) * (1.3 if s["m"] == is_result else 1.0)
                ranked.append((sc, s))
            ranked.sort(key=lambda x: -x[0])
            score, best = ranked[0] if ranked else (0, None)
            second = ranked[1][0] if len(ranked) > 1 else 0
            linked = best if best and score >= 1.0 else None
            stats["lines"] += 1
            if linked and linked["m"]:
                f = finish_of(line)
                if f and is_result:
                    finishes[str(linked["uid"])] = {"finish": f}
                if redundant(line) and is_result:
                    stats["dropped as pure result"] += 1
                    dropped.append(line)
                    continue
            stats["linked" if linked else "show-level"] += 1
            if linked:
                used[linked["uid"]] += 1
            notes.append({"id": f"n{when:%Y%m%d}-{order + 1}", "date": f"{when:%Y-%m-%d}", "show": show,
                          "cardUid": linked["card"] if linked else (day[0].UID if day else None),
                          "segUid": linked["uid"] if linked else None, "order": order, "text": line})
            if day and (not linked or score < 2.0 or (second and score / second < 1.25)):
                review.append(f"{'LOW ' if linked else 'NONE'} {when} [{score:.2f}/{second:.2f}] {line[:150]}\n"
                              f"       => {(best['text'][:110] + ' #' + str(best['uid'])) if best else '-'}"
                              + (f"\n       2nd {ranked[1][1]['text'][:100]} #{ranked[1][1]['uid']}" if len(ranked) > 1 else ""))
    json.dump({"loose": loose, "notes": notes, "segments": finishes, "dropped": dropped}, open(out, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print(f"{len(shows)} shows in the notes, {len(loose)} loose blocks;", dict(stats), f"finishes: {len(finishes)}")
    print(f"--- {len(review)} to review")
    print("\n".join(review))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
