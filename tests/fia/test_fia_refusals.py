import importlib.util
import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from f1data.fia.client import FiaRefusedError

URL = "https://www.fia.com/system/files/decision-document/doc.pdf"
MODULE = Path(__file__).parents[2] / "airflow" / "include" / "fia_refusals.py"


@pytest.fixture(scope="module")
def refusals():
    """airflow/include/fia_refusals.py, loaded from its file: nothing goes on sys.path, and its pure parts need no Airflow."""
    spec = importlib.util.spec_from_file_location("fia_refusals_under_test", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeVariables:
    def __init__(self, **values):
        self.values = dict(values)

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value, description=None):
        self.values[key] = value


def test_refusal_value_is_utc_json(refusals):
    now = datetime(2026, 12, 15, 10, 30, tzinfo=timezone(timedelta(hours=1)))
    assert json.loads(refusals.refusal_value(FiaRefusedError(URL, 302, "redirected to '/'"), now)) == {
        "at": "2026-12-15T09:30:00+00:00", "url": URL, "status": 302, "reason": "redirected to '/'",
    }


def test_stopped_message(refusals):
    value = refusals.refusal_value(FiaRefusedError(URL, 200, "not a PDF"), datetime(2026, 12, 15, tzinfo=UTC))
    message = refusals.stopped_message(value)
    assert f"answered 200 for {URL} at 2026-12-15T00:00:00+00:00 (not a PDF)" in message
    assert refusals.VARIABLE in message
    # Set by hand to anything: still a clear message.
    assert "'yes'" in refusals.stopped_message("yes")


def test_refusal_is_recorded_and_reraised(refusals):
    variables = FakeVariables()
    with pytest.raises(FiaRefusedError), refusals.fia_requests(variables):
        raise FiaRefusedError(URL, 429)
    assert json.loads(variables.values[refusals.VARIABLE])["status"] == 429


def test_recorded_refusal_stops_before_the_work(refusals):
    value = refusals.refusal_value(FiaRefusedError(URL, 429), datetime.now(UTC))
    variables = FakeVariables(**{refusals.VARIABLE: value})
    ran = []
    with pytest.raises(refusals.FiaStoppedError, match="answered 429"), refusals.fia_requests(variables):
        ran.append(True)
    assert not ran


def test_other_errors_record_nothing(refusals):
    variables = FakeVariables()
    with pytest.raises(ValueError), refusals.fia_requests(variables):
        raise ValueError("not under an event")
    with refusals.fia_requests(variables):
        pass
    assert refusals.VARIABLE not in variables.values


def test_refusal_still_raised_when_it_cant_be_recorded(refusals):
    class BrokenVariables(FakeVariables):
        def set(self, key, value, description=None):
            raise ConnectionError("API server unreachable")

    with pytest.raises(FiaRefusedError), refusals.fia_requests(BrokenVariables()):
        raise FiaRefusedError(URL, 429)
