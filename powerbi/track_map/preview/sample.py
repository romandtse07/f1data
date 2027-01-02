"""Writes sample.json: real outlines, per-segment sums and sector gaps for a few comparisons, for preview.py.

Read-only SELECTs through the bq command line. The outline comes from bronze, thinned
by point number, and each point's sector from gold.dim_track_point.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

METHOD = "telemetry-v1"
THINNING_STEP = 8
YEAR = 2026
# Circuit, and the two sides as (column of dim_entry, value).
COMPARISONS = [
    ("Spa-Francorchamps", ("team", "McLaren"), ("team", "Ferrari")),
    ("Suzuka", ("driver_name", "Lando NORRIS"), ("driver_name", "Charles LECLERC")),
]


def bq(sql):
    # On stdin: bq is a .cmd on Windows, which cuts an argument at its first line.
    out = subprocess.run(
        [shutil.which("bq"), "query", "--nouse_legacy_sql", "--format=json", "--quiet",
         "--max_rows=100000", "--maximum_bytes_billed=5000000000"],
        input=sql, env={**os.environ, "PYTHONUTF8": "1"}, capture_output=True, text=True, encoding="utf-8", check=True).stdout
    return json.loads(out[out.index("["):])


def drawn_race(circuit):
    return bq(f"""
        select b.meeting_key, b.circuit_key, b.layout_year
        from bronze.track__segments as b
        join gold.dim_segment as g on g.segment_id = b.meeting_key * 100 + b.segment
        join gold.dim_sector as r on r.sector_id = b.meeting_key * 10 + 1 and starts_with(r.race_label, '{YEAR} R')
        where b.method = '{METHOD}' and g.circuit = '{circuit}'
        group by 1, 2, 3
        order by b.meeting_key desc limit 1""")[0]


def points(race):
    rows = bq(f"""
        select c.point, c.x_m, c.y_m, s.segment, mod(t.sector_id, 10) as sector
        from bronze.track__centerline as c
        join bronze.track__segments as s
          on s.meeting_key = c.meeting_key and s.method = c.method and c.s_m >= s.start_m and c.s_m < s.end_m
        join gold.dim_track_point as t on t.meeting_id = c.meeting_key and t.point_order = c.point
        where c.method = '{METHOD}' and c.meeting_key = {race['meeting_key']}
          and mod(c.point, {THINNING_STEP}) = 0
        order by c.point""")
    return [[int(r["point"]), int(r["segment"]), int(r["sector"]), round(float(r["x_m"]), 1), round(float(r["y_m"]), 1)] for r in rows]


def segments(race, a, b):
    """Per segment_order: how the drawn race labels it, and each side's laps and sums in that year's race."""
    sums = ", ".join(
        f"countif({who}) as laps_{side}, sum(if({who}, vs_field_s, 0)) as vs_{side}, "
        f"sum(if({who}, field_time_s, 0)) as field_{side}"
        for side, who in (("a", f"e.{a[0]} = '{a[1]}'"), ("b", f"e.{b[0]} = '{b[1]}'")))
    rows = bq(f"""
        with facts as (
          select s.segment as segment_order, avg(f.field_time_s) as field_time_s, {sums}
          from bronze.track__segments as s
          join gold.fact_segments as f on f.segment_id = s.meeting_key * 100 + s.segment
          join gold.dim_entry as e using (entry_id)
          join gold.dim_session as d using (session_id)
          join gold.dim_lap as l using (lap_id)
          where s.method = '{METHOD}' and s.circuit_key = {race['circuit_key']}
            and s.layout_year = {race['layout_year']}
            and d.session_name = 'Race' and d.year = {YEAR} and l.is_representative
            and f.is_following = false and f.vs_field_s is not null
          group by 1
        )
        select g.segment_order, g.segment, g.corner_name, g.kind, g.speed_class, facts.* except (segment_order)
        from gold.dim_segment as g
        left join facts using (segment_order)
        where div(g.segment_id, 100) = {race['meeting_key']}
        order by 1""")
    text = {"segment", "corner_name", "kind", "speed_class"}
    whole = {"segment_order", "laps_a", "laps_b"}
    return [
        {k: v if k in text else int(v or 0) if k in whole else float(v or 0) for k, v in r.items()}
        for r in rows]


def sectors(race, a, b):
    """Per sector: each side's pace laps and the gap by official times, as Map gap at sector has it for a race."""
    sums = ", ".join(
        f"countif({who}) as laps_{side}, safe_divide(sum(if({who}, time_s, 0)), sum(if({who}, field_s, 0))) as ratio_{side}"
        for side, who in (("a", f"{a[0]} = '{a[1]}'"), ("b", f"{b[0]} = '{b[1]}'")))
    rows = bq(f"""
        with times as (
          select mod(f.sector_id, 10) as sector, l.lap_number, e.team, e.driver_name, f.time_s,
            percentile_cont(f.time_s, 0.5) over (partition by f.sector_id, l.lap_number) as field_s,
            count(f.time_s) over (partition by f.sector_id, l.lap_number) as cars
          from gold.fact_sectors as f
          join gold.dim_entry as e using (entry_id)
          join gold.dim_session as d using (session_id)
          join gold.dim_lap as l using (lap_id)
          where div(f.sector_id, 10) = {race['meeting_key']} and d.session_name = 'Race' and l.is_pace_lap
            and f.time_s is not null
        ),
        sides as (select sector, {sums} from times where cars >= 5 group by 1),
        field as (
          select sector, avg(field_s) as field_time_s
          from (select distinct sector, lap_number, field_s from times where cars >= 5) group by 1
        )
        select sector, laps_a, laps_b, (ratio_a - ratio_b) * field_time_s as gap_s, field_time_s
        from sides join field using (sector)
        order by 1""")
    whole = {"sector", "laps_a", "laps_b"}
    return [{k: int(v) if k in whole else float(v) for k, v in r.items()} for r in rows]


def main():
    sample = []
    for circuit, a, b in COMPARISONS:
        race = drawn_race(circuit)
        sample.append({
            "circuit": circuit, "meeting_id": int(race["meeting_key"]), "name_a": a[1], "name_b": b[1],
            "points": points(race), "segments": segments(race, a, b),
            "sectors": sectors(race, a, b)})
        print(circuit, race, len(sample[-1]["points"]), "points")
        for s in sample[-1]["segments"]:
            print("  ", s["segment_order"], s["segment"], s["speed_class"], s["laps_a"], s["laps_b"])
    text = json.dumps(sample, ensure_ascii=False, separators=(",", ":"))
    (Path(__file__).parent / "sample.json").write_text(text.replace('{"', '\n{"') + "\n", encoding="utf-8")


main()
