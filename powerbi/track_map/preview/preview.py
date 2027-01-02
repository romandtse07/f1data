"""Draws track_map.deneb.json outside Power BI, with the rows its measures should give for sample.json.

Writes out/track_map.html, a page with the two slicers, and with --png a picture of every circuit at
every resolution. Vega comes from a CDN; --vega takes a folder with vega.min.js to work offline.
measures() is the arithmetic of ../measures.dax written again: it checks the chart, not the DAX.
"""
import argparse
import json
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).parent
OUT = HERE / "out"
CDN = "https://cdn.jsdelivr.net/npm/vega@6.4.0/build/vega.min.js"  # the version in Deneb 2.0
RESOLUTIONS = ["Segment", "Speed class", "Turns vs straights", "Sector"]
LEAST_LAPS = 10
SIZE = (1280, 720)
BROWSERS = ["msedge", "chrome", "chromium", "google-chrome",
            "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
            "C:/Program Files/Google/Chrome/Application/chrome.exe"]

PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<title>Track map preview</title>
<style>
  body { margin: 0; background: #07161D; color: #e6f0f5; font: 14px "Segoe UI", system-ui, sans-serif; }
  #pick { height: 40px; padding: 8px 16px 0; box-sizing: border-box; }
  #chart { margin: 0 16px; }
</style>
<div id="pick"><select id="circuit"></select> <select id="resolution"></select> Preview with sample data, not Power BI</div>
<div id="chart"></div>
<script src="__VEGA__"></script>
<script>
const SPEC = __SPEC__;
const ROWS = __ROWS__;
const asked = new URLSearchParams(location.search), chart = document.getElementById('chart');
const size = () => ({ width: innerWidth - 32, height: innerHeight - 56 });
// Deneb supplies this signal and fills the dataset.
const spec = { ...SPEC, signals: [{ name: 'denebContainer', value: size() }, ...SPEC.signals] };
const tooltip = (handler, event, item, value) => { chart.title = value ? Object.entries(value).map(e => e.join(': ')).join('\\n') : ''; };
const view = new vega.View(vega.parse(spec), { renderer: 'svg', container: chart, tooltip });
const pick = {};
const draw = () => view.signal('denebContainer', size()).data('dataset', ROWS[pick.circuit.value][pick.resolution.value]).runAsync();
for (const [id, names] of [['circuit', Object.keys(ROWS)], ['resolution', Object.keys(Object.values(ROWS)[0])]]) {
  pick[id] = document.getElementById(id);
  for (const name of names) pick[id].add(new Option(name, name));
  pick[id].value = asked.get(id) || names[0];
  pick[id].onchange = draw;
}
addEventListener('resize', draw);
draw();
</script>
"""


def segment_gap(s, least):
    """Map gap at segment: the two sides' vs field there, by the field's time through it. None if laps are few."""
    if min(s["laps_a"], s["laps_b"]) < least:
        return None
    return (s["vs_a"] / s["field_a"] - s["vs_b"] / s["field_b"]) * s["field_time_s"]


def measures(track, by, least=LEAST_LAPS):
    """The visual's rows, as Deneb would pass them: a column per field or measure, null for a blank."""
    by_segment = {}
    for s in track["segments"]:
        gap = segment_gap(s, least)
        by_segment[s["segment_order"]] = {
            "segment": s["segment"], "corner_name": s["corner_name"], "kind": s["kind"], "speed_class": s["speed_class"],
            "Map by picked": by, "Map by picked__highlight": by,
            "Map name A": track["name_a"], "Map name B": track["name_b"],
            "Map laps A": s["laps_a"], "Map laps B": s["laps_b"],
            "Map gap s": gap, "Map field s": s["field_time_s"]}
    pieces = {}
    for point, order, sector, x, y in track["points"]:
        pieces.setdefault((order, sector), []).append(f"{point},{round(x * 10)},{round(y * 10)}")
    rows = [
        {"__row__": row, "__selected__": "neutral", "segment_id": track["meeting_id"] * 100 + order,
         "sector_id": track["meeting_id"] * 10 + sector, "Map path": ";".join(path),
         **by_segment[order]}
        for row, ((order, sector), path) in enumerate(pieces.items())]
    if RESOLUTIONS[by] == "Sector":
        by_sector(track, rows, least)
    return rows


def by_sector(track, rows, least):
    """Official sector times in place of the segments' figures, on each sector's first piece only.

    Sector 2's is one too short to have a point drawn, as the real first piece is at some circuits.
    """
    for r in rows:
        r.update({"Map laps A": None, "Map laps B": None, "Map gap s": None, "Map field s": None})
    for s in track["sectors"]:
        first = next(r for r in rows if r["sector_id"] % 10 == s["sector"])
        if s["sector"] == 2:
            first = {**first, "__row__": len(rows), "Map path": None}
            rows.append(first)
        gap = s["gap_s"] if min(s["laps_a"], s["laps_b"]) >= least else None
        first.update({"Map laps A": s["laps_a"], "Map laps B": s["laps_b"], "Map gap s": gap,
                      "Map field s": s["field_time_s"]})


def check(track, rows):
    """Every segment and every sector has a piece."""
    pieces = {r["segment_id"] % 100: r for r in rows["Segment"]}
    assert set(pieces) == {s["segment_order"] for s in track["segments"]}
    gaps = [r["Map gap s"] for r in pieces.values() if r["Map gap s"] is not None]
    print(f"{track['circuit']}: lap {sum(gaps):+.3f} s, {len(gaps)} of {len(pieces)} segments")
    assert {r["sector_id"] % 10 for r in rows["Sector"]} == {s["sector"] for s in track["sectors"]}
    gaps = [r["Map gap s"] for r in rows["Sector"] if r["Map gap s"] is not None]
    print(f"{track['circuit']}: lap {sum(gaps):+.3f} s by official times, {len(gaps)} of 3 sectors")


def main():
    args = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    args.add_argument("--vega", type=Path, help="folder with vega.min.js")
    args.add_argument("--png", action="store_true", help="also take pictures, with Edge or Chrome")
    args = args.parse_args()

    sample = json.loads((HERE / "sample.json").read_text(encoding="utf-8"))
    rows = {t["circuit"]: {r: measures(t, by) for by, r in enumerate(RESOLUTIONS)} for t in sample}
    for track in sample:
        check(track, rows[track["circuit"]])
    vega = (args.vega / "vega.min.js").resolve().as_uri() if args.vega else CDN
    spec = (HERE.parent / "track_map.deneb.json").read_text(encoding="utf-8")
    OUT.mkdir(exist_ok=True)
    page = OUT / "track_map.html"
    page.write_text(PAGE.replace("__VEGA__", vega).replace("__SPEC__", spec).replace(
        "__ROWS__", json.dumps(rows, ensure_ascii=False)), encoding="utf-8")
    print(page)
    if not args.png:
        return
    browser = next(filter(None, map(shutil.which, BROWSERS)))
    for circuit in rows:
        for resolution in RESOLUTIONS:
            png = OUT / f"{circuit}_{resolution}.png".replace(" ", "-").lower()
            query = f"?circuit={circuit}&resolution={resolution}".replace(" ", "%20")
            subprocess.run(
                [browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", f"--window-size={SIZE[0]},{SIZE[1]}",
                 "--virtual-time-budget=5000", f"--screenshot={png}", page.resolve().as_uri() + query],
                check=True, capture_output=True, timeout=60)
            print(png)


if __name__ == "__main__":
    main()
