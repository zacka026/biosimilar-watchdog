import csv
import io

import pytest

import biosimilar
from conftest import make_row


def test_rows_to_csv_bytes_round_trips_through_snapshot_names():
    rows = [make_row("Foo"), make_row("Bar")]
    csv_bytes = biosimilar._rows_to_csv_bytes(rows)
    reader = csv.DictReader(io.StringIO(csv_bytes.decode("utf-8")))
    assert {r["Biosimilar Name"] for r in reader} == {"Foo", "Bar"}


def test_rows_to_csv_bytes_joins_multiple_links():
    row = make_row(
        "Foo",
        links=[
            {"text": "Label A", "url": "https://example.com/a.pdf"},
            {"text": "Label B", "url": "https://example.com/b.pdf"},
        ],
    )
    csv_bytes = biosimilar._rows_to_csv_bytes([row])
    reader = csv.DictReader(io.StringIO(csv_bytes.decode("utf-8")))
    more_info = next(reader)["More Information"]
    assert "Label A (https://example.com/a.pdf)" in more_info
    assert "Label B (https://example.com/b.pdf)" in more_info


def test_rows_to_csv_bytes_escapes_commas_and_quotes():
    row = make_row('Foo, "the" biosimilar', reference_product='Bar, Inc. "brand"')
    csv_bytes = biosimilar._rows_to_csv_bytes([row])
    reader = csv.DictReader(io.StringIO(csv_bytes.decode("utf-8")))
    parsed = next(reader)
    assert parsed["Biosimilar Name"] == 'Foo, "the" biosimilar'
    assert parsed["Reference Product"] == 'Bar, Inc. "brand"'


def test_save_to_csv_writes_readable_file(tmp_path):
    path = tmp_path / "snapshot.csv"
    biosimilar.save_to_csv([make_row("Foo"), make_row("Bar")], path)
    assert biosimilar._snapshot_names(path) == {"Foo", "Bar"}


class TestSyncAndDiff:
    def test_first_run_seeds_snapshot_and_returns_five_most_recent(
        self, snapshot_path, monkeypatch
    ):
        rows = [make_row(f"Product-{i}") for i in range(7)]
        monkeypatch.setattr(biosimilar, "fetch_biosimilar_table", lambda: rows)

        new_rows = biosimilar.sync_and_diff()

        assert [r["biosimilar_name"] for r in new_rows] == [
            f"Product-{i}" for i in range(5)
        ]
        assert snapshot_path.exists()
        assert biosimilar._snapshot_names(snapshot_path) == {
            f"Product-{i}" for i in range(7)
        }

    def test_first_run_with_fewer_than_five_rows_returns_all(
        self, snapshot_path, monkeypatch
    ):
        rows = [make_row("A"), make_row("B")]
        monkeypatch.setattr(biosimilar, "fetch_biosimilar_table", lambda: rows)

        new_rows = biosimilar.sync_and_diff()

        assert {r["biosimilar_name"] for r in new_rows} == {"A", "B"}

    def test_unchanged_table_short_circuits_without_full_diff(
        self, snapshot_path, monkeypatch
    ):
        rows = [make_row("A"), make_row("B")]
        monkeypatch.setattr(biosimilar, "fetch_biosimilar_table", lambda: rows)
        biosimilar.sync_and_diff()  # seed the snapshot

        # If the hash-equality short-circuit didn't work, this would be called and blow up.
        def boom(path):
            raise AssertionError("_snapshot_names should not be called when unchanged")

        monkeypatch.setattr(biosimilar, "_snapshot_names", boom)
        before = snapshot_path.read_bytes()

        new_rows = biosimilar.sync_and_diff()

        assert new_rows == []
        assert snapshot_path.read_bytes() == before

    def test_new_row_added_is_detected_and_snapshot_updated(
        self, snapshot_path, monkeypatch
    ):
        monkeypatch.setattr(
            biosimilar, "fetch_biosimilar_table", lambda: [make_row("A"), make_row("B")]
        )
        biosimilar.sync_and_diff()  # seed with A, B

        monkeypatch.setattr(
            biosimilar,
            "fetch_biosimilar_table",
            lambda: [make_row("A"), make_row("B"), make_row("C")],
        )
        new_rows = biosimilar.sync_and_diff()

        assert [r["biosimilar_name"] for r in new_rows] == ["C"]
        assert biosimilar._snapshot_names(snapshot_path) == {"A", "B", "C"}

    def test_reordered_but_unchanged_rows_report_no_new_products(
        self, snapshot_path, monkeypatch
    ):
        monkeypatch.setattr(
            biosimilar, "fetch_biosimilar_table", lambda: [make_row("A"), make_row("B")]
        )
        biosimilar.sync_and_diff()  # seed with A, B

        # Same products, different order -> table bytes differ, but no *new* names.
        monkeypatch.setattr(
            biosimilar, "fetch_biosimilar_table", lambda: [make_row("B"), make_row("A")]
        )
        new_rows = biosimilar.sync_and_diff()

        assert new_rows == []
        assert biosimilar._snapshot_names(snapshot_path) == {"A", "B"}
