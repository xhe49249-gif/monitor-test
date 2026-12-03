"""校验手工上传的账号数据，并按来源批次写入。"""

import csv
import io
import json
import re
from collections.abc import Iterator
from decimal import Decimal, DecimalException
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.domain.models.game_account import MANAGED_ACCOUNT_PLATFORMS, GameAccount, GameAccountPayload, InputMethod
from src.infrastructure.adapters.crab import CrabAdapter, CrabConversionError
from src.infrastructure.adapters.panzhi import PanzhiAdapter, PanzhiConversionError
from src.infrastructure.adapters.panzhi_extension import DETAIL_SOURCE, PanzhiExtensionAdapter
from src.infrastructure.adapters.xianyu import XianyuAdapter, XianyuConversionError
from src.infrastructure.persistence.game_account_repository import save_imported_accounts
from src.services.account_notification_policy import evaluate_saved_accounts


MAX_IMPORT_BYTES = 2_000_000
MAX_IMPORT_ROWS = 1_000
_JSON_WHITESPACE = re.compile(r"[ \t\r\n]*")
ImportFormat = Literal["csv", "json", "jsonl"]
ImportAdapter = Literal["panzhi", "panzhi_extension", "xianyu", "crab"]
_NORMALIZE_ACCOUNT = {
    None: GameAccountPayload.model_validate,
    "panzhi": PanzhiAdapter().normalize,
    "panzhi_extension": PanzhiExtensionAdapter().normalize,
    "xianyu": XianyuAdapter().normalize,
    "crab": CrabAdapter().normalize,
}


class AccountImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: ImportFormat
    content: Annotated[str, Field(min_length=1, max_length=MAX_IMPORT_BYTES)]
    adapter: ImportAdapter | None = Field(
        default=None, description="用于本地盼之、盼之扩展、闲鱼或螃蟹商品。省略此项时使用统一账号字段。"
    )
    supported_platforms_only: bool = False


class ImportRowError(BaseModel):
    row: int
    message: str


class AccountImportResult(BaseModel):
    imported: int
    errors: list[ImportRowError]


class ImportDocumentError(ValueError):
    """整份上传内容的格式不合法。"""


def _unique_json_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("JSON 对象字段重复。")
    return result


def _invalid_json_number(value):
    raise ValueError("JSON 数值必须是有限值。")


def _decode_json(content: str):
    return json.loads(
        content,
        parse_float=Decimal,
        parse_constant=_invalid_json_number,
        object_pairs_hook=_unique_json_fields,
    )


def _read_json_document(content: str, *, start_line: int = 1):
    try:
        return _decode_json(content)
    except json.JSONDecodeError as exc:
        line = start_line + exc.lineno - 1
        raise ImportDocumentError(
            f"JSON 文件语法错误，第 {line} 行第 {exc.colno} 列。{exc.msg}。"
        ) from exc
    except ValueError as exc:
        raise ImportDocumentError(f"JSON 文件内容错误。{exc}") from exc
    except DecimalException as exc:
        raise ImportDocumentError("JSON 文件包含无法解析的数值。") from exc
    except RecursionError as exc:
        raise ImportDocumentError("JSON 文件嵌套层级过深。") from exc


def _read_json_rows(content: str, *, adapter: ImportAdapter | None):
    document = _read_json_document(content)
    if isinstance(document, dict):
        data = document.get("data") if adapter == "xianyu" else None
        if isinstance(data, dict) and "resultList" in data:
            document = data["resultList"]
            if not isinstance(document, list):
                raise ImportDocumentError("闲鱼本地搜索结果的 data.resultList 必须是数组。")
        else:
            document = [document]
    if not isinstance(document, list):
        raise ImportDocumentError("JSON 需提供一个账号对象或账号对象数组。")
    return ((number, row, None) for number, row in enumerate(document, start=1))


def _read_jsonl_rows(content: str):
    for number, line in enumerate(io.StringIO(content), start=1):
        if line.strip():
            yield number, _read_json_document(line, start_line=number), None


