"""What a system is told and allowed. The agent, its ablations, B3 and B4 differ here.

They share one loop, so they have the same model, tools and limits (PRD section 8.3).
"""

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property

from nightshift_agent.gateway.messages import ToolSpec
from nightshift_agent.ledger import UPDATE
from nightshift_agent.prompts import load_prompt
from nightshift_agent.reader import CLAIMS, REVIEW
from nightshift_agent.submission import SUBMIT
from nightshift_agent.tools import telemetry_tools
from nightshift_telemetry.answer import compact
from nightshift_telemetry.toolbox import Toolbox

# What our own code says during a run. Every method uses the same words.
FINISH = load_prompt("finish")
CONTINUE = load_prompt("continue")
REPEAT = load_prompt("repeat")
READER = load_prompt("second_reader")
READER_START = load_prompt("second_reader_start")


@dataclass(frozen=True)
class Opening:
    """A tool that our code calls before the first turn.

    Live data may only stand in a tool result (PRD section 6.6), so what the model gets
    at the start has to look like one. `build` returns the content.
    """

    name: str
    description: str
    build: Callable[[Toolbox], str]

    @property
    def spec(self) -> ToolSpec:
        return CLAIMS.model_copy(
            update={"name": self.name, "description": self.description}
        )


@dataclass(frozen=True)
class Method:
    name: str
    system: str
    start: str
    opening: Opening | None = None
    telemetry: bool = True  # Whether it may call the telemetry tools.
    ledger: bool = False  # Whether an answer needs the groundwork in ledger.py.
    checks: bool = False  # The verifier and the second reader.
    one_call: bool = False

    @cached_property
    def tools(self) -> tuple[ToolSpec, ...]:
        """Always in this order, because a changed list can't be read from a cache."""
        return (
            *((self.opening.spec,) if self.opening else ()),
            *(telemetry_tools() if self.telemetry else ()),
            *((UPDATE,) if self.ledger else ()),
            SUBMIT,
        )

    @cached_property
    def prompt_sha256(self) -> str:
        """Hash everything fixed that a model is told, the tools too."""
        texts = [self.system, self.start, FINISH, CONTINUE, REPEAT]
        tools = [*self.tools]
        if self.checks:
            texts += [READER, READER_START]
            tools += [CLAIMS, REVIEW]
        whole = json.dumps([texts, [tool.model_dump() for tool in tools]])
        return hashlib.sha256(whole.encode()).hexdigest()


def triage_opening(*, hint: bool = True) -> Opening:
    """Step 1 of the pipeline. Section 8.5 measures whether the hint helps."""

    def build(toolbox: Toolbox) -> str:
        alert = toolbox.call("get_alert_context", {}).content
        graph = toolbox.call("get_service_graph", {}).content
        found: dict[str, object] = {
            "alert_context": json.loads(alert),
            "service_graph": json.loads(graph),
        }
        if hint:
            triage = toolbox.triage()
            found["hint"] = {
                "label": triage.ranking_label,
                "ranking": [
                    {"component": item.component, "score": item.score}
                    for item in triage.ranking
                ],
            }
        return compact(found)

    return Opening(
        "get_triage",
        "The alert, the service graph and what code found out before you started."
        " Already called for you.",
        build,
    )


NIGHTSHIFT = Method(
    name="nightshift",
    system=load_prompt("nightshift"),
    start=load_prompt("start"),
    opening=triage_opening(),
    ledger=True,
    checks=True,
)
