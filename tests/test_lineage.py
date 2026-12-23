import pytest

from f1data.lineage import (
    BIGQUERY_NAMESPACE,
    DatasetId,
    bigquery_dataset,
    bronze_table_dataset,
    external_table_dataset,
    lake_dataset,
    lake_folder,
)


@pytest.mark.parametrize("path", [
    "openf1/laps/year=2024/meeting_key=1229/part-0.parquet",
    "openf1/laps/year=2024/part-0.parquet",
    "openf1/laps/",
    "openf1/laps",
])
def test_lake_folder_collapses_to_the_table(path):
    assert lake_folder(path) == "openf1/laps"


def test_lake_folder_of_files_that_arent_lake_files():
    assert lake_folder("fia/regulations/year=2024/sporting.pdf") == "fia/regulations"
    assert lake_folder("fia/documents/year=2024/event=bahrain_grand_prix/doc.pdf") == "fia/documents"
    assert lake_folder("fia/provisions/year=2024/sporting.parquet") == "fia/provisions"


@pytest.mark.parametrize("path", ["openf1", "openf1/", "", "openf1/year=2024/part-0.parquet"])
def test_lake_folder_needs_a_source_and_folder(path):
    with pytest.raises(ValueError):
        lake_folder(path)


def test_lake_dataset():
    assert lake_dataset("bkt", "openf1/location/year=2024/session_key=9000/part-0.parquet") == DatasetId(
        "gs://bkt", "openf1/location"
    )


def test_bigquery_datasets():
    assert bigquery_dataset("proj", "silver_x", "t") == DatasetId(BIGQUERY_NAMESPACE, "proj.silver_x.t")
    assert bronze_table_dataset("proj", "multiviewer", "track_segments") == DatasetId(
        BIGQUERY_NAMESPACE, "proj.bronze_multiviewer.track_segments"
    )
    assert external_table_dataset("proj", "openf1/laps") == DatasetId(BIGQUERY_NAMESPACE, "proj.bronze_openf1.laps")


def test_bronze_of_an_unknown_source_fails():
    with pytest.raises(ValueError):
        bronze_table_dataset("proj", "nope", "t")
