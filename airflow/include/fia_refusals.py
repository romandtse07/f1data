"""
Every Airflow task's fia.com work: one pace for all FIA DAGs, and a stop once fia.com refuses.

Each task waits the pace before its request: the Airflow Variable `fia_request_interval_s` if
set, else f1data.fia.client.REQUEST_INTERVAL_S. With the one-slot `fia` pool, that is the gap
between any two fia.com requests from any FIA DAG. Change the pace by setting the Variable.

A refusal (FiaRefusedError: a 403 or 429, a 5xx, a redirect, a page or file that isn't what was
asked for; see f1data.fia.client) is recorded in the Airflow Variable `fia_refused_at`
(when, which URL, which status, why). While it's set, every task that would request fia.com fails
before it waits or sends anything, in either FIA DAG and in every later run. Nothing clears it:
delete the Variable by hand once the block has lifted (UI: Admin > Variables, or
`astro dev run variables delete fia_refused_at`).

Airflow is imported only where it's used, so the pure parts can be tested without it.
"""

import json
import logging
import math
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from f1data.fia.client import REQUEST_INTERVAL_S, FiaRefusedError

log = logging.getLogger(__name__)

VARIABLE = "fia_refused_at"
INTERVAL_VARIABLE = "fia_request_interval_s"


class FiaStoppedError(Exception):
    """An earlier refusal is still recorded; fia.com is left alone until someone clears it."""


def refusal_value(exc: FiaRefusedError, now: datetime) -> str:
    """What `fia_refused_at` holds: JSON with the time (UTC), URL, status and reason of the refusal."""
    return json.dumps({"at": now.astimezone(UTC).isoformat(timespec="seconds"),
                       "url": exc.url, "status": exc.status, "reason": exc.reason})


def stopped_message(value: str) -> str:
    """Why a task won't touch fia.com, given what `fia_refused_at` holds (also if someone set it by hand)."""
    try:
        refusal = json.loads(value)
        what = f"fia.com answered {refusal['status']} for {refusal['url']} at {refusal['at']}"
        if refusal.get("reason"):
            what += f" ({refusal['reason']})"
    except (ValueError, TypeError, KeyError):
        what = f"fia.com refused a request ({value!r})"
    return (f"{what}. Not touching fia.com until the block lifts: then delete the Airflow Variable "
            f"{VARIABLE} and run again.")


def request_interval_s(value) -> float:
    """The pace: `fia_request_interval_s` when set to a positive number, else REQUEST_INTERVAL_S."""
    if value in (None, ""):
        return REQUEST_INTERVAL_S
    interval = float(value)
    if not math.isfinite(interval) or interval <= 0:
        raise ValueError(f"{INTERVAL_VARIABLE} must be a positive number of seconds, got {value!r}")
    return interval


@contextmanager
def fia_requests(variables=None, sleep=time.sleep) -> Iterator[None]:
    """Around every task's fia.com work: fail at once if a refusal is recorded, wait the pace, record a refusal.

    `variables` and `sleep` stand in for airflow.sdk.Variable (get/set) and time.sleep in tests.
    """
    if variables is None:
        from airflow.sdk import Variable
        variables = Variable
    value = variables.get(VARIABLE, default=None)
    if value:
        raise FiaStoppedError(stopped_message(value))
    # The pool's last task may have just requested fia.com; keep the pace from it.
    sleep(request_interval_s(variables.get(INTERVAL_VARIABLE, default=None)))
    try:
        yield
    except FiaRefusedError as e:
        try:
            variables.set(VARIABLE, refusal_value(e, datetime.now(UTC)),
                          description="Set when fia.com refused a request; delete it once the block lifts")
        except Exception:
            # The refusal must still surface; without the Variable, set it by hand before the next run.
            log.exception("couldn't record the fia.com refusal in %s; set it by hand", VARIABLE)
        raise
