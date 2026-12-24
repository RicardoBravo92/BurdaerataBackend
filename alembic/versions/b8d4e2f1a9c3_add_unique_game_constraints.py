"""add unique game constraints

Revision ID: b8d4e2f1a9c3
Revises: a41b54429716
Create Date: 2026-12-23 20:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b8d4e2f1a9c3"
down_revision: str | None = "a41b54429716"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UNIQUE_INDEXES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("uq_game_players_game_user", "game_players", ("game_id", "user_id")),
    ("uq_rounds_game_number", "rounds", ("game_id", "round_number")),
    ("uq_round_answers_round_user", "round_answers", ("round_id", "user_id")),
    ("uq_player_cards_game_user", "player_cards", ("game_id", "user_id")),
)


def _quote(bind: sa.engine.Connection, name: str) -> str:
    return bind.dialect.identifier_preparer.quote(name)


def _index_exists(bind: sa.engine.Connection, name: str, table: str) -> bool:
    return any(
        index["name"] == name for index in sa.inspect(bind).get_indexes(table)
    )


def _dedupe(
    bind: sa.engine.Connection, table: str, columns: tuple[str, ...]
) -> None:
    """Remove duplicate rows so unique indexes can be added to existing databases."""
    q_table = _quote(bind, table)
    q_cols = [_quote(bind, column) for column in columns]
    q_id = _quote(bind, "id")
    partition = ", ".join(q_cols)
    not_null = " AND ".join(f"{column} IS NOT NULL" for column in q_cols)

    # Keep the highest score when merging duplicate game_players entries.
    if table == "game_players":
        bind.execute(
            sa.text(
                f"UPDATE {q_table} SET score = ("
                f" SELECT MAX(d.score) FROM {q_table} d"
                f" WHERE d.game_id = {q_table}.game_id"
                f" AND d.user_id = {q_table}.user_id"
                f") WHERE {not_null}"
            )
        )

    bind.execute(
        sa.text(
            f"DELETE FROM {q_table} WHERE {q_id} IN ("
            f" SELECT {q_id} FROM ("
            f"  SELECT {q_id}, ROW_NUMBER() OVER ("
            f"   PARTITION BY {partition} ORDER BY {q_id}"
            f"  ) AS rn FROM {q_table} WHERE {not_null}"
            f" ) AS ranked WHERE rn > 1"
            f")"
        )
    )


def upgrade() -> None:
    bind = op.get_bind()
    for name, table, columns in _UNIQUE_INDEXES:
        # Databases created via create_all with the new models, or a partially
        # applied migration, may already have these indexes.
        if _index_exists(bind, name, table):
            continue
        _dedupe(bind, table, columns)
        op.create_index(name, table, list(columns), unique=True)


def downgrade() -> None:
    bind = op.get_bind()
    for name, table, _ in reversed(_UNIQUE_INDEXES):
        if _index_exists(bind, name, table):
            op.drop_index(name, table_name=table)
