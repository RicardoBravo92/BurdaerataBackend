"""add unique game constraints

Revision ID: b8d4e2f1a9c3
Revises: a41b54429716
Create Date: 2026-12-23 20:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b8d4e2f1a9c3"
down_revision: str | None = "a41b54429716"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "uq_game_players_game_user", "game_players", ["game_id", "user_id"], unique=True
    )
    op.create_index(
        "uq_rounds_game_number", "rounds", ["game_id", "round_number"], unique=True
    )
    op.create_index(
        "uq_round_answers_round_user",
        "round_answers",
        ["round_id", "user_id"],
        unique=True,
    )
    op.create_index(
        "uq_player_cards_game_user", "player_cards", ["game_id", "user_id"], unique=True
    )


def downgrade() -> None:
    op.drop_index("uq_player_cards_game_user", table_name="player_cards")
    op.drop_index("uq_round_answers_round_user", table_name="round_answers")
    op.drop_index("uq_rounds_game_number", table_name="rounds")
    op.drop_index("uq_game_players_game_user", table_name="game_players")
