"""Check the README against the serialized first OpenRouter requests offline."""

import json
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from cloud import Client
from session import run_task


class RequestCaptured(Exception):
    """Stop the session before the offline transport returns a response."""


class ReadmeProtocolTest(unittest.TestCase):
    def test_first_request_for_both_questions_matches_readme(self):
        readme = Path(__file__).with_name("README.md").read_text(encoding="utf-8")
        system = re.search(r"^### Системный промпт\n\n```text\n(.*?)\n```$", readme, re.M | re.S)
        tools = re.search(
            r"^### Описания инструментов в запросе к OpenRouter\n.*?\n```json\n(.*?)\n```$",
            readme,
            re.M | re.S,
        )
        self.assertIsNotNone(system)
        self.assertIsNotNone(tools)
        questions_section = readme.split("## Что получает модель\n", 1)[1].split("\n## ", 1)[0]
        questions = re.findall(r"^- «(.*?)»$", questions_section, re.M)
        self.assertEqual(len(questions), 2)

        for target, question in zip((True, False), questions, strict=True):
            with self.subTest(question=question):
                client = Client("fp8", "mock-credential", 0.10)
                with patch.object(client._opener, "open", side_effect=RequestCaptured) as send:
                    with self.assertRaises(RequestCaptured):
                        run_task([], target, client.chat)
                    send.assert_called_once()
                request = send.call_args.args[0]
                self.assertEqual(request.full_url, "https://openrouter.ai/api/v1/chat/completions")
                body = json.loads(request.data)
                self.assertEqual(body["messages"], [
                    {"role": "system", "content": system.group(1)},
                    {"role": "user", "content": question},
                ])
                self.assertEqual(body["tools"], json.loads(tools.group(1)))


if __name__ == "__main__":
    unittest.main()
