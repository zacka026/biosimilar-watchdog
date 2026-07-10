import biosimilar

FIXTURE_HTML = """
<!doctype html>
<html>
<body>
<table summary="FDA-Approved Biosimilar Products">
  <thead>
    <tr><th>Biosimilar</th><th>Approval Date</th><th>Reference Product</th><th>More Information</th></tr>
  </thead>
  <tbody>
    <tr>
      <td>Examplezumab-abcd</td>
      <td>01/01/2026</td>
      <td>Example<br>(exampleumab)</td>
      <td><a href="/label-a.pdf">Package Insert</a></td>
    </tr>
    <tr>
      <td>Otherzumab-wxyz</td>
      <td>02/02/2026</td>
      <td>Other (otherumab)</td>
      <td>
        <a href="/label-b1.pdf">Package Insert</a>
        <a href="/label-b2.pdf">Prescribing Information</a>
      </td>
    </tr>
    <tr>
      <td>Noinfozumab-noop</td>
      <td>03/03/2026</td>
      <td>None (noneumab)</td>
      <td></td>
    </tr>
  </tbody>
</table>
</body>
</html>
"""


def test_fetch_biosimilar_table_parses_rows_and_links(tmp_path):
    fixture = tmp_path / "fixture.html"
    fixture.write_text(FIXTURE_HTML, encoding="utf-8")

    rows = biosimilar.fetch_biosimilar_table(url=fixture.as_uri())

    assert len(rows) == 3

    first, second, third = rows

    assert first["biosimilar_name"] == "Examplezumab-abcd"
    assert first["approval_date"] == "01/01/2026"
    # <br> inside the cell collapses to a single space rather than staying multi-line.
    assert first["reference_product"] == "Example (exampleumab)"
    assert first["more_information"] == [
        {"text": "Package Insert", "url": "/label-a.pdf"}
    ]

    # A row can link to more than one product label.
    assert second["more_information"] == [
        {"text": "Package Insert", "url": "/label-b1.pdf"},
        {"text": "Prescribing Information", "url": "/label-b2.pdf"},
    ]

    # A row with no links at all yields an empty list, not an error.
    assert third["more_information"] == []