def _read_csv_rows(content: str) -> Iterator[tuple[int, dict | None, str | None]]:
    reader = csv.reader(io.StringIO(content, newline=""), strict=True)
    number = 1
    try:
        header = [name.strip() for name in next(reader, [])]
        if not header or len(header) != len(set(header)):
            raise ImportDocumentError("CSV 需要表头，且每个列名只能出现一次。")
        if not set(header) <= GameAccountPayload.model_fields.keys():
            raise ImportDocumentError("CSV 表头含未知字段，请使用账号字段名。")

        while True:
            number = reader.line_num + 1
            cells = next(reader, None)
            if cells is None:
                return
            if not cells:
                continue
            if len(cells) != len(header):
                yield number, None, "列数与表头不一致。"
                continue
            if not any(cell.strip() for cell in cells):
                continue
            row = {
                key: None if value.strip().casefold() in {"", "null"} else value
                for key, value in zip(header, cells)
            }
            if row.get("skins") is not None:
                try:
                    row["skins"] = _decode_json(row["skins"])
                except (ValueError, DecimalException, RecursionError):
                    yield number, None, "skins 列需要合法的 JSON 皮肤数组。"
                    continue
            yield number, row, None
    except csv.Error as exc:
        line = reader.line_num
        location = f"第 {line} 行"
        reason = str(exc)
        if reason == "unexpected end of data":
            # The strict reader reaches EOF before the quoted field closes.
            last_break = max(content.rfind("\r"), content.rfind("\n"))
            if last_break == len(content) - 1:
                line += 1
            location = f"第 {line} 行第 {len(content) - last_break} 列"
            reason = "记录在文件结尾仍未结束，可能缺少闭合引号"
        if line != number:
            location += f"（记录起始于第 {number} 行）"
        raise ImportDocumentError(f"CSV 文件解析错误，{location}。{reason}。") from exc


def _validation_message(exc: ValidationError) -> str:
    details = []
    for error in exc.errors(include_input=False, include_url=False):
        # Unknown keys can contain user-entered data. Keep them out of the error output.
        if error["type"] == "extra_forbidden":
            label = "账号含未定义字段"
        else:
            location = ".".join(map(str, error["loc"])) or "账号"
            minimum = error.get("ctx", {}).get("ge")
            if error["type"] == "greater_than_equal" and isinstance(minimum, int) and minimum == 0:
                label = f"{location} 不能小于 0"
            else:
                label = f"{location} {error['msg']}"
        details.append(label)
    return "；".join(details[:5])


def original_account_input(raw_content: bytes, method: InputMethod, row: int) -> str:
    """Read one saved source record, preserving numeric text and CSV quoting."""
    original = raw_content.decode("utf-8")
    content = original.removeprefix("\ufeff")
    if method == "manual":
        return original

    if method == "csv":
        stream = io.StringIO(content, newline="")
        reader = csv.reader(stream, strict=True)
        next(reader, None)
        header = original[:len(original) - len(content) + stream.tell()]
        while reader.line_num < row:
            start = stream.tell()
            line = reader.line_num + 1
            if next(reader, None) is None:
                break
            if line == row:
                return header + content[start:stream.tell()]
        raise ImportDocumentError("无法定位该观测的原始 CSV 记录。")

    decoder = json.JSONDecoder(parse_int=str, parse_float=str)
    start = _JSON_WHITESPACE.match(content).end()
    if content[start:start + 1] == "[":
        for number in range(1, row + 1):
            start = _JSON_WHITESPACE.match(content, start + 1).end()
            if content[start:start + 1] == "]":
                break
            _, end = decoder.raw_decode(content, start)
            if number == row:
                return content[start:end]
            start = _JSON_WHITESPACE.match(content, end).end()
            if content[start:start + 1] != ",":
                break
    else:
        _, end = decoder.raw_decode(content, start)
        if not content[end:].strip() and row == 1:
            return original
        if content[end:].strip():
            # Legacy JSONL inputs share the JSON storage method and use physical line numbers.
            for number, line in enumerate(io.StringIO(content), start=1):
                if number == row and line.strip():
                    return line
    raise ImportDocumentError("无法定位该观测的原始 JSON 记录。")


