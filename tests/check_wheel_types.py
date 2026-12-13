"""Check the installed wheel's public imports from a separate project."""

import json
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory

CORE_IMPORTS = """\
from agents import Agent
from openai.types.responses import ResponseInputAudioFileParam
from turnspan import Server
from turnspan.agents import AgentContext, ResponseStreamConverter
from turnspan.agent_input import InputConverter
from turnspan.actions import Action, ActionConfig
from turnspan.attachments import AttachmentService, AttachmentFileStore, AttachmentRecordStore, PreparedUpload
from turnspan.diagnostics import (
    Delivery, Diagnostic, DiagnosticHandler, Operation as DiagnosticOperation, Outcome,
    OutcomeHandler, RequestOutcome, Stage, current_request_id,
)
from turnspan.errors import (
    ErrorCode, FailureCode, Recovery, TurnspanError, RequestError, StorageError,
    ApprovalError, ConfigurationError, ConflictError, NotFoundError, TurnSupersededError,
)
from turnspan.events import ThreadItemUpdatedEvent, ThreadStreamEvent
from turnspan.models import Attachment, ThreadMetadata
from turnspan.observability import TurnspanJSONFormatter, record_span_event
from turnspan.operations import CreateThread, Operation
from turnspan.protocol import BrowserReply, encode_message, encode_sse, parse_request, to_operation
from turnspan.requests import ChatKitReq
from turnspan.server import StreamingResult
from turnspan.store import (
    ApprovalThreadStore, ClientToolThreadStore, RetryTarget, ThreadPatch, ThreadStore,
)
from turnspan.store_checks import check_client_tool_store, check_thread_store
from turnspan.turns import ActionResult, ShowForm, RunAgent, ToolReview, Turn, TurnOutcome, WidgetActionTurn
from turnspan.widget_models import WidgetComponent, WidgetRoot
from turnspan.widget_stream import stream_widget

report: DiagnosticHandler = record_span_event
finished: OutcomeHandler = record_span_event


class AudioConverter(InputConverter):
    async def attachment_to_message_content(
        self, attachment: Attachment
    ) -> ResponseInputAudioFileParam:
        return {"type": "input_audio", "file_id": "file-synthetic"}
"""


def check_wheel_types(pyright: Path) -> None:
    if find_spec("pyright") is not None:
        raise RuntimeError("Pyright must run outside the consumer environment.")
    with TemporaryDirectory() as project_dir:
        project = Path(project_dir)
        (project / "consumer.py").write_text(CORE_IMPORTS, encoding="utf-8")
        (project / "pyrightconfig.json").write_text(
            json.dumps({
                "pythonVersion": "3.14",
                "reportPrivateImportUsage": "error",
            }),
            encoding="utf-8",
        )
        subprocess.run(
            [str(pyright.resolve()), "--pythonpath", sys.executable, "consumer.py"],
            cwd=project,
            check=True,
        )


if __name__ == "__main__":
    check_wheel_types(Path(sys.argv[1]))
