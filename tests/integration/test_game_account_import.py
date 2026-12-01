import csv
import json
from decimal import Decimal
from io import StringIO

import pytest

from src.domain.models.game_account import GameAccountPayload
from src.infrastructure.persistence.game_account_repository import (
    DuplicateAccountIdentity,
    archive_account,
    get_account,
    list_accounts,
    save_account,
)
from src.infrastructure.persistence.sqlite_connection import sqlite_connection
from src.services.game_account_import_service import (
    AccountImportRequest,
    ImportDocumentError,
    import_game_accounts,
)


@pytest.fixture
def account_db(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_DATABASE_FILE", str(tmp_path / "accounts.sqlite3"))


def test_csv_retains_raw_content_and_reports_the_starting_line_of_bad_rows(account_db):
    source = StringIO(newline="")
    source.write("\ufeff")
    writer = csv.writer(source)
    writer.writerow(["platform", "platform_item_id", "title", "price", "skins", "skins_complete"])
    writer.writerow(["盼之", "item-1", "商品\n标题", "0.00", "[]", "true"])
    writer.writerow(["盼之", "item-2", "坏清单", "10", "[{", "false"])
    writer.writerow(["盼之", "item-3", "零", "", "", "false"])
    content = source.getvalue()

    report = import_game_accounts(AccountImportRequest(format="csv", content=content))
    assert report.imported == 2
    assert [(item.row, item.message) for item in report.errors] == [
        (4, "skins 列需要合法的 JSON 皮肤数组。"),
    ]
    accounts, total = list_accounts(q="ITEM-1")
    assert total == 1
    account = accounts[0]
    assert account.platform == "panzhi"
    assert account.title == "商品\n标题"
    assert account.price == Decimal("0.00")
    assert account.skins == [] and account.skins_complete is True

    with sqlite_connection() as conn:
        row = conn.execute("SELECT raw_content FROM game_account_inputs").fetchone()
        assert row["raw_content"] == content.encode()
        input_rows = conn.execute(
            "SELECT input_row FROM game_account_observations ORDER BY id"
        ).fetchall()
        assert [row["input_row"] for row in input_rows] == [2, 5]


def test_edit_and_reimport_preserve_account_identity_and_original_inputs(account_db):
    raw = b'{"platform":"xianyu","platform_item_id":"one","price":"90.00"}'
    original = save_account(GameAccountPayload.model_validate_json(raw), raw)
    assert original.input_method == "manual"

    updated_raw = b'{"platform":"xianyu","platform_item_id":"one","price":"0.00"}'
    edited = save_account(
        GameAccountPayload.model_validate_json(updated_raw), updated_raw, account_id=original.id
    )
    assert edited.id == original.id and edited.observation_id != original.observation_id
    assert edited.price == 0

    other = save_account(
        GameAccountPayload(platform="pangxie", platform_item_id="one"), b"{}"
    )
    assert other.id != original.id
    with pytest.raises(DuplicateAccountIdentity):
        save_account(
            GameAccountPayload(platform="xianyu", platform_item_id="one"), b"{}",
            account_id=other.id,
        )
    assert get_account(other.id).platform == "pangxie"
    assert archive_account(original.id) is True
    assert get_account(original.id) is None

    imported = '{"platform":"闲鱼","platform_item_id":"one","price":123456789012345.67}'
    result = import_game_accounts(AccountImportRequest(format="json", content=imported))
    assert result.imported == 1
    current = get_account(original.id)
    assert current.input_method == "json" and current.price == Decimal("123456789012345.67")
    with sqlite_connection() as conn:
        rows = conn.execute(
            """
            SELECT raw_content FROM game_account_observations
            JOIN game_account_inputs ON game_account_inputs.id = game_account_observations.input_id
            WHERE account_id = ? ORDER BY game_account_observations.id
            """,
            (original.id,),
        )
        assert [row[0] for row in rows] == [raw, updated_raw, imported.encode()]


@pytest.mark.parametrize(
    ("content", "location", "reason"),
    [
        ('[\n  {"title":"valid"}\n  {"title":"missing comma"}\n]', "第 3 行第 3 列", "Expecting ',' delimiter"),
        ('[\n  {"title":"valid"},\n  {"title":"unterminated', "第 3 行第 12 列", "Unterminated string"),
    ],
)
def test_json_syntax_errors_report_parser_location_and_reject_the_document(account_db, content, location, reason):
    with pytest.raises(ImportDocumentError) as error:
        import_game_accounts(AccountImportRequest(format="json", content=content))
    assert "JSON 文件语法错误" in str(error.value)
    assert location in str(error.value)
    assert reason in str(error.value)
    assert list_accounts() == ([], 0)


@pytest.mark.parametrize(
    ("invalid_record", "location", "reason"),
    [
        ('"unclosed,4\n', "第 4 行第 1 列（记录起始于第 3 行）", "缺少闭合引号"),
        ('"unfinished\r\n文本,4', "第 4 行第 5 列（记录起始于第 3 行）", "缺少闭合引号"),
        ('"title"invalid,4\n', "第 3 行。", "',' expected after"),
    ],
)
def test_csv_syntax_errors_report_available_location_and_reject_the_document(
    account_db, invalid_record, location, reason
):
    content = f"title,hero_count\nknown,2\n{invalid_record}"
    with pytest.raises(ImportDocumentError) as error:
        import_game_accounts(AccountImportRequest(format="csv", content=content))
    assert "CSV 文件解析错误" in str(error.value)
    assert location in str(error.value)
    assert reason in str(error.value)
    assert list_accounts() == ([], 0)


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ('{"title":"first","title":"second"}', "字段重复"),
        ('{"price":NaN}', "数值必须是有限值"),
        ('{"price":1e999999999999999999999}', "无法解析的数值"),
    ],
)
def test_json_content_errors_report_specific_reasons(account_db, content, reason):
    with pytest.raises(ImportDocumentError, match=reason):
        import_game_accounts(AccountImportRequest(format="json", content=content))
    assert list_accounts() == ([], 0)


def test_json_import_keeps_valid_records_when_another_record_has_invalid_fields(account_db):
    result = import_game_accounts(AccountImportRequest(format="json", content=json.dumps([
        {"title": "Unknown", "hero_count": None},
        {"title": "Zero", "hero_count": 0},
        {"title": "Invalid boolean count", "hero_count": False},
    ])))
    assert result.imported == 2
    assert [error.row for error in result.errors] == [3]
    records, _ = list_accounts()
    assert {record.title: record.hero_count for record in records} == {"Unknown": None, "Zero": 0}
