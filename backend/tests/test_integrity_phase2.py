"""Phase 2 money-atomicity regression tests.

Pins: the recurring schedule claim (double-post race), mark-paid conflict
semantics, wallet-delete atomicity + recurring deactivation, goal contribute
transactionality, and the import in-transaction dedupe recheck.
"""
import asyncio
import sys
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

sys.path.insert(0, "D:/Wallume/backend")

from app.api import resources as res
from app.api import wallets as wallet_api
from app.api import transactions as tx_api
from app.repositories.repos import RecurringRepository
from app.schemas.models import GoalContribute


class _Ctx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session(_Ctx):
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


class _Locks:
    async def update_one(self, query, update, upsert=False, session=None):
        return None


class _FakeDB:
    client = _Client()
    idempotency = _Idem()
    import_locks = _Locks()


def _auth(monkeypatch, uid="u1", scope="u1"):
    user = {"user_id": uid, "owner_id": scope, "currency": "IDR"}
    monkeypatch.setattr(res.auth_service, "get_current_user", AsyncMock(return_value=user))
    monkeypatch.setattr(wallet_api.auth_service, "get_current_user", AsyncMock(return_value=user))
    monkeypatch.setattr(tx_api.auth_service, "get_current_user", AsyncMock(return_value=user))


# --- claim_next_date: the anti-double-post primitive ------------------------

class _RecordingUpdateCollection:
    def __init__(self):
        self.last_query = None
        self.modified = 1

    async def update_one(self, query, update, session=None):
        self.last_query = query
        from unittest.mock import MagicMock
        result = MagicMock()
        result.modified_count = self.modified
        return result


def test_claim_next_date_conditions_the_write_on_the_expected_schedule():
    repo = RecurringRepository()
    coll = _RecordingUpdateCollection()
    repo._collection = _fake_collection(coll)

    won = asyncio.run(repo.claim_next_date("u1", "rec1", "2026-06-15", "2026-07-15"))

    assert won is True
    # The filter must pin next_date to the value the caller read — that is
    # the entire race guard.
    assert coll.last_query["next_date"] == "2026-06-15"
    assert coll.last_query["id"] == "rec1"
    assert coll.last_query["user_id"] == "u1"


def test_claim_next_date_reports_a_lost_race():
    repo = RecurringRepository()
    coll = _RecordingUpdateCollection()
    coll.modified = 0
    repo._collection = _fake_collection(coll)

    won = asyncio.run(repo.claim_next_date("u1", "rec1", "2026-06-15", "2026-07-15"))
    assert won is False


def _fake_collection(coll):
    async def _get():
        return coll
    return _get


# --- catch-up: lost claim skips without posting ------------------------------

def _item(**over):
    base = {
        "id": "rec1", "wallet_id": "w1", "type": "expense", "amount": 10.0,
        "category": "Bills", "frequency": "monthly", "next_date": "2026-08-24",
        "active": True, "name": "Rent",
    }
    base.update(over)
    return base


def _catchup_setup(monkeypatch, item, claim_wins=True):
    from datetime import datetime, timezone
    _auth(monkeypatch)
    monkeypatch.setattr(res, "now_utc", lambda: datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc))
    monkeypatch.setattr(res, "get_database", AsyncMock(return_value=_FakeDB()), raising=False)
    monkeypatch.setattr("app.api.transactions.get_database", AsyncMock(return_value=_FakeDB()))
    monkeypatch.setattr(res.recurring_repo, "find_by_user", AsyncMock(return_value=[item]))
    # Claim wins on the first call, loses afterwards when asked.
    async def _claim(user_id, rec_id, expected, new, session=None):
        return claim_wins
    monkeypatch.setattr(res.recurring_repo, "claim_next_date", _claim)
    monkeypatch.setattr(res.wallets_repo, "find_one", AsyncMock(return_value={"id": "w1"}))
    monkeypatch.setattr(res.wallets_repo, "adjust_balance", AsyncMock())
    insert = AsyncMock()
    monkeypatch.setattr(res.tx_repo, "insert_one", insert)
    return insert


def test_catchup_skips_without_posting_when_the_claim_is_lost(monkeypatch):
    insert = _catchup_setup(monkeypatch, _item(), claim_wins=False)
    result = asyncio.run(res.catch_up_recurring("Bearer t", 12))
    # Nothing may be posted on a lost claim — posting first and claiming
    # later would double-debit the wallet.
    insert.assert_not_awaited()
    assert result["data"]["count"] == 0
    assert result["data"]["skipped"][0]["reason"] == "already_posted"


def test_catchup_posts_when_the_claim_wins(monkeypatch):
    insert = _catchup_setup(monkeypatch, _item(), claim_wins=True)
    result = asyncio.run(res.catch_up_recurring("Bearer t", 12))
    assert result["data"]["count"] == 1
    insert.assert_awaited_once()


# --- mark-paid: lost claim surfaces a 409, never a double charge -------------

def test_mark_paid_returns_409_when_the_schedule_already_advanced(monkeypatch):
    from datetime import datetime, timezone
    _auth(monkeypatch)
    monkeypatch.setattr(res, "now_utc", lambda: datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc))
    monkeypatch.setattr(res, "get_database", AsyncMock(return_value=_FakeDB()), raising=False)
    monkeypatch.setattr("app.api.transactions.get_database", AsyncMock(return_value=_FakeDB()))
    monkeypatch.setattr(res.recurring_repo, "find_one", AsyncMock(return_value=_item()))
    async def _claim(*a, **k):
        return False
    monkeypatch.setattr(res.recurring_repo, "claim_next_date", _claim)
    monkeypatch.setattr(res.wallets_repo, "find_one", AsyncMock(return_value={"id": "w1"}))
    insert = AsyncMock()
    monkeypatch.setattr(res.tx_repo, "insert_one", insert)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(res.mark_recurring_paid("rec1", "Bearer t", None))
    assert exc.value.status_code == 409
    insert.assert_not_awaited()


