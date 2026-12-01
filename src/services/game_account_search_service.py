"""Search the supported platforms using the existing account rules."""

from typing import Literal

from src.domain.models.account_rule import RuleCondition, RuleGroup
from src.domain.models.game_account import MANAGED_ACCOUNT_PLATFORMS, GameAccount
from src.infrastructure.persistence.game_account_repository import list_accounts
from src.services.account_rule_engine import evaluate_account_rule


SupportedPlatform = Literal["panzhi", "pangxie"]
SEARCH_FIELDS = frozenset({"price", "server", "os", "skin_count", "skin_qualities", "skins"})


def search_game_accounts(
    offset: int,
    limit: int,
    q: str | None,
    platform: SupportedPlatform | None,
    conditions: list[RuleCondition],
) -> tuple[list[GameAccount], int]:
    platforms = MANAGED_ACCOUNT_PLATFORMS if platform is None else (platform,)
    if not conditions:
        return list_accounts(offset, limit, q, platforms=platforms)

    rule = RuleGroup(type="and", children=conditions)

    def matches(account: GameAccount) -> bool:
        _, result, _ = evaluate_account_rule(rule, account, "reject")
        return result == "match"

    return list_accounts(offset, limit, q, platforms=platforms, matches=matches)
