"""pyproject.toml against airflow/requirements.txt: tests run on the versions the image pins."""
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).parents[1]


def _pins(requirements) -> dict[str, str]:
    """{package: version specifier}, without markers, extras or comments."""
    lines = (re.split(r"[;#]", line)[0].strip() for line in requirements)
    found = (re.match(r"([\w.-]+)(?:\[[^\]]*\])?\s*(.*)", line) for line in lines if line)
    return {m[1].lower(): m[2] for m in found}


def test_the_environment_has_what_the_airflow_image_installs():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    ours = _pins(project["project"]["dependencies"] + project["dependency-groups"]["airflow"])
    image = _pins((ROOT / "airflow" / "requirements.txt").read_text(encoding="utf-8").splitlines())
    assert {name: ours.get(name) for name in image} == image
