"""Phase 1 product-integrity regression tests.

Pins the corrected semantics for: account deletion scope safety (C1/C4),
split-group reconstruction + reversal (C2/M5/M7), reports tenancy scope (C3),
wallet PATCH typing (H4), transaction PATCH type validation (H5), stale
destination cleanup (F1.1), and fail-closed tenancy resolution (H6).
"""
import asyncio
import sys
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

sys.path.insert(0, "D:/Wallume/backend")

from app.api import transactions as tx_api
from app.api import wallets as wallet_api
from app.api import reports as report_api
from app.schemas.models import WalletUpdate
from app.services.auth_service import AuthService


class _Ctx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session(_Ctx):
    in_transaction = False
    def start_transaction(self):
        return _Ctx()


class _Client:
    async def start_session(self):
        return _Session()


class _Idem:
    async def find_one(self, query):
        return None

    async def insert_one(self, doc, session=None):
        return None


class _RecordingCollection:
    def __init__(self, store: dict):
        self._store = store
        self.delete_many = AsyncMock()
        self.delete_one = AsyncMock()

    def __getattr__(self, name):
        raise AttributeError(name)


class _FakeDB:
    client = _Client()
    idempotency = _Idem()

    def __init__(self):
        self.calls: dict[str, _RecordingCollection] = {}
        for name in ("wallets", "transactions", "budgets", "goals", "plans",
                     "debts", "investments", "assets", "chat_messages",
                     "recurring", "user_sessions", "categories", "idempotency",
                     "password_reset_challenges", "receipts",
                     "net_worth_snapshots", "household_members"):
            self.calls[name] = _RecordingCollection({})

    def __getitem__(self, name):
        return self.calls[name]


def _auth(monkeypatch, uid="u1", scope="u1"):
    monkeypatch.setattr(tx_api.auth_service, "get_current_user",
                        AsyncMock(return_value={"user_id": uid, "owner_id": scope, "currency": "IDR"}))
    monkeypatch.setattr(wallet_api.auth_service, "get_current_user",
                        AsyncMock(return_value={"user_id": uid, "owner_id": scope, "currency": "IDR"}))
    monkeypatch.setattr(report_api.auth_service, "get_current_user",
                        AsyncMock(return_value={"user_id": uid, "owner_id": scope, "currency": "IDR"}))


# --- C1/C4: account deletion scope safety ---------------------------------

def _delete_account_with(monkeypatch, purge_shared: bool, uid="member1", scope="owner1"):
    import app.services.auth_service as auth_mod
    import app.services.tenancy_service as tenancy
    fake_db = _FakeDB()
    monkeypatch.setattr(tenancy, "purge_household_if_solo", AsyncMock(return_value=purge_shared))
    monkeypatch.setattr(auth_mod, "get_database", AsyncMock(return_value=fake_db))
    monkeypatch.setattr(auth_mod, "get_database", AsyncMock(return_value=fake_db), raising=False)

    service = AuthService()
    monkeypatch.setattr(service.users, "hard_delete", AsyncMock())
    monkeypatch.setattr(auth_mod, "delete_all_receipts", AsyncMock(), raising=False)

    import app.services.receipt_service as receipt_mod
    monkeypatch.setattr(receipt_mod, "delete_all_receipts", AsyncMock())

    u = {"user_id": uid, "owner_id": scope, "currency": "IDR"}
    monkeypatch.setattr(AuthService, "get_current_user", AsyncMock(return_value=u))
    asyncio.run(service.delete_account("Bearer t"))
    return fake_db, service


def test_member_delete_never_touches_the_shared_scope(monkeypatch):
    fake_db, _ = _delete_account_with(monkeypatch, purge_shared=False)
    # Not one collection may be purged by scope: the household still has users.
    for name, coll in fake_db.calls.items():
        if name != "receipts":
            for call in coll.delete_many.await_args_list:
                assert call.args[0].get("user_id") != "owner1", name
    # The dangling membership row must still go.
    fake_db.calls["household_members"].delete_many.assert_awaited_with({"user_id": "member1"})


def test_solo_purge_lets_auxiliary_collections_be_re_purged_by_scope(monkeypatch):
    fake_db, _ = _delete_account_with(monkeypatch, purge_shared=True)
    # When the household was purged, scope-keyed auxiliary data (idempotency
    # replay results, reset challenges, sessions) must not survive either.
    scope_deletes = [
        call.args[0]
        for coll in fake_db.calls.values()
        for call in coll.delete_many.await_args_list
        if call.args[0].get("user_id") == "owner1"
    ]
    assert scope_deletes, "expected scope-keyed purges after a solo household purge"


def test_net_worth_snapshots_are_purged_on_account_deletion(monkeypatch):
    fake_db, _ = _delete_account_with(monkeypatch, purge_shared=False)
    queried = [c.args[0] for c in fake_db.calls["net_worth_snapshots"].delete_many.await_args_list]
    assert {"user_id": "member1"} in queried


# --- C2/M5/M7: split group reconstruction + reversal -----------------------

