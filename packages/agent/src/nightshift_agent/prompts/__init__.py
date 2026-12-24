"""Prompts are files, so that every change shows in the history (PRD section 6.6).

They are fixed text without blanks to fill in. Live data goes only into tool results.
"""

from importlib.resources import files


def load_prompt(name: str) -> str:
    text = files("nightshift_agent.prompts").joinpath(f"{name}.md").read_text("utf-8")
    return text.strip()
