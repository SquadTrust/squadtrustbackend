"""Demo seed script — wipes the dev DB and seeds three merchants with
realistic transaction histories so trust scores land in the right bands.

Merchants:
  a) Aisha Mohammed     — Instagram fashion vendor, 14 days old
     12 escrow txns, 11 released, 1 refunded, 5 Soft POS sales
     Expected score: ~720

  b) Tunde Adekunle     — electronics, brand new, 0 transactions
     Expected score:   0

  c) Chioma Okafor      — food delivery, 60 days old
     30 escrow txns, 28 released, 2 refunded, 22 Soft POS sales
     Expected score: ~880

Usage:
  python scripts/seed_demo.py

Requires DATABASE_URL in .env (same as the app).
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Ensure project root is on the path
sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv

load_dotenv()

from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import get_settings
from app.models import (  # noqa: F401 — import all for table creation
    AIVerification,
    ChatLog,
    ChatSender,
    Customer,
    EscrowStatus,
    EscrowTransaction,
    Loan,
    LoanStatus,
    Merchant,
    SoftPosStatus,
    SoftPosTransaction,
    TrustScoreHistory,
)
from app.services.trust_score import compute_trust_score
from app.utils.password import hash_password

DEMO_PASSWORD = "demo1234"

settings = get_settings()

engine = create_async_engine(settings.DATABASE_URL, echo=False)
SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

NOW = datetime.now(timezone.utc)


def ago(days: float = 0, hours: float = 0) -> datetime:
    return NOW - timedelta(days=days, hours=hours)


CHAT_SUCCESSFUL = [
    (ChatSender.buyer, "Hi, I just saw the package arrived at my gate, thank you!"),
    (ChatSender.merchant, "Great news! Enjoy your purchase. Please rate us 5 stars!"),
    (ChatSender.buyer, "Received everything — items look exactly as described. Happy customer!"),
    (ChatSender.merchant, "Wonderful! Come back anytime. We deliver fast 🚀"),
]

CHAT_REFUNDED = [
    (ChatSender.buyer, "The item delivered is not what I ordered at all. Wrong colour, wrong size."),
    (ChatSender.merchant, "I'm so sorry, let me check with my team."),
    (ChatSender.buyer, "Please process my refund, I can't use this item."),
    (ChatSender.merchant, "Refund initiated. Apologies for the inconvenience."),
]


async def wipe_tables(session: AsyncSession) -> None:
    """Delete all rows in dependency order."""
    print("⏳ Wiping existing data...")
    await session.execute(delete(TrustScoreHistory))
    await session.execute(delete(AIVerification))
    await session.execute(delete(ChatLog))
    await session.execute(delete(EscrowTransaction))
    await session.execute(delete(SoftPosTransaction))
    await session.execute(delete(Loan))
    await session.execute(delete(Customer))
    await session.execute(delete(Merchant))
    await session.flush()
    print("✅ Tables wiped.")


async def create_merchant(
    session: AsyncSession,
    business_name: str,
    phone: str,
    email: str,
    days_old: int,
    gtbank_account: str = "0933384111",
) -> Merchant:
    merchant = Merchant(
        id=uuid.uuid4(),
        business_name=business_name,
        phone=phone,
        email=email,
        password_hash=hash_password(DEMO_PASSWORD),
        gtbank_account=gtbank_account,
        trust_score=0,
        created_at=ago(days=days_old),
    )
    session.add(merchant)
    await session.flush()
    return merchant


async def create_escrow(
    session: AsyncSession,
    merchant: Merchant,
    amount_naira: float,
    status: EscrowStatus,
    days_ago_created: float,
    chat_messages: list[tuple[ChatSender, str]],
    product: str = "Fashion item",
) -> EscrowTransaction:
    ref = f"esc_{uuid.uuid4().hex}"
    amount_kobo = int(amount_naira * 100)

    customer = Customer(
        id=uuid.uuid4(),
        phone=f"080{uuid.uuid4().hex[:8]}",
        name="Demo Customer",
        created_at=ago(days=days_ago_created + 0.1),
    )
    session.add(customer)
    await session.flush()

    created = ago(days=days_ago_created)
    released_at = created + timedelta(hours=3) if status == EscrowStatus.released else None

    txn = EscrowTransaction(
        id=uuid.uuid4(),
        merchant_id=merchant.id,
        customer_id=customer.id,
        transaction_ref=ref,
        amount_kobo=amount_kobo,
        virtual_account_number=f"927{uuid.uuid4().hex[:7]}",
        product_description=product,
        delivery_method="dispatch",
        status=status,
        released_by="merchant" if status == EscrowStatus.released else None,
        refund_reason="Wrong item delivered" if status == EscrowStatus.refunded else None,
        released_at=released_at,
        delivery_confirmed_at=released_at,
        created_at=created,
    )
    session.add(txn)
    await session.flush()

    # Chat logs
    for i, (sender, message) in enumerate(chat_messages):
        chat = ChatLog(
            id=uuid.uuid4(),
            escrow_transaction_id=txn.id,
            sender=sender,
            message=message,
            sentiment_score=(0.8 if status == EscrowStatus.released else -0.7)
            if sender == ChatSender.buyer else None,
            created_at=created + timedelta(minutes=i * 30),
        )
        session.add(chat)

    await session.flush()
    return txn


async def create_softpos(
    session: AsyncSession,
    merchant: Merchant,
    amount_naira: float,
    days_ago: float,
) -> SoftPosTransaction:
    txn = SoftPosTransaction(
        id=uuid.uuid4(),
        merchant_id=merchant.id,
        transaction_ref=f"spos_{uuid.uuid4().hex}",
        amount_kobo=int(amount_naira * 100),
        status=SoftPosStatus.success,
        card_last4="4242",
        created_at=ago(days=days_ago),
    )
    session.add(txn)
    await session.flush()
    return txn


async def seed(session: AsyncSession) -> None:
    await wipe_tables(session)

    # ── Merchant A: Aisha Mohammed ─────────────────────────────────────────────
    print("🌱 Seeding Aisha Mohammed (Instagram fashion, 14 days, ~720 score)...")
    aisha = await create_merchant(
        session,
        business_name="Aisha Mohammed Fashion",
        phone="08023456789",
        email="aisha@squadtrust.io",
        days_old=14,
    )

    # 11 successful escrows (spread over 14 days)
    for i in range(11):
        await create_escrow(
            session,
            aisha,
            amount_naira=15_000 + i * 2_000,
            status=EscrowStatus.released,
            days_ago_created=i + 1.5,
            chat_messages=CHAT_SUCCESSFUL,
            product=f"Fashion item #{i+1}",
        )

    # 1 refunded
    await create_escrow(
        session,
        aisha,
        amount_naira=8_000,
        status=EscrowStatus.refunded,
        days_ago_created=12,
        chat_messages=CHAT_REFUNDED,
        product="Bag (wrong colour delivered)",
    )

    # 5 Soft POS sales (₦8k–₦12k each, last 14 days)
    for i in range(5):
        await create_softpos(session, aisha, 8_000 + i * 1_000, days_ago=i + 1)

    print("   ✅ Aisha seeded")

    # ── Merchant B: Tunde Adekunle ─────────────────────────────────────────────
    print("🌱 Seeding Tunde Adekunle (brand new, 0 transactions, score=0)...")
    await create_merchant(
        session,
        business_name="Tunde Electronics",
        phone="08134567890",
        email="tunde@squadtrust.io",
        days_old=0,
    )
    print("   ✅ Tunde seeded (no transactions)")

    # ── Merchant C: Chioma Okafor ──────────────────────────────────────────────
    print("🌱 Seeding Chioma Okafor (food delivery, 60 days, ~880 score)...")
    chioma = await create_merchant(
        session,
        business_name="Chioma's Kitchen Delivery",
        phone="08045678901",
        email="chioma@squadtrust.io",
        days_old=60,
    )

    # 28 successful escrows
    for i in range(28):
        await create_escrow(
            session,
            chioma,
            amount_naira=5_000 + i * 500,
            status=EscrowStatus.released,
            days_ago_created=(i % 59) + 1,
            chat_messages=CHAT_SUCCESSFUL,
            product=f"Food order #{i+1}",
        )

    # 2 refunded
    for i in range(2):
        await create_escrow(
            session,
            chioma,
            amount_naira=7_500,
            status=EscrowStatus.refunded,
            days_ago_created=55 + i,
            chat_messages=CHAT_REFUNDED,
            product="Food order (wrong delivery address)",
        )

    # 22 Soft POS sales (₦3k–₦10k each)
    for i in range(22):
        await create_softpos(session, chioma, 3_000 + i * 350, days_ago=(i % 29) + 1)

    print("   ✅ Chioma seeded")

    # ── Commit ─────────────────────────────────────────────────────────────────
    await session.commit()
    print("\n✅ All merchants seeded. Computing trust scores...")

    # Recompute scores for Aisha and Chioma (Tunde stays 0)
    for merchant in [aisha, chioma]:
        async with SessionLocal() as score_session:
            score_result = await compute_trust_score(merchant.id, score_session)
            await score_session.commit()
            print(
                f"   {merchant.business_name.split()[0]}: "
                f"score={score_result.total_score} rank='{score_result.rank}' "
                f"loan=₦{score_result.loan_eligibility_naira:,}"
            )


async def main() -> None:
    print("=" * 60)
    print("SquadTrust Demo Seed Script")
    print("=" * 60)
    async with SessionLocal() as session:
        await seed(session)
    print("\n🎉 Seed complete! Run the server and visit /docs to explore.")
    print("Demo merchants:")
    print("  • Aisha:  email=aisha@squadtrust.io  (expects ~720, loan ₦100k)")
    print("  • Tunde:  email=tunde@squadtrust.io  (expects 0,   loan ₦0)")
    print("  • Chioma: email=chioma@squadtrust.io (expects ~880, loan ₦500k)")


if __name__ == "__main__":
    asyncio.run(main())
