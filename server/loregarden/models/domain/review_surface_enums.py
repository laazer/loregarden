"""What a visual review stage looks at: a running web page, or a rendered asset.

Its own module rather than a block in `enums.py`, which sits at the module size
cap; `models.domain.__init__` star-exports it like every sibling.
"""

from __future__ import annotations

from enum import StrEnum


class VisualReviewSurface(StrEnum):
    """The surface a `visual_qa` lane reviews, declared on the stage that runs it.

    Declared by the workflow template (`WorkflowStageDef.review_surface`), never
    chosen by the lane: a lane that could pick `RENDERED_ASSET` could skip the
    browser on any ticket. `services.visual_qa_result` holds a record whose
    surface differs from its stage's.
    """

    #: An instance of the ticket's workspace, driven in a browser at a desktop
    #: and a phone width. The default, and what every stage authored before this
    #: field existed decodes to.
    WEB_PAGE = "web_page"
    #: Images the change produces (sprite sheets, their contact sheets, loops
    #: and in-scene previews), reviewed as rendered. No instance runs and no
    #: viewport applies; the record names what it compared and stores the
    #: captures it looked at.
    RENDERED_ASSET = "rendered_asset"
