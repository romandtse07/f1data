"""An index of the FIA season documents in the lake, each classified from its title.

The documents DAG keeps the FIA's title, URL, event and publish time on every PDF it uploads
(fia/documents/...; see f1data.fia.documents). This reads them back into one row per PDF, with
what the title says: the document number, its kind, the cars named, the session and, for the
stewards' documents, the offence. One file per season, rebuilt from the bucket listing alone:

    fia/document_index/year=<season>/part-0.parquet

Titles checked 2026-12-20 against every PDF in the lake (2022-2026). They mostly run
"Doc 62 - Infringement - Car 1 - Leaving the track and gaining an advantage", but about half
(2022-23 and some later) have no "Doc N", and the rest of the wording drifts ("Offence",
"P1"/"Free Practice 1", "Sprint Shootout"/"Sprint Qualifying"). What a decision decided is in
the PDF, not the title.

    row = classify("Doc 58 - Summons - Car 63 - Leaving the track and gaining an advantage by Car 1")
    row["kind"], row["category"], row["car"], row["cars"]   # summons, stewards, 63, [63, 1]
"""
import re
import unicodedata
from collections.abc import Iterable, Mapping
from datetime import datetime

import pyarrow as pa

from f1data.fia import DOCUMENT_INDEX_ENDPOINT, SOURCE
from f1data.fia.documents import lake_prefix
from f1data.lake import lake_name

ENDPOINT = DOCUMENT_INDEX_ENDPOINT

# What issued a document, broadly. dbt/seeds/documents/fia_document_codes.csv repeats these three
# vocabularies for BigQuery; a test keeps it in step.
CATEGORIES: dict[str, str] = {
    "stewards": "The stewards: summonses, decisions (infringements and others), hearings.",
    "lap_deletions": "Lap times deleted in a session.",
    "results": "Classifications, starting grids, championship points.",
    "technical": "The technical delegate: scrutineering, parc ferme, components, checks, tyres.",
    "race_director": "The race director: event notes, procedures, timetable, declarations.",
    "admin": "Entry list, visas, driver changes, power unit and car presentation information.",
    "other": "None of the above.",
}
# Each kind, the category it belongs to, and what it is.
KINDS: dict[str, tuple[str, str]] = {
    "summons": ("stewards", "Called before the stewards over an incident or a breach."),
    "infringement": ("stewards", "The stewards' decision that a breach happened, with its penalty (\"Offence\" in older titles)."),
    "decision": ("stewards", "Any other stewards' decision: mostly no further action, protests, rights of review."),
    "hearing": ("stewards", "A hearing postponed or adjourned, or who attends one."),
    "stewards_note": ("stewards", "Any other communication from the stewards."),
    "deleted_laps": ("lap_deletions", "Lap times deleted in a session (track limits, yellow flags)."),
    "classification": ("results", "A session's classification, provisional or final."),
    "starting_grid": ("results", "The starting grid of a race or sprint, provisional or final."),
    "championship_points": ("results", "The championship standings after a race or sprint."),
    "scrutineering": ("technical", "The technical delegate's scrutineering report for one or more sessions."),
    "parc_ferme": ("technical", "Parts changed or work done under parc ferme."),
    "components": ("technical", "Power unit elements, gearboxes and other limited components used."),
    "post_race_checks": ("technical", "Checks on cars after the race."),
    "technical_report": ("technical", "A technical delegate's report on one car or one check."),
    "tyres": ("technical", "Tyre allocation, returns and use."),
    "event_notes": ("race_director", "The race director's event notes, maps and previews."),
    "race_director_note": ("race_director", "A one-off note from the race director."),
    "safety_car_times": ("race_director", "SC2-SC1 times and the like."),
    "procedure": ("race_director", "Pre- and post-session procedures, curfew, restricted periods."),
    "drivers_meeting": ("race_director", "The drivers' meeting."),
    "timetable": ("race_director", "The timetable and changes to it."),
    "hazard_declaration": ("race_director", "Heat, rain or lightning declarations."),
    "entry_list": ("admin", "The entry list."),
    "competition_visa": ("admin", "The competition visa."),
    "driver_change": ("admin", "A driver replaced or added."),
    "power_unit_information": ("admin", "The power unit suppliers' information."),
    "car_presentation": ("admin", "Car presentation and display."),
    "other": ("other", "None of the above."),
}
# What the stewards' documents are about, from the title.
OFFENCES: dict[str, str] = {
    "leaving_track_advantage": "Leaving the track and gaining an advantage.",
    "track_limits": "Leaving the track, track limits.",
    "impeding": "Impeding another car.",
    "unsafe_release": "Unsafe release from the pit stop.",
    "pit_lane_speeding": "Speeding in the pit lane.",
    "pit_lane": "Pit entry, pit exit or another pit lane breach.",
    "start": "Start procedure, practice starts, grid.",
    "yellow_flags": "Yellow flags not respected.",
    "red_flag": "Red flag not respected.",
    "penalty_not_served": "A penalty not served, or not served correctly.",
    "blue_flags": "Blue flags not respected.",
    "safety_car": "Safety car or VSC rules, SC2-SC1 times.",
    "race_director_instructions": "Race director's instructions not followed.",
    "collision": "A collision, contact or incident between cars.",
    "driving": "Erratic, slow or dangerous driving, or an unsafe car.",
    "parc_ferme": "Work or changes under parc ferme.",
    "components": "Power unit elements, gearboxes and other limited components.",
    "technical": "A technical breach: DRS, fuel, weight, skids, tyre pressures and the like.",
    "tyres": "Tyre returns and tyre use.",
    "right_of_review": "A petition for a right of review.",
    "protest": "A protest by a competitor.",
    "qualifying_107": "No qualifying time, or none within 107% of the fastest.",
    "conduct": "Media duties, meetings, ceremonies, behaviour and dress.",
    "other": "None of the above.",
}
# Sessions a title can name, as OpenF1 names them.
SESSIONS = ("Practice 1", "Practice 2", "Practice 3", "Sprint Qualifying", "Sprint", "Qualifying", "Race")

