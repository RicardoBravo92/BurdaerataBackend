from __future__ import annotations

import secrets
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ws_manager import ws_manager
from app.models.game import Game
from app.models.game_player import GamePlayer
from app.models.player_card import PlayerCard
from app.models.round import Round
from app.models.round_answer import RoundAnswer
from app.models.user import User
from app.repositories.game_repository import game_repository
from app.repositories.user_repository import ensure_clerk_user
from app.services.card_service import card_service
from app.services.exceptions import (
    AllPlayersMustSubmitError,
    AlreadySubmittedError,
    GameAlreadyStartedError,
    GameFullError,
    GameNotFoundError,
    GameNotInProgressError,
    InvalidCardsError,
    JudgeCannotSubmitError,
    JudgeCannotWinError,
    NotEnoughPlayersError,
    NotGameHostError,
    NotInGameError,
    PlayerAlreadyInGameError,
    PlayerNotFoundError,
    RoundAlreadyFinishedError,
    RoundNotAcceptingAnswersError,
)


def _player_to_dict(
    p: GamePlayer, host_id: str, profile: User | None
) -> dict[str, Any]:
    return {
        "id": p.id,
        "game_id": p.game_id,
        "user_id": p.user_id,
        "score": p.score or 0,
        "is_host": p.user_id == host_id,
        "is_ready": False,
        "avatar_url": profile.avatar_url if profile else "",
        "profile": {"full_name": profile.full_name} if profile else None,
    }


def _answer_to_dict(a: RoundAnswer, profile: User | None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": a.id,
        "round_id": a.round_id,
        "user_id": a.user_id,
        "cards_used": list(a.cards_used or []),
        "final_text": a.final_text or "",
        "is_winner": bool(a.is_winner),
    }
    if getattr(a, "created_at", None):
        out["created_at"] = a.created_at.isoformat()
    if profile:
        out["user"] = {"full_name": profile.full_name}
    return out


async def _load_users_map(db: AsyncSession, user_ids: set[str]) -> dict[str, User]:
    if not user_ids:
        return {}
    result = await db.execute(select(User).where(User.id.in_(user_ids)))
    return {u.id: u for u in result.scalars().all()}


