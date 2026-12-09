"""Run both load scenarios with references from the actual hull family."""
from datetime import date

from psycopg.errors import UniqueViolation

from core.errors import DomainError
from core.jobs import enqueue
from domain import kernel_pressure, seat_inventory, static_maps

# Fittings in these phases still belong to the re-test queue; signed loans never move.
RETEST_PHASES = ("setup", "queued", "assessed")


def queue(conn, row):
    if {trial["load_state"] for trial in static_maps.tests(conn,row["code"])} != {"empty","loaded"}:
        raise DomainError(409,"A fitting requires separate empty and occupied recorded maps")
    conn.execute("UPDATE seat_fittings SET phase='queued' WHERE code=%s",(row["code"],))
    return _enqueue_once(conn, row["code"])


def _enqueue_once(conn, code):
    """Enqueue a reconstruction job unless an identical queued job already exists.

    The partial unique index on jobs makes this concurrency safe; catching the
    conflict means repeated retries and late calibration batches never duplicate
    queue entries or result rows.
    """
    try:
        # Nested transaction creates a savepoint so a unique conflict does not
        # abort the surrounding batch transaction.
        with conn.transaction():
            return enqueue(conn,"reconstruct_seat_pressure",{"code":code})
    except UniqueViolation:
        existing = conn.execute(
            "SELECT id, kind, status FROM jobs "
            "WHERE kind='reconstruct_seat_pressure' AND status='queued' "
            "AND payload->>'code'=%s ORDER BY id LIMIT 1",
            (code,),
        ).fetchone()
        if existing is None:
            raise
        return existing


def batch_requeue(conn, day=None):
    """Re-issue every fitting of one day as queued scoring cases from the intake.

    Already signed loans (loaned/returned) keep their original verdict and are only
    reported as skipped; late records never open a second loan. Re-queueing is
    idempotent, so calling it again for split-arriving calibration batches or after a
    failed retry never creates duplicate jobs.
    """
    day = day or date.today()
    queued, skipped = [], []
    rows = conn.execute(
        "SELECT code, phase FROM seat_fittings WHERE created_at::date=%s ORDER BY code",
        (day,),
    ).fetchall()
    for row in rows:
        code = row["code"]
        if row["phase"] not in RETEST_PHASES:
            skipped.append({"code": code, "phase": row["phase"],
                            "reason": "signed loan keeps its original verdict"})
            continue
        evidence = static_maps.tests(conn, code)
        if {trial["load_state"] for trial in evidence} != {"empty", "loaded"}:
            skipped.append({"code": code, "phase": row["phase"],
                            "reason": "both empty and loaded maps are required"})
            continue
        conn.execute("UPDATE seat_fittings SET phase='queued' WHERE code=%s", (code,))
        queued.append(_enqueue_once(conn, code))
    return {"day": day.isoformat(), "total": len(rows),
            "queued": queued, "skipped": skipped}


def estimate(conn, code):
    fitting=seat_inventory.load(conn,code,lock=True)
    if fitting["phase"] not in RETEST_PHASES:
        # A signed loan is frozen: a late job must not overwrite its verdict or results.
        raise DomainError(409,"Signed fitting records cannot be re-assessed")
    style=conn.execute("SELECT profile FROM rental_hulls WHERE code=%s",(fitting["hull"],)).fetchone()["profile"]
    for actual in static_maps.tests(conn,code):
        name=actual["load_state"]
        rows=conn.execute(
            "SELECT ref,meter_points FROM pressure_references WHERE profile=%s AND load_state=%s",
            (style,name),
        ).fetchall()
        history=kernel_pressure.select_references(rows)
        projected=kernel_pressure.reconstruct(history,actual["meter_points"])
        # Upsert keeps one verdict per fitting/state: retries overwrite the stale
        # assessment instead of inserting a duplicate pressure_fits row.
        conn.execute(
            "INSERT INTO pressure_fits(fitting,load_state,reconstructed,kernel_axes,relative_residual,"
            "maximum_residual,training_digest) VALUES (%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (fitting,load_state) DO UPDATE SET reconstructed=EXCLUDED.reconstructed,"
            "kernel_axes=EXCLUDED.kernel_axes,relative_residual=EXCLUDED.relative_residual,"
            "maximum_residual=EXCLUDED.maximum_residual,training_digest=EXCLUDED.training_digest",
            (code,name,*projected),
        )
    conn.execute("UPDATE seat_fittings SET phase='assessed' WHERE code=%s",(code,))
    return {"states":scores(conn,code)}


def scores(conn, code):
    return conn.execute("SELECT * FROM pressure_fits WHERE fitting=%s ORDER BY load_state",(code,)).fetchall()
