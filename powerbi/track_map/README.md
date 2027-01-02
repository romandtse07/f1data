# Track map for Power BI

One circuit in one year, coloured by who is quicker on each piece of track: side A against side B, each one or more teams or
drivers. The gap is shown by segment, by speed class, turns against straights, or by official sector. Only the track is a Deneb visual (Vega);
the headline, the bars and the dropdowns are Power BI's own. It reads the `gold` tables; the model and `% vs field` are
set up as in `dbt/BI.md`.

| File | What |
|---|---|
| `track_map.deneb.json` | the track, to paste into Deneb |
| `measures.dax` | the small tables and the measures |
| `preview/` | draws it outside Power BI |

It works in Power BI Desktop; what was checked, and what wasn't, is at the end.

## Put it in a report

1. Set up the model and `% vs field` from `dbt/BI.md`, with `dim_track_point` loaded, and `dim_segment` with its `layout_year`. Load
   `dim_sector`, `fact_sectors` and `fact_sector_segments` too, with their relationships from there.
2. Add the tables and measures in `measures.dax`. Relate its tables to nothing.
3. One filter on the page, `dim_session[session_name]`: Qualifying, Race, Sprint and Sprint Qualifying, since practice isn't
   wanted here. Which of them, and which laps, is picked in the dropdowns, and the headline says it.
4. Dropdowns. The filter goes on the slicer itself, as "is not blank". It only shortens the list, and is what makes them
   follow each other:

   | Slicer | Filter |
   |---|---|
   | `dim_session[year]`, single select, which forces a year | `Map has laps` |
   | `dim_segment[circuit]`, single select | `Map has laps` |
   | `dim_session[session_name]` | `Map has laps` |
   | `'Map A'[team]` with `'Map A'[driver]` under it. Several picks count as one side | `Map A raced` |
   | The same for `Map B` | `Map B raced` |
   | `'Map by'[Map by]`, single select | |
   | `dim_lap[is_representative]`: True leaves out slow, in, out and safety car laps. By sector it counts as `is_pace_lap` | |
   | `fact_segments[is_following]`: False is clean air. Not by sector, and the headline says so | |
   | `'Map laps needed'[laps]`: segments or sectors with fewer laps on a side are left out | |

   Circuits, teams and drivers are those of the year and race picked. A pick left over from another race stays picked;
   the headline says so.
5. A card with `Map headline`: the whole lap in a sentence, or what to pick ("Select a year").
6. A clustered bar chart: `Map by` on the Y-axis, `Map gap s` on the X-axis, `Map gap %`, `Map laps A`, `Map laps B` and
   `Map bar order` in the tooltips. Sort by `Map bar order`, ascending. Bars' colour: fx, field value, `Map colour`. If the
   list there stays empty, put `Map colour` in the tooltips, pick it, and take it out again.
