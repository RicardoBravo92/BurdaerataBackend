from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel


class Round(SQLModel, table=True):
    __tablename__ = "rounds"
    __table_args__ = (
        UniqueConstraint("game_id", "round_number", name="uq_rounds_game_number"),
    )

    id: str = Field(primary_key=True, max_length=36)
    game_id: str = Field(
        foreign_key="games.id", max_length=36, index=True, ondelete="CASCADE"
    )
    round_number: int
    question_card_id: str = Field(max_length=64)
    judge_user_id: str = Field(
        foreign_key="users.id", max_length=255, ondelete="CASCADE"
    )
    status: str = Field(default="submitting", max_length=32)
    winning_answer_id: str | None = Field(default=None, max_length=36)
