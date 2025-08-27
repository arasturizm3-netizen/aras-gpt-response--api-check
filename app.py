# -*- coding: utf-8 -*-
import os
import datetime as dt
from typing import Optional, List, Dict, Any

from fastapi import FastAPI, Query
from pydantic import BaseModel, Field
from dotenv import load_dotenv

from obus_core import (
    load_env, ensure_session, post_with_session, ztime
)

app = FastAPI(title="OBUS Bridge API", version="1.1.0")

@app.on_event("startup")
def _startup():
    load_dotenv()


# ------------ MODELLER ------------
class TicketRange(BaseModel):
    start: str  # YYYY-MM-DD
    end: str    # YYYY-MM-DD
    creation_time: int = 1  # 1: order creation time, 0: sale time


# Alias model: startDate / endDate adlarıyla gelen istekleri de destekleyelim
class SalesRefundsBody(BaseModel):
    startDate: str        # YYYY-MM-DD
    endDate: str          # YYYY-MM-DD
    creation_time: Optional[int] = 1  # 1: order creation time, 0: sale time


class SalesRefundsByUsersBody(BaseModel):
    startDate: str = Field(..., description="YYYY-MM-DD")
    endDate: str = Field(..., description="YYYY-MM-DD")
    creation_time: Optional[int] = Field(1, description="1: order creation time, 0: sale time")
    userIds: List[int] = Field(..., description="Kullanıcı ID listesi (ör. [330, 481, 512])")
    branchId: Optional[int] = Field(None, description="Şube ID (boşsa .env/BRANCH_ID kullanılır)")


# ------------ YARDIMCI: basit özetleyici ------------
def _summarize_obus_items(raw_response: Dict[str, Any]) -> Dict[str, Any]:
    """
    OBUS 'journey-ticket-list' ham yanıtından kaba bir satış/iade özeti çıkarır.
    Şema partnerden partnere değişebildiği için alanları 'tahmine dayalı' tarar.

    Beklenen örnek alanlar: amount, total-price, price
    İade tespiti için: is-refund, refund, action in ["refund","cancel"], type in ["Refund","Sale"] vb.
    Bulamazsa 'summary' None döner ve ham veri aynen bırakılır.
    """
    summary = {"totalSales": 0.0, "totalRefunds": 0.0, "netRevenue": 0.0}
    data = (raw_response or {}).get("response", {}).get("data")

    if not isinstance(data, list):
        return {"summary": None, "items": data}

    def _as_float(x):
        try:
            return float(x)
        except Exception:
            return 0.0

    any_flag = False
    for item in data:
        # tutar alanı denemeleri
        amount = (
            item.get("amount")
            or item.get("total-amount")
            or item.get("total-price")
            or item.get("price")
            or item.get("fare")
            or 0
        )
        val = _as_float(amount)

        # iade mi? çeşitli ipuçları:
        is_refund = False
        if isinstance(item.get("is-refund"), bool):
            is_refund = item["is-refund"]
        elif str(item.get("is-refund")).lower() in ("1", "true"):
            is_refund = True
        elif str(item.get("refund")).lower() in ("1", "true"):
            is_refund = True
        elif str(item.get("action", "")).lower() in ("refund", "cancel", "iade", "iptal"):
            is_refund = True
        elif str(item.get("type", "")).lower() in ("refund", "iade"):
            is_refund = True

        if val != 0:
            any_flag = True
            if is_refund:
                summary["totalRefunds"] += abs(val)
            else:
                summary["totalSales"] += abs(val)

    if any_flag:
        summary["netRevenue"] = summary["totalSales"] - summary["totalRefunds"]
        return {"summary": summary, "items": data}
    else:
        return {"summary": None, "items": data}


# ------------ KÖK & HEALTH ------------
@app.get("/", include_in_schema=False)
def root_info():
    return {
        "ok": True,
        "message": "OBUS Bridge API aktif",
        "version": "1.1.0",
        "endpoints": [
            "/getsession",
            "/stations",
            "/journey-ticket-list",
            "/getSalesAndRefunds",
            "/getSalesAndRefundsByUsers",
            "/healthz"
        ]
    }

@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"ok": True, "service": "obus-bridge", "status": "up"}


# ------------ ÇEKİRDEK UÇLAR ------------
@app.post("/getsession")
def getsession():
    cfg = load_env()
    sess = ensure_session(cfg)
    return {"ok": True, "session": {"session-id": sess["session-id"], "device-id": sess["device-id"]}}


