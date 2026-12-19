"""`loregarden_record_visual_qa_result`: one visual review lane's structured verdict.

The tool is MCP's spelling of the `visual_qa_result_record` operation
(`services/operations/visual_qa_operations.py`), so its arguments and its
schema come from that operation's args model — which IS the record model — and
nothing here restates them.

Validated on write, as `record_ux_answers` is. A record half-read now and refused
only when the verdict reads it back would send the stage that comes after this
one back for something this lane did; refusing it here tells the lane, in the
same turn, exactly which rule it broke (`services.visual_qa_result`).
"""

from __future__ import annotations

from typing import Any

from loregarden.mcp.tool_ids import McpTool

VISUAL_QA_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.RECORD_VISUAL_QA_RESULT,
        "description": (
            "Record what a visual review lane compared, at what size, and what it found. The "
            "lane's claimed pass is held until a conforming record exists: state the viewports "
            "(one >= 1280 CSS px and one <= 430), both captures' dimensions in device pixels "
            "and their density (window.devicePixelRatio), a count or an explicit none at each "
            "severity, the accepted differences with reasons, console_errors (present even when "
            "empty), the baseline with pre-existing failures kept apart from new ones, and the "
            "capture_ids a review kit stored — never a filesystem path. When the workspace "
            "declares no instance template or runner, send outcome=not_captured with "
            "not_captured naming the slug and what is missing: that is reported as a non-pass, "
            "never as a green. A stage declares which of three surfaces its lane reviews, and "
            "the record says the same in surface: review_surface web_page is the default and "
            "the shape above, an instance of the ticket's workspace driven in a browser at the "
            "two widths. When the stage declares review_surface rendered_asset (images the "
            "change produces, such as sprite sheets), send surface=rendered_asset with no "
            "instance_template and no viewports, naming each image and its viewing scale in "
            "compared_regions. When the stage declares review_surface terminal (a command's own "
            "output), send surface=terminal with no instance_template and no viewports, stating "
            "the command, its exit code and the byte count on stdout and on stderr in the "
            "terminal block, and the decided refusal copy in decided_copy_compared. On a ticket "
            "whose design output names a surface, send built_surface "
            "too: it amends that design record with what you measured and your one-word "
            "disposition, so the promise and the build sit at one address. This tool takes "
            "no design field — those are the design stage's. Validated on write; the "
            "latest record wins."
        ),
    }
]
