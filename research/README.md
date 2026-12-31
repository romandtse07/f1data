# Research

Experiments behind decisions in the pipeline, kept so they can be rerun. Nothing here runs in the pipeline: no DAG, dbt model or test imports it. Code the pipeline needs goes in `src/f1data`.

One folder per investigation, with its scripts and dated findings:
- `track_position/`: how accurately OpenF1's positions can time a car crossing a line, and which method does it best. Findings and how to rerun it: [`position.md`](track_position/position.md). The result is [`src/f1data/track/position.py`](../src/f1data/track/position.py).
