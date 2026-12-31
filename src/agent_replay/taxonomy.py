"""Failure categories mined from archived sessions.

The ids are stable: reports, the MCP ``failure_stats`` tool and later eval tags
all use these strings. Add a category at the end; do not rename an existing one.
"""

from __future__ import annotations

from enum import StrEnum


class FailureCategory(StrEnum):
    API_ERROR = "api_error"
    TURN_ABORTED = "turn_aborted"
    TOOL_ERROR = "tool_error"
    TEST_FAILURE = "test_failure"
    PERMISSION_DENIED = "permission_denied"
    MISSING_PATH = "missing_path"
    USER_CORRECTION = "user_correction"
    INCOMPLETE = "incomplete"
    CONTEXT_PRESSURE = "context_pressure"


CATEGORY_HELP = {
    FailureCategory.API_ERROR: "The harness recorded an API or provider error.",
    FailureCategory.TURN_ABORTED: "A turn was interrupted, aborted, or ended with an error status.",
    FailureCategory.TOOL_ERROR: "A tool call failed or returned an error result.",
    FailureCategory.TEST_FAILURE: "A test run reported failures.",
    FailureCategory.PERMISSION_DENIED: "A tool hit a permission or access error.",
    FailureCategory.MISSING_PATH: "A tool could not find a file or path.",
    FailureCategory.USER_CORRECTION: "The user said the previous result was wrong or asked to retry.",
    FailureCategory.INCOMPLETE: "The session ended without a final answer after a user prompt.",
    FailureCategory.CONTEXT_PRESSURE: "The conversation was compacted, a sign the context window filled up.",
}