SCHEMA = pa.schema([
    ("document", pa.string()),       # the lake object
    ("event", pa.string()),          # as the FIA lists it
    ("published", pa.timestamp("us", tz="UTC")),
    ("title", pa.string()),
    ("source_url", pa.string()),
    ("doc_number", pa.int32()),      # "Doc 62", if the title has it
    ("kind", pa.string()),           # KINDS
    ("category", pa.string()),       # CATEGORIES
    ("session", pa.string()),        # SESSIONS, if the title names one only
    ("car", pa.int32()),             # the car a stewards' document is addressed to
    ("cars", pa.list_(pa.int32())),  # every car named, in order
    ("offence", pa.string()),        # OFFENCES, stewards' documents only
    ("subject", pa.string()),        # the title after its kind (and car)
    ("version", pa.int32()),         # "V2"
    ("corrected", pa.bool_()),       # corrected, revised, amended, updated
])

_STEWARDS = {"summons", "infringement", "decision"}
_YEAR_FOLDER = re.compile(r"year=(\d{4})/")
_DOC_NUMBER = re.compile(r"^\W*doc(?:ument)?\s*\.?\s*(\d+)[a-z]?\b\W*", re.I)
_SEPARATOR = re.compile(r"\s+-\s*|\s*-\s+|\s*;\s*")
_VERSION = re.compile(r"\bv(\d+)\b", re.I)
_CORRECTED = re.compile(r"\b(?:corrected|correction|revised|amended|updated)\b", re.I)
# "Car 1", "Cars 81 & 63", "Car numbers 16, 63 and 14", "Car 1 and Car 44".
_CARS = re.compile(r"\bcars?\s+(?:numbers?\s+)?(\d+(?:\s*(?:,|&|and)\s*(?:car\s+)?\d+)*)", re.I)
_CAR_ALONE = re.compile(r"^car\s+(\d+)$", re.I)
# First match wins; deleted laps before the stewards' kinds ("Infringement - Race Deleted Lap Times").
_KIND_RULES: list[tuple[str, re.Pattern]] = [(kind, re.compile(pattern, re.I)) for kind, pattern in [
    ("deleted_laps", r"\bdeleted lap"),
    ("summons", r"^summons\b"),
    ("infringement", r"^(?:infringe?ments?|infringment|offence)\b"),
    ("decision", r"^decisions?\b"),
    ("hearing", r"\bhearings?\b|review meeting"),
    ("stewards_note", r"\bstewards?\b|right of review|protest|^information\b|^clarification\b|penalty point|^correction$"),
    ("starting_grid", r"\bstarting grid\b|\brestart grid\b"),
    ("championship_points", r"\bchampionship points\b"),
    ("classification", r"\bclassification\b"),
    ("post_race_checks", r"post[- ]race (?:physical )?(?:checks|inspections|technical checks)"),
    ("parc_ferme", r"\bparc ferme\b|parts (?:and parameters )?(?:been )?replaced"),
    ("scrutineering", r"scrutineering"),
    ("components", r"\bpu elements?\b|\brncs?\b|survival cell change|gearbox"),
    ("power_unit_information", r"power unit information"),
    ("event_notes", r"event notes?\b|competition notes|testing notes|pirelli preview|circuit map"
                    r"|pit lane drawing|event drawings|race director'?s? notes\b"),
    ("safety_car_times", r"\bsc2\b|\bscl?2\b"),
    ("race_director_note", r"race director'?s? (?:note|communication)"),
    ("drivers_meeting", r"drivers?'? meeting"),
    ("timetable", r"timetable|change of schedule"),
    ("hazard_declaration", r"hazard declaration|lightn?ing risk"),
    ("tyres", r"\btyres?\b"),
    ("car_presentation", r"car presentation|display procedure"),
    ("procedure", r"procedure|covers[- ]on|curfew|restricted period|garage doors|grid boxes|kerbs"),
    ("entry_list", r"entry list"),
    ("competition_visa", r"competition visa"),
    ("driver_change", r"driver change|replacement driver|^driver\b"),
    ("technical_report", r"skid|weight|fuel|plank|legality|deflection|mgu|\bdrs\b|set-up sheet|components on car"
                         r"|\bcds\b|wing|infringement"),
]]
_OFFENCE_RULES: list[tuple[str, re.Pattern]] = [(offence, re.compile(pattern, re.I)) for offence, pattern in [
    ("right_of_review", r"right of review"),
    ("protest", r"protest"),
    ("qualifying_107", r"107|failing to set a (?:lap )?time"),
    ("conduct", r"press conference|\bmedia\b|fan engagement|drivers?'? (?:meeting|parade)|jewell?ery|unsportsmanlike"
                r"|appendix l\b|late (?:attendance|for)"
                r"|national anthem|medical centre|team principal"),
    ("leaving_track_advantage", r"leaving the track and gaining|gaining (?:a lasting )?advantage"),
    ("track_limits", r"leaving the track|track limits"),
    ("impeding", r"imped"),
    ("unsafe_release", r"unsafe release"),
    ("pit_lane_speeding", r"speeding in the pit|pit lane speeding|pit ?lane speed"),
    ("penalty_not_served", r"serv(?:e|ing) (?:a |time )?penalty"),
    ("start", r"\b(?:re)?start\b|practice starts?|starting (?:location|grid|procedure)|grid position|formation lap"),
    ("yellow_flags", r"yellow"),
    ("red_flag", r"red flag"),
    ("blue_flags", r"blue flag"),
    ("safety_car", r"\bscl?\d?\b|safety car|\bvsc\b"),
    ("race_director_instructions", r"race directors?'?s? (?:instruction|event notes)|\brd (?:instruction|event notes)"),
    ("pit_lane", r"\bpit\b|pit ?lane|pit entry|pit exit"),
    ("collision", r"collision|contact|incident|causing|crash|forcing"),
    ("driving", r"erratic|unnecessarily|slowly|unsafe|dangerous|overtak|driving|change (?:of )?direction|crossing the track|on foot|scooter"),
    ("parc_ferme", r"parc ferme"),
    ("components", r"\bpu\b|power unit|gearbox|\brnc|energy store|control electronics"),
    ("tyres", r"tyre"),
    ("technical", r"technical|\bdrs\b|mgu|\bers\b|fuel|weigh|skid|plank|deflection|wing|floor|legality|scrutineering"),
]]
# Session names as titles write them, most specific first; matched on the title with "race director" taken out.
_SESSION_RULES: list[tuple[str, re.Pattern]] = [(session, re.compile(pattern, re.I)) for session, pattern in [
    ("Sprint Qualifying", r"\bsprint (?:qualifying|shootout)\b|\bshootout\b|\bsq\b"),
    ("Practice 1", r"\b(?:f?p1|(?:free )?practice 1)\b"),
    ("Practice 2", r"\b(?:f?p2|(?:free )?practice 2)\b"),
    ("Practice 3", r"\b(?:f?p3|(?:free )?practice 3)\b"),
    ("Sprint", r"\bsprint\b"),
    ("Qualifying", r"\bqualifying\b|\bq\b"),
    # Not "Grand Prix": a title names its event whatever it's about ("2026 Dutch Grand Prix - Power Unit Information").
    ("Race", r"\brace\b|starting grid|restart grid|championship points"),
]]


