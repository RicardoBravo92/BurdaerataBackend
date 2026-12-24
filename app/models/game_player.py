from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel


class GamePlayer(SQLModel, table=True):
    __tablename__ = "game_players"
    __table_args__ = (
        UniqueConstraint("game_id", "user_id", name="uq_game_players_game_user"),
    )

    id: str = Field(primary_key=True, max_length=36)
    game_id: str = Field(
        foreign_key="games.id", max_length=36, index=True, ondelete="CASCADE"
    )
    user_id: str = Field(
        foreign_key="users.id", max_length=255, index=True, ondelete="CASCADE"
    )
    score: int = Field(default=0)