def _group():
    return [
        {"id": "tx1", "user_id": "u1", "wallet_id": "w1", "type": "expense",
         "amount": 60.0, "currency": "IDR", "split_group_id": "spl1",
         "split_total": 100.0, "split_index": 0, "category": "Food",
         "wallet_amount": 60.0},
        {"id": "tx2", "user_id": "u1", "wallet_id": "w1", "type": "expense",
         "amount": 40.0, "currency": "IDR", "split_group_id": "spl1",
         "split_total": 100.0, "split_index": 1, "category": "Household",
         "wallet_amount": 40.0},
    ]


def _fx_offline(monkeypatch):
    """Same-currency identity: keeps tests off the motor event loop."""
    async def _convert(amount, from_ccy, to_ccy):
        return float(amount)
    async def _convert_rate(amount, from_ccy, to_ccy):
        return float(amount), None
    monkeypatch.setattr(tx_api.FxService, "convert", _convert)
    monkeypatch.setattr(tx_api.FxService, "convert_with_rate", _convert_rate)


def _delete_setup(monkeypatch, group_parts, tx_over=None):
    _auth(monkeypatch)
    _fx_offline(monkeypatch)
    monkeypatch.setattr(tx_api, "get_database", AsyncMock(return_value=_FakeDB()))
    monkeypatch.setattr(tx_api.wallets, "find_one", AsyncMock(return_value={"id": "w1", "currency": "IDR"}))
    adjust = AsyncMock()
    monkeypatch.setattr(tx_api.wallets, "adjust_balance", adjust)
    monkeypatch.setattr(tx_api.txs, "find_one", AsyncMock(return_value={
        "id": "tx1", "user_id": "u1", "wallet_id": "w1", "type": "expense",
        "amount": 60.0, "currency": "IDR", "split_group_id": "spl1",
        "split_total": 100.0, **(tx_over or {}),
    }))
    monkeypatch.setattr(tx_api.txs, "find_split_group", AsyncMock(return_value=group_parts))
    deleted = AsyncMock()
    monkeypatch.setattr(tx_api.txs, "delete_many", deleted)
    return adjust, deleted


def test_delete_reverses_the_full_sum_of_stored_wallet_amounts(monkeypatch):
    adjust, _ = _delete_setup(monkeypatch, _group())
    asyncio.run(tx_api.delete_transaction("tx1", "Bearer t", None))
    assert float(adjust.await_args.args[2]) == 100.0


def test_delete_of_legacy_group_with_no_wallet_amounts_falls_back_to_split_total(monkeypatch):
    parts = [
        {"id": "tx1", "split_group_id": "spl1", "amount": 60.0},
        {"id": "tx2", "split_group_id": "spl1", "amount": 40.0},
    ]
    adjust, _ = _delete_setup(monkeypatch, parts)
    asyncio.run(tx_api.delete_transaction("tx1", "Bearer t", None))
    # Never 0.0 — the pre-fix code credited back nothing for legacy groups.
    assert float(adjust.await_args.args[2]) == 100.0


def test_delete_with_partial_wallet_amounts_never_trusts_the_partial_sum(monkeypatch):
    parts = [
        {"id": "tx1", "split_group_id": "spl1", "wallet_amount": 60.0},
        {"id": "tx2", "split_group_id": "spl1"},  # amount missing (legacy)
    ]
    adjust, _ = _delete_setup(monkeypatch, parts)
    asyncio.run(tx_api.delete_transaction("tx1", "Bearer t", None))
    # A partial sum (60) would under-reverse by 40 — the fallback total is
    # the only safe answer when any leg lacks its applied amount.
    assert float(adjust.await_args.args[2]) == 100.0


def test_patch_splits_accepts_a_legacy_group_missing_split_total(monkeypatch):
    """A group predating split_total must still be editable: the target sum
    is the group's own stored sum, not a hard-coded 0."""
    _auth(monkeypatch)
    monkeypatch.setattr(tx_api, "get_database", AsyncMock(return_value=_FakeDB()))
    group = _group()
    for p in group:
        p.pop("split_total")
    monkeypatch.setattr(tx_api.txs, "find_one", AsyncMock(return_value={
        "id": "tx1", "user_id": "u1", "wallet_id": "w1", "type": "expense",
        "amount": 60.0, "currency": "IDR", "split_group_id": "spl1",
        "split_index": 0, "category": "Food", "wallet_amount": 60.0,
    }))
    monkeypatch.setattr(tx_api.txs, "find_split_group", AsyncMock(return_value=group))
    update = AsyncMock()
    monkeypatch.setattr(tx_api.txs, "update_one", update)
    monkeypatch.setattr(tx_api.txs, "delete_many", AsyncMock())
    monkeypatch.setattr(tx_api.txs, "insert_one", AsyncMock())
    monkeypatch.setattr(tx_api.wallets, "find_one", AsyncMock(return_value={"id": "w1", "currency": "IDR"}))

    result = asyncio.run(tx_api.update_transaction_splits(
        "tx1", {"parts": [{"category": "Transport", "amount": 60}, {"category": "Food", "amount": 40}]},
        "Bearer t", None))

    assert result["success"] is True
    data = result["data"]
    assert round(sum(p["amount"] for p in data["parts"]), 2) == 100.0


