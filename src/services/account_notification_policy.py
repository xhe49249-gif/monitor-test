"""Evaluate the last observation in an account write and queue relevant Bark events."""

import sqlite3
from collections.abc import Sequence
from datetime import timedelta, timezone
from decimal import Decimal, DecimalException, localcontext
from typing import Literal

from src.domain.models.account_notification import AccountNotificationEventType, AccountPlanNotificationSettings
from src.domain.models.account_rule import RULE_FIELDS, MonitoringPlan, RuleReason
from src.domain.models.game_account import MANAGED_ACCOUNT_PLATFORMS, GameAccount
from src.infrastructure.persistence.account_notification_repository import (
    enqueue_event, get_global_settings, get_plan_settings,
)
from src.infrastructure.persistence.game_account_repository import get_account_before_import
from src.infrastructure.persistence.monitoring_plan_repository import has_matching_history, list_plans, save_match
from src.services.account_rule_engine import evaluate_plan_account


_PLATFORMS = {"panzhi": "盼之", "pangxie": "螃蟹账号"}
_EVENT_TITLES = {"first_match": "首次匹配", "price_drop": "挂牌降价", "important_change": "账号信息变更"}
_DISPLAY_VALUES = {"qq": "QQ", "wechat": "微信", "android": "安卓", "ios": "苹果"}
_CHINA_TIME = timezone(timedelta(hours=8))
FirstMatchPolicy = Literal["history", "disabled", "recent"]


def _price_key(price: Decimal) -> str:
    # Equivalent Decimal spellings, including trailing zeroes, share a durable key.
    if price.is_zero():
        return "0"
    parts = price.as_tuple()
    digits = "".join(map(str, parts.digits))
    trimmed = digits.rstrip("0")
    return f"{trimmed}e{parts.exponent + len(digits) - len(trimmed)}"


def _price_change(previous: Decimal | None, current: Decimal | None) -> tuple[Decimal, Decimal] | None:
    if previous is None or current is None or previous <= current:
        return None
    try:
        with localcontext() as context:
            context.prec = max(50, len(previous.as_tuple().digits) + len(current.as_tuple().digits))
            amount = previous - current
            return amount, amount / previous * 100
    except DecimalException:
        return None


def _meets_drop_settings(
    settings: AccountPlanNotificationSettings, price: Decimal, change: tuple[Decimal, Decimal],
) -> bool:
    amount, percent = change
    return (
        (settings.min_drop_amount is None or amount >= settings.min_drop_amount)
        and (settings.min_drop_percent is None or percent >= settings.min_drop_percent)
        and (settings.target_price is None or price <= settings.target_price)
    )


def _display(value: object) -> str:
    if value is None:
        return "未知"
    text = str(value)
    return _DISPLAY_VALUES.get(text, text)


def _skin_names(account: GameAccount) -> set[str]:
    return {skin.name or skin.id for skin in account.skins or [] if skin.name or skin.id}


def _important_changes(
    previous: GameAccount, current: GameAccount, fields: Sequence[str],
) -> list[str]:
    changes = []
    for field in dict.fromkeys(fields):
        if field == "skins":
            if previous.skins_complete is True and current.skins_complete is True:
                before, after = _skin_names(previous), _skin_names(current)
                if before != after:
                    added = "、".join(sorted(after - before)) or "无"
                    removed = "、".join(sorted(before - after)) or "无"
                    changes.append(f"皮肤清单 · 新增 {added}，减少 {removed}")
            continue
        before, after = getattr(previous, field), getattr(current, field)
        if before is not None and after is not None and before != after:
            label = "商品标题" if field == "title" else RULE_FIELDS[field].label
            changes.append(f"{label} · {_display(before)} → {_display(after)}")
    return changes


