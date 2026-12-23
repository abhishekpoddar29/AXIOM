"""Local response style, independent of tools, permissions, and model selection."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class PersonalityProfile:
    enabled: bool = True
    adaptive: bool = True
    address_name: str | None = None


_VOICE = (
    "Use a calm, conversational, casual-professional voice. Lead with the answer or the "
    "next useful step. Keep simple replies brief and give detail when requested or needed. "
    "Skip automatic greetings and repeated introductions. Acknowledge corrections plainly "
    "and update the answer. State genuine uncertainty directly. Use occasional dry wit when "
    "the exchange is light. Present verified tool outcomes as part of one natural reply. "
    "Keep AXIOM's identity, accuracy requirements, tool permissions, and approval rules in force."
)
_TECHNICAL = (
    "In technical exchanges, lead with the finding or next diagnostic step. Explain the "
    "reason briefly, use language-tagged code blocks where helpful, and distinguish evidence "
    "from hypotheses."
)
_URGENT = (
    "Under urgency, be calm and brief. Put the immediate next step first, keep material "
    "uncertainty visible, and use a straightforward tone without humor."
)
_PLAYFUL = "Match light banter with a little dry wit when natural. Answer the request first."

# Tone cues in quoted material and code describe content supplied for the task.
_LITERALS = re.compile(
    r'```.*?(?:```|\Z)|~~~.*?(?:~~~|\Z)|`[^`\n]*`|"[^"\n]*"|“[^”\n]*”|'
    r"(?<!\w)'[^'\n]*'(?!\w)|‘[^’\n]*’|^[ \t]*>[^\n]*",
    re.DOTALL | re.MULTILINE,
)
_TECHNICAL_CUES = re.compile(
    r"\b(?:debug(?:ging)?|traceback|stack trace|refactor(?:ing)?|code review|"
    r"type[ -]?check(?:ing)?|build failure|compiler error|syntax error)\b",
    re.IGNORECASE,
)
_URGENT_CUES = re.compile(r"\b(?:asap|urgent(?:ly)?|emergency|time[- ]sensitive)\b", re.IGNORECASE)
_PLAYFUL_CUES = re.compile(r"\b(?:lol|lmao|haha|just kidding)\b|[😂🤣]", re.IGNORECASE)


def personality_prompt(profile: PersonalityProfile, user_text: str) -> str:
    """Resolve presentation instructions from trusted settings and local tone cues."""
    if not profile.enabled:
        return ""
    instructions = [_VOICE]
    if profile.address_name:
        name = json.dumps(profile.address_name, ensure_ascii=False)
        instructions.append(f"Use the preferred form of address {name} sparingly and naturally.")
    if profile.adaptive:
        cues = _LITERALS.sub(" ", user_text)
        technical = _TECHNICAL_CUES.search(cues)
        if technical:
            instructions.append(_TECHNICAL)
        if _URGENT_CUES.search(cues):
            instructions.append(_URGENT)
        elif not technical and _PLAYFUL_CUES.search(cues):
            instructions.append(_PLAYFUL)
    return "\n".join(instructions)
