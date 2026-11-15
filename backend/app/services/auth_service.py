from __future__ import annotations

from typing import Any, Optional
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorDatabase
from app.database.mongo import get_database
from app.repositories.repos import (
    UserRepository, UserSessionRepository, TokenBlacklistRepository,
    WalletRepository, TransactionRepository, BudgetRepository,
    GoalRepository, PlanRepository, DebtRepository,
    InvestmentRepository, AssetRepository, RecurringRepository,
    ChatMessageRepository,
)
from app.security.auth import (
    hash_password, verify_password, create_access_token, decode_access_token,
    password_policy_error,
)
from app.utils.helpers import new_id, now_utc, clean_user
from app.utils.money import round_money
from app.utils.email import normalize_email
from pymongo.errors import DuplicateKeyError


class AuthService:
    def __init__(self) -> None:
        self.users = UserRepository()
        self.sessions = UserSessionRepository()
        self.blacklist = TokenBlacklistRepository()

    async def signup(self, email: str, password: str, name: str, payday_day: Optional[int] = None, currency: Optional[str] = None, work_week: Optional[int] = None) -> dict:
        policy_error = password_policy_error(password)
        if policy_error:
            raise HTTPException(400, policy_error)

        normalized = normalize_email(email)
        existing = await self.users.find_by_email(normalized)
        if existing:
            raise HTTPException(400, "Email already registered")

        user_id = new_id("user")
        doc = {
            "user_id": user_id,
            "email": normalized,
            "name": name.strip() or email.split("@")[0],
            "password_hash": hash_password(password),
            "picture": None,
            "provider": "email",
            "currency": currency or "USD",
            "theme": "light",
            "payday_day": payday_day if payday_day and 1 <= payday_day <= 31 else None,
            "work_week": work_week if work_week in (5, 6, 7) else 5,
            "auth_version": 0,
            "created_at": now_utc(),
        }
        try:
            await self.users.insert_one(doc)
        except DuplicateKeyError:
            # Check-then-insert race on the unique email index: two concurrent
            # signups with the same address must 400, not 500.
            raise HTTPException(400, "Email already registered")
        # Every account belongs to exactly one household, so tenancy scope is
        # never missing later. Creating it here keeps that invariant total.
        try:
            from app.services.tenancy_service import ensure_personal_household
            await ensure_personal_household(doc)
        except Exception:
            # Lazy repair in get_current_user covers a failure here.
            pass
        return {"token": create_access_token(user_id, 0), "user": clean_user(doc)}

    async def login(self, email: str, password: str) -> dict:
        user = await self.users.find_by_email(normalize_email(email))
        if not user or not user.get("password_hash") or not verify_password(password, user["password_hash"]):
            raise HTTPException(401, "Invalid credentials")
        return {
            "token": create_access_token(user["user_id"], user.get("auth_version", 0)),
            "user": clean_user(user),
        }

    async def get_current_user(self, authorization: Optional[str]) -> dict:
        user = await self._authenticate(authorization)
        # Resolve the tenancy scope once, here, so every downstream endpoint
        # keeps using `user["user_id"]` and needs no change. For a personal
        # household the scope equals the user's own id, so this is
        # behaviour-preserving for pre-household accounts.
        from app.services.tenancy_service import resolve_scope
        try:
            user["owner_id"] = await resolve_scope(user)
        except Exception:
            # One retry: a transient blip must not strand writes in the
            # wrong scope.
            try:
                user["owner_id"] = await resolve_scope(user)
            except Exception as cause:
                # Fail closed. A personal household's id equals the user id,
                # so falling back to the personal scope would be correct for
                # a solo account — but during a lookup failure we cannot know
                # whether the user is in a shared household, and silently
                # re-scoping a shared member to their personal scope would
                # strand their writes outside the household they share.
                raise HTTPException(503, "Tenancy scope unavailable") from cause
        return user

    async def _authenticate(self, authorization: Optional[str]) -> dict:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(401, "Missing bearer token")
        token = authorization.split(" ", 1)[1]
        payload = None
        try:
            payload = decode_access_token(token)
        except Exception:
            # Non-JWT historical provider session tokens continue through the
            # legacy user_sessions lookup below.
            pass
        if payload is not None:
            jti = payload.get("jti", "")
            if jti and await self.blacklist.is_blacklisted(jti):
                raise HTTPException(401, "Invalid or expired token")
            user = await self.users.find_by_user_id(payload.get("sub", ""))
            if not user or payload.get("ver", 0) != user.get("auth_version", 0):
                raise HTTPException(401, "Invalid or expired token")
            return user
        session = await self.sessions.find_one({"session_token": token})
        if not session:
            raise HTTPException(401, "Invalid or expired token")
        exp = session["expires_at"]
        if exp.tzinfo is None:
            from datetime import timezone
            exp = exp.replace(tzinfo=timezone.utc)
        if exp < now_utc():
            raise HTTPException(401, "Session expired")
        user = await self.users.find_by_user_id(session["user_id"])
        if not user:
            raise HTTPException(401, "User not found")
        return user

    async def logout(self, authorization: Optional[str]) -> None:
        if authorization and authorization.startswith("Bearer "):
            token = authorization.split(" ", 1)[1]
            await self.sessions.delete_many({"session_token": token})
            try:
                payload = decode_access_token(token)
                jti = payload.get("jti")
                exp = payload.get("exp")
                if jti:
                    from datetime import datetime, timezone
                    await self.blacklist.blacklist(
                        jti,
                        datetime.fromtimestamp(exp, tz=timezone.utc) if exp else now_utc(),
                    )
            except Exception:
                pass

    async def update_profile(self, authorization: Optional[str], body: dict) -> dict:
        user = await self.get_current_user(authorization)
        allowed = {k: v for k, v in body.items() if k in {"name", "currency", "theme", "picture", "payday_day", "work_week"}}
        if allowed:
            await self.users.update_profile(user["user_id"], allowed)
        updated = await self.users.find_by_user_id(user["user_id"])
        if not updated:
            raise HTTPException(404, "User not found")
        return clean_user(updated)

    async def delete_account(self, authorization: Optional[str]) -> None:
        u = await self.get_current_user(authorization)
        uid = u["user_id"]
        scope = u.get("owner_id", uid)
        # Shared data belongs to the household, so deleting one member's
        # account must not wipe a household other people still use.
        # purge_shared is True only when this account was the household's
        # last member AND the scope-keyed financial data has already been
        # removed by the purge — only then may the scope be deleted again
        # here (for the auxiliary collections the purge does not cover).
        from app.services.tenancy_service import purge_household_if_solo
        purge_shared = await purge_household_if_solo(uid)
        collections = [
            "wallets", "transactions", "budgets", "goals", "plans",
            "debts", "investments", "assets", "chat_messages",
            "recurring", "user_sessions", "categories",
            # Per-user auxiliary records: without these the delete leaves
            # replayable idempotency results and reset challenges behind.
            "idempotency", "password_reset_challenges", "receipts",
            # Net-worth history is scope-keyed like the financial records.
            "net_worth_snapshots",
        ]
        # Receipt bytes live in GridFS, not a plain collection, so they need an
        # explicit purge — otherwise account deletion leaves the user's images
        # in the database forever. Scope-keyed images go only when the
        # household itself was purged.
        try:
            from app.services.receipt_service import delete_all_receipts
            await delete_all_receipts(uid)
            if purge_shared and scope != uid:
                await delete_all_receipts(scope)
        except Exception:
            pass
        db: AsyncIOMotorDatabase = await get_database()
        for coll in collections:
            # Hard delete: an account deletion must not leave soft-deleted
            # shells behind, and these collections are purge-on-delete.
            # Personal records are keyed by the user id; financial records
            # joined to a shared household are re-keyed to the household
            # scope and survive under it (they are the household's data).
            await db[coll].delete_many({"user_id": uid})
            if purge_shared and scope != uid:
                await db[coll].delete_many({"user_id": scope})
        if not purge_shared:
            # The solo purge already removed the membership; in the shared
            # case it must still go, otherwise a dangling membership row
            # references a user that no longer exists.
            await db["household_members"].delete_many({"user_id": uid})
        await self.users.hard_delete(uid)
