from __future__ import annotations

import math
from datetime import timedelta
from typing import Any, Optional
from fastapi import APIRouter, Header, HTTPException
from pymongo.errors import DuplicateKeyError
from app.schemas.models import BudgetCreate, GoalCreate, GoalContribute, PlanCreate, CategoryCreate, CategoryUpdate
from app.schemas.models import DebtCreate, InvestmentCreate, AssetCreate, RecurringCreate
from app.repositories.repos import (
    BudgetRepository, GoalRepository, PlanRepository,
    DebtRepository, InvestmentRepository, AssetRepository,
    RecurringRepository, WalletRepository, TransactionRepository,
    CategoryRepository,
)
from app.services.auth_service import AuthService
from app.services.domain_services import DebtService, FxService
from app.api.transactions import run_in_txn
from app.utils.helpers import new_id, now_utc, advance_date, to_canonical_date

auth_service = AuthService()

# --- Budgets ---
budgets_router = APIRouter(prefix="/budgets")
budgets_repo = BudgetRepository()
tx_repo = TransactionRepository()


def _budget_window(period: Optional[str], now) -> tuple[str, str]:
    """Return the canonical [start, end) date window for a budget period.

    `period` is stored on the budget but was previously ignored: spend was
    always measured from the 1st of the calendar month, so a weekly budget
    reported a whole month of spending and a yearly budget only one month.
    """
    period = period if period in {"weekly", "monthly", "yearly"} else "monthly"
    if period == "weekly":
        start = (now - timedelta(days=now.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0,
        )
        end = start + timedelta(days=7)
    elif period == "yearly":
        start = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
        end = start.replace(year=start.year + 1)
    else:
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        # 32 days always lands in the next month, then snap back to its 1st.
        end = (start + timedelta(days=32)).replace(day=1)
    return start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")


@budgets_router.get("")
async def list_budgets(authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    home_ccy = u.get("currency", "USD")
    items = await budgets_repo.find_by_user(u["owner_id"])
    now = now_utc()

    # Budgets can mix periods, so each distinct period needs its own window.
    # In the common all-monthly case this is a single aggregation.
    periods = {b.get("period") or "monthly" for b in items}
    spent_by_period: dict[str, dict] = {}
    windows: dict[str, tuple[str, str]] = {}
    for period in periods:
        start, end = _budget_window(period, now)
        windows[period] = (start, end)
        pipeline = [
            {"$match": {
                "user_id": u["owner_id"],
                "type": "expense",
                # Aggregations bypass BaseRepository's soft-delete filter, so
                # deleted transactions must be excluded explicitly or the budget
                # "spent" total keeps counting money the user removed.
                "deleted_at": None,
                # Compare the date-prefix (YYYY-MM-DD) so both full-ISO and
                # date-only stored transaction dates are matched correctly.
                "$expr": {"$and": [
                    {"$gte": [{"$substr": ["$date", 0, 10]}, start]},
                    {"$lt": [{"$substr": ["$date", 0, 10]}, end]},
                ]},
            }},
            {"$group": {"_id": "$category", "total": {"$sum": {"$toDouble": "$amount"}}}},
        ]
        spent_by_period[period] = {
            r["_id"]: round(r["total"], 2) for r in await tx_repo.aggregate(pipeline)
        }

    for b in items:
        period = b.get("period") or "monthly"
        b["spent"] = spent_by_period.get(period, {}).get(b["category"], 0.0)
        start, end = windows.get(period, _budget_window(period, now))
        b["period_start"] = start
        b["period_end"] = end
    await FxService.convert_items(items, home_ccy, ["amount", "spent"])
    return {"success": True, "data": {"budgets": items}}


@budgets_router.post("")
async def create_budget(payload: BudgetCreate, authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    doc = {"id": new_id("bud"), "user_id": u["owner_id"], "currency": payload.currency or u.get("currency", "USD"),
           **payload.model_dump(exclude={"currency"}), "created_at": now_utc()}
    await budgets_repo.insert_one(doc)
    return {"success": True, "data": {"budget": {k: v for k, v in doc.items() if k != "_id"}}}


@budgets_router.patch("/{budget_id}")
async def update_budget(budget_id: str, body: dict[str, Any], authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    allowed_keys = {"category", "amount", "period", "icon", "color"}
    allowed = {k: v for k, v in body.items() if k in allowed_keys}
    if "amount" in allowed:
        try:
            amount = float(allowed["amount"])
        except (TypeError, ValueError):
            raise HTTPException(400, "amount must be a number")
        if not math.isfinite(amount) or amount <= 0:
            raise HTTPException(400, "amount must be greater than 0")
        allowed["amount"] = amount
    if "period" in allowed and allowed["period"] not in {"weekly", "monthly", "yearly"}:
        raise HTTPException(400, "Invalid period")
    if allowed:
        await budgets_repo.update_one({"id": budget_id, "user_id": u["owner_id"]}, {"$set": allowed})
    b = await budgets_repo.find_one({"id": budget_id, "user_id": u["owner_id"]})
    if not b:
        raise HTTPException(404, "Not found")
    return {"success": True, "data": {"budget": b}}


@budgets_router.delete("/{budget_id}")
async def delete_budget(budget_id: str, authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    await budgets_repo.delete_one({"id": budget_id, "user_id": u["owner_id"]})
    return {"success": True, "data": None}


# --- Goals ---
goals_router = APIRouter(prefix="/goals")
goals_repo = GoalRepository()


@goals_router.get("")
async def list_goals(authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    items = await goals_repo.find_by_user(u["owner_id"])
    await FxService.convert_items(items, u.get("currency", "USD"), ["saved_amount", "target_amount"])
    return {"success": True, "data": {"goals": items}}


@goals_router.post("")
async def create_goal(payload: GoalCreate, authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    doc = {"id": new_id("goal"), "user_id": u["owner_id"], "currency": payload.currency or u.get("currency", "USD"),
           **payload.model_dump(exclude={"currency"}), "created_at": now_utc()}
    await goals_repo.insert_one(doc)
    return {"success": True, "data": {"goal": {k: v for k, v in doc.items() if k != "_id"}}}


@goals_router.patch("/{goal_id}")
async def update_goal(goal_id: str, body: dict[str, Any], authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    allowed_keys = {"name", "target_amount", "saved_amount", "target_date", "icon", "color", "kind"}
    allowed = {k: v for k, v in body.items() if k in allowed_keys}
    for money_key in ("target_amount", "saved_amount"):
        if money_key in allowed:
            try:
                value = float(allowed[money_key])
            except (TypeError, ValueError):
                raise HTTPException(400, f"{money_key} must be a number")
            if not math.isfinite(value) or value < 0:
                raise HTTPException(400, f"{money_key} must be zero or greater")
            allowed[money_key] = value
    if allowed:
        await goals_repo.update_one({"id": goal_id, "user_id": u["owner_id"]}, {"$set": allowed})
    g = await goals_repo.find_one({"id": goal_id, "user_id": u["owner_id"]})
    if not g:
        raise HTTPException(404, "Not found")
    return {"success": True, "data": {"goal": g}}


@goals_router.post("/{goal_id}/contribute")
async def contribute_goal(
    goal_id: str,
    body: GoalContribute,
    authorization: Optional[str] = Header(None),
    x_client_mutation_id: Optional[str] = Header(None, alias="X-Client-Mutation-Id"),
):
    u = await auth_service.get_current_user(authorization)
    # A double-tapped "add contribution" used to credit the goal twice; $inc is
    # not naturally idempotent, so replay through the shared idempotency store.
    from app.api.transactions import _find_idempotency_result, _idempotency_fingerprint
    from app.database.mongo import get_database

    fingerprint = _idempotency_fingerprint(
        "POST /goals/contribute", goal_id, {"amount": body.amount},
    )
    db = await get_database()
    found, result = await _find_idempotency_result(db, u["owner_id"], x_client_mutation_id, fingerprint)
    if found:
        return {"success": True, "data": result}

    amount = float(body.amount)
    if not math.isfinite(amount) or amount <= 0:
        raise HTTPException(400, "amount must be greater than 0")

    async def txn(session):
        g = await goals_repo.find_one({"id": goal_id, "user_id": u["owner_id"]}, session)
        if not g:
            raise HTTPException(404, "Not found")
        await goals_repo.update_one(
            {"id": goal_id, "user_id": u["owner_id"]},
            {"$inc": {"saved_amount": amount}}, session=session,
        )
        updated = await goals_repo.find_one({"id": goal_id, "user_id": u["owner_id"]}, session)
        payload = {"goal": updated}
        if x_client_mutation_id:
            # The replay record commits in the SAME transaction as the $inc:
            # a concurrent retry with the same mutation id conflicts on the
            # unique index, aborts, and its $inc rolls back with it — the
            # previous check-then-inc-then-record order credited the goal
            # twice and masked it as success.
            await db.idempotency.insert_one({
                "user_id": u["owner_id"], "client_mutation_id": x_client_mutation_id,
                "operation": "POST /goals/contribute", "resource_type": "goal", "resource_id": goal_id,
                "fingerprint": fingerprint, "status": "completed", "result": payload, "created_at": now_utc(),
            }, session=session)
        return payload

    try:
        payload = await run_in_txn(txn)
    except DuplicateKeyError:
        found, result = await _find_idempotency_result(db, u["owner_id"], x_client_mutation_id, fingerprint)
        if found:
            return {"success": True, "data": result}
        raise
    return {"success": True, "data": payload}


@goals_router.delete("/{goal_id}")
async def delete_goal(goal_id: str, authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    await goals_repo.delete_one({"id": goal_id, "user_id": u["owner_id"]})
    return {"success": True, "data": None}


# --- Plans ---
plans_router = APIRouter(prefix="/plans")
plans_repo = PlanRepository()

_PLAN_TEMPLATES = {
    "wedding": ["Venue", "Catering", "Photography", "Attire", "Decoration", "Music", "Invitations", "Rings"],
    "house": ["Down Payment", "Mortgage Reserve", "Furniture", "Renovation", "Appliances", "Moving"],
    "car": ["Down Payment", "Insurance", "Registration", "Accessories", "Maintenance Fund"],
    "vacation": ["Flights", "Accommodation", "Food & Dining", "Activities", "Transport", "Shopping"],
}


@plans_router.get("")
async def list_plans(authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    home_ccy = u.get("currency", "USD")
    items = await plans_repo.find_by_user(u["owner_id"])
    for p in items:
        await FxService.convert_item(p, home_ccy, ["total_budget"])
        p_ccy = p.get("currency") or home_ccy
        for it in p.get("items", []):
            it["currency"] = p_ccy
            await FxService.convert_item(it, home_ccy, ["amount", "paid"])
    return {"success": True, "data": {"plans": items}}


@plans_router.post("")
async def create_plan(payload: PlanCreate, authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    items = [{"id": new_id("it"), "label": lbl, "amount": 0.0, "paid": 0.0, "done": False}
             for lbl in _PLAN_TEMPLATES.get(payload.kind, [])]
    doc = {"id": new_id("plan"), "user_id": u["owner_id"], "currency": payload.currency or u.get("currency", "USD"),
           **payload.model_dump(exclude={"currency"}), "items": items, "created_at": now_utc()}
    await plans_repo.insert_one(doc)
    return {"success": True, "data": {"plan": {k: v for k, v in doc.items() if k != "_id"}}}


@plans_router.patch("/{plan_id}")
async def update_plan(plan_id: str, body: dict[str, Any], authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    allowed = {k: v for k, v in body.items() if k in {"name", "total_budget", "target_date", "notes", "items"}}
    await plans_repo.update_one({"id": plan_id, "user_id": u["owner_id"]}, {"$set": allowed})
    p = await plans_repo.find_one({"id": plan_id, "user_id": u["owner_id"]})
    return {"success": True, "data": {"plan": p}}


@plans_router.delete("/{plan_id}")
async def delete_plan(plan_id: str, authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    await plans_repo.delete_one({"id": plan_id, "user_id": u["owner_id"]})
    return {"success": True, "data": None}


# --- Debts ---
debts_router = APIRouter(prefix="/debts")
debts_repo = DebtRepository()
wallets_repo = WalletRepository()


@debts_router.get("")
async def list_debts(authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    items = await debts_repo.find_by_user(u["owner_id"])
    await FxService.convert_items(items, u.get("currency", "USD"), ["remaining", "principal"])
    return {"success": True, "data": {"debts": items}}


@debts_router.post("")
async def create_debt(payload: DebtCreate, authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    doc = {"id": new_id("debt"), "user_id": u["owner_id"], "currency": payload.currency or u.get("currency", "USD"),
           **payload.model_dump(exclude={"currency"}), "created_at": now_utc()}
    await debts_repo.insert_one(doc)
    return {"success": True, "data": {"debt": {k: v for k, v in doc.items() if k != "_id"}}}


@debts_router.patch("/{debt_id}")
async def update_debt(debt_id: str, body: dict[str, Any], authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    allowed_keys = {"name", "principal", "remaining", "interest_rate", "monthly_payment", "due_day", "kind"}
    old = await debts_repo.find_one({"id": debt_id, "user_id": u["owner_id"]})
    allowed = {k: v for k, v in body.items() if k in allowed_keys}
    if allowed:
        await debts_repo.update_one({"id": debt_id, "user_id": u["owner_id"]}, {"$set": allowed})
    d = await debts_repo.find_one({"id": debt_id, "user_id": u["owner_id"]})
    if not d:
        raise HTTPException(404, "Not found")
    just_paid = old and float(old.get("remaining", 0)) > 0 and float(d.get("remaining", 0)) <= 0
    return {"success": True, "data": {"debt": d, "celebrate": just_paid}}


@debts_router.delete("/{debt_id}")
async def delete_debt(debt_id: str, authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    await debts_repo.delete_one({"id": debt_id, "user_id": u["owner_id"]})
    return {"success": True, "data": None}


@debts_router.get("/payoff-plan")
async def debts_payoff_plan(extra_monthly: float = 0.0, authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    home_ccy = u.get("currency", "USD")
    debts = await debts_repo.find_by_user(u["owner_id"])
    svc = DebtService()
    if not debts:
        return {"success": True, "data": {"avalanche": None, "snowball": None, "has_debts": False}}
    # Convert each debt into the user's home currency so the simulation's
    # interest/balance figures are all in the displayed currency.
    await FxService.convert_items(debts, home_ccy, ["remaining", "principal", "monthly_payment"])
    for d in debts:
        d["remaining"] = d.get("converted_remaining", d.get("remaining"))
        d["principal"] = d.get("converted_principal", d.get("principal"))
        d["monthly_payment"] = d.get("converted_monthly_payment", d.get("monthly_payment"))
    avalanche = svc.simulate_payoff(debts, "avalanche", extra_monthly)
    snowball = svc.simulate_payoff(debts, "snowball", extra_monthly)
    return {
        "success": True,
        "data": {
            "avalanche": avalanche,
            "snowball": snowball,
            "has_debts": True,
            "interest_saved_with_avalanche": round(snowball["total_interest"] - avalanche["total_interest"], 2),
        },
    }


# --- Investments ---
investments_router = APIRouter(prefix="/investments")
investments_repo = InvestmentRepository()


@investments_router.get("")
async def list_investments(authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    items = await investments_repo.find_by_user(u["owner_id"])
    # Bond and cash holdings are valued from these fields, so they need the
    # same home-currency conversion as quantity Ã— price holdings â€” otherwise
    # the portfolio total silently mixes currencies.
    await FxService.convert_items(
        items, u.get("currency", "USD"),
        ["avg_cost", "current_price", "face_value", "purchase_price", "current_value"],
    )
    return {"success": True, "data": {"investments": items}}


@investments_router.post("")
async def create_investment(payload: InvestmentCreate, authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    doc = {"id": new_id("inv"), "user_id": u["owner_id"], "currency": payload.currency or u.get("currency", "USD"),
           **payload.model_dump(exclude={"currency"}), "created_at": now_utc()}
    await investments_repo.insert_one(doc)
    return {"success": True, "data": {"investment": {k: v for k, v in doc.items() if k != "_id"}}}


@investments_router.patch("/{inv_id}")
async def update_investment(inv_id: str, body: dict[str, Any], authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    allowed_keys = {"name", "ticker", "kind", "quantity", "avg_cost", "current_price",
                    "face_value", "coupon_rate", "purchase_price", "current_value",
                    "broker", "purchase_date", "notes"}
    allowed = {k: v for k, v in body.items() if k in allowed_keys}
    if allowed:
        await investments_repo.update_one({"id": inv_id, "user_id": u["owner_id"]}, {"$set": allowed})
    inv = await investments_repo.find_one({"id": inv_id, "user_id": u["owner_id"]})
    if not inv:
        raise HTTPException(404, "Not found")
    return {"success": True, "data": {"investment": inv}}


@investments_router.delete("/{inv_id}")
async def delete_investment(inv_id: str, authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    await investments_repo.delete_one({"id": inv_id, "user_id": u["owner_id"]})
    return {"success": True, "data": None}


# --- Assets ---
assets_router = APIRouter(prefix="/assets")
assets_repo = AssetRepository()


@assets_router.get("")
async def list_assets(authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    items = await assets_repo.find_by_user(u["owner_id"])
    await FxService.convert_items(items, u.get("currency", "USD"), ["value"])
    return {"success": True, "data": {"assets": items}}


@assets_router.post("")
async def create_asset(payload: AssetCreate, authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    doc = {"id": new_id("as"), "user_id": u["owner_id"], "currency": payload.currency or u.get("currency", "USD"),
           **payload.model_dump(exclude={"currency"}), "created_at": now_utc()}
    await assets_repo.insert_one(doc)
    return {"success": True, "data": {"asset": {k: v for k, v in doc.items() if k != "_id"}}}


@assets_router.patch("/{asset_id}")
async def update_asset(asset_id: str, body: dict[str, Any], authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    allowed_keys = {"name", "value", "kind"}
    allowed = {k: v for k, v in body.items() if k in allowed_keys}
    if "value" in allowed:
        try:
            value = float(allowed["value"])
        except (TypeError, ValueError):
            raise HTTPException(400, "value must be a number")
        if not math.isfinite(value) or value < 0:
            raise HTTPException(400, "value must be zero or greater")
        allowed["value"] = value
    if allowed:
        await assets_repo.update_one({"id": asset_id, "user_id": u["owner_id"]}, {"$set": allowed})
    a = await assets_repo.find_one({"id": asset_id, "user_id": u["owner_id"]})
    if not a:
        raise HTTPException(404, "Not found")
    return {"success": True, "data": {"asset": a}}


@assets_router.delete("/{asset_id}")
async def delete_asset(asset_id: str, authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    await assets_repo.delete_one({"id": asset_id, "user_id": u["owner_id"]})
    return {"success": True, "data": None}


# --- Recurring ---
recurring_router = APIRouter(prefix="/recurring")
recurring_repo = RecurringRepository()


@recurring_router.get("")
async def list_recurring(authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    items = await recurring_repo.find_by_user(u["owner_id"])
    await FxService.convert_items(items, u.get("currency", "USD"), ["amount"])
    today = now_utc().date()
    for r in items:
        try:
            nd = now_utc().fromisoformat(r["next_date"].replace("Z", "+00:00")).date()
            r["days_until"] = (nd - today).days
        except Exception:
            r["days_until"] = None
    return {"success": True, "data": {"recurring": items}}


@recurring_router.post("")
async def create_recurring(payload: RecurringCreate, authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    doc = {"id": new_id("rec"), "user_id": u["owner_id"], "currency": payload.currency or u.get("currency", "USD"),
           **payload.model_dump(exclude={"currency"}), "created_at": now_utc()}
    await recurring_repo.insert_one(doc)
    return {"success": True, "data": {"recurring": {k: v for k, v in doc.items() if k != "_id"}}}


@recurring_router.patch("/{rec_id}")
async def update_recurring(rec_id: str, body: dict[str, Any], authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    allowed_keys = {"name", "amount", "type", "category", "wallet_id", "frequency", "next_date", "note", "active"}
    allowed = {k: v for k, v in body.items() if k in allowed_keys}
    if allowed:
        await recurring_repo.update_one({"id": rec_id, "user_id": u["owner_id"]}, {"$set": allowed})
    r = await recurring_repo.find_one({"id": rec_id, "user_id": u["owner_id"]})
    if not r:
        raise HTTPException(404, "Not found")
    return {"success": True, "data": {"recurring": r}}


@recurring_router.delete("/{rec_id}")
async def delete_recurring(rec_id: str, authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    await recurring_repo.delete_one({"id": rec_id, "user_id": u["owner_id"]})
    return {"success": True, "data": None}


class ScheduleChanged(Exception):
    """Raised when another racer already advanced the recurring schedule.

    Not retried: the occurrence is legitimately already handled; the caller
    should skip (catch-up) or surface a conflict (mark-paid).
    """


async def _apply_recurring_occurrence(u: dict, r: dict, occurrence_date: str, session) -> tuple[dict, str]:
    """Materialise one occurrence of a recurring item inside a session.

    The transaction date is the *scheduled* occurrence date, not today, so a
    catch-up of missed bills lands on the days they were due instead of
    bunching a month of charges onto the current day.

    The schedule slot is claimed FIRST (conditional on the next_date the
    caller read): the ledger row and balance only move when the claim wins.
    A stale reader (second device, retried request) loses the claim and
    posts nothing instead of double-debiting the wallet.

    Returns the created transaction document and the advanced next_date.
    """
    next_date = advance_date(r["next_date"], r["frequency"])
    claimed = await recurring_repo.claim_next_date(
        u["owner_id"], r["id"], r["next_date"], next_date, session=session,
    )
    if not claimed:
        raise ScheduleChanged()
    tx_doc = {
        "id": new_id("tx"), "user_id": u["owner_id"], "wallet_id": r["wallet_id"],
        "to_wallet_id": None, "type": r["type"], "amount": r["amount"], "category": r["category"],
        # Canonical YYYY-MM-DD — full-ISO dates here were the original source of
        # the mixed-format ordering bug (migrated 2026-08-22); never regress it.
        "note": r.get("note") or f"{r['name']} (recurring)",
        "date": to_canonical_date(occurrence_date),
        "created_at": now_utc(),
    }
    delta = r["amount"] if r["type"] == "income" else -r["amount"]
    await tx_repo.insert_one(tx_doc, session)
    await wallets_repo.adjust_balance(r["wallet_id"], u["owner_id"], delta, session)
    return tx_doc, next_date


@recurring_router.post("/{rec_id}/mark-paid")
async def mark_recurring_paid(
    rec_id: str,
    authorization: Optional[str] = Header(None),
    x_client_mutation_id: Optional[str] = Header(None, alias="X-Client-Mutation-Id"),
):
    u = await auth_service.get_current_user(authorization)
    # Each call logs one transaction and debits a wallet, so a retried request
    # (or a double tap) used to charge twice. Replay is now idempotent.
    from app.api.transactions import _find_idempotency_result, _idempotency_fingerprint
    from app.database.mongo import get_database

    fingerprint = _idempotency_fingerprint("POST /recurring/mark-paid", rec_id, {})
    db = await get_database()
    found, result = await _find_idempotency_result(db, u["owner_id"], x_client_mutation_id, fingerprint)
    if found:
        return {"success": True, "data": result}

    r = await recurring_repo.find_one({"id": rec_id, "user_id": u["owner_id"]})
    if not r:
        raise HTTPException(404, "Not found")
    if r.get("active") is False:
        raise HTTPException(400, "Recurring item is paused")
    wallet = await wallets_repo.find_one({"id": r["wallet_id"], "user_id": u["owner_id"]})
    if not wallet:
        raise HTTPException(400, "Wallet not found")

    async def txn(session):
        # Atomic: schedule claim + transaction + balance + replay record
        # commit together, or nothing. The conditional claim makes a racing
        # catch-up (or a second mark-paid tap on another device) lose
        # instead of double-charging the wallet.
        tx_doc, next_date = await _apply_recurring_occurrence(
            u, r, now_utc().isoformat(), session,
        )
        if x_client_mutation_id:
            # The replay record must commit with the money so a retry can
            # never observe a charged wallet without a replayable receipt.
            await db.idempotency.insert_one({
                "user_id": u["owner_id"], "client_mutation_id": x_client_mutation_id,
                "operation": "POST /recurring/mark-paid", "resource_type": "recurring", "resource_id": rec_id,
                "fingerprint": fingerprint, "status": "completed",
                "result": {"recurring": {k: v for k, v in r.items() if k != "_id"},
                           "transaction": {k: v for k, v in tx_doc.items() if k != "_id"}},
                "created_at": now_utc(),
            }, session=session)
        return tx_doc

    try:
        # run_in_txn retries transient aborts instead of surfacing them as
        # opaque 500s under contention.
        tx_doc = await run_in_txn(txn)
    except ScheduleChanged:
        raise HTTPException(409, "This occurrence was already posted — refresh and retry")
    updated = await recurring_repo.find_one({"id": rec_id, "user_id": u["owner_id"]})
    return {"success": True, "data": {"recurring": updated, "transaction": tx_doc}}


@recurring_router.post("/catch-up")
async def catch_up_recurring(
    authorization: Optional[str] = Header(None),
    max_per_item: int = 12,
):
    """Post every recurring item that is due today or overdue.

    This is what makes the app self-running: without it a bill is only logged
    when the user remembers to tap "mark as paid".

    Safety properties:
    - Idempotent by construction. Each occurrence advances `next_date` inside
      the same transaction that inserts the ledger row, so a re-run (or a
      retried HTTP call) sees nothing due and posts nothing.
    - Bounded. `max_per_item` caps backfill so a stale item created years ago
      cannot suddenly drain the wallet. The cap is clamped below.
    - Paused items and items whose wallet has vanished are skipped, not failed.
    """
    from app.database.mongo import get_database

    u = await auth_service.get_current_user(authorization)
    max_per_item = max(1, min(max_per_item, 60))
    today = to_canonical_date(now_utc().isoformat())
    items = await recurring_repo.find_by_user(u["owner_id"])
    db = await get_database()

    posted: list[dict] = []
    skipped: list[dict] = []

    for original in items:
        if original.get("active") is False:
            continue
        r = original
        scheduled = to_canonical_date(r.get("next_date") or "")
        if not scheduled or scheduled > today:
            continue
        wallet = await wallets_repo.find_one({"id": r["wallet_id"], "user_id": u["owner_id"]})
        if not wallet:
            skipped.append({"id": r["id"], "reason": "wallet_not_found"})
            continue

        posted_for_item = 0
        while scheduled and scheduled <= today and posted_for_item < max_per_item:
            async def txn(session, item=r, occ=scheduled):
                return await _apply_recurring_occurrence(u, item, occ, session)

            try:
                # run_in_txn retries transient aborts; the conditional
                # schedule claim inside makes concurrent catch-ups post each
                # occurrence exactly once.
                tx_doc, next_date = await run_in_txn(txn)
            except ScheduleChanged:
                # Another device or request already posted this occurrence.
                skipped.append({"id": r["id"], "reason": "already_posted"})
                break
            except HTTPException:
                raise
            except Exception as cause:  # pragma: no cover - defensive
                skipped.append({"id": r["id"], "reason": f"post_failed: {cause}"})
                break
            posted.append(tx_doc)
            posted_for_item += 1
            r = {**r, "next_date": next_date}
            scheduled = to_canonical_date(next_date)

    return {"success": True, "data": {"posted": posted, "count": len(posted), "skipped": skipped}}


# --- Custom Categories ---
categories_router = APIRouter(prefix="/categories")
categories_repo = CategoryRepository()


@categories_router.get("")
async def list_categories(authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    items = await categories_repo.find_by_user(u["owner_id"])
    return {"success": True, "data": {"categories": items}}


@categories_router.post("")
async def create_category(payload: CategoryCreate, authorization: Optional[str] = Header(None)):
    u = await auth_service.get_current_user(authorization)
    label = payload.label.strip()
    if not label:
        raise HTTPException(400, "Category label is required")
    existing = await categories_repo.find_one({"user_id": u["owner_id"], "label": label, "type": payload.type})
    if existing:
        raise HTTPException(400, "Category already exists")
    doc = {"id": new_id("cat"), "user_id": u["owner_id"], **payload.model_dump(exclude={"label"}), "label": label, "created_at": now_utc()}
    await categories_repo.insert_one(doc)
    return {"success": True, "data": {"category": {k: v for k, v in doc.items() if k != "_id"}}}


@categories_router.patch("/{category_id}")
async def update_category(
    category_id: str,
    payload: CategoryUpdate,
    authorization: Optional[str] = Header(None),
):
    u = await auth_service.get_current_user(authorization)
    cat = await categories_repo.find_one({"id": category_id, "user_id": u["owner_id"]})
    if not cat:
        raise HTTPException(404, "Not found")

    new_label = (payload.label or cat["label"]).strip()
    if not new_label:
        raise HTTPException(400, "Category label is required")
    new_type = payload.type or cat.get("type", "expense")

    # Same duplicate check create_category performs (per user+type).
    if new_label != cat["label"] or new_type != cat.get("type"):
        dup = await categories_repo.find_one({"user_id": u["owner_id"], "label": new_label, "type": new_type})
        if dup and dup["id"] != category_id:
            raise HTTPException(400, "Category already exists")

    allowed = {}
    if payload.label is not None:
        allowed["label"] = new_label
    if payload.type is not None:
        allowed["type"] = new_type
    if payload.color is not None:
        allowed["color"] = payload.color
    if payload.icon is not None:
        allowed["icon"] = payload.icon

    if not allowed:
        return {"success": True, "data": {"category": cat}}

    # The bulk transaction relabel and the category rename must commit
    # together: a failure between them leaves transactions pointing at a
    # label no category carries (or the reverse) — an inconsistency that
    # survives every later read.
    async def txn(session):
        if "label" in allowed and allowed["label"] != cat["label"]:
            await tx_repo.update_category_for_user(
                u["owner_id"], cat["label"], allowed["label"], session=session
            )
        await categories_repo.update_one(
            {"id": category_id, "user_id": u["owner_id"]}, {"$set": allowed}, session=session
        )

    await run_in_txn(txn)
    updated = await categories_repo.find_one({"id": category_id, "user_id": u["owner_id"]})
    return {"success": True, "data": {"category": updated}}


@categories_router.delete("/{category_id}")
async def delete_category(
    category_id: str,
    reassign_to: Optional[str] = None,
    authorization: Optional[str] = Header(None),
):
    """Delete a category.

    - If no transaction references the category, it is deleted immediately.
    - If transactions reference it and `reassign_to` names another category of
      the same user, those transactions are bulk-reassigned first, then the
      category is deleted.
    - If transactions reference it and no `reassign_to` is given, return
      409 Conflict with the usage count â€” never silently drop transaction data.
    """
    u = await auth_service.get_current_user(authorization)
    cat = await categories_repo.find_one({"id": category_id, "user_id": u["owner_id"]})
    if not cat:
        raise HTTPException(404, "Not found")

    async def txn(session):
        usage = await tx_repo.count_by_category(u["owner_id"], cat["label"], session=session)

        if usage > 0:
            if not reassign_to:
                raise HTTPException(409, detail={"message": "in_use", "count": usage})
            target = await categories_repo.find_one({
                "id": reassign_to, "user_id": u["owner_id"],
            }, session=session)
            if not target:
                raise HTTPException(400, "Reassign target category not found")
            if target["id"] == category_id:
                raise HTTPException(400, "Reassign target must be a different category")
            await tx_repo.update_category_for_user(u["owner_id"], cat["label"], target["label"], session=session)

        await categories_repo.delete_one({"id": category_id, "user_id": u["owner_id"]}, session=session)

    # Reassign + delete commit together: a partial application would leave
    # transactions reassigned while the category survives, or vice versa.
    # The usage count is read inside the txn so the 409 decision matches
    # the rows the delete actually sees.
    await run_in_txn(txn)
    return {"success": True, "data": None}