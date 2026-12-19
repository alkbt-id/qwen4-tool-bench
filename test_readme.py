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
        schema_link = re.search(
            r"^\[Полная схема инструментов в запросе к OpenRouter\]"
            r"\(protocol\.json#L(\d+)-L(\d+)\)$",
            readme,
            re.M,
        )
        self.assertIsNotNone(system)
        self.assertIsNotNone(schema_link)
        protocol_text = Path(__file__).with_name("protocol.json").read_text(encoding="utf-8")
        tools = json.loads(protocol_text)["tools"]
        start, end = map(int, schema_link.groups())
        linked_lines = "\n".join(protocol_text.splitlines()[start - 1:end])
        self.assertEqual(json.loads("{" + linked_lines.strip().removesuffix(",") + "}"), {"tools": tools})

        tools_section = readme.split("### Инструменты\n", 1)[1].split("\n### ", 1)[0]
        functions = [tool["function"] for tool in tools]
        for function in functions:
            rows = re.findall(
                rf"^\| `{re.escape(function['name'])}\([^|]*` \|[^|]*\| (.*?) \|$",
                tools_section,
                re.M,
            )
            self.assertEqual(rows, [function["description"]])

        operation_intro, operation_table = tools_section.split(
            "| Операция | Аргументы | Описание в запросе |\n", 1
        )
        intro = operation_intro.strip().split("\n")[-1]
        rows = re.findall(r"^\| `[^|]* \|[^|]*\| (.*?) \|$", operation_table, re.M)
        query, = (function for function in functions if function["name"] == "query")
        operation = query["parameters"]["properties"]["steps"]["items"]["properties"]["op"]
        self.assertEqual(" ".join([intro, *rows]), operation["description"])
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
                self.assertEqual(body["tools"], tools)


if __name__ == "__main__":
    unittest.main()
