"""Persist one observation reported by the running Chrome extension."""

import hashlib
import json
from datetime import timezone
from functools import partial
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, JsonValue, StringConstraints

from src.domain.models.game_account import GameAccount, GameAccountPayload
from src.infrastructure.adapters.panzhi_extension import DETAIL_SOURCE, PanzhiExtensionAdapter
from src.infrastructure.persistence.game_account_repository import (
    PanzhiObservationReceipt,
    save_panzhi_extension_observation,
)
from src.services.account_notification_policy import evaluate_saved_accounts
from src.services.game_account_import_service import merge_panzhi_extension_observation


class PanzhiExtensionSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")

    submission_id: Annotated[str, StringConstraints(min_length=1, max_length=160, pattern=r"^[A-Za-z0-9:_-]+$")]
    captured_at: AwareDatetime
    stage: Literal["list", "detail"]
    record: dict[str, JsonValue]


def _merge_observation(previous: GameAccount, incoming: GameAccountPayload) -> GameAccountPayload:
    # A verified complete list can supply missing skins if all earlier evidence still agrees.
    if (
        incoming.source == DETAIL_SOURCE and incoming.skins_complete is True and incoming.skins is not None
        and previous.skins_complete is not True and previous.skins is not None
        and previous.skin_count in (None, len(incoming.skins))
        and all(skin in incoming.skins for skin in previous.skins)
    ):
        previous = previous.model_copy(update={"skins": None, "skins_complete": None})
    return merge_panzhi_extension_observation(previous, incoming)


def ingest_panzhi_observation(submission: PanzhiExtensionSubmission, *, db_path: str) -> PanzhiObservationReceipt:
    captured_at = submission.captured_at.astimezone(timezone.utc).isoformat(timespec="microseconds")
    raw_content = json.dumps(
        submission.record, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    content_hash = hashlib.sha256(b"\0".join((submission.stage.encode(), captured_at.encode(), raw_content))).hexdigest()
    payload = PanzhiExtensionAdapter().normalize(submission.record, stage=submission.stage)
    return save_panzhi_extension_observation(
        payload, raw_content, submission_id=submission.submission_id, content_hash=content_hash,
        stage=submission.stage, captured_at=captured_at, db_path=db_path,
        merge_existing=_merge_observation,
        on_saved=partial(evaluate_saved_accounts, match_all_plans=True),
    )
