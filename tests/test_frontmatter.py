"""The metadata block: reading nested YAML and editing one key without touching the rest."""

import pytest

from app import frontmatter, meta

OKF = """---
type: Metric
title: Revenue
tags:
  - finance
  - revenue
# reviewed quarterly
status: stable
generated: { by: ref/gemini, at: "2026-06-20T22:53:05Z" }
verified:
  - { by: "human:ana", at: "2026-06-25T09:00:00Z" }
sources:
- id: policy
  title: Policy title
  type: document
  status: live
  resource: https://example.com/policy
x-acme-owner: finance   # kept as written
---
# Definition

Body with trailing spaces.  
"""


def test_nested_keys_do_not_replace_the_page_metadata():
    data, body = frontmatter.parse(OKF)
    assert data["type"] == "Metric"
    assert data["title"] == "Revenue"
    assert data["status"] == "stable"
    assert data["generated"]["by"] == "ref/gemini"
    assert data["verified"][0]["by"] == "human:ana"
    assert data["sources"][0]["title"] == "Policy title"
    assert meta.extract_tags(OKF) == ["finance", "revenue"]
    assert body.startswith("# Definition")


def test_windows_line_endings_read_the_same():
    assert frontmatter.parse(OKF.replace("\n", "\r\n"))[0] == frontmatter.parse(OKF)[0]


def test_scalars_keep_their_written_text():
    data, _ = frontmatter.parse("---\na: no\nb: 12:30\nc: 010\nd: 2026-06-30\ne:\n---\nx")
    assert data == {"a": "no", "b": "12:30", "c": "010", "d": "2026-06-30", "e": ""}


def test_invalid_yaml_falls_back_to_simple_lines():
    content = "---\ntitle: RPI: redes\ntags: [a, b]\nsources:\n  - title: nested\n---\nx"
    assert not frontmatter.is_valid(content)
    data, _ = frontmatter.parse(content)
    assert data["title"] == "RPI: redes"
    assert data["tags"] == ["a", "b"]
    assert frontmatter.is_valid(OKF) and frontmatter.is_valid("no block")


@pytest.mark.parametrize(
    "block",
    [
        "a: &x [1, 2]\nb: [*x, *x]",
        "a: " + "[" * 5000,
        "a: " + "x" * frontmatter.MAX_YAML_CHARS,
        "a: !!python/object/apply:os.system ['true']\nb: [",
        "- just\n- a list",
    ],
)
def test_hostile_or_odd_blocks_never_raise(block):
    data, body = frontmatter.parse(f"---\n{block}\n---\nbody")
    assert isinstance(data, dict)
    assert body == "body"


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_editing_a_key_changes_only_its_line(eol):
    content = OKF.replace("\n", eol)
    edited = frontmatter.set_properties(content, {"status": "archived"})
    assert edited == content.replace("status: stable", 'status: "archived"')


def test_editing_replaces_a_whole_nested_value():
    edited = frontmatter.set_properties(OKF, {"sources": "none"})
    data, _ = frontmatter.parse(edited)
    assert data["sources"] == "none"
    assert data["x-acme-owner"] == "finance"
    assert "Policy title" not in edited


def test_editing_adds_missing_keys_and_a_missing_block():
    assert frontmatter.set_properties("Body", {"type": "Service"}) == (
        '---\ntype: "Service"\n---\nBody'
    )
    assert frontmatter.parse(frontmatter.set_properties(OKF, {"source": 'a "b" \\ c'}))[0][
        "source"
    ] == ('a "b" \\ c')


@pytest.mark.parametrize("block", ["{type: a, status: b}", "  type: a\n  status: b"])
def test_layouts_that_cannot_be_edited_are_refused(block):
    with pytest.raises(ValueError):
        frontmatter.set_properties(f"---\n{block}\n---\nx", {"status": "archived"})


def test_okf_status_names_are_equivalent():
    assert meta.normalize_status(None) == "active"
    assert meta.normalize_status("stable") == "active"
    assert meta.normalize_status("Deprecated") == "archived"
    assert meta.normalize_status("draft") == "draft"
    assert meta.normalize_status(["active"]) == "unknown"
