"""在统一账号观测上执行纯规则评估。"""

from datetime import datetime
from decimal import Decimal

from src.domain.models.account_rule import (
    RULE_FIELDS,
    MatchResult,
    MonitoringPlanInput,
    Rule,
    RuleCondition,
    RuleExclusion,
    RuleGroup,
    RuleReason,
    Truth,
    UnknownPolicy,
    parse_rule_threshold,
)

from src.domain.skin_catalog import skin_names, skin_quality
from src.domain.models.game_account import GameAccount, OS_ALIASES, PLATFORM_ALIASES, SERVER_ALIASES

_SKIN_ATTRIBUTES = {
    "skin_qualities": "quality",
    "skin_rarities": "rarity",
    "skin_limited": "limited",
}
_FIELD_ALIASES = {"platform": PLATFORM_ALIASES, "server": SERVER_ALIASES, "os": OS_ALIASES}
_TRUTH_LABELS = {"true": "满足", "false": "不满足", "unknown": "未知"}
_UNKNOWN_RESULTS: dict[UnknownPolicy, MatchResult] = {
    "reject": "no_match",
    "accept": "match",
    "review": "review",
}
_UNKNOWN_LABELS = {"reject": "拒绝", "accept": "放行", "review": "待确认"}


def _truth(value: bool) -> Truth:
    return "true" if value else "false"


def _and(truths: list[Truth]) -> Truth:
    if "false" in truths:
        return "false"
    return "unknown" if "unknown" in truths else "true"


def _or(truths: list[Truth]) -> Truth:
    if "true" in truths:
        return "true"
    return "unknown" if "unknown" in truths else "false"


def _normalized(value: str | bool) -> str | bool:
    return value.strip().casefold() if isinstance(value, str) else value


def _normalized_field_value(field: str, value: str) -> str:
    normalized = value.strip().casefold()
    aliases = _FIELD_ALIASES.get(field, {})
    return aliases.get(normalized, normalized)


def _skin_ownership(choices: list[str], account: GameAccount) -> list[Truth]:
    if account.skins is None:
        return ["unknown"] * len(choices)
    aliases = {
        _normalized(value)
        for skin in account.skins
        for value in (skin.id, skin.name, *(skin.aliases or ()), *skin_names(skin.name, account.source))
        if value is not None
    }
    absent: Truth = "false" if account.skins_complete is True else "unknown"
    return [
        "true" if _normalized(choice) in aliases else absent
        for choice in choices
    ]


def _evaluate_skins(condition: RuleCondition, account: GameAccount) -> tuple[Truth, str]:
    if account.skins is None:
        return "unknown", "皮肤清单未知。"
    choices = condition.value
    truths = _skin_ownership(choices, account)
    combined = _and(truths) if condition.operator == "all_of" else _or(truths)
    checks = "、".join(
        f"{choice.strip()}（{_TRUTH_LABELS[state]}）"
        for choice, state in zip(choices, truths)
    )
    return combined, f"指定皮肤{_TRUTH_LABELS[combined]}。核对结果为 {checks}。"


def _evaluate_skin_attribute(condition: RuleCondition, account: "GameAccount") -> tuple[Truth, str]:
    label = RULE_FIELDS[condition.field].label
    if account.skins is None:
        return "unknown", f"{label}未知。"
    choices = {_normalized(value) for value in condition.value}
    values = [getattr(skin, _SKIN_ATTRIBUTES[condition.field]) for skin in account.skins]
    if condition.field == "skin_qualities":
        choices = {skin_quality(value) for value in choices}
        values = [skin_quality(value) for value in values]
    if any(value is not None and _normalized(value) in choices for value in values):
        return "true", f"{label}包含所选值。"
    if account.skins_complete is not True or None in values:
        return "unknown", f"{label}缺少完整信息。"
    return "false", f"{label}无所选值。"


