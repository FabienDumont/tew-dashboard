"""TEW IX live dashboard server.

Watches a TEW IX save database (TEW9Save.mdb), and whenever the game writes to
it, copies it to a temp snapshot, queries the snapshot and pushes fresh data to
the browser. The live save file is only ever *copied*, never opened or modified.

Run:  python server.py   then open http://127.0.0.1:8765
"""
import datetime as dt
import json
import os
import queue
import shutil
import sys
import tempfile
import threading
import time
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pyodbc

import suggest as ai

HERE = os.path.dirname(os.path.abspath(__file__))
try:
    with open(os.path.join(HERE, "config.json"), encoding="utf-8") as f:
        CONFIG = json.load(f)
    CONFIG["game_path"], CONFIG["notes_path"]
except (OSError, ValueError, KeyError) as e:
    sys.exit(f"config.json is missing or incomplete ({e}).\nCopy config.example.json to config.json and set "
             "game_path (your TEW IX folder), notes_path (a folder for the dashboard's files) and password.")

# Two folders are all the dashboard needs to know about:
GAME_PATH = CONFIG["game_path"]      # the TEW IX folder, the one that holds "Databases"
NOTES_PATH = CONFIG["notes_path"]    # where the dashboard keeps its own files, one notes file per save
SAVE_FILE = "TEW9Save.mdb"
STATE_FILE = os.path.join(NOTES_PATH, "_dashboard.json")   # which save is followed, which are hidden
PASSWORD = CONFIG.get("password", "")
PORT = int(CONFIG.get("port", 8765))
POLL = float(CONFIG.get("poll_seconds", 2))
SETTLE = float(CONFIG.get("settle_seconds", 3))
MAX_WAIT = float(CONFIG.get("max_wait_seconds", 20))
FORCE = float(CONFIG.get("force_refresh_seconds", 0))

SNAP_DIR = os.path.join(tempfile.gettempdir(), "tew-dashboard")
SNAP_PATH = os.path.join(SNAP_DIR, "snapshot.mdb")

# While the game is running it works on a copy in a "temp" folder next to the save, and only
# writes the save itself when you save in game. Reading that working copy is what makes this live.
SAVE_PATH = WORK_PATH = ""           # set by pick_save() at startup and by use_save()

# Road agent note codes seen in tblUserBookingNote (decoded from test bookings, 2026-12-22).
NOTE_WINNER = 1
NOTE_FINISH = {8: "Clean", 9: "Tainted", 10: "Cheap"}
NOTE_WAY = {26: "Pinfall"}


def note_codes():
    """The code tables, re-read from roadagent.json each time so new codes need no restart."""
    try:
        with open(os.path.join(HERE, "roadagent.json"), encoding="utf-8") as f:
            j = json.load(f)
        return (int(j.get("winner", NOTE_WINNER)), {int(k): v for k, v in j.get("finish", {}).items()},
                {int(k): v for k, v in j.get("way", {}).items()})
    except (OSError, ValueError):
        return NOTE_WINNER, NOTE_FINISH, NOTE_WAY


def load_prefs():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            j = json.load(f)
    except (OSError, ValueError):
        j = {}
    return {"current": j.get("current") or "", "hidden": list(j.get("hidden") or [])}


def save_prefs(prefs):
    os.makedirs(NOTES_PATH, exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(prefs, f, indent=2, ensure_ascii=False)
    os.replace(tmp, STATE_FILE)


def find_saves():
    """Every save of the game: <game>/Databases/<database>/SaveGames/<save>/TEW9Save.mdb."""
    root = os.path.join(GAME_PATH, "Databases")
    prefs = load_prefs()
    cur = os.path.normcase(os.path.abspath(SAVE_PATH)) if SAVE_PATH else ""
    found = []
    for db in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        sg = os.path.join(root, db, "SaveGames")
        if not os.path.isdir(sg):
            continue
        for name in sorted(os.listdir(sg)):
            path = os.path.join(sg, name, SAVE_FILE)
            key = f"{db}/{name}"
            current = os.path.normcase(os.path.abspath(path)) == cur
            if os.path.isfile(path) and (current or key not in prefs["hidden"]):
                found.append({"path": path, "key": key, "database": db, "name": name, "current": current,
                              "saved": dt.datetime.fromtimestamp(os.path.getmtime(path)).isoformat(timespec="minutes")})
    return found


def save_label(path):
    path = os.path.abspath(path)
    return {"path": path, "name": os.path.basename(os.path.dirname(path)),
            "database": os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(path))))}


def story_path_for(save):
    """Each save has its own notes file in the notes folder, named after its database and save."""
    lab = save_label(save)
    safe = "".join(c if c.isalnum() or c in " -_." else "_" for c in f"{lab['database']} - {lab['name']}")
    return os.path.join(NOTES_PATH, safe + ".json")


def set_save(path):
    global SAVE_PATH, WORK_PATH, STORY
    SAVE_PATH = path
    WORK_PATH = os.path.join(os.path.dirname(path), "temp", os.path.basename(path))
    STORY = Story(story_path_for(path))


def pick_save():
    """At startup: the save followed last time, else the one most recently saved in game."""
    saves = find_saves()
    if not saves:
        sys.exit(f"No save found under {os.path.join(GAME_PATH, 'Databases')}\nCheck game_path in config.json.")
    want = load_prefs()["current"]
    chosen = next((f for f in saves if f["key"] == want), None) or max(saves, key=lambda f: f["saved"])
    set_save(chosen["path"])