7. The track. Get Deneb from the visuals gallery, which needs a Microsoft sign-in, or import the `.pbiviz` from its
   [releases](https://github.com/deneb-viz/deneb/releases). Add a Deneb visual with exactly these in **Values**, under these names:

   | From | Names |
   |---|---|
   | `fact_sector_segments`, each set to **Don't summarize** | `segment_id`, `sector_id` |
   | `dim_segment` | `segment`, `corner_name`, `kind`, `speed_class` |
   | Measures | `Map path`, `Map by picked`, `Map name A`, `Map name B`, `Map laps A`, `Map laps B`, `Map gap s`, `Map field s` |

   `dbt/BI.md` hides the `_id` columns: unhide these two, or switch on View hidden, to drag them in.
   Nothing from `dim_track_point` goes in: see Rows. Filter the visual to
   `dim_track_point[thinning_step]` at least 8, and nothing else, or it shows other laps than the bars. Turn its title off and set its padding to 0, or a white
   border shows.
8. In Deneb choose an empty **Vega** specification (not Vega-Lite), paste `track_map.deneb.json` over it, and apply.
   Under Project setup switch on cross-filtering (Simple) and cross-highlighting: a click on a bar then lights its piece
   of track, and a click on the track its bar. Power BI doesn't pass hovering from one visual to another.

Filters on team or driver elsewhere on the page don't apply to the two sides; other filters do, to both. A filter on
`dim_segment`, such as `kind`, leaves the rest of the track dashed, without a colour or a corner's label, and its bars out.
It doesn't change the headline, which is always the whole lap, or a sector's figures, which are for the whole sector.

## By sector

- The gap is from the timing system's own sector times (`fact_sectors`), not from ours, so no error of ours is in it. The
  three sectors add up to the gap in lap time, to the thousandth for one lap each.
- It is worked out as for a segment: each side against the field's median on the same lap of a race, or over the session
  otherwise, then by the field's time in the sector. That median is always of pace laps, whichever laps are picked, and
  blank with fewer cars than `field_min_cars`. So a lap with no such median, such as lap 1 or most safety car laps, isn't
  in the gap or the lap counts, by sector or by segment.
- The track is cut at the sector lines, marked S2 and S3, with a segment the line runs through in two pieces. Where the
  lines are is worked out from the cars' positions; `dim_sector` has how well each is known.
- The laps are the pace laps, where segments use the representative ones: those also leave out laps whose segments don't
  add up, which an official time doesn't depend on, and keep the first lap after a red flag, which pace laps don't. So the lap's gap by sector and by segment can differ.
- Which turns and straights a sector holds, and how much of each, is in `fact_sector_segments`.

## Rows

The visual gets a row for each piece of track, a row of `fact_sector_segments`, with the piece's points in one text,
`Map path`. A row for every point makes Power BI work out every figure at every point: a click on a bar took 21 s by sector
and 11 s by segment, against 3 s and 0.7 s now (2027-01-01, Suzuka 2026 qualifying, nothing cached).

The filter on `dim_track_point[thinning_step]` sets how many points each text has. It changes the drawing only, not the
figures. Every segment of every race keeps a point at each of these, but a
piece cut off by a sector line can be too short for one: 17 are at 8 (2027-01-01). Such a piece isn't drawn, and its sector's
figures still show.

| `thinning_step` at least | Points at Spa | |
|---|---|---|
| 1 | 6,949 | not tried since the points became a text; the longest would be 17,605 characters, and Power BI cuts at 32,767 |
| 8 | 869 | recommended |
| 16 | 435 | coarser bends |

The map needs no other points, so `dim_track_point` can be loaded with that filter in Power Query, for a smaller file.

## How a gap is worked out

1. **A segment:** A's `% vs field` there less B's, times the field's average time through it (`field_time_s`): seconds a lap.
   Below zero, A is quicker.
2. **A class, turns, straights or the lap:** the sum of its segments' seconds. `Map gap %` divides that by the field's time
   through the same segments. So each segment's percentage counts **by the field's time through it**, the same
   weight for both sides.
3. **Too few laps:** a segment where either side has fewer than `Map laps limit` is in no sum. It is drawn dashed and has
   no bar; no gap is solid grey. The headline says how many segments were counted.

Why not something simpler, for Norris less Leclerc on Suzuka's straights, 2025 and 2026 together, worked out by query since the page shows one year (2027-01-01):

| | |
|---|---|
| As here | -0.19% |
| Plain average of the segments' percentages: a short link counts as much as a long straight | -0.23% |
| `% vs field` of the class for A, less B's: each side weighted by its own laps, thin segments included | -0.13% |

- **Kinks** (bends with no turn number, `kind` and `speed_class` kink) are a group of their own by speed class and by turns
  vs straights, with a colour of their own, in neither the corners nor the straights. They
  have no label on the track, only in the bars and tooltips.
- Colour is seconds, not percent, so a long straight shows more than a short corner with the same percentage. The
  percentage is in the tooltip. Each choice of `Map by` has its own colour scale.
- With nothing picked every lap with a field time to compare with counts, in and out laps too, which moves the gap a lot in
  qualifying.
- How many laps to ask for: a two-driver gap on one lap carries 20 to 55 ms of noise (`dbt/README.md`, "How far to trust
  segment_times", 2026-12-21), so 10 laps leave about 6 to 17 ms if it averages out.

- **Single laps, as in qualifying.** `is_representative` keeps one lap a driver there. `dim_lap[timing_error_s]` is how far a
  lap's segments are from its official time. Over 2025 and 2026 qualifying (2027-01-01) two such laps' errors differ by a
  median 19 ms, 95% of pairs by under 69 ms, so a gap under about 0.07 s can be timing alone. It checks whole laps only: times
  shifted from one segment to the next cancel out and don't show.
- **That one lap isn't always the driver's best.** A best lap whose segments don't add up is passed over for the next: 44 of
  1,175 drivers' sessions (2027-01-01), a median 0.26 s slower. Norris in Suzuka 2026 qualifying is one.

## Check it without Power BI

```powershell
.venv\Scripts\python powerbi\track_map\preview\preview.py "--png"
```

It writes a page with the two pickers, and the pictures, to `preview/out/` (gitignored). Vega comes from a CDN; `"--vega"`
takes a local folder instead. `preview/sample.json` is real (2026 races, representative laps in clean air; for sectors, pace laps), for one
pair of teams and one of drivers; `preview/sample.py` makes it again, with SELECTs only.

## Tested in Power BI

On 2027-01-01, in Deneb 2.0.1.0 (Vega 6.4.0) at the recommended thinning:

- Races, representative laps in clean air, at least 10 laps. Spa 2026, McLaren v Ferrari: the lap's gap is the same in the measures, in BigQuery and in the preview. Suzuka 2026,
  Norris v Leclerc: the same in the measures and the preview. The three choices made of segments each add up to the lap.
- Suzuka 2026 qualifying, every lap and representative laps only. The clean air and minimum laps dropdowns were checked by
  query.
- Dropdowns: 2025 and 2026 always; circuits of the year; Tsunoda and not Hadjar at Madring 2026. A whole team, one driver, and a
  team with one driver unticked.
- Clicks from bar to track and from track to bar, tooltips on both, and the headline's message for a circuit not raced
  that year. The other messages were checked by query only: a year, once picked, can't be unset.

- By sector, Suzuka 2026 qualifying and race: track, bars, headline and clicks both ways. Norris v Leclerc on pace laps in
  qualifying is 0.106 s, exactly the official times. The other dropdowns were checked by query.
- A row for each piece gives the same figures and points as a row for each point did: Suzuka 2026 qualifying and the Spa
  2026 race, by segment and by sector.

- Every 2025 and 2026 race and qualifying by sector, McLaren v Ferrari, on every lap and on pace laps: the gaps and lap counts match a
  separate calculation from the official times. In all 47 races the map's spec, run outside Power BI on the model's rows,
  draws every sector with its bar's figure. By segment nothing changed.
- Sector 2 at Catalunya 2026, whose first piece is too short to draw: track, bar and clicks both ways.
- A page filter on `kind`, corners only, by query and drawn outside Power BI: Spa 2026, by segment and by sector.
- Several sessions at once by sector, Norris v Leclerc in every 2025 and 2026 race weekend: the same as a separate calculation.
- A sector view with clean air picked, and the laps and minimum laps dropdowns, by query for two races.

In the 2026 Hungaroring race it isn't known whether a car was following, and few laps are representative.

## Not tested

- **A circuit with two layouts in one year:** there is none in `dim_segment` (2027-01-01).
- Export to PDF and PowerPoint, and focus mode, since the bars became a visual of their own.
- Without thinning, and the Power BI service.
- `preview/sample.py` since sectors were added: it hasn't been run. The sample's sector figures were taken from the Power BI
  model.
- The sample's track comes from the bronze tables `dim_track_point` is made from, not from `dim_track_point` itself.