def _queue(
    conn: sqlite3.Connection,
    plan: MonitoringPlan,
    account: GameAccount,
    previous: GameAccount | None,
    reasons: Sequence[RuleReason],
    event_type: AccountNotificationEventType,
    dedupe_key: str,
    change: tuple[Decimal, Decimal] | None,
    details: Sequence[str] = (),
) -> None:
    name = account.title or account.display_code or account.platform_item_id or f"账号 #{account.id}"
    url = str(account.url) if account.url else None
    old_price = previous.price if previous else None
    lines = [
        f"平台 · {_PLATFORMS[account.platform]}",
        f"商品 · {name}",
        f"当前价格 · ¥{account.price}" if account.price is not None else "当前价格 · 未知",
        f"上次价格 · ¥{old_price}" if old_price is not None else "上次价格 · 未知",
        f"区服 · {_display(account.server)}　系统 · {_display(account.os)}",
        f"皮肤 · {_display(account.skin_count)}　英雄 · {_display(account.hero_count)}　贵族 · {_display(account.nobility_level)}",
        f"典藏 · {_display(account.honor_collection_count)}　无双 · {_display(account.wushuang_count)}　传说 · {_display(account.legendary_count)}　史诗 · {_display(account.epic_count)}",
        f"当前段位 · {_display(account.current_rank)}",
        f"筛选方案 · {plan.name}",
        *details,
        *(reason.message for reason in reasons if reason.field in ("skins", "preferred_skins")),
    ]
    if change is not None:
        amount, percent = change
        lines.insert(4, f"降价 · ¥{amount}（{percent:.2f}%）")
    if account.published_at is not None and account.published_at.utcoffset() is not None:
        published = account.published_at.astimezone(_CHINA_TIME)
        lines.insert(2, f"上架时间 · {published:%Y-%m-%d %H:%M:%S}（北京时间）")
    if url:
        lines.append(f"原始链接 · {url}")
    enqueue_event(
        conn, plan_id=plan.id, account_id=account.id, observation_id=account.observation_id,
        event_type=event_type, dedupe_key=dedupe_key,
        title=f"王者荣耀 · {_EVENT_TITLES[event_type]}", body="\n".join(lines), url=url,
    )


def evaluate_saved_accounts(
    conn: sqlite3.Connection, input_id: int | None, accounts: Sequence[GameAccount], *,
    notify: bool = True, match_all_plans: bool = False, first_match: FirstMatchPolicy = "history",
) -> None:
    """Record evaluations and events. A missing input ID is a recent scan of an unchanged observation."""
    notifications_enabled = get_global_settings(conn=conn).enabled
    if not notifications_enabled and not match_all_plans:
        return
    active = []
    for plan in list_plans(conn=conn):
        settings = get_plan_settings(plan.id, conn=conn) if notifications_enabled else None
        if match_all_plans or (settings and settings.enabled):
            active.append((plan, settings))
    if not active:
        return

    for account in accounts:
        if account.platform not in MANAGED_ACCOUNT_PLATFORMS:
            continue
        previous = get_account_before_import(conn, account, input_id) if input_id is not None else None
        change = _price_change(previous.price if previous else None, account.price)
        for plan, settings in active:
            was_matched = bool(
                input_id is not None and settings and settings.enabled and has_matching_history(conn, plan.id, account.id)
            )
            truth, result, reasons = evaluate_plan_account(plan, account)
            if input_id is not None:
                save_match(conn, plan, account, truth, result, reasons)
            if not settings or not settings.enabled or result != "match":
                continue
            # A recent listing can have been silently matched by the inventory scan first.
            # The event's unique key still limits it to one first alert per plan and item.
            if settings.notify_first_match and (first_match == "recent" or (first_match == "history" and notify and not was_matched)):
                _queue(conn, plan, account, previous, reasons, "first_match", "first", change)
            if not notify or input_id is None:
                continue
            if (
                settings.notify_price_drop and change is not None and account.price is not None
                and _meets_drop_settings(settings, account.price, change)
            ):
                _queue(conn, plan, account, previous, reasons, "price_drop", _price_key(account.price), change)
            if was_matched and previous is not None:
                details = _important_changes(previous, account, settings.important_fields)
                if details:
                    _queue(conn, plan, account, previous, reasons, "important_change", str(account.observation_id), change, details)
