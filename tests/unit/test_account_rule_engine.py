import pytest
from pydantic import ValidationError

from src.domain.models.account_rule import MonitoringPlanInput
from src.domain.models.game_account import GameAccount
from src.services.account_rule_engine import evaluate_account_rule


def condition(field, operator, value):
    return {"type": "condition", "field": field, "operator": operator, "value": value}


def evaluate(rule, payload, policy="review"):
    plan = MonitoringPlanInput(name="样例", rule=rule, unknown_policy=policy)
    account = GameAccount.model_validate({
        **payload, "id": 1, "observation_id": 1, "input_method": "manual",
    })
    return evaluate_account_rule(plan.rule, account, plan.unknown_policy)


def test_group_logic_preserves_known_decisions_and_records_each_child():
    unknown = condition("hero_count", "gte", 0)
    true = condition("price", "range", {"min": "42.36", "max": "42.36"})
    false = condition("server", "in", ["wechat"])
    data = {"price": "42.36", "server": "qq"}

    and_rule = {"type": "and", "children": [unknown, true, false]}
    truth, result, reasons = evaluate(and_rule, data, "accept")
    assert (truth, result) == ("false", "no_match")
    assert [(reason.path, reason.truth) for reason in reasons] == [
        ("$", "false"), ("$.children[0]", "unknown"),
        ("$.children[1]", "true"), ("$.children[2]", "false"),
    ]

    or_rule = {"type": "or", "children": [unknown, true, false]}
    assert evaluate(or_rule, data, "reject")[:2] == ("true", "match")

    negation = {"type": "not", "child": unknown}
    assert evaluate(negation, data)[:2] == ("unknown", "review")
    assert evaluate({"type": "not", "child": false}, data)[:2] == ("true", "match")
    assert evaluate({"type": "not", "child": true}, data)[:2] == ("false", "no_match")


@pytest.mark.parametrize("policy, expected", [
    ("reject", "no_match"),
    ("accept", "match"),
    ("review", "review"),
])
def test_unknown_policy_only_applies_to_indeterminate_rule(policy, expected):
    rule = condition("hero_count", "lte", 0)
    assert evaluate(rule, {"hero_count": 0}, policy)[:2] == ("true", "match")
    truth, result, reasons = evaluate(rule, {"hero_count": None}, policy)
    assert (truth, result) == ("unknown", expected)
    assert reasons[-1].path == "$policy"


@pytest.mark.parametrize("complete, operation, targets, expected", [
    (False, "all_of", ["skin-a", "missing"], "unknown"),
    (True, "all_of", ["skin-a", "missing"], "false"),
    (False, "all_of", ["skillful", "示例乙"], "true"),
    (False, "any_of", ["missing", "SKILLFUL"], "true"),
    (True, "any_of", ["missing"], "false"),
    (None, "any_of", ["missing"], "unknown"),
])
def test_skin_list_conditions_use_ids_names_aliases_and_scope(complete, operation, targets, expected):
    account = {
        "skins_complete": complete,
        "skins": [
            {"id": "skin-a", "aliases": [" Skillful "]},
            {"id": "skin-b", "name": "示例乙"},
        ],
    }
    assert evaluate(condition("skins", operation, targets), account)[0] == expected


def test_explicit_empty_skin_list_is_distinct_from_unknown_and_skin_attributes_are_nullable():
    rule = condition("skins", "any_of", ["mix"])
    assert evaluate(rule, {"skins": []})[0] == "unknown"
    assert evaluate(rule, {"skins": [], "skins_complete": True})[0] == "false"

    account = {"skins_complete": True, "skins": [{"id": "mix", "limited": False, "quality": "史诗"}]}
    assert evaluate(condition("skin_limited", "in", [False]), account)[0] == "true"
    assert evaluate(condition("skin_limited", "in", [True]), account)[0] == "false"
    assert evaluate(condition("skin_qualities", "in", ["史诗"]), account)[0] == "true"
    assert evaluate(condition("skin_rarities", "in", ["限时"]), account)[0] == "unknown"


def test_field_options_use_aliases_and_published_date_is_inclusive():
    rule = {"type": "and", "children": [
        condition("platform", "in", ["闲鱼", "盼之"]),
        condition("server", "in", ["微信"]),
        condition("os", "in", ["苹果"]),
        condition("published_at", "gte", "2026-07-01"),
        condition("published_at", "lte", "2026-07-01"),
    ]}
    data = {
        "platform": "panzhi", "server": "wechat", "os": "ios",
        "published_at": "2026-07-01T00:01:00+08:00",
    }
    assert evaluate(rule, data)[:2] == ("true", "match")


@pytest.mark.parametrize("rule", [
    condition("not_a_field", "in", ["a"]),
    condition("price", "range", {"min": "20", "max": 10}),
    condition("price", "range", {"min": None}),
    condition("price", "gte", "NaN"),
    condition("hero_count", "lte", False),
    condition("published_at", "gte", "2026-02-29"),
    condition("skin_limited", "in", ["false"]),
    condition("skins", "any_of", []),
    {"type": "and", "children": []},
])
def test_invalid_conditions_cannot_be_saved(rule):
    with pytest.raises(ValidationError):
        MonitoringPlanInput(name="无效方案", rule=rule)
