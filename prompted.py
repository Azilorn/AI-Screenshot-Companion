"""Whether a hook call is a prompt that has nothing to do with us. The prompt hook runs before every
prompt the person sends, so this is looked at before anything else is loaded.
"""

import json
import re

# What the link of "New Claude session" puts into the first prompt.
REFERENCE = re.compile(r"\bASC-[0-9a-f]{16}\b")


def nothing_to_do(raw: bytes) -> bool:
    try:
        given = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        return False
    if not isinstance(given, dict) or given.get("hook_event_name") != "UserPromptSubmit":
        return False
    prompt = given.get("prompt")
    return not (isinstance(prompt, str) and REFERENCE.search(prompt))