def classify(title: str) -> dict:
    """What the title says: SCHEMA's doc_number to corrected."""
    text = _normalize(title)
    m = _DOC_NUMBER.match(text)
    doc_number = int(m.group(1)) if m else None
    rest = text[m.end():] if m else text.lstrip(" -?(")
    parts = [p for p in map(_unwrap, _SEPARATOR.split(rest)) if p]
    kind = _kind(rest, parts)
    cars = _cars(rest)
    # A stewards' document names its car (or team, official) right after its kind.
    car = None
    subject_parts = parts[1:] if kind in _STEWARDS and parts else parts
    if kind in _STEWARDS and subject_parts and (alone := _CAR_ALONE.match(subject_parts[0])):
        car = int(alone.group(1))
        subject_parts = subject_parts[1:]
    version = _VERSION.search(rest)
    return {
        "doc_number": doc_number,
        "kind": kind,
        "category": KINDS[kind][0],
        "session": _session(rest, kind),
        "car": car,
        "cars": cars,
        "offence": _offence(" - ".join(subject_parts)) if kind in _STEWARDS else None,
        "subject": " - ".join(subject_parts) or None,
        "version": int(version.group(1)) if version else None,
        "corrected": bool(_CORRECTED.search(rest)),
    }


def index_rows(
        objects: Iterable[tuple[str, Mapping[str, str]]], seasons: Iterable[int] | None = None,
    ) -> dict[int, list[dict]]:
    """SCHEMA rows by season, from (lake object name, its metadata) for the documents under lake_prefix().

    Objects that aren't PDFs, and with `seasons` those under another season's year= folder, are left out.
    A PDF left in without the DAG's metadata is an error.
    """
    seasons = set(seasons or ())
    by_season: dict[int, list[dict]] = {}
    for name, meta in objects:
        if not name.startswith(lake_prefix()) or not name.lower().endswith(".pdf"):
            continue
        folder = _YEAR_FOLDER.match(name[len(lake_prefix()):])
        if seasons and not (folder and int(folder.group(1)) in seasons):
            continue
        missing = [k for k in ("title", "season", "event", "published", "source_url") if not meta.get(k)]
        if missing:
            raise ValueError(f"{name}: no {missing} in its metadata; was it uploaded by fia_documents_download?")
        season = int(meta["season"])
        by_season.setdefault(season, []).append({
            "document": name,
            "event": meta["event"],
            "published": datetime.fromisoformat(meta["published"]),
            "title": meta["title"],
            "source_url": meta["source_url"],
            **classify(meta["title"]),
        })
    for rows in by_season.values():
        rows.sort(key=lambda r: (r["published"], r["document"]))
    return by_season


