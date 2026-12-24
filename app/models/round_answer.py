from typing import Any

from sqlalchemy import UniqueConstraint
from sqlmodel import JSON, Field, SQLModel


class RoundAnswer(SQLModel, table=True):
    __tablename__ = "round_answers"
    __table_args__ = (
        UniqueConstraint("round_id", "user_id", name="uq_round_answers_round_user"),
    )

    id: str = Field(primary_key=True, max_length=36)
    round_id: str = Field(
        foreign_key="rounds.id", max_length=36, index=True, ondelete="CASCADE"
    )
    user_id: str = Field(foreign_key="users.id", max_length=255, ondelete="CASCADE")
    cards_used: list[Any] = Field(default_factory=list, sa_type=JSON)
    final_text: str | None = Field(default=None, max_length=2048)
    is_winner: bool = Field(default=False)
