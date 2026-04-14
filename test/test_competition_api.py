import unittest

from src.core.competition_api import (
    CompetitionChallenge,
    build_competition_target,
    extract_flag_candidates,
    select_challenge_portfolio,
)


def _challenge(code: str, difficulty: str, *, solved: bool = False) -> CompetitionChallenge:
    return CompetitionChallenge(
        code=code,
        title=code,
        difficulty=difficulty,
        description=f"{difficulty} target",
        level=1,
        total_score=100,
        total_got_score=100 if solved else 0,
        flag_count=1,
        flag_got_count=1 if solved else 0,
        hint_viewed=False,
        instance_status="stopped",
        entrypoint=(),
    )


class CompetitionApiTests(unittest.TestCase):
    def test_selects_hard_medium_easy_portfolio(self) -> None:
        selected = select_challenge_portfolio(
            [_challenge("e1", "easy"), _challenge("m1", "medium"), _challenge("h1", "hard")],
            active_runs={},
            limit=3,
        )
        self.assertEqual([item.code for item in selected], ["h1", "m1", "e1"])

    def test_fills_missing_slots_with_harder_challenges_first(self) -> None:
        selected = select_challenge_portfolio(
            [
                _challenge("h1", "hard"),
                _challenge("h2", "hard"),
                _challenge("m1", "medium"),
            ],
            active_runs={},
            limit=3,
        )
        self.assertEqual([item.code for item in selected], ["h1", "m1", "h2"])

    def test_respects_existing_active_difficulty_slots(self) -> None:
        selected = select_challenge_portfolio(
            [
                _challenge("e1", "easy"),
                _challenge("e2", "easy"),
                _challenge("m1", "medium"),
                _challenge("h1", "hard"),
            ],
            active_runs={"h1": {"difficulty": "hard"}},
            limit=3,
        )
        self.assertEqual([item.code for item in selected], ["m1", "e1"])

    def test_build_target_includes_hint_and_entrypoints(self) -> None:
        target = build_competition_target(
            _challenge("h1", "hard"),
            entrypoints=["http://127.0.0.1:8080"],
            hint="check /admin",
        )
        self.assertIn("challenge_code: h1", target)
        self.assertIn("http://127.0.0.1:8080", target)
        self.assertIn("check /admin", target)

    def test_extract_flag_candidates_deduplicates_from_result_payload(self) -> None:
        flags = extract_flag_candidates(
            {
                "flag": "FLAG{one}",
                "flags": ["flag{two}", "FLAG{one}"],
                "result": {"notes": "possible flag{three}"},
            }
        )
        self.assertEqual(flags, ["FLAG{one}", "flag{two}", "flag{three}"])


if __name__ == "__main__":
    unittest.main()
