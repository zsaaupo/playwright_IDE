"""Literal source packets for Gemini QA writes and edits."""

import json

from apps.common.ai.protocol import WorkspaceProtocol, decode_first_action_batch, parse_actions
from apps.common.ai.provider import ProviderProblem


SOURCE_MARKER = "EQA_SOURCE"
SOURCE_END = "EQA_END_SOURCE"
EDIT_SEPARATOR = "EQA_REPLACE_WITH"

SOURCE_INSTRUCTIONS = """
For Gemini QA, batch independent reads in one EQA_ACTIONS JSON array. For a write or an edit,
use one EQA_SOURCE packet instead of putting source code in JSON. Use this format for a new file:

EQA_SOURCE
{"tool":"write_file","path":"tests/example.spec.ts"}
<complete file contents as literal text>
EQA_END_SOURCE

For an edit, read the file first, then use this format:

EQA_SOURCE
{"tool":"edit_file","path":"tests/example.spec.ts"}
<exact old text to match>
EQA_REPLACE_WITH
<replacement text>
EQA_END_SOURCE

Only the second line is JSON. Copy source literally, with ordinary newlines and backslashes.
Omit the angle-bracket examples and Markdown fences, and end immediately after EQA_END_SOURCE.
""".strip()


def parse_source_action(reply):
    if not reply.startswith(SOURCE_MARKER):
        raise ProviderProblem("The literal workspace request is missing its EQA_SOURCE marker.")
    payload = reply.removeprefix(SOURCE_MARKER).lstrip().removeprefix(":").lstrip()
    header, header_break, body = payload.partition("\n")
    lines = body.split("\n")
    if not header_break or len(lines) < 2 or lines[-1] != SOURCE_END:
        raise ProviderProblem("End the literal workspace request with EQA_END_SOURCE on its own line.")
    try:
        metadata = json.loads(header)
    except (ValueError, RecursionError) as error:
        raise ProviderProblem("The literal workspace request needs a valid JSON tool and path header.") from error
    if (
        not isinstance(metadata, dict) or metadata.keys() != {"tool", "path"}
        or metadata["tool"] not in ("write_file", "edit_file") or not isinstance(metadata["path"], str)
    ):
        raise ProviderProblem("Choose write_file or edit_file and provide the workspace path in the header.")

    source = lines[:-1]
    if any(line.removesuffix("\r") == SOURCE_END for line in source):
        raise ProviderProblem("Send only one literal workspace request per reply.")
    if metadata["tool"] == "write_file":
        return {**metadata, "content": "\n".join(source).removesuffix("\r")}

    separators = [index for index, line in enumerate(source) if line.removesuffix("\r") == EDIT_SEPARATOR]
    if len(separators) != 1:
        raise ProviderProblem("Separate the exact old text and replacement with EQA_REPLACE_WITH on its own line.")
    split = separators[0]
    return {
        **metadata,
        "old_text": "\n".join(source[:split]).removesuffix("\r"),
        "new_text": "\n".join(source[split + 1:]).removesuffix("\r"),
    }


class GeminiDraftProtocol(WorkspaceProtocol):
    def __init__(self):
        self.escape_retry_round = None

    def instructions(self, proposals, round_index):
        instructions = SOURCE_INSTRUCTIONS
        if round_index == self.escape_retry_round:
            instructions += (
                "\nThe previous workspace request failed JSON escape validation and no actions ran. "
                "Reissue the intended request, using EQA_SOURCE for write_file or edit_file."
            )
        if proposals:
            instructions += (
                "\nAlready staged for review: " + json.dumps([item["path"] for item in proposals])
                + ". Do not repeat completed work. If all requested drafts are staged, "
                "return EQA_QA_RESULT and the workflows JSON now, without tools."
            )
        return instructions

    def recognizes(self, reply):
        return reply.startswith(SOURCE_MARKER) or super().recognizes(reply)

    def parse(self, reply):
        if reply.startswith(SOURCE_MARKER):
            return [parse_source_action(reply)]
        # Gemini can append text after a complete batch. Only the first batch is actionable.
        return parse_actions(reply, decode=decode_first_action_batch)

    def preserve_staged_drafts(self, proposals):
        return bool(proposals)

    def retry_message(self, error, reply, round_index, max_rounds):
        cause = error.__cause__
        if (
            reply.startswith(SOURCE_MARKER) or self.escape_retry_round is not None or round_index + 1 >= max_rounds
            or not isinstance(cause, json.JSONDecodeError) or not cause.msg.startswith("Invalid \\")
        ):
            return None
        self.escape_retry_round = round_index + 1
        return "Gemini returned an invalid JSON escape. Retrying the request as literal source…"