def use_save(path):
    """Switch the dashboard to another save and remember the choice."""
    match = next((f for f in find_saves() if os.path.normcase(f["path"]) == os.path.normcase(os.path.abspath(path))), None)
    if not match:
        raise ValueError("That save was not found among this game's saves.")
    with STATE.lock:
        set_save(match["path"])
        STATE.payload = STATE.chronicle = STATE.records = None
        STATE.error = None
        save_prefs(dict(load_prefs(), current=match["key"]))
    print(f"[{time.strftime('%H:%M:%S')}] switched to {SAVE_PATH}\n  notes: {STORY.path}", flush=True)
    STATE.refresh.set()
    return match


def current_source():
    try:
        if os.path.getmtime(WORK_PATH) > os.path.getmtime(SAVE_PATH):
            return WORK_PATH
    except OSError:
        pass
    return SAVE_PATH


NULL_YEAR = 1700  # the game stores "no date" as 1665-12-11

SIZES = ["Insignificant", "Tiny", "Small", "Medium", "Big", "Large", "Titanic"]
PERCEPTION = {1: "Major Star", 2: "Star", 3: "Well Known", 4: "Recognisable", 5: "Unimportant"}
AREAS = [("USA", 1, 11), ("Canada", 12, 18), ("Mexico", 19, 24), ("British Isles", 25, 30),
         ("Japan", 31, 38), ("Europe", 39, 46), ("Oceania", 47, 53), ("India", 54, 57)]
REGIONS = [
    "Great Lakes", "Mid Atlantic", "Mid South", "Mid West", "New England", "North West",
    "South East", "South West", "Tri State", "Puerto Rico", "Hawaii",
    "Maritimes", "Quebec", "Ontario", "Alberta", "Saskatchewan", "Manitoba", "British Columbia",
    "Noreste", "Noroccidente", "Sureste", "Sur", "Centro", "Occidente",
    "Midlands", "Northern England", "Scotland", "Southern England", "Ireland", "Wales",
    "Tohoku", "Kanto", "Chubu", "Kansai", "Chugoku", "Shikoku", "Kyushu", "Hokkaido",
    "Western Europe", "Iberia", "Southern Med", "Southern Europe", "Central Europe",
    "Scandinavia", "Eastern Europe", "Russia",
    "New South Wales", "Queensland", "South Australia", "Victoria", "Western Australia",
    "Tasmania", "New Zealand",
    "India 1", "India 2", "India 3", "India 4",
]
INCOME = [("Inc_Broadcast", "Broadcasting"), ("Inc_PPVRev", "Pay-per-view"),
          ("Inc_Merchandise", "Merchandise"), ("Inc_Ticket", "Tickets"),
          ("Inc_Sponsor", "Sponsors"), ("Inc_Media", "Media"), ("Inc_Alliance", "Alliance"),
          ("Inc_Dev", "Developmental"), ("Inc_Misc", "Misc")]
EXPENSE = [("Exp_Worker", "Workers"), ("Exp_Media", "Media"), ("Exp_Showcosts", "Show costs"),
           ("Exp_Marketing", "Marketing"), ("Exp_Production", "Production"),
           ("Exp_Merchandise", "Merchandise"), ("Exp_Tax", "Tax"), ("Exp_Dev", "Developmental"),
           ("Exp_Dojo", "Performance centre"), ("Exp_Alliance", "Alliance"), ("Exp_Misc", "Misc")]


# ---------------------------------------------------------------- helpers

def d(v):
    """Date -> ISO string, or None for the game's null date."""
    if isinstance(v, (dt.datetime, dt.date)) and v.year > NULL_YEAR:
        return v.strftime("%Y-%m-%d")
    return None


def n(v):
    if v is None:
        return 0
    if isinstance(v, Decimal):
        return float(v)
    return v


def rows(cur, sql, *params):
    cur.execute(sql, params)
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def area_avgs(row, prefix="Over"):
    out = []
    for name, a, b in AREAS:
        vals = [n(row.get(f"{prefix}{i}")) for i in range(a, b + 1)]
        out.append({"name": name, "avg": round(sum(vals) / len(vals) / 10, 1),
                    "regions": [{"name": REGIONS[i - 1], "v": round(n(row.get(f"{prefix}{i}")) / 10, 1)}
                                for i in range(a, b + 1)]})
    return out


def month_label(date, back):
    y, m = date.year, date.month - back
    while m < 1:
        m += 12
        y -= 1
    return f"{y}-{m:02d}"


# ---------------------------------------------------------------- data build

def build(path):
    cn = pyodbc.connect(
        r"DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};DBQ=" + path
        + ";PWD=" + PASSWORD + ";ReadOnly=1", autocommit=True)
    try:
        return _build(cn.cursor())
    finally:
        cn.close()


