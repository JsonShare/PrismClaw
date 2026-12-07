from __future__ import annotations

import pytest

from china_law_mcp.citations import (
    CitationResolution,
    chinese_number,
    parse_citation,
    resolve_citation,
)


class FakeBackend:
    def __init__(self, acts=(), articles=()):
        self.acts = tuple(acts)
        self.articles = tuple(articles)
        self.article_calls = []

    def resolve_act(self, act):
        return self.acts

    def resolve_article(self, act_folder, article, branch):
        self.article_calls.append((act_folder, article, branch))
        return self.articles


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("一", 1),
        ("十", 10),
        ("十一", 11),
        ("二十", 20),
        ("五百八十五", 585),
        ("第五百六十三条".removeprefix("第").removesuffix("条"), 563),
        ("一千二百六十", 1260),
        ("一万零一", 10001),
        ("0585", 585),
    ],
)
def test_chinese_number(raw, expected):
    assert chinese_number(raw) == expected


@pytest.mark.parametrize("raw", ["零", "零五", "百", "十零", "abc", "-1"])
def test_invalid_chinese_number(raw):
    with pytest.raises(ValueError):
        chinese_number(raw)


@pytest.mark.parametrize(
    "text,act,article",
    [
        ("民法典第五百八十五条", "民法典", 585),
        ("《中华人民共和国民法典》第五百六十三条", "中华人民共和国民法典", 563),
        ("民法典 第585条", "民法典", 585),
        ("民法典 585", "民法典", 585),
        ("china/民法典/第五百八十五条", "民法典", 585),
        ("china/民法典/第五百八十五", "民法典", 585),
    ],
)
def test_parse_citation(text, act, article):
    citation = parse_citation(text)
    assert citation is not None
    assert citation.act == act
    assert citation.article == article


def test_bare_article_is_not_a_citation():
    assert parse_citation("第五百八十五条").act is None
    result = resolve_citation("第五百八十五条", FakeBackend(acts=("x",)))
    assert result.status == "act_required"


def test_unrelated_search_is_not_citation():
    assert parse_citation("违约金 调整") is None


def test_western_numeric_path_is_not_chinese_citation():
    assert parse_citation("united-states/federal/usc/title-11/1182.md") is None
    assert parse_citation("Equality Act 2010 section 4") is None


def test_resolve_unique_article():
    backend = FakeBackend(
        acts=("法律/民法典",), articles=("china/national/acts/法律/民法典/第0585条.md",)
    )
    result = resolve_citation("民法典第五百八十五条", backend)
    assert result.status == "resolved"
    assert result.path.endswith("第0585条.md")
    assert backend.article_calls == [("法律/民法典", 585, "")]


def test_ambiguous_act_and_article_return_candidates():
    acts = ("法律/民法典", "其他/民法典")
    result = resolve_citation("民法典585", FakeBackend(acts=acts))
    assert result.status == "ambiguous_act"
    assert result.candidates == acts

    articles = ("a/第585条.md", "b/第585条.md")
    result = resolve_citation("民法典585", FakeBackend(acts=("法律/民法典",), articles=articles))
    assert result.status == "ambiguous_article"
    assert result.candidates == articles


def test_missing_article_is_not_a_guessed_path():
    result = resolve_citation(
        "民法典第九千九百九十九条",
        FakeBackend(acts=("法律/民法典",), articles=()),
    )
    assert result.status == "article_not_found"
    assert result.path is None
    assert isinstance(result, CitationResolution)
