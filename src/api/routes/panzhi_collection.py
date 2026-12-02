"""Control the Panzhi listing collector."""
from fastapi import APIRouter, HTTPException

from src.services import panzhi_collection as collector

router = APIRouter(prefix="/api/collectors/panzhi", tags=["panzhi"])


@router.get("")
def get_status():
    return collector.status()


@router.put("")
def save_settings(settings: collector.CollectionSettings):
    try:
        return collector.configure(settings)
    except collector.CollectionBusy:
        raise HTTPException(status_code=409, detail="请暂停当前采集后再切换盼之访问模式") from None


@router.post("/pause")
def pause_inventory():
    return collector.pause_full()


@router.post("/run", status_code=202)
def run_now(login: bool = False, recent: bool = False):
    try:
        start = collector.start_recent if recent else collector.start_full
        return start(login=login)
    except collector.CollectionBusy:
        raise HTTPException(status_code=409, detail="盼之采集已在运行") from None
