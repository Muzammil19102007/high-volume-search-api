from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.user import User


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "operation",
            "idempotency_key",
            name="uq_idempotency_keys_user_operation_key",
        ),
        CheckConstraint(
            "expires_at > created_at",
            name="ck_idempotency_keys_expiry_after_creation",
        ),
        CheckConstraint(
            "(response_body IS NULL) = (status_code IS NULL)",
            name="ck_idempotency_keys_response_complete",
        ),
        CheckConstraint(
            "status_code IS NULL OR (status_code >= 100 AND status_code <= 599)",
            name="ck_idempotency_keys_status_code_range",
        ),
        Index(
            "ix_idempotency_keys_expires_at",
            "expires_at",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger, Identity(), primary_key=True
    )

    user_id: Mapped[int] = mapped_column(
        ForeignKey(
            "users.id",
            ondelete="CASCADE",
            name="fk_idempotency_keys_user_id_users",
        )
    )

    idempotency_key: Mapped[str] = mapped_column(String(255))

    operation: Mapped[str] = mapped_column(String(100))

    request_hash: Mapped[str] = mapped_column(String(64))

    response_body: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True)
    )

    status_code: Mapped[int | None] = mapped_column(SmallInteger)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )

    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True)
    )

    user: Mapped["User"] = relationship(
        back_populates="idempotency_keys"
    )