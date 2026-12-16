import pytest

from f1data.lake import lake_name, lake_table_of, partition_keys


def test_default_file_name_is_unchanged():
    assert lake_name("openf1", "laps", 2024, session_key=9472) == "openf1/laps/year=2024/session_key=9472/part-0.parquet"


def test_a_table_can_name_its_own_files():
    name = lake_name("fia", "regulation_provisions", 2026, file_name="2026-10-19_section_b.parquet")
    assert name == "fia/regulation_provisions/year=2026/2026-10-19_section_b.parquet"
    assert (lake_table_of(name), partition_keys(name)) == ("fia/regulation_provisions", ("year",))


@pytest.mark.parametrize("file_name", ["a.pdf", ".parquet", "x/y.parquet", "k=v.parquet"])
def test_bad_file_names_are_refused(file_name):
    with pytest.raises(ValueError, match="bad file name"):
        lake_name("fia", "regulation_provisions", 2026, file_name=file_name)