def to_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=SCHEMA)


def index_lake_name(season: int) -> str:
    """fia/document_index/year=<season>/part-0.parquet."""
    return lake_name(SOURCE, ENDPOINT, season)


def _normalize(title: str) -> str:
    """ASCII, one space between words, dashes as '-', curly quotes straight: "Parc Fermé" reads "Parc Ferme"."""
    title = title.translate(str.maketrans({"\u2013": "-", "\u2014": "-", "\u2019": "'", "\u2018": "'"}))
    title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    return " ".join(title.split())


def _unwrap(part: str) -> str:
    """A title part without its spaces, or a parenthesis it doesn't close: "(Infringement" reads "Infringement"."""
    part = part.strip()
    if part.startswith("(") and ")" not in part:
        part = part[1:].strip()
    if part.endswith(")") and "(" not in part:
        part = part[:-1].strip()
    return part


def _kind(rest: str, parts: list[str]) -> str:
    head = parts[0] if parts else ""
    for kind, pattern in _KIND_RULES:
        # The stewards' kinds only as the title's first part: "MGU-K infringement, Car 30" is a technical report.
        if pattern.search(head if kind in _STEWARDS else rest):
            return kind
    return "other"


def _cars(text: str) -> list[int]:
    cars: list[int] = []
    for m in _CARS.finditer(text):
        for number in re.findall(r"\d+", m.group(1)):
            if int(number) not in cars:
                cars.append(int(number))
    return cars


def _offence(subject: str) -> str:
    for offence, pattern in _OFFENCE_RULES:
        if pattern.search(subject):
            return offence
    return "other"


def _session(rest: str, kind: str) -> str | None:
    """The one session the title names, else None. Stewards' titles seldom name one."""
    text = re.sub(r"race directo?r'?s?|race track", "", rest, flags=re.I)
    found = []
    for session, pattern in _SESSION_RULES:
        if pattern.search(text):
            found.append(session)
            # "Sprint Qualifying" isn't also "Sprint" and "Qualifying".
            if session == "Sprint Qualifying":
                text = _SESSION_RULES[0][1].sub("", text)
    if kind in ("starting_grid", "championship_points") and "Sprint" in found:
        return "Sprint"
    return found[0] if len(found) == 1 else None
