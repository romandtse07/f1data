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
RESOLUTIONS = ["Segment", "Speed class", "Turns vs straights"]
LEAST_LAPS = 20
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


def measures(track, resolution, least=LEAST_LAPS):
    """The visual's rows, as Power BI would pass them: a column per field or measure, null for a blank."""
    group = {
        "Segment": lambda s: s["segment_order"], "Speed class": lambda s: s["speed_class"],
        "Turns vs straights": lambda s: s["kind"]}[resolution]
    gaps = {s["segment_order"]: segment_gap(s, least) for s in track["segments"]}

    def total(members):
        counted = [s for s in members if gaps[s["segment_order"]] is not None]
        if not counted:
            return None, None
        gap = sum(gaps[s["segment_order"]] for s in counted)
        return gap, gap / sum(s["field_time_s"] for s in counted)

    lap_gap, _ = total(track["segments"])
    by_segment = {}
    for s in track["segments"]:
        gap, share = total([other for other in track["segments"] if group(other) == group(s)])
        by_segment[s["segment_order"]] = {
            "Map segment": s["segment"], "Map corner name": s["corner_name"], "Map kind": s["kind"],
            "Map speed class": s["speed_class"], "Map resolution picked": resolution,
            "Map name A": track["name_a"], "Map name B": track["name_b"],
            "Map laps A": s["laps_a"] or None, "Map laps B": s["laps_b"] or None, "Map least laps": least,
            "Map gap s": gap, "Map gap %": share, "Map segment gap s": gaps[s["segment_order"]],
            "Map lap gap s": lap_gap}
    return [
        {"segment_id": track["meeting_id"] * 100 + order, "point_order": point, "x_m": x, "y_m": y, **by_segment[order]}
        for point, order, x, y in track["points"]]


def check(track, rows):
    """Every segment has a point, and the groups of any resolution add up to the lap."""
    assert {r["segment_id"] % 100 for r in rows["Segment"]} == {s["segment_order"] for s in track["segments"]}
    for resolution, key in zip(RESOLUTIONS, ["segment_id", "Map speed class", "Map kind"]):
        groups = {r[key]: r["Map gap s"] for r in rows[resolution]}
        lap = rows[resolution][0]["Map lap gap s"]
        assert abs(sum(g or 0 for g in groups.values()) - (lap or 0)) < 1e-9, resolution
        print(f"{track['circuit']}, {resolution}: lap {lap:+.3f} s",
              {} if resolution == "Segment" else {k: round(v, 3) for k, v in groups.items() if v is not None})


def main():
    args = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    args.add_argument("--vega", type=Path, help="folder with vega.min.js")
    args.add_argument("--png", action="store_true", help="also take pictures, with Edge or Chrome")
    args = args.parse_args()

    sample = json.loads((HERE / "sample.json").read_text(encoding="utf-8"))
    rows = {t["circuit"]: {r: measures(t, r) for r in RESOLUTIONS} for t in sample}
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
