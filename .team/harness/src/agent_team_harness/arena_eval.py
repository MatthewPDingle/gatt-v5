from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class MatchResult:
    winner: str
    loser: str
    draw: bool = False


@dataclass(frozen=True)
class LadderEvaluation:
    ordered: bool
    rating_spread: float
    violations: list[tuple[str, str]]


def expected_score(rating_a: float, rating_b: float) -> float:
    return 1.0 / (1.0 + 10 ** ((rating_b - rating_a) / 400.0))


def update_pair(
    rating_a: float,
    rating_b: float,
    *,
    score_a: float,
    k_factor: float = 24.0,
) -> tuple[float, float]:
    exp_a = expected_score(rating_a, rating_b)
    exp_b = expected_score(rating_b, rating_a)
    next_a = rating_a + k_factor * (score_a - exp_a)
    next_b = rating_b + k_factor * ((1.0 - score_a) - exp_b)
    return next_a, next_b


def run_evaluation(
    *,
    initial_ratings: Mapping[str, float],
    matches: Sequence[MatchResult],
    k_factor: float = 24.0,
) -> dict[str, float]:
    ratings = {name: float(value) for name, value in initial_ratings.items()}

    for match in matches:
        if match.winner not in ratings:
            raise KeyError(f"unknown winner: {match.winner}")
        if match.loser not in ratings:
            raise KeyError(f"unknown loser: {match.loser}")
        if match.winner == match.loser:
            raise ValueError("winner and loser must be different bots")

        score_winner = 0.5 if match.draw else 1.0
        next_winner, next_loser = update_pair(
            ratings[match.winner],
            ratings[match.loser],
            score_a=score_winner,
            k_factor=k_factor,
        )
        ratings[match.winner] = next_winner
        ratings[match.loser] = next_loser

    return ratings


def evaluate_ladder(
    ratings: Mapping[str, float],
    *,
    expected_order: Sequence[str],
    min_spread: float,
) -> LadderEvaluation:
    violations: list[tuple[str, str]] = []

    for index, stronger in enumerate(expected_order):
        stronger_rating = ratings[stronger]
        for weaker in expected_order[index + 1 :]:
            weaker_rating = ratings[weaker]
            if stronger_rating <= weaker_rating:
                violations.append((stronger, weaker))

    if not expected_order:
        spread = 0.0
    else:
        strongest = ratings[expected_order[0]]
        weakest = ratings[expected_order[-1]]
        spread = strongest - weakest

    ordered = not violations and spread >= min_spread
    return LadderEvaluation(ordered=ordered, rating_spread=spread, violations=violations)
