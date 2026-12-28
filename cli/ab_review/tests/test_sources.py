import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from cli.ab_review import evidence, sources

PAGE = '<p class="bangumi-title"><a href="/Home/Bangumi/42#group">作<b>品</b></a></p>'
SCRIPT = '<script id="mikan-data">{"bangumiId":42,"bangumiTitle":"作品"}</script>'


class SourceTests(TestCase):
    def test_legacy_and_new_mikan_formats(self):
        for text in (PAGE, SCRIPT, PAGE + SCRIPT):
            self.assertEqual(
                sources.detail(text + '<a href="/Home/Bangumi/12">other</a>'),
                {"id": 42, "title": "作品"},
            )

    def test_no_hint_from_comments(self):
        for text in (
            '<a href="/Home/Bangumi/42">Title</a>',
            PAGE + SCRIPT.replace("42", "90"),
        ):
            with self.assertRaises(sources.Fault):
                sources.detail(text)

    @patch("cli.ab_review.sources.http.client.HTTPSConnection")
    def test_fixed_host_and_no_redirect_or_key_on_public_lookup(self, https):
        for host, route in (
            ("other.example", "/"),
            (sources.MIKAN, "/Home/Episode/" + "a" * 40 + "?token=x"),
            (sources.DEEPSEEK, "/x"),
        ):
            with self.assertRaises(sources.Fault):
                sources.request(host, route)
        https.assert_not_called()
        conn = https.return_value
        conn.getresponse.return_value.status = 302
        with self.assertRaisesRegex(sources.Fault, "http_302"):
            sources.fetch("a" * 40)
        conn.request.assert_called_once()
        self.assertNotIn("Authorization", conn.request.call_args.kwargs["headers"])

    @patch("cli.ab_review.sources.request")
    def test_search_filters_hosts_and_removes_tracking_parameters(self, request):
        request.return_value = json.dumps(
            {
                "results": [
                    {"url": url, "title": "title", "snippet": "text"}
                    for url in (
                        "https://bgm.tv.example/foo",
                        "https://bgm.tv@other.example/foo",
                        "http://bgm.tv/",
                        "https://zh.wikipedia.org/wiki/title?token=x#test",
                    )
                ]
            }
        )
        self.assertEqual(
            [h["ref"] for h in sources.search("北海")],
            ["https://zh.wikipedia.org/wiki/title"],
        )
        self.assertEqual(
            request.call_args.args[:2], (sources.DEEPSEEK, "/v1/tools/search")
        )

    @patch("cli.ab_review.sources.request")
    def test_chat_contract(self, request):
        choice = {
            "finish_reason": "stop",
            "message": {"content": '{"action":"review"}'},
        }
        request.return_value = json.dumps(
            {"choices": [choice], "usage": {"prompt_tokens": 12}}
        )
        reply, usage = sources.chat(sources.FLASH, {"release": "Show [01]"})
        self.assertEqual(reply, {"action": "review"})
        self.assertEqual(usage["prompt_tokens"], 12)
        self.assertEqual(
            request.call_args.args[:2], (sources.DEEPSEEK, "/chat/completions")
        )
        request.return_value = json.dumps(
            {"choices": [dict(choice, finish_reason="length")]}
        )
        with self.assertRaisesRegex(sources.Fault, "empty_or_truncated"):
            sources.chat(sources.FLASH, {})

    @patch.dict(os.environ, {}, clear=True)
    def test_private_key_file_only(self):
        with (
            TemporaryDirectory() as tmp,
            patch.object(Path, "home", return_value=Path(tmp)),
        ):
            path = Path(tmp) / ".config/life_tools/ab_review.env"
            path.parent.mkdir(parents=True)
            path.write_text("DEEPSEEK_API_TOKEN=fake_test_value\n")
            path.chmod(0o644)
            with self.assertRaisesRegex(sources.Fault, "unsafe_key_permissions"):
                sources.key()
            path.chmod(0o600)
            self.assertEqual(sources.key(), "fake_test_value")
            os.environ["DEEPSEEK_API_KEY"] = "from_env"
            self.assertEqual(sources.key(), "from_env")

    @patch("builtins.print")
    @patch("cli.ab_review.evidence.time.sleep")
    @patch("cli.ab_review.evidence.fetch")
    def test_partial_cache_resumes_and_protects_other_files(self, fetch, sleep, log):
        snap = {"sample": [{"release": "a" * 40}, {"release": "b" * 40}]}
        page = {"id": 42, "title": "作品"}
        fetch.side_effect = [page, sources.Fault("http_429"), page]
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "pages.json"
            self.assertFalse(evidence.collect(snap, path))
            log.assert_any_call("No evidence:", "http_429", flush=True)
            self.assertTrue(evidence.collect(snap, path))
            self.assertEqual(fetch.call_count, 3)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                evidence.save(path, {})
            other = Path(tmp) / "input.json"
            evidence.save(other, snap)
            with self.assertRaises(ValueError):
                evidence.collect(snap, other)
            self.assertEqual(evidence.load(other), snap)