def _build(cur):
    gi = rows(cur, "SELECT CurrentGameDate, StartDate FROM tblGameInfo")[0]
    today = gi["CurrentGameDate"]
    feds = rows(cur, "SELECT * FROM tblFed WHERE User_Controlled<>0")
    if not feds:
        raise RuntimeError("No user-controlled company found in this save.")
    fed = feds[0]
    fid = fed["UID"]

    names = {r["UID"]: r["Name"] for r in rows(cur, "SELECT UID, Name FROM tblWorker")}
    player = rows(cur, "SELECT Player FROM tblPlayerInfo")
    player_name = names.get(player[0]["Player"], "") if player else ""

    # ---- roster ---------------------------------------------------------
    contracts = rows(cur, """
        SELECT c.WorkerUID, c.Name, c.Face, c.Perception, c.PerceptionScore, c.ContractMomentum,
               c.Amount, c.PaidMonthly, c.Daysleft, c.WrittenContract, c.Developmental,
               c.Position_Wrestler, c.Position_Occasional, c.Position_Referee, c.Position_Announcer,
               c.Position_Colour, c.Position_Manager, c.Position_Personality, c.Position_Roadagent,
               c.Away, c.Leaving, c.PlasterCaster_Gimmick, c.PlasterCaster_Rating, w.Birthday
        FROM tblContract AS c LEFT JOIN tblWorker AS w ON c.WorkerUID = w.UID
        WHERE c.FedUID = ?""", fid)
    ring = {c["WorkerUID"]: c["Name"] for c in contracts}

    def who(uid):
        return ring.get(uid) or names.get(uid) or "?"

    home = next((i for i, (_, a, b) in enumerate(AREAS) if a <= n(fed["Based_In"]) <= b), 0)
    ha, hb = AREAS[home][1], AREAS[home][2]
    pops = {}
    for r in rows(cur, """SELECT o.* FROM tblWorkerOver AS o INNER JOIN tblContract AS c
                          ON o.WorkerUID = c.WorkerUID WHERE c.FedUID = ?""", fid):
        vals = [n(r.get(f"Over{i}")) for i in range(ha, hb + 1)]
        pops[r["WorkerUID"]] = round(sum(vals) / len(vals) / 10, 1)

    # ---- matches & segments --------------------------------------------
    cards = rows(cur, """SELECT UID, CardName, TV, Attendance, Viewers, Overall_Rating, PastCardWhen,
                                SellOut, Cancelled FROM tblPastCard WHERE Fed = ? ORDER BY UID""", fid)
    card_by_id = {c["UID"]: c for c in cards}
    segs = rows(cur, """SELECT UID, CardUID, LogEntry, Match_Type, Rating, Victor, Extra_Notes,
                               PreShow, PostShow, TimeStampText, Title1, Title2, Title3
                        FROM tblMatchLog WHERE Fed = ? ORDER BY UID""", fid)
    comps = rows(cur, """SELECT c.MatchLogUID, c.Worker, c.Side, c.Performance
                         FROM tblMatchLogCompetitor AS c INNER JOIN tblMatchLog AS m
                         ON c.MatchLogUID = m.UID WHERE m.Fed = ?""", fid)
    by_match = {}
    for c in comps:
        by_match.setdefault(c["MatchLogUID"], []).append(c)

    cutoff = today - dt.timedelta(days=90)
    rec = {}  # worker -> stats

    def stat(uid):
        return rec.setdefault(uid, {"w": 0, "l": 0, "d": 0, "w90": 0, "l90": 0, "d90": 0,
                                    "perf": [], "last": []})

    matches = []
    for s in segs:
        if n(s["Victor"]) == -1 and not n(s["Match_Type"]):
            continue  # angle
        card = card_by_id.get(s["CardUID"])
        when = card["PastCardWhen"] if card else None
        matches.append({"text": s["LogEntry"], "rating": n(s["Rating"]) / 10,
                        "note": s["Extra_Notes"] or "", "show": card["CardName"] if card else "",
                        "date": d(when), "_when": when})
        people = by_match.get(s["UID"], [])
        sides = {n(p["Side"]) for p in people}
        victor = n(s["Victor"])
        if victor and victor not in sides:
            continue  # battle royals etc: winner is not encoded as a side
        recent = bool(when and when >= cutoff)
        for p in people:
            st = stat(p["Worker"])
            res = "d" if not victor else ("w" if n(p["Side"]) == victor else "l")
            st[res] += 1
            st["last"].append(res)
            if recent:
                st[res + "90"] += 1
                if n(p["Performance"]) > 0:
                    st["perf"].append(n(p["Performance"]) / 10)

    roster = []
    for c in contracts:
        st = rec.get(c["WorkerUID"], {})
        perf = st.get("perf", [])
        roles = [lbl for key, lbl in (("Position_Wrestler", "Wrestler"), ("Position_Occasional", "Occasional"),
                                      ("Position_Manager", "Manager"), ("Position_Announcer", "Announcer"),
                                      ("Position_Colour", "Colour"), ("Position_Referee", "Referee"),
                                      ("Position_Roadagent", "Road agent"), ("Position_Personality", "Personality"))
                 if c.get(key)]
        bday = c.get("Birthday")
        age = None
        if bday and bday.year > NULL_YEAR:
            age = today.year - bday.year - ((today.month, today.day) < (bday.month, bday.day))
        roster.append({
            "id": c["WorkerUID"], "name": c["Name"], "face": bool(c["Face"]),
            "perception": n(c["Perception"]), "perceptionName": PERCEPTION.get(n(c["Perception"]), ""),
            "momentum": n(c["ContractMomentum"]), "wage": n(c["Amount"]), "monthly": bool(c["PaidMonthly"]),
            "daysLeft": n(c["Daysleft"]), "written": bool(c["WrittenContract"]),
            "dev": bool(c["Developmental"]), "roles": roles, "wrestler": bool(c["Position_Wrestler"]),
            "away": bool(c["Away"]), "leaving": bool(c["Leaving"]),
            "gimmick": c["PlasterCaster_Gimmick"] or "", "gimmickRating": n(c["PlasterCaster_Rating"]) / 10,
            "age": age, "pop": pops.get(c["WorkerUID"]),
            "w": st.get("w", 0), "l": st.get("l", 0), "d": st.get("d", 0),
            "w90": st.get("w90", 0), "l90": st.get("l90", 0), "d90": st.get("d90", 0),
            "perf90": round(sum(perf) / len(perf), 1) if perf else None, "n90": len(perf),
            "form": "".join(st.get("last", [])[-6:]).upper(),
        })

    # ---- shows ----------------------------------------------------------
    shows = [{"id": c["UID"], "date": d(c["PastCardWhen"]), "name": c["CardName"], "tv": bool(c["TV"]),
              "attendance": n(c["Attendance"]), "viewers": max(n(c["Viewers"]), 0),
              "rating": n(c["Overall_Rating"]) / 10, "sellout": bool(c["SellOut"])}
             for c in cards if not c["Cancelled"]]
    last_show = None
    if shows:
        last_show = dict(shows[-1])
        last_show["segments"] = [
            {"text": s["LogEntry"], "rating": n(s["Rating"]) / 10,
             "isMatch": not (n(s["Victor"]) == -1 and not n(s["Match_Type"])),
             "note": s["Extra_Notes"] or "", "time": (s["TimeStampText"] or "").strip(),
             "pre": bool(s["PreShow"]), "post": bool(s["PostShow"])}
            for s in segs if s["CardUID"] == last_show["id"]]

    month_ago = today - dt.timedelta(days=30)

    def top(ms):
        return [{k: v for k, v in m.items() if k != "_when"}
                for m in sorted(ms, key=lambda m: -m["rating"])[:10]]

    top_matches = {"recent": top([m for m in matches if m["_when"] and m["_when"] >= month_ago]),
                   "allTime": top(matches)}

    # ---- finance --------------------------------------------------------
    def fin(r):
        inc = [{"k": lbl, "v": n(r.get(k))} for k, lbl in INCOME if n(r.get(k))]
        exp = [{"k": lbl, "v": n(r.get(k))} for k, lbl in EXPENSE if n(r.get(k))]
        inc.sort(key=lambda x: -x["v"])
        exp.sort(key=lambda x: -x["v"])
        return inc, exp

    months = []
    for r in rows(cur, "SELECT * FROM tblFinanceHistory WHERE Fed = ? ORDER BY Howlong DESC", fid):
        inc, exp = fin(r)
        ti, te = sum(x["v"] for x in inc), sum(x["v"] for x in exp)
        months.append({"label": month_label(today, n(r["Howlong"])), "income": ti, "expenses": te,
                       "net": ti - te, "balance": n(r["FinalMoney"])})
    cur_fin = rows(cur, "SELECT * FROM tblFinance WHERE Fed = ?", fid)
    inc, exp = fin(cur_fin[0]) if cur_fin else ([], [])
    ti, te = sum(x["v"] for x in inc), sum(x["v"] for x in exp)
    months.append({"label": month_label(today, 0), "income": ti, "expenses": te, "net": ti - te,
                   "balance": n(fed["Money"]), "partial": True})
    finance = {"months": months, "income": inc, "expenses": exp, "incomeTotal": ti, "expenseTotal": te}

    # ---- popularity -----------------------------------------------------
    fo = rows(cur, "SELECT * FROM tblFedOver WHERE FedUID = ?", fid)
    areas = area_avgs(fo[0]) if fo else []
    hist = []
    for r in rows(cur, """SELECT h.HowLong, h.Prestige, o.* FROM tblFedHistory AS h
                          INNER JOIN tblFedHistoryOver AS o ON h.UID = o.FedHistoryUID
                          WHERE h.FedUID = ? ORDER BY h.HowLong DESC""", fid):
        av = area_avgs(r)
        world = [n(r.get(f"Over{i}")) for i in range(1, 58)]
        hist.append({"label": month_label(today, n(r["HowLong"])), "home": av[home]["avg"],
                     "world": round(sum(world) / len(world) / 10, 1), "prestige": n(r["Prestige"]) / 10})
    if areas:
        world = [n(fo[0].get(f"Over{i}")) for i in range(1, 58)]
        hist.append({"label": month_label(today, 0), "home": areas[home]["avg"],
                     "world": round(sum(world) / len(world) / 10, 1), "prestige": n(fed["Prestige"]) / 10})
    popularity = {"areas": areas, "history": hist, "homeArea": AREAS[home][0]}

    # ---- titles ---------------------------------------------------------
    belts = rows(cur, """SELECT UID, Name, BeltLevel, Prestige, Holder1, Holder2, Holder3, Defences,
                                BeltCaptured, Active, Achievement FROM tblBelt WHERE Fed = ?""", fid)
    trophies = {b["UID"] for b in belts if b["Achievement"]}   # Royal Rumble, King of the Ring: won, not defended
    live_belts = {b["UID"] for b in belts if b["Active"]}
    belt_name = {b["UID"]: b["Name"] for b in belts}
    champions = []
    for b in belts:
        if not b["Active"] or not n(b["Holder1"]):
            continue
        cap = b["BeltCaptured"]
        champions.append({"belt": b["Name"], "level": n(b["BeltLevel"]), "prestige": n(b["Prestige"]) / 10,
                          "holders": [who(h) for h in (b["Holder1"], b["Holder2"], b["Holder3"]) if n(h)],
                          "since": d(cap), "days": (today - cap).days if d(cap) else None,
                          "defences": max(n(b["Defences"]), 0)})
    champions.sort(key=lambda c: -c["prestige"])
    changes = []
    if belt_name:
        for r in rows(cur, "SELECT TOP 60 * FROM tblBeltHistory ORDER BY UID DESC"):
            hs = [h for h in (r["Holder_Name1"], r["Holder_Name2"], r["Holder_Name3"]) if h]
            if r["BeltUID"] in belt_name and hs and d(r["BeltCaptured"]):
                changes.append({"belt": belt_name[r["BeltUID"]], "holders": hs, "date": d(r["BeltCaptured"]),
                                "lost": d(r["BeltLost"])})
        changes.sort(key=lambda c: c["date"], reverse=True)
        changes = changes[:10]

    # ---- storylines -----------------------------------------------------
    inv = {}
    for r in rows(cur, "SELECT StorylineUID, WorkerUID, MajorRole FROM tblStorylineInvolved WHERE FedUID = ?", fid):
        inv.setdefault(r["StorylineUID"], []).append((not r["MajorRole"], who(r["WorkerUID"])))
    storylines = [{"name": s["Name"], "heat": n(s["Heat"]) / 10, "start": d(s["StoryStartDate"]),
                   "people": [p for _, p in sorted(inv.get(s["UID"], []))]}
                  for s in rows(cur, "SELECT UID, Name, Heat, StoryStartDate FROM tblStoryline WHERE FedUID = ?", fid)]
    storylines.sort(key=lambda s: -s["heat"])

    # ---- absences -------------------------------------------------------
    absences = []
    for tbl, default in (("tblOutInj", "Injured"), ("tblAway", "Away")):
        for r in rows(cur, f"""SELECT o.Worker, o.DaysLeft, i.Name FROM {tbl} AS o
                               LEFT JOIN tblInjury AS i ON o.Reason = i.UID"""):
            if r["Worker"] in ring:
                absences.append({"name": ring[r["Worker"]], "reason": r["Name"] or default,
                                 "daysLeft": n(r["DaysLeft"]), "injury": bool(r["Name"])})
    absences.sort(key=lambda a: a["daysLeft"])

    # ---- news, schedule, world -----------------------------------------
    news = [{"date": d(r["TickerDate"]), "heading": r["Heading"], "story": r["Story"],
             "importance": n(r["Importance"]), "mine": fid in (r["Fed1"], r["Fed2"])}
            for r in rows(cur, """SELECT TOP 80 Heading, Story, TickerDate, Importance, Fed1, Fed2
                                  FROM tblTicker ORDER BY StoryOrder DESC""")]
    schedule = [{"date": d(r["DiaryDate"]), "name": r["Name"]}
                for r in rows(cur, """SELECT TOP 12 DiaryDate, Name FROM tblCalendar
                                      WHERE DiaryDate >= ? AND UserFed <> 0 ORDER BY DiaryDate""", today)]
    rankings = [{"rank": n(r["Ranking"]), "name": r["Name"], "initials": r["Initials"],
                 "size": SIZES[n(r["Size"])] if 0 <= n(r["Size"]) < len(SIZES) else "",
                 "prestige": n(r["Prestige"]) / 10, "momentum": n(r["Momentum"]) / 10,
                 "money": n(r["Money"]), "mine": r["UID"] == fid}
                for r in rows(cur, """SELECT TOP 15 UID, Name, Initials, Size, Prestige, Momentum, Money, Ranking
                                      FROM tblFed WHERE Trading <> 0 AND Ranking > 0 ORDER BY Ranking""")]
    locker = [{"story": r["Story"], "impact": n(r["Impact"]), "daysLeft": n(r["DaysLeft"])}
              for r in rows(cur, "SELECT Story, Impact, DaysLeft FROM tblLocker WHERE Fed = ? ORDER BY DaysLeft", fid)]

    # ---- chronicle: every show with every segment, for the story view ----
    used = {}
    seg_by_card = {}
    for s in segs:
        ppl = [p["Worker"] for p in by_match.get(s["UID"], [])]
        for p in ppl:
            used[p] = who(p)
        seg_by_card.setdefault(s["CardUID"], []).append({
            "id": s["UID"], "text": s["LogEntry"], "rating": n(s["Rating"]) / 10,
            "m": not (n(s["Victor"]) == -1 and not n(s["Match_Type"])),
            "note": s["Extra_Notes"] or "", "time": (s["TimeStampText"] or "").strip(), "people": ppl})
    chronicle = {"people": used, "shows": [
        {"id": c["UID"], "date": d(c["PastCardWhen"]), "name": c["CardName"], "tv": bool(c["TV"]),
         "rating": n(c["Overall_Rating"]) / 10, "attendance": n(c["Attendance"]),
         "segs": seg_by_card.get(c["UID"], [])}
        for c in cards if not c["Cancelled"]]}

    # ---- records: every match with its sides and winner, plus every title reign ----
    rec_matches = []
    for s in segs:
        card = card_by_id.get(s["CardUID"])
        if (n(s["Victor"]) == -1 and not n(s["Match_Type"])) or not card or card["Cancelled"]:
            continue
        sides = {}
        for p in by_match.get(s["UID"], []):
            sides.setdefault(n(p["Side"]), []).append(p["Worker"])
        if len(sides) < 2 or not d(card["PastCardWhen"]):
            continue
        order = sorted(sides)
        victor = n(s["Victor"])
        rec_matches.append({
            "id": s["UID"], "d": d(card["PastCardWhen"]), "show": card["CardName"], "tv": bool(card["TV"]),
            "r": n(s["Rating"]) / 10, "sides": [sides[k] for k in order],
            "win": order.index(victor) if victor in sides else -1,
            "titles": [belt_name[t] for t in (n(s["Title1"]), n(s["Title2"]), n(s["Title3"]))
                       if t in belt_name and t not in trophies],
            "text": s["LogEntry"], "note": s["Extra_Notes"] or ""})
    reigns, seen = [], set()

    def reign(belt, ids, hnames, cap, lost, defs):
        ids = [i for i in ids if n(i)]
        if not ids or not d(cap) or (belt, d(cap)) in seen:
            return
        seen.add((belt, d(cap)))
        end = lost if d(lost) else None
        reigns.append({"belt": belt_name[belt], "ids": ids, "trophy": belt in trophies, "_b": belt, "_cap": cap,
                       "holders": [h or who(i) for i, h in zip(ids, hnames)], "from": d(cap), "to": d(end),
                       "days": max(((end or today) - cap).days, 0), "defences": n(defs) if n(defs) >= 0 else None})
    if belt_name:
        for r in rows(cur, "SELECT * FROM tblBeltHistory ORDER BY UID"):
            if r["BeltUID"] in belt_name:
                reign(r["BeltUID"], (r["Holder1"], r["Holder2"], r["Holder3"]),
                      (r["Holder_Name1"], r["Holder_Name2"], r["Holder_Name3"]), r["BeltCaptured"], r["BeltLost"],
                      r["Defences"])
        for b in belts:
            if b["Active"]:
                reign(b["UID"], (b["Holder1"], b["Holder2"], b["Holder3"]), ("", "", ""), b["BeltCaptured"], None,
                      b["Defences"])
    # A reign with no end date is only current if nothing came after it on that title.
    by_belt = {}
    for r in sorted(reigns, key=lambda r: r["_cap"]):
        by_belt.setdefault(r["_b"], []).append(r)
    for belt, rs in by_belt.items():
        for a, b in zip(rs, rs[1:]):
            if not a["to"]:
                a["to"], a["days"] = b["from"], max((b["_cap"] - a["_cap"]).days, 0)
        if not rs[-1]["to"] and belt not in live_belts:
            rs[-1]["to"], rs[-1]["days"] = "unknown", 0
    for r in reigns:
        del r["_b"], r["_cap"]
    records = {"today": d(today), "matches": rec_matches, "reigns": reigns}

    # ---- the card being booked right now, with its road agent notes ----
    booking = []
    try:
        ub = rows(cur, "SELECT UID, Segment_Name, Match FROM tblUserBooking")
        inv_b, notes_b = {}, {}
        for r in rows(cur, "SELECT UserBookingUID, Involved FROM tblUserBookingInvolvedMatch"):
            inv_b.setdefault(r["UserBookingUID"], []).append(r["Involved"])
        for r in rows(cur, """SELECT UserBookingUID, RoadAgent_Type, RoadAgent_Worker, RoadAgent_Attack
                              FROM tblUserBookingNote ORDER BY UserBookingUID, Position"""):
            notes_b.setdefault(r["UserBookingUID"], []).append(
                [n(r["RoadAgent_Type"]), n(r["RoadAgent_Worker"]), n(r["RoadAgent_Attack"])])
        c_win, c_fin, c_way = note_codes()
        for b in ub:
            if not b["Match"] or not inv_b.get(b["UID"]):
                continue
            codes = notes_b.get(b["UID"], [])
            booking.append({
                "name": b["Segment_Name"], "people": sorted(inv_b[b["UID"]]),
                "winner": next((who(w) for t, w, _ in codes if t == c_win and w), None),
                "finish": next((c_fin[t] for t, _, _ in codes if t in c_fin), None),
                "way": next((c_way[t] for t, _, _ in codes if t in c_way), None),
                "codes": codes})
        tonight = rows(cur, "SELECT COUNT(*) AS c FROM tblTonightsSchedule WHERE FedUID = ?", fid)[0]["c"]
    except pyodbc.Error:
        tonight = 0

    size = n(fed["Size"])
    return {
        "_chronicle": chronicle, "_booking": booking, "_records": records, "showsTonight": tonight,
        "game": {"date": d(today), "startDate": d(gi["StartDate"]), "player": player_name},
        "fed": {"name": fed["Name"], "initials": fed["Initials"],
                "size": SIZES[size] if 0 <= size < len(SIZES) else str(size),
                "prestige": n(fed["Prestige"]) / 10, "momentum": n(fed["Momentum"]) / 10,
                "money": n(fed["Money"]), "ranking": n(fed["Ranking"]),
                "lockerroom": n(fed["Lockerroom"]) / 10, "rosterSize": len(roster)},
        "finance": finance, "popularity": popularity, "shows": shows, "lastShow": last_show,
        "topMatches": top_matches, "roster": roster, "champions": champions, "titleChanges": changes,
        "storylines": storylines, "absences": absences, "news": news, "schedule": schedule,
        "rankings": rankings, "locker": locker,
    }


