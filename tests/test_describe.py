from __future__ import annotations

from jsonschema import Draft202012Validator

import maruvan_schemas
from conftest import DummyStrategy
from maruvan_core.describe import describe
from maruvan_core.exitcodes import ExitCode
from maruvan_core.registry import StrategyEntry


def test_describe_without_strategies_matches_schema() -> None:
    document = describe(strategies=[])
    Draft202012Validator(maruvan_schemas.load("describe")).validate(document)
    assert [item["code"] for item in document["exit_codes"]] == [int(c) for c in ExitCode]


def test_describe_with_strategy_matches_schema() -> None:
    entry = StrategyEntry(strategy=DummyStrategy, distribution="maruvan-test")  # type: ignore[arg-type]
    document = describe(strategies=[entry])
    Draft202012Validator(maruvan_schemas.load("describe")).validate(document)
    [strategy] = document["strategies"]
    assert strategy["id"] == "cms.wordpress.hybrid"
    assert strategy["options_schema"]["type"] == "object"
    assert strategy["plugin"] == "maruvan-test"
