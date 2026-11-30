"""
app/db/models.py – SQLAlchemy ORM models for users, tickets, and answer_history.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(16), default="user", nullable=False)  # user | tech
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    tickets: Mapped[list["Ticket"]] = relationship(
        back_populates="user",
        foreign_keys="Ticket.user_id",
        cascade="all, delete-orphan",
    )


class Ticket(Base):
    __tablename__ = "tickets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    query_text: Mapped[str] = mapped_column(Text, nullable=False)
    original_transcript_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reason: Mapped[str] = mapped_column(String(512), default="", nullable=False)
    team: Mapped[str] = mapped_column(
        String(64), default="Technical/Platform", index=True, nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(20), default="open", index=True, nullable=False
    )  # open | in_progress | answered
    answer_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    answered_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    user_seen: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    updated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    user: Mapped["User"] = relationship(
        back_populates="tickets",
        foreign_keys=[user_id],
    )
    answer_owner: Mapped["User | None"] = relationship(foreign_keys=[answered_by])
    history: Mapped[list["AnswerHistory"]] = relationship(
        back_populates="ticket",
        cascade="all, delete-orphan",
        order_by="AnswerHistory.changed_at.desc()",
    )


class AnswerHistory(Base):
    __tablename__ = "answer_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(
        ForeignKey("tickets.id"), index=True, nullable=False
    )
    edited_by: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    old_answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    new_answer: Mapped[str] = mapped_column(Text, nullable=False)
    old_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    new_status: Mapped[str] = mapped_column(String(20), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    ticket: Mapped["Ticket"] = relationship(back_populates="history")
    editor: Mapped["User"] = relationship(foreign_keys=[edited_by])
