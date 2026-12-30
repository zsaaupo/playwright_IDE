import json

from .provider import ProviderProblem
from .workspace_tools import ACTION_PREFIX, MAX_CALLS_PER_ROUND

ACTION_MARKER = ACTION_PREFIX.removesuffix("\n")


def decode_first_action_batch(payload):
    actions, end = json.JSONDecoder().raw_decode(payload)
    trailing = payload[end:].lstrip(" \t")
    if trailing and not trailing.startswith(("\n", "\r\n")):
        raise ProviderProblem("Unexpected text on the same line as the workspace request.")
    return actions


def parse_actions(reply, *, decode=json.loads):
    if not reply.startswith(ACTION_MARKER):
        raise ProviderProblem("The workspace request is missing its EQA_ACTIONS marker.")
    payload = reply.removeprefix(ACTION_MARKER).strip().removeprefix(":").lstrip()
    if payload.startswith("```"):
        fence, opening_break, fenced_payload = payload.partition("\n")
        enclosed, closing_break, closing_fence = fenced_payload.rpartition("\n")
        if (
            not opening_break or not closing_break
            or fence.rstrip() not in {"```", "```json"} or closing_fence.strip() != "```"
        ):
            raise ProviderProblem("The workspace request has an incomplete or invalid JSON code fence.")
        payload = enclosed.strip()
    try:
        actions = decode(payload)
    except json.JSONDecodeError as error:
        raise ProviderProblem(
            f"Invalid workspace JSON at line {error.lineno}, column {error.colno}: {error.msg}."
        ) from error
    except (ValueError, RecursionError) as error:
        raise ProviderProblem("The model returned an unreadable workspace request.") from error
    if not isinstance(actions, list) or not 1 <= len(actions) <= MAX_CALLS_PER_ROUND:
        raise ProviderProblem("The model returned an invalid number of workspace calls.")
    return actions


class WorkspaceProtocol:
    def instructions(self, proposals, round_index):
        return ""

    def recognizes(self, reply):
        return reply.startswith(ACTION_MARKER)

    def parse(self, reply):
        return parse_actions(reply)

    def preserve_staged_drafts(self, proposals):
        return False

    def retry_message(self, error, reply, round_index, max_rounds):
        return None
