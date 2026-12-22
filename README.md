# TEW IX live dashboard

A local web dashboard that follows a TEW IX save in real time.

## Run

Double-click `run.bat`, or:

```
python server.py
```

then open http://127.0.0.1:8765. Requires Python 3 with `pyodbc` (`pip install pyodbc`) and the
64-bit Microsoft Access ODBC driver.

## How it works

- `server.py` polls `TEW9Save.mdb` every 2 seconds. When the file changes and has been quiet for
  3 seconds, it copies it to `%TEMP%\tew-dashboard\snapshot.mdb`, queries the copy and pushes the
  new data to the browser. The live save is only ever copied, never opened or written.
- `static/index.html` is the whole front end (no dependencies, works offline).
- `config.json` holds the save path, database password, port and timings. Set
  `force_refresh_seconds` above 0 to re-read the save on a timer as well.

To follow another save, change `save_path` in `config.json` and restart. The dashboard shows the
first user-controlled company in the save.

## Notes on the data

The save format is undocumented, so these are readings of the tables, not official definitions:

- Ratings, popularity, prestige and heat are stored 0-1000 and shown out of 100.
- Worker momentum is shown as the raw stored number (the highest seen is 600).
- Win/loss records skip matches whose winner is not stored as a side (battle royals, rumbles).
- Area and region names follow the order of the game's 57 regions; the four India regions are
  not named.

## Chronicle (story notes)

The Chronicle tab shows every show in the save with its segments and ratings, and attaches your
own story notes to them. Notes live in `data/chronicle.json` (the previous version is kept as
`chronicle.json.bak` on every change); set `story_path` in `config.json` to keep the file elsewhere.
Notes are tied to a segment by its id in the save, and fall back to the show, then the date.

`import_notes.py <notes.txt> <draft.json>` proposes a segment for each line of a yearly notes file.
Its output is a draft to review, not the final file. Only 1992 has been imported so far.

## Live reading and booked finishes

While the game runs it works on `temp\TEW9Save.mdb` next to the save and only writes the save
itself when you save in game. The server follows whichever of the two is newer, so the dashboard
updates as you play.

The save does not keep how past matches ended, but the card being booked carries road agent notes
(`tblUserBookingNote`). Codes decoded so far: 1 = winner, 8 = clean decisive finish, 9 = tainted
finish, 10 = cheap finish, 200 = match aim "Regular". Each snapshot stores the booked finishes in
`data/chronicle.json` under `bookings`; once the show has run they are attached to the matching
segments (same date, same participants), never overwriting a finish set by hand.

## Story suggestions from Claude

In the Chronicle, the note editor has a **Suggest with Claude** button. It sends the target segment, the rest
of its show, the recent history of the people involved (with your notes), the stories written in the weeks
before, and what happened to them afterwards, then shows three candidate story lines. Click one to put it in
the box; nothing is saved until you press Save. Whatever you typed in the box first is used as a direction.

It needs the `anthropic` Python package and a Claude API sign-in, which is billed per use and is separate
from a claude.ai subscription:

    ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart

Restart the dashboard afterwards. The model and effort can be changed in `config.json`:
`"ai": {"model": "claude-opus-5-6", "effort": "medium"}`. The code is in `suggest.py`.

## Records tab

Win-loss records and analysis, recomputed in the browser from every match in the save each time the game
writes. Filters: wrestlers or exact teams, period, kind of match, TV or events, title matches, current roster
or everyone, minimum number of matches. Click a row for opponents, partners, yearly win rate, recorded
finishes, titles and latest matches. Battle royals are left out unless you pick them. Titles the save marks
as achievements (Royal Rumble, King of the Ring, Money In The Bank, Survivor) are listed as trophies and do
not count as title matches or reigns. The code is in `static/records.js`; the data comes from `/api/records`.

## Setting up on another PC

1. Install Python and run `python -m pip install pyodbc anthropic`.
2. Install the 64-bit Microsoft Access Database Engine if the Access driver is missing.
3. Copy `config.example.json` to `config.json` and fill in the save path, its password and `story_path`
   (the notes file, best kept in a synced folder so both PCs share it).
4. Optional, for story suggestions: set `ANTHROPIC_API_KEY` for your Windows user.
5. Double-click `run.bat`.

`config.json` and `data/` are not in git. Do not run the dashboard on two PCs at once: both would write
the notes file.
