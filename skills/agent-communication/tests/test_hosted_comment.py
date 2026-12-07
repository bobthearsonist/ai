import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from hosted_comment import format_comment, publish


PREFIX = "\U0001f916 Agent: "
ADO_SHA = "9a1b2c3d4e5f678901234567890abcdef1234567"
GITHUB_SHA = "1234abcdef00112233445566778899aabbccddee"
ADO_COMMIT = f"https://dev.azure.com/example/Engineering/_git/launchpad/commit/{ADO_SHA}"
GITHUB_COMMIT = f"https://github.com/example/client/commit/{GITHUB_SHA}"
ADO_PR = "https://dev.azure.com/example/Engineering/_git/launchpad/pullrequest/42"
GITHUB_PR = "https://github.com/example/backend/pull/17"


class CommentFormatting(unittest.TestCase):
    def test_legacy_reply_gets_one_prefix_and_two_repository_specific_links(self):
        text = 'Agent: Done in {{commit:9a1b2c3}} and {{commit:1234abc}}. Use "${SPINE_MEMORY:-14g}".'
        expected = (
            PREFIX + f"Done in [9a1b2c3]({ADO_COMMIT}) and [1234abc]({GITHUB_COMMIT})."
            ' Use "${SPINE_MEMORY:-14g}".'
        )
        self.assertEqual(format_comment(text, [ADO_COMMIT, GITHUB_COMMIT]), expected)
        self.assertEqual(format_comment(PREFIX + expected, []), expected)

    def test_unresolved_ambiguous_and_bare_references_are_refused(self):
        with self.assertRaisesRegex(ValueError, "exactly one"):
            format_comment("Done in {{commit:9a1b2c3}}.", [])
        with self.assertRaisesRegex(ValueError, "found 2"):
            format_comment("Done in {{commit:1234abc}}.", [
                GITHUB_COMMIT, GITHUB_COMMIT.replace("example/client", "fork/client"),
            ])
        with self.assertRaisesRegex(ValueError, "unlinked commit"):
            format_comment("Agent: Done in 9a1b2c3.", [])
        with self.assertRaisesRegex(ValueError, "full object ID"):
            format_comment("Done in {{commit:9a1b2c3}}.", [ADO_COMMIT[:-(40 - 7)]])
        with self.assertRaisesRegex(ValueError, "does not match"):
            format_comment(f"Done in [9a1b2c3]({GITHUB_COMMIT}).", [])

    def test_bot_and_code_block_keep_their_intended_content(self):
        text = "```sh\ngit show 9a1b2c3\n```"
        self.assertEqual(format_comment(text, []), PREFIX + "\n\n" + text)
        self.assertEqual(format_comment(text, [], bot_identity=True), text)

    def test_cli_default_is_a_utf8_preview_without_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "body.md"
            path.write_text("Agent: Done in {{commit:9a1b2c3}}.", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(SCRIPTS / "hosted_comment.py"), "--body-file", str(path), "--commit-url", ADO_COMMIT],
                capture_output=True, check=True,
            )
        self.assertEqual(result.stdout.decode("utf-8"), PREFIX + f"Done in [9a1b2c3]({ADO_COMMIT}).\n")


class CommentPublishing(unittest.TestCase):
    def test_azure_reply_serializes_the_corrected_comment_as_ascii_json(self):
        body = PREFIX + f"Done in [9a1b2c3]({ADO_COMMIT})."

        def azure(args, *, cwd, check):
            self.assertTrue(check)
            self.assertIn("pullRequestThreadComments", args)
            self.assertIn("threadId=123", args)
            self.assertIn("POST", args)
            data = (Path(cwd) / args[args.index("--in-file") + 1]).read_bytes()
            self.assertIn(b"\\ud83e\\udd16 Agent: ", data)
            self.assertEqual(json.loads(data), {"content": body, "parentCommentId": 2, "commentType": 1})

        publish(ADO_PR, "123", 2, None, "Agent: Done in {{commit:9a1b2c3}}.", [ADO_COMMIT], run=azure)

    def test_azure_work_item_edit_uses_the_work_item_contract(self):
        def azure(args, *, cwd, check):
            self.assertIn("wit", args)
            self.assertIn("comments", args)
            self.assertIn("project=Example Team", args)
            self.assertIn("workItemId=42", args)
            self.assertIn("commentId=7", args)
            self.assertIn("PATCH", args)
            self.assertEqual(json.loads((Path(cwd) / "comment.json").read_bytes()), {"text": PREFIX + "Updated."})

        publish("https://example.visualstudio.com/Example%20Team/_workitems/edit/42", None, None, "7", "Updated.", run=azure)

    def test_github_edits_and_replies_use_the_correct_comment_routes(self):
        body = format_comment("Done in {{commit:1234abc}}.", [GITHUB_COMMIT])
        cases = (
            (None, "456", "PATCH", "repos/example/backend/issues/comments/456"),
            ("456", None, "POST", "repos/example/backend/pulls/17/comments/456/replies"),
        )
        for thread, comment, method, endpoint in cases:
            with self.subTest(method=method):
                run = Mock()
                publish(GITHUB_PR, thread, None, comment, body, run=run)
                args, = run.call_args.args
                data = run.call_args.kwargs["input"]
                self.assertIn(method, args)
                self.assertIn(endpoint, args)
                self.assertIn(b"\\ud83e\\udd16 Agent: ", data)
                self.assertEqual(json.loads(data), {"body": body})

    def test_unsupported_targets_and_invalid_thread_flags_cannot_send(self):
        run = Mock()
        with self.assertRaisesRegex(ValueError, "Unsupported publish target"):
            publish("https://gitlab.example/test/repo/-/merge_requests/1", None, None, None, "draft", run=run)
        with self.assertRaisesRegex(ValueError, "--parent"):
            publish(ADO_PR, "123", None, None, "draft", run=run)
        with self.assertRaisesRegex(ValueError, "unlinked commit"):
            publish(ADO_PR, "123", 2, None, "Agent: Done in 9a1b2c3.", run=run)
        run.assert_not_called()
