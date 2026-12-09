"""Static fitting intake, review and physical loan custody."""
from datetime import date

from fastapi import APIRouter, Depends
from core.access import allow
from core.db import transaction
from core.errors import DomainError
from domain import pad_checkout, pressure_review, seat_inventory as inv, static_maps

router=APIRouter(tags=["Boat seat pad static fittings"])


@router.post("/hulls",status_code=201)
def hull(data:inv.HullInput,_user=Depends(allow("admin"))):
    with transaction() as conn:
        return inv.add_hull(conn,data)


@router.post("/pads",status_code=201)
def pad(data:inv.PadInput,_user=Depends(allow("admin"))):
    with transaction() as conn:
        return inv.add_pad(conn,data)


@router.get("/inventory")
def inventory(_user=Depends(allow())):
    with transaction() as conn:
        return {"hulls":conn.execute("SELECT * FROM rental_hulls ORDER BY code").fetchall(),
                "pads":conn.execute("SELECT * FROM seat_pads ORDER BY code").fetchall()}


@router.post("/references",status_code=201)
def reference(data:static_maps.ReferenceInput,_user=Depends(allow("admin"))):
    with transaction() as conn:
        return static_maps.reference(conn,data)


@router.post("/fittings",status_code=201)
def setup(data:inv.FitInput,_user=Depends(allow("operator","admin"))):
    with transaction() as conn:
        return inv.open_fit(conn,data)


@router.post("/fittings/requeue")
def requeue_batch(day: date | None = None, user=Depends(allow("operator","admin"))):
    """Re-issue the day's fitting queue; old and backfilled maps score together."""
    with transaction() as conn:
        return pressure_review.batch_requeue(conn,day)


@router.get("/fittings/{code}")
def fitting(code:inv.Code,_user=Depends(allow())):
    with transaction() as conn:
        row=inv.load(conn,code)
        ledger=conn.execute("SELECT * FROM pad_loans WHERE fitting=%s",(code,)).fetchone()
        return {"fitting":row,"maps":static_maps.tests(conn,code),"projection":pressure_review.scores(conn,code),
                "loan":ledger}


@router.post("/fittings/{code}/maps",status_code=201)
def add_map(code:inv.Code,data:static_maps.TrialInput,user=Depends(allow("operator"))):
    with transaction() as conn:
        row=inv.load(conn,code,lock=True)
        if row["phase"] not in pressure_review.RETEST_PHASES:
            raise DomainError(409,"Signed fitting records cannot accept new bench maps")
        return static_maps.add(conn,row,data,user["username"])


@router.post("/fittings/{code}/estimate",status_code=202)
def estimate(code:inv.Code,user=Depends(allow("operator","admin"))):
    with transaction() as conn:
        row=inv.load(conn,code,lock=True)
        if row["phase"] not in pressure_review.RETEST_PHASES:
            raise DomainError(409,f"Static fitting must be one of {', '.join(pressure_review.RETEST_PHASES)}")
        return pressure_review.queue(conn,row)


@router.post("/fittings/{code}/loan",status_code=201)
def loan(code:inv.Code,data:pad_checkout.LoanInput,user=Depends(allow("admin"))):
    with transaction() as conn:
        return pad_checkout.signature(conn,inv.load(conn,code,lock=True,phase="assessed"),data,user["username"])


@router.post("/fittings/{code}/return")
def return_pad(code:inv.Code,data:pad_checkout.ReturnInput,user=Depends(allow("operator","admin"))):
    with transaction() as conn:
        return pad_checkout.reclaim(conn,inv.load(conn,code,lock=True,phase="loaned"),data,user["username"])