# --- wallet delete: atomic + deactivates recurring ----------------------------

def test_wallet_delete_404s_on_a_missing_wallet(monkeypatch):
    _auth(monkeypatch)
    monkeypatch.setattr(wallet_api, "get_database", AsyncMock(return_value=_FakeDB()))
    import app.api.transactions as tx_mod
    monkeypatch.setattr(tx_mod, "run_in_txn", _passthrough_txn)
    monkeypatch.setattr(wallet_api.wallets, "find_one", AsyncMock(return_value=None))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(wallet_api.delete_wallet("nope", "Bearer t", None))
    assert exc.value.status_code == 404


def test_wallet_delete_deactivates_active_recurring_items_in_the_same_commit(monkeypatch):
    _auth(monkeypatch)
    fake_db = _FakeDB()
    monkeypatch.setattr(wallet_api, "get_database", AsyncMock(return_value=fake_db))
    monkeypatch.setattr(wallet_api.wallets, "find_one", AsyncMock(return_value={"id": "w1", "user_id": "u1"}))
    monkeypatch.setattr(wallet_api.wallets, "delete_one", AsyncMock())
    monkeypatch.setattr(wallet_api, "run_in_txn", _passthrough_txn, raising=False)

    import app.api.transactions as tx_mod
    monkeypatch.setattr(tx_mod, "run_in_txn", _passthrough_txn)
    # delete_wallet instantiates its own repositories; keep both off motor.
    tx_delete_many = AsyncMock()
    monkeypatch.setattr("app.repositories.repos.TransactionRepository.delete_many", tx_delete_many)

    class _RecurringRepo:
        update_many = AsyncMock()
    repo = _RecurringRepo()
    monkeypatch.setattr("app.repositories.repos.RecurringRepository.update_many", repo.update_many)

    asyncio.run(wallet_api.delete_wallet("w1", "Bearer t", None))

    query, update = repo.update_many.await_args.args[0], repo.update_many.await_args.args[1]
    assert query["wallet_id"] == "w1"
    assert query["active"]["$ne"] is False  # already-paused items stay paused
    assert update["$set"] == {"active": False}
    # Both transaction legs are swept with the same session-bound commit.
    assert tx_delete_many.await_count == 2


async def _passthrough_txn(fn):
    return await fn(None)


# --- contribute: idempotent replay returns the same result -------------------

def test_contribute_replays_the_recorded_result_for_a_repeated_mutation_id(monkeypatch):
    _auth(monkeypatch)
    replayed = {"goal": {"id": "g1", "saved_amount": 150.0}}
    monkeypatch.setattr(res, "get_database", AsyncMock(return_value=_FakeDB()), raising=False)
    monkeypatch.setattr("app.api.transactions.get_database", AsyncMock(return_value=_FakeDB()))
    monkeypatch.setattr("app.api.transactions._find_idempotency_result",
                        AsyncMock(return_value=(True, replayed)))
    result = asyncio.run(res.contribute_goal("g1", GoalContribute(amount=50), "Bearer t", "mid-1"))
    assert result["data"] == replayed


def test_contribute_rejects_non_positive_amounts(monkeypatch):
    _auth(monkeypatch)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(res.contribute_goal("g1", GoalContribute(amount=0), "Bearer t", None))
    assert exc.value.status_code == 400


# --- import: the in-txn dedupe recheck ---------------------------------------

def test_import_rechecks_duplicates_inside_the_transaction(monkeypatch):
    """Rows that appear in the ledger only AFTER the pre-txn scan must be
    caught by the in-txn recheck, not imported twice."""
    _auth(monkeypatch)
    monkeypatch.setattr(tx_api, "get_database", AsyncMock(return_value=_FakeDB()))
    monkeypatch.setattr(tx_api.wallets, "find_one", AsyncMock(return_value={"id": "w1", "currency": "IDR"}))
    monkeypatch.setattr(tx_api.wallets, "adjust_balance", AsyncMock())
    insert = AsyncMock()
    monkeypatch.setattr(tx_api.txs, "insert_one", insert)

    calls = {"n": 0}

    async def _find_by_user(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            return []  # pre-txn scan: ledger looks empty
        return [{"date": "2026-01-05", "amount": 25.0, "merchant": "Coffee"}]  # in-txn: row exists

    monkeypatch.setattr(tx_api.txs, "find_by_user", _find_by_user)

    payload = _import_payload([{"date": "2026-01-05", "amount": 25.0, "type": "expense",
                                "category": "Food", "merchant": "coffee"}])
    result = asyncio.run(tx_api.import_transactions(payload, "Bearer t", None))

    assert result["data"]["imported"] == 0
    assert result["data"]["duplicate_count"] == 1
    insert.assert_not_awaited()


def _import_payload(rows):
    from app.schemas.models import TransactionImportRequest, TransactionImportRow
    return TransactionImportRequest(
        wallet_id="w1", dry_run=False,
        rows=[TransactionImportRow(**r) for r in rows],
    )
