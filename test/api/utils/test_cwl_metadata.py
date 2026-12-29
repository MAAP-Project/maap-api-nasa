import pytest

from api.utils.ogc_process_util import get_cwl_metadata


HEADER = """\
cwlVersion: v1.2
$namespaces:
  s: https://schema.org/
"""


def test_metadata_from_workflow_ignores_tool():
    metadata = get_cwl_metadata(HEADER + """\
id: file:///workflow.cwl
$graph:
  - class: CommandLineTool
    id: echo
    baseCommand: echo
    inputs: []
    outputs: []
    s:author: {s:name: Tool Author}
    s:keywords: tool
  - class: Workflow
    id: main
    s:version: "1.0"
    s:author:
      - s:name: " Ada Lovelace "
      - s:name: null
      - s:name: " NuLl "
      - s:name: 42
      - 7
      - s:email: nobody@example.org
      - s:name: Grace Hopper
    s:keywords:
      - forest cover
      - " NULL "
      - 42
      - null
      - " "
      - >-
        land surface
        temperature
    inputs: []
    outputs: []
    steps:
      greet:
        run: "#echo"
        in: []
        out: []
""")
    assert metadata.author == "Ada Lovelace, Grace Hopper"
    assert metadata.keywords == "forest cover,land surface temperature"


def test_workflow_falls_back_to_document_per_field():
    metadata = get_cwl_metadata(HEADER + """\
id: file:///workflow.cwl
s:author: {s:name: "Null Island"}
s:keywords: ignored
$graph:
  - class: Workflow
    id: main
    s:version: "1.0"
    s:keywords: ["null hypothesis", " null ", "Null Island"]
    inputs: []
    outputs: []
    steps: []
""")
    assert metadata.author == "Null Island"
    assert metadata.keywords == "null hypothesis,Null Island"


@pytest.mark.parametrize("fields, author, keywords", [
    ("s:author: {s:name: Mary Jane Doe}\ns:keywords: >-\n  sea ice, , surface\n  water,",
     "Mary Jane Doe", "sea ice,surface water"),
    ("s:author: {s:name: Author}\ns:keywords: test,raw", "Author", "test,raw"),
    ("s:author: null\ns:keywords: null", None, None),
    ("s:author: {s:name: ' '}\ns:keywords: ['', null]", None, None),
    ('s:author: {s:name: "null"}', None, None),
    ('s:keywords: "null"', None, None),
    ('s:keywords: "RTC, null, radiometric terrain correction,"',
     None, "RTC,radiometric terrain correction"),
    ('s:author: {s:name: " nULL "}\ns:keywords: " NuLl "', None, None),
    ('s:author: [42, "NULL", "Jane Null", {s:name: Null Island}]\n'
     's:keywords: [123, "null hypothesis", "NULL, sea ice", null]',
     "Jane Null, Null Island", "null hypothesis,sea ice"),
    ("", None, None),
])
def test_top_level_metadata(tmp_path, fields, author, keywords):
    path = tmp_path / "main.cwl"
    document = HEADER + f"""\
class: Workflow
id: {path.as_uri()}
s:version: "1.0"
inputs: []
outputs: []
steps: []
""" + fields
    path.write_text(document)
    metadata = get_cwl_metadata(document, path.as_uri())
    assert metadata.author == author
    assert metadata.keywords == keywords