def _evaluate_condition(condition: RuleCondition, account: "GameAccount") -> tuple[Truth, str]:
    definition = RULE_FIELDS[condition.field]
    label = definition.label
    if condition.field == "skins":
        return _evaluate_skins(condition, account)
    if condition.field in _SKIN_ATTRIBUTES:
        return _evaluate_skin_attribute(condition, account)

    observed = getattr(account, condition.field)
    if observed is None:
        return "unknown", f"{label}未知。"
    if condition.operator == "in":
        choices = {_normalized_field_value(condition.field, value) for value in condition.value}
        result = _truth(_normalized_field_value(condition.field, observed) in choices)
        return result, f"{label}为 {observed}，{_TRUTH_LABELS[result]}所选值。"

    actual = observed.date() if isinstance(observed, datetime) else Decimal(observed)
    if condition.operator == "range":
        minimum = condition.value.get("min")
        maximum = condition.value.get("max")
    else:
        minimum = condition.value if condition.operator == "gte" else None
        maximum = condition.value if condition.operator == "lte" else None
    lower = parse_rule_threshold(minimum, definition.type) if minimum is not None else None
    upper = parse_rule_threshold(maximum, definition.type) if maximum is not None else None
    result = _truth((lower is None or actual >= lower) and (upper is None or actual <= upper))
    limits = " 至 ".join(
        f"{prefix} {bound}"
        for prefix, bound in (("≥", lower), ("≤", upper))
        if bound is not None
    )
    return result, f"{label}为 {actual}，{_TRUTH_LABELS[result]} {limits}。"


def _evaluate_node(rule: Rule, account: "GameAccount", path: str) -> tuple[Truth, list[RuleReason]]:
    if isinstance(rule, RuleCondition):
        truth, message = _evaluate_condition(rule, account)
        return truth, [RuleReason(path=path, field=rule.field, truth=truth, message=message)]

    if isinstance(rule, RuleExclusion):
        child_truth, child_reasons = _evaluate_node(rule.child, account, f"{path}.child")
        truth = "unknown" if child_truth == "unknown" else _truth(child_truth == "false")
        child_results = child_reasons
        label = "排除条件"
    else:
        assert isinstance(rule, RuleGroup)
        children = [
            _evaluate_node(child, account, f"{path}.children[{index}]")
            for index, child in enumerate(rule.children)
        ]
        truth = (_and if rule.type == "and" else _or)([state for state, _ in children])
        child_results = [reason for _, reasons in children for reason in reasons]
        label = "全部条件" if rule.type == "and" else "任一条件"

    group_reason = RuleReason(path=path, truth=truth, message=f"{label}的结果为{_TRUTH_LABELS[truth]}。")
    return truth, [group_reason, *child_results]


def evaluate_account_rule(
    rule: Rule, account: "GameAccount", unknown_policy: UnknownPolicy,
) -> tuple[Truth, MatchResult, list[RuleReason]]:
    """先合并三值逻辑，再对整条规则应用未知值策略。"""
    truth, reasons = _evaluate_node(rule, account, "$")
    if truth == "unknown":
        result = _UNKNOWN_RESULTS[unknown_policy]
        reasons.append(RuleReason(
            path="$policy",
            truth=truth,
            message=f"按方案的未知数据策略处理为{_UNKNOWN_LABELS[unknown_policy]}。",
        ))
    else:
        result = "match" if truth == "true" else "no_match"
    return truth, result, reasons


def evaluate_plan_account(plan: MonitoringPlanInput, account: GameAccount) -> tuple[Truth, MatchResult, list[RuleReason]]:
    if plan.rule is None:
        truth, result, reasons = "true", "match", []
    else:
        truth, result, reasons = evaluate_account_rule(plan.rule, account, plan.unknown_policy)
    if plan.preferred_skins:
        ownership = _skin_ownership(plan.preferred_skins, account)
        labels = {"true": "已拥有", "false": "未拥有", "unknown": "清单未确认"}
        for state, label in labels.items():
            names = [name for name, owned in zip(plan.preferred_skins, ownership) if owned == state]
            if names:
                reasons.append(RuleReason(path=f"$preferred_skins.{state}", field="preferred_skins", truth=state,
                                          message=f"偏好皮肤 · {label} {'、'.join(names)}"))
    return truth, result, reasons
