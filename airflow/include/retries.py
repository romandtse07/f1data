"""Only let Airflow retry errors that a retry can fix."""

from contextlib import contextmanager

from airflow.sdk.exceptions import AirflowFailException

from f1data.f1_api import is_transient


@contextmanager
def retry_only_transient(what: str):
    """Re-raise transient API errors so the task retries; fail everything else now.

    Bad data or a rejected query fails the same way every time, so a retry would
    only download it all again.
    """
    try:
        yield
    except Exception as e:
        if is_transient(e):
            raise
        raise AirflowFailException(f"{what}: {e!r}") from e
