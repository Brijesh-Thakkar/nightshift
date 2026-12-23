"""The fixed list of actions from PRD section 7.1.

This only says which actions can be named. The policy engine will check the
arguments of each action, and nothing here can run one.
"""

from enum import StrEnum
from typing import Annotated

from pydantic import Field

from nightshift_core.model import StrictModel


class ActionName(StrEnum):
    ROLLBACK_DEPLOYMENT = "rollback_deployment"
    RESTART_DEPLOYMENT = "restart_deployment"
    SCALE_DEPLOYMENT = "scale_deployment"
    RAISE_RESOURCE_LIMIT = "raise_resource_limit"
    REVERT_CONFIG = "revert_config"
    SET_FEATURE_FLAG = "set_feature_flag"
    CREATE_APPROVED_INDEX = "create_approved_index"
    END_LONG_TRANSACTIONS = "end_long_transactions"
    QUARANTINE_MESSAGE = "quarantine_message"
    ESCALATE = "escalate"


type ArgumentName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
type ArgumentValue = bool | int | float | Annotated[str, Field(max_length=400)]


class Action(StrictModel):
    action: ActionName
    args: Annotated[dict[ArgumentName, ArgumentValue], Field(max_length=6)]
