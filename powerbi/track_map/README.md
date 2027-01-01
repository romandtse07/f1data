# Track map for Power BI

One circuit, coloured by who is quicker on each piece of track: side A against side B, each one or more teams or
drivers. The gap is shown by segment, by speed class, or turns against straights. A Deneb visual (Vega) over the
`gold` tables; the model and `% vs field` are set up as in `dbt/BI.md`.

| File | What |
|---|---|
| `track_map.deneb.json` | the visual, to paste into Deneb |
| `measures.dax` | four small tables and the measures |
| `preview/` | draws it outside Power BI |

**Not yet tried in Power BI**: see the end.

## Put it in a report

1. Set up the model and `% vs field` from `dbt/BI.md`, with `dim_track_point` loaded, and `dim_segment` with its `layout_year`.
2. Add the tables and measures in `measures.dax`. Relate the new tables to nothing. Sort `'Map resolution'[resolution]`
   by `resolution_order`.
3. Slicers:
   - `dim_segment[circuit]` and `dim_segment[layout_year]`, single select.
   - `'Map A'[type]` with `'Map A'[name]` under it, and the same for `Map B`. Several picks on a side count as one.
   - `'Map resolution'[resolution]`, single select, and if wanted `'Map laps needed'[laps]`, single select.
4. Add a Deneb visual with exactly these in **Values**, under these names:

   | From | Names |
   |---|---|
   | `dim_track_point`, each set to **Don't summarize** | `segment_id`, `point_order`, `x_m`, `y_m` |
   | Measures: the track | `Map segment`, `Map corner name`, `Map kind`, `Map speed class` |
   | Measures: what is picked | `Map resolution picked`, `Map name A`, `Map name B`, `Map least laps` |
   | Measures: the figures | `Map gap s`, `Map gap %`, `Map segment gap s`, `Map lap gap s`, `Map laps A`, `Map laps B` |

   A column left summarised arrives as `Sum of x_m` and nothing is drawn. Add no column of `dim_segment`: every
   point would come back once for every segment.
5. Filters on the visual: `dim_track_point[is_layout_shape]` True, `dim_track_point[thinning_step]` at least 8,
   `dim_lap[is_representative]` True, and one `dim_session[session_name]`. For clean air add
   `fact_segments[is_following]`, False only, not blank.
6. In Deneb choose an empty **Vega** specification (not Vega-Lite), paste `track_map.deneb.json` over it, and apply.

The colours use every race on the layout that the page's filters leave. Filters on team or driver elsewhere on the page
don't apply to the two sides; other filters do, to both.

## Rows

Deneb takes 30,000 rows by default since 2.0, and 10,000 before that
([docs](https://deneb.guide/docs/dataset), [changelog](https://deneb.guide/docs/changelog)). **Override row limit**, under
Data management in the Format pane, asks for more, but exports to PDF and PowerPoint may not get them.

The longest lap, Spa, has 6,949 points (2026-12-31), so a circuit fits without thinning. Thin for speed:

| `thinning_step` at least | Points at Spa | |
|---|---|---|
| 1 | 6,949 | |
| 8 | 869 | recommended |
| 16 | 435 | coarser bends |

Every segment of every race keeps a point at each of these (2027-01-01). Thinning changes the drawing only, not the figures.

## How a gap is worked out

1. **A segment:** A's `% vs field` there less B's, times the field's average time through it (`field_time_s`): seconds a lap.
   Below zero, A is quicker.
2. **A class, turns, straights or the lap:** the sum of its segments' seconds. `Map gap %` divides that by the field's time
   through the same segments. So each segment's percentage counts **by the field's time through it**, the same
   weight for both sides.
3. **Too few laps:** a segment where either side has fewer than `Map least laps` is in no sum. It is drawn dashed and
   listed as "few laps"; no gap is solid grey. The subtitle and the bars say how many segments were counted.

Why not something simpler, for Norris less Leclerc on Suzuka's straights in the sample data:

| | |
|---|---|
| As here | -0.18% |
| Plain average of the segments' percentages: a short link counts as much as a long straight | -0.82% |
| `% vs field` of the class for A, less B's: each side weighted by its own laps, thin segments included | +0.05% |

- The class of a corner is the drawn race's. So these can differ from `% vs field` by `speed_class` elsewhere in a report,
  where each race's own class counts.
- **Kinks** (bends with no turn number, `kind` and `speed_class` kink) are a group of their own by speed class and by turns
  vs straights, with a colour of their own, in neither the corners nor the straights. They
  have no label on the track, only in the bars and tooltips.
- Colour is seconds, not percent, so a long straight shows more than a short corner with the same percentage. The
  percentage is in the tooltip. Each resolution has its own colour scale.
- The default for `Map least laps` is a judgement: a two-driver gap on one lap carries 20 to 55 ms of noise (`dbt/README.md`,
  "How far to trust segment_times"), so 20 laps leave about 5 to 12 ms if it averages out.

## Check it without Power BI

```powershell
.venv\Scripts\python powerbi\track_map\preview\preview.py "--png"
```

It writes a page with the two pickers, and the pictures, to `preview/out/` (gitignored). Vega comes from a CDN; `"--vega"`
takes a local folder instead. `preview/sample.json` is real (races since 2025, representative laps in clean air), for one
pair of teams and one of drivers; `preview/sample.py` makes it again, with SELECTs only.

## Not tested

- **Nothing here has run in Power BI or Deneb.** The chart was drawn with the Vega version Deneb 2.0 ships.
- **The DAX has never been run**, not even for syntax. The preview works the same sums out in Python, so it checks the
  chart, not the measures. Check first: the preview's figures against the visual's, with the same filters.
- **Speed of the measures.** They are worked out for every point. If it is slow, look at Performance analyzer.
- The sample is from before kinks were segments of their own, so the preview shows none. Its track comes from the bronze
  tables `dim_track_point` is made from.
- Tooltips as Deneb shows them, the size of the visual next to its scrollbars, and export.
