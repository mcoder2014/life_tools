import json
import unittest
from unittest.mock import Mock

from cli.ab_review import identify as ab
from cli.ab_review import sources

RULE = {
    "id": 7,
    "title": "北海旅人",
    "aliases": ["Northbound", "北海の旅人"],
    "season": 2,
    "offset": -12,
    "kind": "episode",
}
TITLE = "[Group] Northbound - 19 [1080p]"
ANSWER = {"action": "choose", "candidate": "C1", "season": 2, "episode": 19}
PAGE = {"id": 28, "title": "北海旅人 第二季"}
BINDING = {
    "source_title": PAGE["title"],
    "rules": [7],
    "title": RULE["title"],
    "season": 2,
    "offset": -12,
}


def fake(*answers):
    io = Mock()
    io.chat.side_effect = [(answer, {"prompt_tokens": 10}) for answer in answers]
    io.search.return_value = [
        {"ref": "https://bgm.tv/subject/1", "title": "Northbound"}
    ]
    return io


class TitleTests(unittest.TestCase):
    def test_mixed_languages(self):
        for title, expected in [
            (TITLE, (None, 19)),
            ("[组] 海 第０８話 [1080p]", (None, 8)),
            ("Show S02E03.mkv", (2, 3)),
            ("Show 3rd Season [15v2]", (3, 15)),
            ("Show II 第三季 第1080集", (3, 1080)),
            ("Show [1122]", (None, 1122)),
        ]:
            with self.subTest(title=title):
                self.assertEqual(ab.numbers(title), expected)

    def test_unclear_numbers(self):
        for title in (
            "Show [01-12]",
            "Show [12.5]",
            "S01E01-E02",
            "合集 [01]",
            "SP1 [01]",
            "[2025]",
            "[1080]",
            "S02 Season 3 [04]",
            "Show [05][06]",
            "Show [00]",
            "[1080p]",
        ):
            with self.subTest(title=title):
                self.assertEqual(ab.numbers(title), (None, None))

    def test_different_groups_share_one_identity(self):
        works = ab.catalog(
            [RULE, dict(RULE, id=8, aliases=["Nord"]), dict(RULE, id=9, kind="special")]
        )
        self.assertEqual(len(works), 1)
        self.assertEqual(works[0]["rules"], [7, 8])
        self.assertIn("Nord", works[0]["aliases"])

    def test_limit_short_keywords(self):
        works = ab.catalog(
            [
                dict(RULE, id=i, title="旅人" + str(i), aliases=["旅人"])
                for i in range(8)
            ]
            + [RULE]
        )
        self.assertEqual(ab.rank(TITLE, works, 1)["C1"]["title"], RULE["title"])

    def test_season_cannot_carry_free_text(self):
        with self.assertRaises(ValueError):
            ab.catalog([dict(RULE, season="untrusted")])

    def test_typed_answer_only(self):
        for changes in (
            {"candidate": "C99"},
            {"season": 3},
            {"episode": True},
            {"episode": -1},
            {"path": "../other"},
            {"episode": 2.0},
        ):
            with self.subTest(changes=changes), self.assertRaises(sources.Fault):
                ab.parse_answer(
                    dict(ANSWER, **changes), ab.rank(TITLE, ab.catalog([RULE]))
                )


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.works = ab.catalog([RULE])
        self.result = ab.predict(TITLE, self.works, io=fake(ANSWER))
        self.rules = {7: RULE}

    def check(self, result=None, rule=7, page=PAGE, binding=BINDING):
        return ab.check(result or self.result, rule, page, {"28": binding}, self.rules)

    def test_blind_evidence(self):
        io = fake(ANSWER)
        result = ab.predict(TITLE, self.works, io=io)
        io.search.assert_not_called()
        model, payload = io.chat.call_args.args
        self.assertEqual(model, sources.FLASH)
        self.assertEqual(set(payload), {"release", "can_search", "candidates"})
        self.assertEqual(
            set(payload["candidates"]["C1"]), {"title", "season", "aliases"}
        )
        self.assertNotIn("offset", json.dumps(payload))
        self.assertEqual(self.check(result), "identity_match")

    def test_light_no_search(self):
        io = fake({"action": "search"})
        self.assertEqual(
            ab.predict(TITLE, self.works, "light", io)["error"], "model_unsure"
        )
        io.search.assert_not_called()

    def test_balanced_search_only_once(self):
        io = fake({"action": "search"}, ANSWER)
        result = ab.predict(TITLE, self.works, io=io)
        self.assertEqual(self.check(result), "identity_match")
        io.search.assert_called_once_with("Northbound - 19 [1080p]")
        self.assertEqual(io.chat.call_count, 2)
        self.assertFalse(io.chat.call_args.args[1]["can_search"])

    def test_thorough_needs_agreement(self):
        io = fake(ANSWER, dict(ANSWER, episode=20))
        self.assertEqual(
            ab.predict(TITLE, self.works, "thorough", io)["error"], "model_disagreement"
        )
        self.assertEqual(io.chat.call_args.args[0], sources.PRO)
        self.assertEqual(
            ab.predict(
                TITLE, self.works, "thorough", fake({"action": "search"}, ANSWER)
            )["error"],
            "no_consensus",
        )

    def test_episode_requires_local_number(self):
        self.assertEqual(
            self.check(ab.predict("Show [20]", self.works, "light", fake(ANSWER))),
            "episode_uncertain",
        )
        self.assertEqual(
            self.check(ab.predict("Show S01E19", self.works, "light", fake(ANSWER))),
            "season_conflict",
        )

    def test_wrong_season_even_if_model_and_rule_agree(self):
        self.assertEqual(
            self.check(page=dict(PAGE, title="北海旅人 第三季"), binding=None),
            "source_season_conflict",
        )

    def test_missing_sources_and_catalog(self):
        self.assertEqual(self.check(page=None), "no_source")
        self.assertEqual(self.check(page=dict(PAGE, id=29)), "needs_binding")
        self.assertEqual(
            self.check(binding=dict(BINDING, source_title="other")), "source_changed"
        )
        self.assertEqual(
            self.check(binding=dict(BINDING, rules=[])), "no_eligible_rule"
        )
        self.assertEqual(
            self.check(binding=dict(BINDING, rules=[2])), "identity_conflict"
        )

    def test_old_rule_and_missing_assignment(self):
        self.assertEqual(self.check(rule=8), "source_conflict")
        self.assertEqual(self.check(rule=None), "unassigned")
        self.assertEqual(
            self.check(rule=8, binding=dict(BINDING, rules=[7, 8])), "ab_conflict"
        )

    def test_offset_cannot_be_guessed(self):
        self.assertEqual(self.check(binding=dict(BINDING, offset=0)), "stale_binding")
        self.rules[7] = dict(RULE, season_offset=1)
        self.assertEqual(self.check(), "stale_binding")
        self.rules[7] = dict(RULE, offset=-24)
        self.assertEqual(
            self.check(binding=dict(BINDING, offset=-24)), "offset_uncertain"
        )

    def test_rejects_unsafe_input_before_network(self):
        io = fake(ANSWER)
        for value in (
            "https://invalid.example",
            "/home/user/path",
            "passkey=secret",
            "a" * 40,
            "magnet:?x",
        ):
            self.assertEqual(
                ab.predict(value, self.works, io=io)["error"],
                "private_or_invalid_input",
            )
        io.chat.assert_not_called()
        io.search.assert_not_called()