def merge_panzhi_extension_observation(previous: GameAccount, incoming: GameAccountPayload) -> GameAccountPayload:
    """Apply fresh list fields and use detail fields to supplement the listing."""
    values = previous.model_dump(include=set(GameAccountPayload.model_fields))
    updates = incoming.model_dump(exclude_none=True, exclude={"field_sources", "field_conflicts", "source"})
    if incoming.source == DETAIL_SOURCE:
        updates = {name: value for name, value in updates.items() if values[name] in (None, value)}
        if "skins" in updates and previous.skins is None and incoming.skins_complete is not None:
            updates["skins_complete"] = incoming.skins_complete
    if "published_at_text" in updates and incoming.published_at != updates.get("published_at", previous.published_at):
        updates.pop("published_at_text")
    if "skins_complete" in updates and incoming.skins != previous.skins and "skins" not in updates:
        updates.pop("skins_complete")

    sources = dict(previous.field_sources or {})
    incoming_sources = incoming.field_sources or {}
    incoming_conflicts = incoming.field_conflicts or {}
    conflicts = {**(previous.field_conflicts or {}), **incoming_conflicts}
    for name, value in updates.items():
        if name in conflicts:
            continue
        old_sources = sources.get(name, []) if value == values[name] else []
        combined = list(dict.fromkeys([*old_sources, *incoming_sources.get(name, [])]))
        if combined:
            sources[name] = combined
        else:
            sources.pop(name, None)
    for name in conflicts:
        if name in values:
            updates[name] = None
        if name in incoming_conflicts and name in incoming_sources:
            sources[name] = incoming_sources[name]

    merged = {**values, **updates}
    if merged["skins_complete"] is True and merged["skin_count"] is not None:
        if len(merged["skins"] or []) != merged["skin_count"]:
            merged["skins_complete"] = False
            sources.pop("skins_complete", None)
    return GameAccountPayload.model_validate({
        **merged, "source": incoming.source, "field_sources": sources or None, "field_conflicts": conflicts or None,
    })


def import_game_accounts(batch: AccountImportRequest) -> AccountImportResult:
    if batch.supported_platforms_only and batch.adapter == "xianyu":
        raise ImportDocumentError("当前账号管理支持盼之和螃蟹账号。")
    if batch.adapter in ("panzhi", "panzhi_extension", "crab") and batch.format != "json":
        platform_name = "螃蟹账号" if batch.adapter == "crab" else "盼之"
        raise ImportDocumentError(f"{platform_name}适配器仅接受 JSON 文件。")
    if batch.adapter == "xianyu" and batch.format == "csv":
        raise ImportDocumentError("闲鱼适配器仅接受 JSON 或 JSONL 文件。")
    if batch.format == "jsonl" and batch.adapter != "xianyu":
        raise ImportDocumentError("JSONL 导入仅支持闲鱼适配器。")
    try:
        raw_content = batch.content.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ImportDocumentError("导入文本需使用有效的 UTF-8 字符。") from exc
    if len(raw_content) > MAX_IMPORT_BYTES:
        raise ImportDocumentError("导入内容不能超过 2 MB。")

    content = batch.content.removeprefix("\ufeff")
    if batch.format == "csv":
        rows = _read_csv_rows(content)
    elif batch.format == "jsonl":
        rows = _read_jsonl_rows(content)
    else:
        rows = _read_json_rows(content, adapter=batch.adapter)
    normalize = _NORMALIZE_ACCOUNT[batch.adapter]
    valid_rows = []
    errors = []
    for index, (row_number, payload, error) in enumerate(rows, start=1):
        if index > MAX_IMPORT_ROWS:
            raise ImportDocumentError("一次最多导入 1000 行，请分批上传。")
        if error is None:
            try:
                account = normalize(payload)
                if batch.supported_platforms_only and account.platform not in MANAGED_ACCOUNT_PLATFORMS:
                    error = "请选择盼之或螃蟹账号作为商品平台。"
                else:
                    valid_rows.append((row_number, account))
            except ValidationError as exc:
                error = _validation_message(exc)
            except (PanzhiConversionError, XianyuConversionError, CrabConversionError) as exc:
                error = str(exc)
        if error is not None:
            errors.append(ImportRowError(row=row_number, message=error))

    method = "csv" if batch.format == "csv" else "json"
    count = save_imported_accounts(
        method, raw_content, valid_rows, on_saved=evaluate_saved_accounts,
        merge_existing=merge_panzhi_extension_observation if batch.adapter == "panzhi_extension" else None,
    )
    return AccountImportResult(imported=count, errors=errors)
