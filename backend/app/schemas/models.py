import math
import re

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StrictFloat, field_validator, model_validator
from typing import Literal, Optional


# --- Auth ---
class SignupRequest(BaseModel):
    email: EmailStr
    password: str
    name: str
    payday_day: Optional[int] = None
    currency: Optional[str] = None
    work_week: Optional[int] = None

class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class PasswordResetRequest(BaseModel):
    email: EmailStr
    locale: Literal["en", "id"] = "en"


class PasswordResetVerifyRequest(BaseModel):
    request_id: str = Field(min_length=16, max_length=200)
    code: str = Field(pattern=r"^\d{6}$")


class PasswordResetConfirmRequest(BaseModel):
    reset_token: str = Field(min_length=32, max_length=512)
    new_password: str = Field(max_length=256)
    confirm_password: str = Field(max_length=256)


class PasswordResetResendRequest(BaseModel):
    request_id: str = Field(min_length=16, max_length=200)

class UserUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, max_length=80)
    currency: Optional[str] = Field(default=None, min_length=3, max_length=3)
    theme: Optional[Literal["light", "dark"]] = None
    picture: Optional[str] = Field(default=None, max_length=500)
    payday_day: Optional[int] = Field(default=None, ge=1, le=31)
    work_week: Optional[Literal[5, 6, 7]] = None

# --- Category ---
class CategoryCreate(BaseModel):
    label: str
    type: Literal["income", "expense"] = "expense"
    color: Optional[str] = None
    icon: Optional[str] = None


class CategoryUpdate(BaseModel):
    label: Optional[str] = None
    type: Optional[Literal["income", "expense"]] = None
    color: Optional[str] = None
    icon: Optional[str] = None

# --- Wallet ---
class WalletCreate(BaseModel):
    name: str
    type: Literal["cash", "bank", "credit_card", "e_wallet", "savings", "investment"]
    balance: float = 0.0
    currency: Optional[str] = None
    color: Optional[str] = None
    icon: Optional[str] = None
    client_mutation_id: Optional[str] = None


