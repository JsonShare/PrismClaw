from __future__ import annotations

import pytest

from china_law_mcp.citations import (
    CitationConfig,
    CitationResolution,
    CitationResolver,
    chinese_number,
    chinese_number_text,
    parse_citation,
    resolve_citation,
)


class FakeCancelled(Exception):
    pass


class FakeBackend:
    corpus = "china/national/acts"
    cancelled_type = FakeCancelled

    def __init__(self, acts=(), articles=()):
        self.acts = tuple(acts)
        self.articles = tuple(articles)
        self.article_calls = []
        self.act_calls = []

    def corpus_head(self):
        return "sha"

    def checkpoint(self):
        return None

    def resolve_act(self, act, pin):
        self.act_calls.append(act)
        return self.acts

    def resolve_article(self, act_folder, article, branch, pin):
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
        ("５８５", 585),
        ("一千零一十", 1010),
        ("一万零一百", 10100),
        ("一万零一十一", 10011),
        ("两", 2),
    ],
)
def test_chinese_number(raw, expected):
    assert chinese_number(raw) == expected


def test_chinese_number_round_trip_through_wan():
    for number in range(1, 20_001):
        assert chinese_number(chinese_number_text(number)) == number


@pytest.mark.parametrize(
    "raw",
    ["零", "零五", "百", "十零", "abc", "-1", "²", "一千二十", "一万一百", "一百零十"],
)
def test_invalid_chinese_number(raw):
    with pytest.raises(ValueError):
        chinese_number(raw)


@pytest.mark.parametrize(
    "text,act,article",
    [
        ("民法典第五百八十五条", "民法典", 585),
        ("《中华人民共和国民法典》第五百六十三条", "中华人民共和国民法典", 563),
        ("民法典 第585条", "民法典", 585),
        ("民法典第 585 条", "民法典", 585),
        ("民法典第 五百八十五 条", "民法典", 585),
        ("民法典 585", "民法典", 585),
        ("民法典第一万零一条", "民法典", 10001),
        ("根据《中华人民共和国民法典》第五百八十五条", "中华人民共和国民法典", 585),
        ("依据《民法典》第５８５条之一", "民法典", 585),
        ("按照民法典第五百六十三条的规定", "民法典", 563),
        ("我们讨论违约金，根据民法典第五百八十五条处理", "民法典", 585),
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
    assert parse_citation("民法典 合同编 违约金") is None


def test_western_and_japanese_citations_are_not_chinese_citations():
    assert parse_citation("united-states/federal/usc/title-11/1182.md") is None
    assert parse_citation("united-states/federal/usc/title-11/1182") is None
    assert parse_citation("Equality Act 2010 section 4") is None
    # Kanji-only Japanese remains indistinguishable until corpus uniqueness.
    assert parse_citation("日本民法第五百八十五条") is not None
    assert parse_citation("日本民法第585条の規定") is None


def test_malformed_article_is_invalid_not_a_plain_search():
    with pytest.raises(ValueError, match="位序|无法识别"):
        parse_citation("民法典第一千二十条")


@pytest.mark.parametrize(
    "text",
    [
        "民法典第五百八十五条和第五百六十三条",
        "民法典第585条、第563条",
        "民法典第585条之一、之二",
    ],
)
def test_multiple_articles_and_subprovisions_are_rejected(text):
    with pytest.raises(ValueError, match="一个条号|多个条/分支"):
        parse_citation(text)


@pytest.mark.parametrize("deadline", [0, -1, float("nan"), float("inf")])
def test_deadline_must_be_finite_positive(deadline):
    with pytest.raises(ValueError, match="finite positive"):
        CitationConfig(deadline_s=deadline)


@pytest.mark.parametrize(
    "text",
    ["民法典第五百八十五条第一款", "民法典第五百八十五条之一第二款"],
)
def test_subprovision_is_explicitly_unsupported_not_silent_base_article(text):
    with pytest.raises(ValueError, match="款/项/目"):
        parse_citation(text)


def test_resolve_unique_article():
    backend = FakeBackend(
        acts=("法律/民法典",), articles=("china/national/acts/法律/民法典/第0585条.md",)
    )
    result = resolve_citation("民法典第五百八十五条", backend)
    assert result.status == "resolved"
    assert result.path.endswith("第0585条.md")
    assert backend.article_calls == [("法律/民法典", 585, "")]
    assert result.corpus == "china/national/acts"
    assert result.jurisdiction == "china"
    assert result.pin == "sha"
    assert result.as_of is None


def test_request_resolver_deduplicates_act_and_article_lookups():
    backend = FakeBackend(acts=("法律/民法典",))

    def _article(act_folder, article, branch, pin):
        backend.article_calls.append((act_folder, article, branch))
        return ("a/第0585条.md",) if article == 585 else ()

    backend.resolve_article = _article
    resolver = CitationResolver(backend)

    first = resolver.resolve("民法典第五百八十五条")
    second = resolver.resolve("根据《民法典》第585条")
    third = resolver.resolve("民法典第五百六十三条")

    assert first.status == second.status == "resolved"
    assert third.status == "article_not_found"
    assert backend.act_calls == ["民法典"]
    assert backend.article_calls == [
        ("法律/民法典", 585, ""),
        ("法律/民法典", 563, ""),
    ]


def test_cancellation_propagates_instead_of_becoming_lookup_failure():
    backend = FakeBackend(acts=("法律/民法典",))

    def _cancel(_act, _pin):
        raise FakeCancelled()

    backend.resolve_act = _cancel
    resolver = CitationResolver(backend)

    with pytest.raises(FakeCancelled):
        resolver.resolve("民法典第五百八十五条")


def test_deadline_stops_later_items_and_marks_timeout():
    backend = FakeBackend(acts=("法律/民法典",), articles=())
    resolver = CitationResolver(
        backend, CitationConfig(deadline_s=0.001)
    )
    resolver.deadline = 0

    result = resolver.resolve("民法典第五百八十五条")
    later = resolver.resolve("民法典第五百六十三条")

    assert result.status == "timeout"
    assert later.status == "timeout"
    assert backend.act_calls == []
    assert backend.article_calls == []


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