# ---------------------------------------------------------------- state + watcher

class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.payload = None      # JSON bytes
        self.chronicle = None    # dict: shows + people, rebuilt with each snapshot
        self.records = None      # dict: every match with sides and winner, and title reigns
        self.version = 0
        self.error = None
        self.listeners = set()
        self.refresh = threading.Event()

    def publish(self, data=None, error=None):
        with self.lock:
            self.error = error
            if data is not None:
                self.chronicle = data.pop("_chronicle", None)
                self.records = data.pop("_records", None)
                data["booking"] = data.pop("_booking", [])
                try:
                    data["finishesCaptured"] = STORY.capture(data["game"]["date"], data["booking"], self.chronicle,
                                                             replace=data.get("showsTonight") == 1)
                except Exception as e:   # never let story bookkeeping block the dashboard
                    print(f"booking capture failed: {e}", file=sys.stderr, flush=True)
                self.version += 1
                data["version"] = self.version
                data["snapshotAt"] = dt.datetime.now().isoformat(timespec="seconds")
                self.payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
            msg = {"version": self.version, "error": error}
            for q in list(self.listeners):
                q.put(msg)


STATE = State()


class Story:
    """The user's own story notes, kept in a JSON file that the dashboard owns."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            data = {}
        data.setdefault("version", 1)
        data.setdefault("notes", [])
        data.setdefault("yearNotes", [])
        data.setdefault("segments", {})   # per-segment facts the save does not keep, e.g. the finish
        return data

    def _save(self, data):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        if os.path.exists(self.path):
            shutil.copyfile(self.path, self.path + ".bak")
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    def upsert(self, body):
        text = str(body.get("text", "")).strip()
        if not text:
            raise ValueError("A note needs some text.")
        with self.lock:
            data = self.load()
            if body.get("year") is not None:   # a note about a whole year
                bucket = data["yearNotes"]
                note = {"year": int(body["year"]), "title": str(body.get("title", "")).strip(), "text": text}
            else:
                bucket = data["notes"]
                note = {"date": str(body["date"]), "show": str(body.get("show", "")),
                        "cardUid": body.get("cardUid"), "segUid": body.get("segUid"),
                        "order": body.get("order", 999), "text": text}
            nid = body.get("id")
            old = next((x for x in bucket if x["id"] == nid), None) if nid else None
            if old:
                old.update(note)
                note = old
            else:
                note["id"] = "u" + format(time.time_ns() // 1000, "x")
                bucket.append(note)
            self._save(data)
            return note

    def set_finish(self, seg_uid, way, finish):
        """How a match ended (way: pinfall, submission...; finish: clean, tainted...). Not in the save."""
        entry = {k: str(v).strip() for k, v in (("way", way), ("finish", finish)) if v and str(v).strip()}
        with self.lock:
            data = self.load()
            key = str(int(seg_uid))
            if entry:
                data["segments"][key] = entry
            else:
                data["segments"].pop(key, None)
            self._save(data)
            return entry

    def capture(self, date, booking, chronicle, replace=False):
        """Remember the finishes booked for today's card; once the show has run, attach them to its matches.

        The save forgets road agent notes after a show, so this is the only record of them.
        Finishes you set by hand are never overwritten. Returns how many were attached this time.

        replace: the company has a single show tonight, so the card on screen is the whole truth and
        matches removed from it are forgotten. With several shows the same day the booking screen is
        reused for each, so records are merged instead.
        """
        with self.lock:
            data = self.load()
            before = json.dumps(data, sort_keys=True)
            booked = data.setdefault("bookings", {})
            if booking:
                day = {} if replace else {",".join(map(str, b["people"])): b for b in booked.get(date, [])}
                day.update({",".join(map(str, b["people"])): b for b in booking})
                booked[date] = list(day.values())
            applied = 0
            for show in (chronicle or {}).get("shows", []):
                for b in booked.get(show["date"], []):
                    found = {k: b[k] for k in ("way", "finish") if b.get(k)}
                    if not found:
                        continue
                    for seg in show["segs"]:
                        key = str(seg["id"])
                        if seg["m"] and set(b["people"]) <= set(seg["people"]) and key not in data["segments"]:
                            data["segments"][key] = dict(found, source="booking")
                            applied += 1
            if json.dumps(data, sort_keys=True) != before:
                self._save(data)
            return applied

    def delete(self, nid):
        with self.lock:
            data = self.load()
            for key in ("notes", "yearNotes"):
                data[key] = [x for x in data[key] if x["id"] != nid]
            self._save(data)


STORY = None      # the notes of the save being followed; set with the save


def snapshot_and_build():
    os.makedirs(SNAP_DIR, exist_ok=True)
    tmp = SNAP_PATH + ".tmp"
    source = current_source()
    shutil.copyfile(source, tmp)
    os.replace(tmp, SNAP_PATH)
    t = time.time()
    data = build(SNAP_PATH)
    data["source"] = "working" if source == WORK_PATH else "saved"
    data["save"] = save_label(SAVE_PATH)
    print(f"[{time.strftime('%H:%M:%S')}] snapshot built in {time.time() - t:.1f}s "
          f"(game date {data['game']['date']})", flush=True)
    return data


def watch():
    built = None        # signature of the last snapshot we built
    seen = None         # last signature observed
    seen_at = first_at = 0.0
    last_build = 0.0
    while True:
        forced = STATE.refresh.is_set()
        now = time.time()
        try:
            source = current_source()
            st = os.stat(source)
            sig = (source, st.st_mtime_ns, st.st_size)
        except OSError as e:
            STATE.publish(error=f"Cannot read save file: {e}")
            time.sleep(max(POLL, 5))
            continue
        if sig != seen:
            seen, seen_at = sig, now
            if not first_at:
                first_at = now
        due = sig != built and (now - seen_at >= SETTLE or now - first_at >= MAX_WAIT)
        if FORCE and now - last_build >= FORCE:
            due = True
        if due or forced or built is None:
            STATE.refresh.clear()
            try:
                target = SAVE_PATH
                data = snapshot_and_build()
                if target != SAVE_PATH:          # the save was switched while this one was being read
                    STATE.refresh.set()
                    continue
                STATE.publish(data=data)
                built, first_at, last_build = sig, 0.0, time.time()
            except Exception as e:  # mid-write copy, file locked, etc: keep old data, retry
                print(f"[{time.strftime('%H:%M:%S')}] build failed: {e}", file=sys.stderr, flush=True)
                STATE.publish(error=f"Last refresh failed, retrying: {e}")
                built = built or ()
                seen_at, first_at = time.time() + 5, time.time() + 5
        STATE.refresh.wait(POLL)


# ---------------------------------------------------------------- http

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            with open(os.path.join(HERE, "static", "index.html"), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif path == "/api/data":
            with STATE.lock:
                body, err = STATE.payload, STATE.error
            if body is None:
                self._send(503, json.dumps({"error": err or "Loading the save…"}).encode(), "application/json")
            else:
                self._send(200, body, "application/json; charset=utf-8")
        elif path == "/api/saves":
            self._send(200, json.dumps(find_saves(), ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
        elif path == "/records.js":
            with open(os.path.join(HERE, "static", "records.js"), "rb") as f:
                self._send(200, f.read(), "text/javascript; charset=utf-8")
        elif path == "/api/records":
            with STATE.lock:
                rec, chron = STATE.records, STATE.chronicle
            if rec is None or chron is None:
                self._send(503, b'{"error": "Loading the save"}', "application/json")
            else:
                body = dict(rec, people=chron["people"], finishes=STORY.load()["segments"])
                self._send(200, json.dumps(body, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
        elif path == "/api/chronicle":
            with STATE.lock:
                chron = STATE.chronicle
            if chron is None:
                self._send(503, b'{"error": "Loading the save"}', "application/json")
            else:
                story = STORY.load()
                body = dict(chron, notes=story["notes"], yearNotes=story["yearNotes"], segments=story["segments"])
                self._send(200, json.dumps(body, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
        elif path == "/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            q = queue.Queue()
            with STATE.lock:
                STATE.listeners.add(q)
                q.put({"version": STATE.version, "error": STATE.error})
            try:
                while True:
                    try:
                        msg = q.get(timeout=15)
                        self.wfile.write(f"data: {json.dumps(msg)}\n\n".encode())
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
            except OSError:
                pass
            finally:
                with STATE.lock:
                    STATE.listeners.discard(q)
                self.close_connection = True
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if self.path == "/api/refresh":
            STATE.refresh.set()
            self._send(200, b"{}", "application/json")
        elif self.path == "/api/save":
            try:
                out = use_save(json.loads(raw.decode("utf-8"))["path"])
                self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except (ValueError, KeyError, OSError) as e:
                self._send(400, json.dumps({"error": str(e)}).encode("utf-8"), "application/json")
        elif self.path == "/api/suggest":
            try:
                body = json.loads(raw.decode("utf-8"))
                with STATE.lock:
                    chron = STATE.chronicle
                if chron is None:
                    raise ai.SuggestError("Loading the save", 503)
                out = ai.suggest(chron, STORY.load(), int(body["segUid"]), str(body.get("direction") or ""),
                                 CONFIG.get("ai"))
                self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except ai.SuggestError as e:
                self._send(e.status, json.dumps({"error": str(e)}).encode("utf-8"), "application/json")
            except (ValueError, KeyError, TypeError) as e:
                self._send(400, json.dumps({"error": str(e)}).encode("utf-8"), "application/json")
        elif self.path in ("/api/notes", "/api/notes/delete", "/api/segment"):
            try:
                body = json.loads(raw.decode("utf-8"))
                if self.path == "/api/segment":
                    out = STORY.set_finish(body["segUid"], body.get("way"), body.get("finish"))
                elif self.path.endswith("/delete"):
                    STORY.delete(body["id"])
                    out = {}
                else:
                    out = STORY.upsert(body)
                self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except (ValueError, KeyError) as e:
                self._send(400, json.dumps({"error": str(e)}).encode("utf-8"), "application/json")
        else:
            self._send(404, b"not found", "text/plain")


def main():
    pick_save()
    save_prefs(dict(load_prefs(), current=next(f["key"] for f in find_saves() if f["current"])))
    threading.Thread(target=watch, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    srv.daemon_threads = True
    print(f"TEW dashboard: http://127.0.0.1:{PORT}\nWatching: {SAVE_PATH}\nNotes: {STORY.path}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
