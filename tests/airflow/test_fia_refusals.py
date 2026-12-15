import json
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from f1data.fia.client import FiaRefusedError

# airflow/include is the DAGs' package, not on pytest's path; its pure parts don't need Airflow.
sys.path.insert(0, str(Path(__file__).parents[2] / "airflow"))
from include.fia_refusals import (
    VARIABLE,
    FiaStoppedError,
    fia_requests,
    refusal_value,
    stopped_message,
)

URL = "https://www.fia.com/system/files/decision-document/doc.pdf"


class FakeVariables:
    def __init__(self, **values):
        self.values = dict(values)

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value, description=None):
        self.values[key] = value


def test_refusal_value_is_utc_json():
    now = datetime(2026, 12, 15, 10, 30, tzinfo=timezone(timedelta(hours=1)))
    assert json.loads(refusal_value(FiaRefusedError(URL, 429), now)) == {
        "at": "2026-12-15T09:30:00+00:00", "url": URL, "status": 429,
    }


def test_stopped_message():
    message = stopped_message(refusal_value(FiaRefusedError(URL, 403), datetime(2026, 12, 15, tzinfo=UTC)))
    assert f"answered 403 for {URL} at 2026-12-15T00:00:00+00:00" in message
    assert VARIABLE in message
    # Set by hand to anything: still a clear message.
    assert "'yes'" in stopped_message("yes")


def test_refusal_is_recorded_and_reraised():
    variables = FakeVariables()
    with pytest.raises(FiaRefusedError), fia_requests(variables):
        raise FiaRefusedError(URL, 429)
    assert json.loads(variables.values[VARIABLE])["status"] == 429


def test_recorded_refusal_stops_before_the_work():
    variables = FakeVariables(**{VARIABLE: refusal_value(FiaRefusedError(URL, 429), datetime.now(UTC))})
    ran = []
    with pytest.raises(FiaStoppedError, match="answered 429"), fia_requests(variables):
        ran.append(True)
    assert not ran


def test_other_errors_record_nothing():
    variables = FakeVariables()
    with pytest.raises(ValueError), fia_requests(variables):
        raise ValueError("not a PDF")
    with fia_requests(variables):
        pass
    assert VARIABLE not in variables.values
