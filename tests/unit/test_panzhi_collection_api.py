from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from src.api.routes import panzhi_collection


@pytest.mark.parametrize("recent", [False, True])
@pytest.mark.parametrize("login", [False, True])
def test_run_dispatches_to_requested_collection(monkeypatch, recent, login):
    start_full = Mock(return_value={"scope": "full"})
    start_recent = Mock(return_value={"scope": "recent"})
    monkeypatch.setattr(panzhi_collection.collector, "start_full", start_full)
    monkeypatch.setattr(panzhi_collection.collector, "start_recent", start_recent)

    assert panzhi_collection.run_now(login=login, recent=recent) == {"scope": "recent" if recent else "full"}
    selected, other = (start_recent, start_full) if recent else (start_full, start_recent)
    selected.assert_called_once_with(login=login)
    other.assert_not_called()


def test_run_reports_a_busy_recent_collection(monkeypatch):
    monkeypatch.setattr(panzhi_collection.collector, "start_recent", Mock(side_effect=panzhi_collection.collector.CollectionBusy))

    with pytest.raises(HTTPException) as error:
        panzhi_collection.run_now(recent=True)

    assert error.value.status_code == 409