# --- C3: reports tenancy scope ---------------------------------------------

def test_report_summary_aggregates_the_tenancy_scope(monkeypatch):
    _auth(monkeypatch, uid="member1", scope="owner1")
    monkeypatch.setattr(report_api.txs, "aggregate_report_summary", AsyncMock(return_value={
        "transaction_count": 0, "income_total": 0, "expense_total": 0, "net_total": 0,
    }))
    asyncio.run(report_api.report_summary("2026-01-01", "2026-01-31", "Bearer t"))
    assert report_api.txs.aggregate_report_summary.await_args.args[0] == "owner1"


# --- H4: wallet PATCH typing ------------------------------------------------

def _wallet_setup(monkeypatch, existing=None):
    _auth(monkeypatch)
    monkeypatch.setattr(wallet_api.wallets, "find_one", AsyncMock(return_value=existing))
    update = AsyncMock()
    monkeypatch.setattr(wallet_api.wallets, "update_one", update)
    return update


def test_wallet_patch_rejects_a_non_numeric_balance():
    with pytest.raises(ValidationError):
        WalletUpdate(balance="12.50")  # type: ignore[arg-type]


def test_wallet_patch_rejects_unknown_type():
    with pytest.raises(ValidationError):
        WalletUpdate(type="whatever")


def test_wallet_patch_rejects_a_bogus_currency():
    with pytest.raises(ValidationError):
        WalletUpdate(currency="dollar$")


def test_wallet_patch_rejects_unknown_fields():
    with pytest.raises(ValidationError):
        WalletUpdate(owner_backdoor="x")


def test_wallet_patch_404s_on_a_missing_wallet(monkeypatch):
    _wallet_setup(monkeypatch, existing=None)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(wallet_api.update_wallet("nope", WalletUpdate(name="X"), "Bearer t"))
    assert exc.value.status_code == 404


def test_wallet_patch_writes_only_the_changed_fields(monkeypatch):
    update = _wallet_setup(monkeypatch, existing={"id": "w1", "user_id": "u1", "name": "Cash", "balance": 5})
    asyncio.run(wallet_api.update_wallet("w1", WalletUpdate(name="  Bank  "), "Bearer t"))
    written = update.await_args.args[1]["$set"]
    assert written == {"name": "Bank"}
    # Only live wallets: the active filter rides on the repo now.


# --- H5/F1.1: transaction PATCH ---------------------------------------------

def _tx_patch_setup(monkeypatch, tx, money_unchanged=True):
    _auth(monkeypatch)
    _fx_offline(monkeypatch)
    monkeypatch.setattr(tx_api, "get_database", AsyncMock(return_value=_FakeDB()))
    monkeypatch.setattr(tx_api.txs, "find_one", AsyncMock(return_value=tx))
    monkeypatch.setattr(tx_api.wallets, "find_one", AsyncMock(return_value={"id": "w1", "currency": "IDR"}))
    # Keep the reversal off the real wallet repository (its session protocol
    # is not modelled by the fake session).
    monkeypatch.setattr(tx_api.wallets, "adjust_balance", AsyncMock())
    update = AsyncMock()
    monkeypatch.setattr(tx_api.txs, "update_one", update)
    return update


def test_tx_patch_rejects_an_unknown_type(monkeypatch):
    tx = {"id": "tx1", "user_id": "u1", "wallet_id": "w1", "type": "expense",
          "amount": 50.0, "currency": "IDR"}
    _tx_patch_setup(monkeypatch, tx)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(tx_api.update_transaction("tx1", {"type": "foo"}, "Bearer t", None))
    assert exc.value.status_code == 400


def test_tx_patch_clears_a_stale_destination_when_type_leaves_transfer(monkeypatch):
    tx = {"id": "tx1", "user_id": "u1", "wallet_id": "w1", "type": "transfer",
          "amount": 50.0, "currency": "IDR", "to_wallet_id": "w2",
          "wallet_amount": 50.0, "to_wallet_amount": 50.0}
    update = _tx_patch_setup(monkeypatch, tx)
    asyncio.run(tx_api.update_transaction("tx1", {"type": "expense"}, "Bearer t", None))
    assert update.await_args.args[1]["$set"]["to_wallet_id"] is None


# --- H6: fail-closed tenancy ------------------------------------------------

def test_scope_resolution_failure_fails_closed(monkeypatch):
    import app.services.tenancy_service as tenancy
    service = AuthService()

    async def _authed(authorization):
        return {"user_id": "u1", "email": "a@b.c", "auth_version": 0}

    monkeypatch.setattr(service, "_authenticate", _authed)

    calls = {"n": 0}

    async def _flaky(u):
        calls["n"] += 1
        raise RuntimeError("transient")

    monkeypatch.setattr(tenancy, "resolve_scope", _flaky)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(service.get_current_user("Bearer whatever"))
    assert exc.value.status_code == 503
    assert calls["n"] == 2  # one retry before failing closed
