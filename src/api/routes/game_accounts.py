"""王者荣耀账号挂牌管理与离线导入 API。"""

import csv
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.concurrency import run_in_threadpool

from src.domain.models.account_rule import RuleCondition
from src.domain.models.game_account import AccountFieldConflict, AccountObservation, GameAccount, GameAccountPayload
from src.infrastructure.persistence import game_account_repository as repository
from src.services.account_notification_policy import evaluate_saved_accounts
from src.services.game_account_import_service import (
    MAX_IMPORT_BYTES,
    AccountImportRequest,
    AccountImportResult,
    ImportDocumentError,
    import_game_accounts,
    original_account_input,
)
from src.services.game_account_search_service import SEARCH_FIELDS, SupportedPlatform, search_game_accounts


router = APIRouter(prefix="/api/game-accounts", tags=["game-accounts"])


class AccountPage(BaseModel):
    items: list[GameAccount]
    total: int


class AccountSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=100, ge=1, le=200)
    q: str | None = Field(default=None, max_length=500)
    platform: SupportedPlatform | None = None
    conditions: list[RuleCondition] = Field(default_factory=list, max_length=12)

    @field_validator("conditions")
    @classmethod
    def validate_search_fields(cls, conditions: list[RuleCondition]) -> list[RuleCondition]:
        if any(condition.field not in SEARCH_FIELDS for condition in conditions):
            raise ValueError("列表筛选不支持该规则字段。")
        return conditions


@router.get("", response_model=AccountPage)
def list_game_accounts(
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
    q: str | None = Query(None, max_length=500),
):
    accounts, total = repository.list_accounts(offset, limit, q)
    return AccountPage(items=accounts, total=total)


class SkinCatalogGroup(BaseModel):
    quality: str | None
    names: list[str]


@router.get("/skin-catalog", response_model=list[SkinCatalogGroup])
def skin_catalog():
    return repository.list_skin_catalog()


@router.post("/search", response_model=AccountPage)
def search_account_list(request: AccountSearchRequest):
    accounts, total = search_game_accounts(
        request.offset, request.limit, request.q, request.platform, request.conditions,
    )
    return AccountPage(items=accounts, total=total)


@router.post("/import", response_model=AccountImportResult)
def import_accounts(batch: AccountImportRequest):
    try:
        return import_game_accounts(batch)
    except ImportDocumentError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


async def _save_manual(
    request: Request, payload: GameAccountPayload, *, account_id: int | None = None
) -> GameAccount:
    raw_content = await request.body()
    if len(raw_content) > MAX_IMPORT_BYTES:
        raise HTTPException(status_code=413, detail="录入内容不能超过 2 MB。")
    try:
        account = await run_in_threadpool(
            repository.save_account, payload, raw_content, account_id=account_id, on_saved=evaluate_saved_accounts,
        )
    except repository.DuplicateAccountIdentity as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if account is None:
        raise HTTPException(status_code=404, detail="账号商品不存在。")
    return account


@router.post("", response_model=GameAccount, status_code=201)
async def create_game_account(payload: GameAccountPayload, request: Request):
    return await _save_manual(request, payload)


@router.get("/{account_id}", response_model=GameAccount)
def get_game_account(account_id: int):
    account = repository.get_account(account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="账号商品不存在。")
    return account


@router.put("/{account_id}", response_model=GameAccount)
async def update_game_account(account_id: int, payload: GameAccountPayload, request: Request):
    return await _save_manual(request, payload, account_id=account_id)


@router.delete("/{account_id}", status_code=204)
def delete_game_account(account_id: int):
    if not repository.archive_account(account_id):
        raise HTTPException(status_code=404, detail="账号商品不存在。")
    return Response(status_code=204)


class AccountObservationPage(BaseModel):
    items: list[AccountObservation]
    total: int


class AccountObservationSource(AccountObservation):
    raw_content: str
    raw_format: Literal["csv", "json"]
    field_sources: dict[str, list[str]] | None
    field_conflicts: dict[str, AccountFieldConflict] | None


@router.get("/{account_id}/observations", response_model=AccountObservationPage)
def list_observations(
    account_id: int, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
):
    result = repository.list_account_observations(account_id, offset, limit)
    if result is None:
        raise HTTPException(status_code=404, detail="账号商品不存在。")
    items, total = result
    return AccountObservationPage(items=items, total=total)


@router.get("/{account_id}/observations/{observation_id}/raw", response_model=AccountObservationSource)
def read_observation_source(account_id: int, observation_id: int):
    result = repository.get_account_observation_source(account_id, observation_id)
    if result is None:
        raise HTTPException(status_code=404, detail="账号商品的观测记录不存在。")
    observation, payload, raw_content = result
    try:
        original = original_account_input(raw_content, observation.input_method, observation.input_row)
    except (ValueError, csv.Error) as exc:
        raise HTTPException(status_code=422, detail="无法读取该观测的原始记录。") from exc
    return AccountObservationSource(
        **observation.model_dump(),
        raw_content=original,
        raw_format="csv" if observation.input_method == "csv" else "json",
        field_sources=payload.field_sources,
        field_conflicts=payload.field_conflicts,
    )
