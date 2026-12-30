import json

from apps.common.ai.protocol import WorkspaceProtocol


class CopilotWorkspaceProtocol(WorkspaceProtocol):
    def __init__(self):
        self.retry_round = None

    def instructions(self, proposals, round_index):
        if round_index != self.retry_round:
            return ""
        return (
            "Your previous workspace request contained extra content after the JSON. "
            "No actions from that request ran. Reissue only the intended actions. "
            "Use EQA_ACTIONS on its own line, followed by exactly one JSON array. "
            "End immediately after the array and wait for eQA to return the tool results. "
            "Use this workspace protocol for file access."
        )

    def retry_message(self, error, reply, round_index, max_rounds):
        cause = error.__cause__
        if (
            self.retry_round is not None or round_index + 1 >= max_rounds
            or not isinstance(cause, json.JSONDecodeError) or cause.msg != "Extra data"
        ):
            return None
        self.retry_round = round_index + 1
        return "Copilot appended extra content to its tool request. Asking for a clean request…"