@app.get("/stations")
def stations(country_id: int = Query(1, ge=1)):
    cfg = load_env()
    status, j = post_with_session(
        cfg,
        "/web/getstations",
        {"country-id": int(country_id)},
        token=None,
        retry_alt_auth=True
    )
    return {"status": status, "response": j}


@app.post("/journey-ticket-list")
def journey_ticket_list(body: TicketRange):
    cfg = load_env()
    d0 = dt.date.fromisoformat(body.start)
    d1 = dt.date.fromisoformat(body.end)
    data_obj = {
        "start-date": ztime(d0, True),
        "end-date":   ztime(d1, False),
        "is-order-creation-time": 1 if int(body.creation_time) == 1 else 0
    }

    # .env'de varsa branch/user otomatik (obus_core.post_with_session zaten session/headers'ı hallediyor)
    status, j = post_with_session(
        cfg,
        "/web/getjourneyticketlist",
        data_obj,
        token=cfg["TOKEN"],
        retry_alt_auth=True
    )
    # Basit özet ekleyelim (fail-safe)
    agg = _summarize_obus_items({"response": j})
    return {"status": status, "response": j, "summary": agg.get("summary")}


# ------------ ALIAS: /getSalesAndRefunds ------------
@app.post("/getSalesAndRefunds")
def get_sales_and_refunds(body: SalesRefundsBody):
    """
    Alias endpoint — /journey-ticket-list ile aynı işi yapar.
    startDate/endDate alır; istek içerde start/end'e dönüştürülür.
    """
    cfg = load_env()
    s = body.startDate
    e = body.endDate
    ct = int(body.creation_time or 1)

    d0 = dt.date.fromisoformat(s)
    d1 = dt.date.fromisoformat(e)
    data_obj = {
        "start-date": ztime(d0, True),
        "end-date":   ztime(d1, False),
        "is-order-creation-time": 1 if ct == 1 else 0
    }
    status, j = post_with_session(
        cfg,
        "/web/getjourneyticketlist",
        data_obj,
        token=cfg["TOKEN"],
        retry_alt_auth=True
    )
    agg = _summarize_obus_items({"response": j})
    return {"status": status, "response": j, "summary": agg.get("summary")}


# ------------ YENİ: /getSalesAndRefundsByUsers ------------
@app.post("/getSalesAndRefundsByUsers")
def get_sales_and_refunds_by_users(payload: SalesRefundsByUsersBody):
    """
    Verilen kullanıcı ID listesi için, aynı tarih aralığında tek tek sorgu yapar.
    Her kullanıcıya özel OBUS yanıtını ham olarak döndürür ve mümkünse basit bir özet üretir.
    """
    cfg = load_env()

    # tarih hazırlığı
    d0 = dt.date.fromisoformat(payload.startDate)
    d1 = dt.date.fromisoformat(payload.endDate)

    # şube: body > env
    branch_id = payload.branchId if payload.branchId is not None else (int(os.getenv("BRANCH_ID")) if os.getenv("BRANCH_ID") else None)
    ct = int(payload.creation_time or 1)

    results = []
    for uid in payload.userIds:
        data_obj = {
            "start-date": ztime(d0, True),
            "end-date":   ztime(d1, False),
            "is-order-creation-time": 1 if ct == 1 else 0,
            "user-id": int(uid)
        }
        if branch_id is not None:
            data_obj["branch-id"] = int(branch_id)

        status, j = post_with_session(
            cfg,
            "/web/getjourneyticketlist",
            data_obj,
            token=cfg["TOKEN"],
            retry_alt_auth=True
        )
        agg = _summarize_obus_items({"response": j})
        results.append({
            "userId": uid,
            "status": status,
            "summary": agg.get("summary"),
            "response": j
        })

    # basit toplu özet (varsa)
    team_summary = None
    s_total = r_total = 0.0
    any_sum = False
    for r in results:
        if r.get("summary"):
            any_sum = True
            s_total += float(r["summary"].get("totalSales", 0.0))
            r_total += float(r["summary"].get("totalRefunds", 0.0))
    if any_sum:
        team_summary = {
            "totalSales": round(s_total, 2),
            "totalRefunds": round(r_total, 2),
            "netRevenue": round(s_total - r_total, 2)
        }

    return {
        "ok": True,
        "range": {"startDate": payload.startDate, "endDate": payload.endDate, "creation_time": ct, "branchId": branch_id},
        "results": results,
        "teamSummary": team_summary
    }
