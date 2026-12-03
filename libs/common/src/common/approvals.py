"""How a reply to an approval request is read, the same in the agent and the BFF."""

APPROVE_WORDS = frozenset({"approve", "approved", "yes", "ok", "y"})
REJECTED_BY_USER = "Rejected by the user."


def is_approval(text: str) -> bool:
    return text.strip().lower().rstrip(".!") in APPROVE_WORDS