class GameService:
    async def _deal_cards(
        self, db: AsyncSession, game_id: str, players: list[GamePlayer]
    ) -> None:
        n = len(players)
        need = 10 * n
        if need > card_service.answer_count:
            raise ValueError("Not enough answer cards in pool")
        picked = card_service.get_random_answers(need)
        picked_ids = [a.id for a in picked]
        for i, p in enumerate(players):
            chunk = picked_ids[i * 10 : (i + 1) * 10]
            row = PlayerCard(user_id=p.user_id, game_id=game_id, cards=list(chunk))
            await game_repository.add(db, row)

    async def create_game(
        self,
        db: AsyncSession,
        user_id: str,
        max_players: int = 8,
        score_to_win: int = 7,
    ) -> Game:
        await ensure_clerk_user(db, user_id)
        code = ""
        for _ in range(10):
            # Use cryptographically secure random for game codes
            # 3 bytes = 6 hex chars, uppercase for readability
            candidate = secrets.token_hex(3).upper()
            if not await game_repository.code_exists(db, candidate):
                code = candidate
                break
        if not code:
            raise ValueError("Failed to generate unique game code")

        gid = str(uuid4())
        game = Game(
            id=gid,
            code=code,
            host_player_id=user_id,
            status="waiting",
            max_players=max_players,
            score_to_win=score_to_win,
            public=True,
        )
        await game_repository.add(db, game)
        gp = GamePlayer(id=str(uuid4()), game_id=gid, user_id=user_id, score=0)
        await game_repository.add(db, gp)
        try:
            await db.commit()
        except IntegrityError as e:
            await db.rollback()
            raise ValueError("Failed to generate unique game code") from e
        await db.refresh(game)

        await ws_manager.send_to_game(gid, "game_created", game.model_dump())
        return game

    async def get_game_by_id(
        self, db: AsyncSession, game_id: str, user_id: str | None = None
    ) -> Game | None:
        if user_id is not None and not await game_repository.get_player_row(
            db, game_id, user_id
        ):
            raise NotInGameError()
        return await game_repository.get_game_by_id(db, game_id)

    async def get_game_by_code(self, db: AsyncSession, code: str) -> Game | None:
        return await game_repository.get_game_by_code(db, code)

    async def join_game(
        self, db: AsyncSession, user_id: str, code_or_game_id: str
    ) -> Game:
        await ensure_clerk_user(db, user_id)
        game = await game_repository.resolve_game(db, code_or_game_id, lock=True)
        if not game:
            raise GameNotFoundError()

        if game.status != "waiting":
            raise GameAlreadyStartedError()

        if await game_repository.get_player_row(db, game.id, user_id):
            raise PlayerAlreadyInGameError()

        n = await game_repository.count_players(db, game.id)
        if n >= game.max_players:
            raise GameFullError()

        gp = GamePlayer(id=str(uuid4()), game_id=game.id, user_id=user_id, score=0)
        await game_repository.add(db, gp)
        try:
            await db.commit()
        except IntegrityError as e:
            await db.rollback()
            raise PlayerAlreadyInGameError() from e

        await ws_manager.send_to_game(
            game.id, "player_joined", {"user_id": user_id, "game": game.model_dump()}
        )
        return game

    async def get_game_players(
        self, db: AsyncSession, game_id: str, user_id: str | None = None
    ) -> list[dict[str, Any]]:
        if user_id is not None and not await game_repository.get_player_row(
            db, game_id, user_id
        ):
            raise NotInGameError()
        game = await game_repository.get_game_by_id(db, game_id)
        if not game:
            return []
        players = list(await game_repository.list_players(db, game_id))
        uids = {p.user_id for p in players}
        users = await _load_users_map(db, uids)
        return [
            _player_to_dict(p, game.host_player_id, users.get(p.user_id))
            for p in players
        ]

    async def start_game(self, db: AsyncSession, user_id: str, game_id: str) -> Round:
        game = await game_repository.get_game_by_id(db, game_id, lock=True)
        if not game:
            raise GameNotFoundError()
        if game.status != "waiting":
            raise GameAlreadyStartedError()

        players = list(await game_repository.list_players(db, game_id))
        if len(players) < 2:
            raise NotEnoughPlayersError()
        if not any(p.user_id == user_id for p in players):
            raise NotInGameError()
        if game.host_player_id != user_id:
            raise NotGameHostError()

        first_judge = players[0].user_id
        question = card_service.get_random_question()
        round_obj = Round(
            id=str(uuid4()),
            game_id=game_id,
            round_number=1,
            question_card_id=question.id,
            judge_user_id=first_judge,
            status="submitting",
            winning_answer_id=None,
        )
        await game_repository.add(db, round_obj)
        game.status = "playing"
        db.add(game)

        await self._deal_cards(db, game_id, players)
        try:
            await db.commit()
        except IntegrityError as e:
            await db.rollback()
            raise GameAlreadyStartedError() from e

        await ws_manager.send_to_game(
            game_id, "game_started", {"round": round_obj.model_dump()}
        )
        await ws_manager.send_to_game(game_id, "new_round", round_obj.model_dump())
        return round_obj

    async def get_last_round(
        self, db: AsyncSession, game_id: str, user_id: str | None = None
    ) -> Round | None:
        if user_id is not None and not await game_repository.get_player_row(
            db, game_id, user_id
        ):
            raise NotInGameError()
        return await game_repository.get_last_round(db, game_id)

    async def start_next_round(
        self, db: AsyncSession, user_id: str, game_id: str
    ) -> Round:
        game = await game_repository.get_game_by_id(db, game_id, lock=True)
        if not game:
            raise GameNotFoundError()
        if game.status != "playing":
            raise GameNotInProgressError()

        players = list(await game_repository.list_players(db, game_id))
        if not any(p.user_id == user_id for p in players):
            raise NotInGameError()
        if game.host_player_id != user_id:
            raise NotGameHostError()

        last = await game_repository.get_last_round(db, game_id)
        if not last:
            raise GameNotFoundError("Round not found")

        if last.status != "finished":
            raise RoundAlreadyFinishedError()

        next_num = last.round_number + 1
        judge_idx = (next_num - 1) % len(players)
        question = card_service.get_random_question()
        next_round = Round(
            id=str(uuid4()),
            game_id=game_id,
            round_number=next_num,
            question_card_id=question.id,
            judge_user_id=players[judge_idx].user_id,
            status="submitting",
            winning_answer_id=None,
        )
        await game_repository.add(db, next_round)
        try:
            await db.commit()
        except IntegrityError as e:
            await db.rollback()
            raise RoundAlreadyFinishedError() from e

        await ws_manager.send_to_game(game_id, "new_round", next_round.model_dump())
        return next_round

    async def create_round_answer(
        self, db: AsyncSession, round_id: str, user_id: str, cards_used: list[str]
    ) -> dict[str, Any]:
        round_obj = await game_repository.get_round(db, round_id)
        if not round_obj:
            raise GameNotFoundError("Round not found")
        game = await game_repository.get_game_by_id(db, round_obj.game_id, lock=True)
        if not game or game.status == "finished":
            raise GameNotInProgressError()
        if not await game_repository.get_player_row(db, round_obj.game_id, user_id):
            raise NotInGameError()
        if round_obj.status != "submitting":
            raise RoundNotAcceptingAnswersError()
        if round_obj.judge_user_id == user_id:
            raise JudgeCannotSubmitError()

        existing = await game_repository.get_answer_by_user(db, round_id, user_id)
        if existing:
            raise AlreadySubmittedError()

        clean = list(dict.fromkeys(c for c in cards_used if c))
        if not clean:
            raise InvalidCardsError("You must submit at least one card")

        row = await game_repository.get_player_cards_row(db, round_obj.game_id, user_id)
        if row is None:
            raise InvalidCardsError("You do not have a hand in this game")
        current = list(row.cards or [])
        for card_id in clean:
            if card_id not in current:
                raise InvalidCardsError("You do not have one of the submitted cards")

        ans = RoundAnswer(
            id=str(uuid4()),
            round_id=round_id,
            user_id=user_id,
            cards_used=clean,
            final_text=card_service.compose_answer_text(
                round_obj.question_card_id, clean
            ),
            is_winner=False,
        )
        await game_repository.add(db, ans)

        for card_id in clean:
            current.remove(card_id)

        used_ids = set(current)
        new_cards: list[str] = []
        attempts = 0
        while len(new_cards) < len(clean) and attempts < card_service.answer_count:
            attempts += 1
            card = card_service.get_random_answer()
            if card.id not in used_ids:
                new_cards.append(card.id)
                used_ids.add(card.id)

        if len(new_cards) < len(clean):
            raise InvalidCardsError("Not enough unused answer cards in pool")

        current.extend(new_cards)
        row.cards = current
        db.add(row)
        try:
            await db.commit()
        except IntegrityError as e:
            await db.rollback()
            raise AlreadySubmittedError() from e

        prof = await db.get(User, user_id)
        answer_data = _answer_to_dict(ans, prof)
        await ws_manager.send_to_game(
            round_obj.game_id, "answer_submitted", answer_data
        )
        return answer_data

    async def get_round_answers(
        self, db: AsyncSession, round_id: str, user_id: str | None = None
    ) -> list[dict[str, Any]]:
        round_obj = await game_repository.get_round(db, round_id)
        if not round_obj:
            raise GameNotFoundError("Round not found")
        if user_id is not None:
            if not await game_repository.get_player_row(db, round_obj.game_id, user_id):
                raise NotInGameError()
            if round_obj.status == "submitting":
                # During submission, only reveal the caller's own answer so
                # opponents' cards cannot be copied before judging.
                own = await game_repository.get_answer_by_user(db, round_id, user_id)
                answers = [own] if own else []
            else:
                answers = list(await game_repository.list_answers(db, round_id))
        else:
            answers = list(await game_repository.list_answers(db, round_id))
        uids = {a.user_id for a in answers}
        users = await _load_users_map(db, uids)
        return [_answer_to_dict(a, users.get(a.user_id)) for a in answers]

    async def select_winner(
        self,
        db: AsyncSession,
        user_id: str,
        round_id: str,
        winning_answer_id: str,
    ) -> dict[str, Any]:
        round_obj = await game_repository.get_round(db, round_id)
        if not round_obj:
            raise GameNotFoundError("Round not found")
        await game_repository.get_game_by_id(db, round_obj.game_id, lock=True)
        if round_obj.judge_user_id != user_id:
            raise JudgeCannotSubmitError()
        if round_obj.status == "finished":
            raise RoundAlreadyFinishedError()

        players_count = await game_repository.count_players(db, round_obj.game_id)
        answers = list(await game_repository.list_answers(db, round_id))
        if len(answers) < players_count - 1:
            raise AllPlayersMustSubmitError()

        answer = await game_repository.get_answer(db, winning_answer_id)
        if not answer or answer.round_id != round_obj.id:
            raise GameNotFoundError("Winning answer not found")
        if answer.user_id == round_obj.judge_user_id:
            raise JudgeCannotWinError()

        answer.is_winner = True
        round_obj.winning_answer_id = winning_answer_id
        round_obj.status = "finished"
        db.add(answer)
        db.add(round_obj)

        gplayer = await game_repository.get_player_row(
            db, round_obj.game_id, answer.user_id
        )
        if not gplayer:
            raise PlayerNotFoundError()

        gplayer.score = (gplayer.score or 0) + 1
        db.add(gplayer)

        await db.commit()

        await ws_manager.send_to_game(
            round_obj.game_id,
            "round_finished",
            {
                "round_id": round_obj.id,
                "winning_answer_id": winning_answer_id,
            },
        )

        game = await game_repository.get_game_by_id(db, round_obj.game_id)
        if (
            game
            and game.score_to_win is not None
            and gplayer.score >= game.score_to_win
        ):
            game.status = "finished"
            db.add(game)
            await db.commit()

            await ws_manager.send_to_game(
                game.id,
                "game_finished",
                {
                    "winner_user_id": answer.user_id,
                    "winner_score": gplayer.score,
                },
            )
        winner_profile = await db.get(User, answer.user_id)
        return _answer_to_dict(answer, winner_profile)

    async def get_player_cards(
        self, db: AsyncSession, game_id: str, user_id: str
    ) -> dict[str, Any]:
        if not await game_repository.get_player_row(db, game_id, user_id):
            raise NotInGameError()
        row = await game_repository.get_player_cards_row(db, game_id, user_id)
        cards = list(row.cards) if row and row.cards else []
        return {"game_id": game_id, "user_id": user_id, "cards": cards}

    async def leave_game(
        self, db: AsyncSession, user_id: str, game_id: str
    ) -> dict[str, Any]:
        game = await game_repository.get_game_by_id(db, game_id, lock=True)
        if not game:
            raise GameNotFoundError()
        if not await game_repository.get_player_row(db, game_id, user_id):
            raise NotInGameError()
        last_round = await game_repository.get_last_round(db, game_id)

        await game_repository.delete_player(db, game_id, user_id)
        await game_repository.delete_player_cards(db, game_id, user_id)
        await db.commit()

        game = await game_repository.get_game_by_id(db, game_id)
        players = list(await game_repository.list_players(db, game_id))
        remaining = len(players)

        # Hand over hosting so the game can continue (the host drives next rounds).
        if game and game.host_player_id == user_id and players:
            game.host_player_id = players[0].user_id
            db.add(game)

        # Reassign the judge if they left mid-round, preferring players who
        # have not submitted an answer yet (so the new judge can't self-vote).
        if (
            last_round
            and last_round.status != "finished"
            and last_round.judge_user_id == user_id
            and players
        ):
            answered = {
                a.user_id for a in await game_repository.list_answers(db, last_round.id)
            }
            candidates = [p for p in players if p.user_id not in answered] or players
            last_round.judge_user_id = candidates[0].user_id
            db.add(last_round)

        if game or last_round:
            await db.commit()

        await ws_manager.send_to_game(
            game_id, "player_left", {"user_id": user_id, "remaining": remaining}
        )
        # Only drop empty lobbies that never started. Played/finished games are
        # kept for history, stats, and rematch.
        if remaining == 0 and game and game.status == "waiting":
            await game_repository.delete_game_cascade(db, game_id)
            await ws_manager.send_to_game(game_id, "game_deleted", {"game_id": game_id})
        return {"success": True}


game_service = GameService()