class WalletUpdate(BaseModel):
    """Typed PATCH body for wallets.

    Previously the endpoint accepted an untyped dict, so a string balance
    ("12.50") or a bogus type persisted verbatim — and the next
    adjust_balance ($inc Decimal128 onto a string) failed, bricking every
    later transaction on that wallet. Mirrors the create-side enum.
    """
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = None
    type: Optional[Literal["cash", "bank", "credit_card", "e_wallet", "savings", "investment"]] = None
    # Strict: "12.50" as a string must be rejected, not coerced — a string
    # balance would poison the Decimal128 invariant and brick the wallet.
    balance: Optional[StrictFloat] = None
    currency: Optional[str] = None
    color: Optional[str] = None
    icon: Optional[str] = None

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and not v.strip():
            raise ValueError("name must not be blank")
        return v.strip()[:80] if v is not None else v

    @field_validator("balance")
    @classmethod
    def _balance_finite(cls, v: Optional[float]) -> Optional[float]:
        # Credit cards legitimately go negative; NaN/inf do not.
        if v is not None and not math.isfinite(v):
            raise ValueError("balance must be a finite number")
        return v

    @field_validator("currency")
    @classmethod
    def _currency_shape(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and (not re.fullmatch(r"[A-Za-z]{3}", v.strip() or "")):
            raise ValueError("currency must be a 3-letter code")
        return v.strip().upper() if v is not None else v

# --- Transaction ---
class TransactionSplitPart(BaseModel):
    """One part of a split expense.

    Splits are stored as *separate transaction rows* sharing a split_group_id
    rather than as a nested array, so budgets, reports, the analytics
    aggregation and the category breakdown all keep working unchanged — they
    read `category` off a flat row.
    """
    category: str
    amount: float
    note: Optional[str] = ""

    @field_validator("amount")
    @classmethod
    def _split_amount_positive(cls, v: float) -> float:
        import math
        if not math.isfinite(v) or v <= 0:
            raise ValueError("split amount must be greater than 0")
        return v


class TransactionCreate(BaseModel):
    wallet_id: str
    to_wallet_id: Optional[str] = None
    type: Literal["income", "expense", "transfer"]
    amount: float
    category: str
    merchant: Optional[str] = ""
    note: Optional[str] = ""
    date: Optional[str] = None
    currency: Optional[str] = None
    client_mutation_id: Optional[str] = None
    # Optional split legs. When present they must sum to `amount`, and only
    # expense transactions may be split (a transfer has two real wallets and
    # income is rarely split across categories).
    splits: Optional[list[TransactionSplitPart]] = None

    @field_validator("amount")
    @classmethod
    def _amount_must_be_positive(cls, v: float) -> float:
        # A negative expense would INCREASE the wallet balance (the effect is
        # negated downstream), so the boundary must reject it outright.
        import math
        if not math.isfinite(v) or v <= 0:
            raise ValueError("amount must be greater than 0")
        return v

    @field_validator("merchant")
    @classmethod
    def _merchant_normalized(cls, v: Optional[str]) -> str:
        # Trim whitespace and cap length; None collapses to "" so list views
        # can always assume a string field on every stored transaction.
        return (v or "").strip()[:120]

    @model_validator(mode="after")
    def _validate_splits(self):
        if not self.splits:
            return self
        if self.type != "expense":
            raise ValueError("only expense transactions can be split")
        if len(self.splits) < 2:
            raise ValueError("a split needs at least two parts")
        # Comparing with a tolerance would let the parts disagree with the
        # wallet movement, which is exactly the drift splits must not create.
        total = round(sum(part.amount for part in self.splits), 2)
        if total != round(self.amount, 2):
            raise ValueError("split amounts must sum to the transaction amount")
        return self


class TransactionImportRow(BaseModel):
    """One row of an imported statement. Amount is always positive; `type`
    carries the direction. Transfers are intentionally unsupported — a bank
    statement cannot tell us which of our wallets was the other leg."""
    date: Optional[str] = None
    amount: float
    type: Literal["income", "expense"] = "expense"
    category: Optional[str] = None
    merchant: Optional[str] = ""
    note: Optional[str] = ""


class TransactionImportRequest(BaseModel):
    wallet_id: str
    rows: list[TransactionImportRow]
    # Preview mode: validate, dedupe and return what *would* happen without
    # writing anything.
    dry_run: bool = False
    client_mutation_id: Optional[str] = None

# --- Budget ---
class BudgetCreate(BaseModel):
    category: str
    amount: float
    period: Literal["monthly", "weekly", "yearly"] = "monthly"
    icon: Optional[str] = None
    color: Optional[str] = None
    currency: Optional[str] = None

# --- Goal ---
class GoalCreate(BaseModel):
    name: str
    target_amount: float
    saved_amount: float = 0.0
    target_date: Optional[str] = None
    icon: Optional[str] = None
    color: Optional[str] = None
    kind: Literal["general", "emergency", "car", "vacation", "education", "gadget", "business"] = "general"
    currency: Optional[str] = None

class GoalContribute(BaseModel):
    amount: float

# --- Plan ---
class PlanCreate(BaseModel):
    kind: Literal["wedding", "house", "car", "vacation"]
    name: str
    total_budget: float
    target_date: Optional[str] = None
    notes: Optional[str] = ""
    currency: Optional[str] = None

# --- Debt ---
class DebtCreate(BaseModel):
    name: str
    principal: float
    remaining: float
    interest_rate: float = 0.0
    monthly_payment: float = 0.0
    due_day: Optional[int] = None
    kind: Literal["loan", "credit_card", "mortgage", "personal", "other"] = "loan"
    currency: Optional[str] = None

# --- Investment ---
class InvestmentCreate(BaseModel):
    name: str
    ticker: Optional[str] = None
    kind: Literal["stock", "etf", "mutual_fund", "bond", "crypto", "gold", "cash", "other"] = "stock"
    quantity: float = 0.0
    avg_cost: float = 0.0
    current_price: float = 0.0
    face_value: Optional[float] = None
    coupon_rate: Optional[float] = None
    purchase_price: Optional[float] = None
    current_value: Optional[float] = None
    broker: Optional[str] = None
    purchase_date: Optional[str] = None
    notes: Optional[str] = None
    currency: Optional[str] = None

# --- Asset ---
class AssetCreate(BaseModel):
    name: str
    value: float
    kind: Literal["real_estate", "vehicle", "gadget", "cash", "receivable", "other"] = "other"
    currency: Optional[str] = None

# --- Recurring ---
class RecurringCreate(BaseModel):
    name: str
    amount: float
    type: Literal["income", "expense"] = "expense"
    category: str = "Bills"
    wallet_id: str
    frequency: Literal["weekly", "monthly", "yearly"] = "monthly"
    next_date: str
    note: Optional[str] = ""
    active: bool = True
    currency: Optional[str] = None


# --- Coach ---
class CoachChatRequest(BaseModel):
    session_id: str
    message: str
