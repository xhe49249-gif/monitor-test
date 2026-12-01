"""Control the public Panzhi listing collector."""
from fastapi import APIRouter, HTTPException

from src.services import panzhi_collection as collector

router = APIRouter(prefix="/api/collectors/panzhi", tags=["panzhi"])


@router.get("")
def get_status():
    return collector.status()


@router.put("")
def save_settings(settings: collector.CollectionSettings):
    return collector.configure(settings)


@router.post("/pause")
def pause_inventory():
    return collector.pause_full()


@router.post("/run", status_code=202)
def run_now(login: bool = False):
    try:
        return collector.start_full(login=login)
    except collector.CollectionBusy:
        raise HTTPException(status_code=409, detail="盼之采集已在运行") from None
