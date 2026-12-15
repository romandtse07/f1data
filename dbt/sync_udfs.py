"""Copy the Python UDF bodies under functions/ from their modules in src/f1data.

dbt reads a Python UDF's body from functions/<name>.py and can't point elsewhere, so the
file there is a copy. Edit the module, then run this from the repo root:

    .venv\\Scripts\\python dbt\\sync_udfs.py

tests/multiviewer/test_udfs.py checks the copies match, so a forgotten sync fails the tests.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# functions/<name>.py: the module it's copied from.
UDFS = {
    "crossing_times": ROOT / "src" / "f1data" / "multiviewer" / "track_position.py",
}
HEADER = "# Copied from {source} by dbt/sync_udfs.py: edit that file, then run the script.\n"


def udf_path(name: str) -> Path:
    return ROOT / "dbt" / "functions" / f"{name}.py"


def udf_body(name: str) -> str:
    """What functions/<name>.py should hold."""
    source = UDFS[name]
    return HEADER.format(source=source.relative_to(ROOT).as_posix()) + source.read_text(encoding="utf-8")


def main():
    for name in UDFS:
        udf_path(name).write_text(udf_body(name), encoding="utf-8", newline="\n")
        print(f"wrote {udf_path(name).relative_to(ROOT).as_posix()}")


if __name__ == "__main__":
    main()
