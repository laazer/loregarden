"""What a visual review stage looks at: a running web page, a rendered asset, or a terminal.

Its own module rather than a block in `enums.py`, which sits at the module size
cap; `models.domain.__init__` star-exports it like every sibling.
"""

from __future__ import annotations

from enum import StrEnum


class VisualReviewSurface(StrEnum):
    """The surface a `visual_qa` lane reviews, declared on the stage that runs it.

    Declared by the workflow template (`WorkflowStageDef.review_surface`), never
    chosen by the lane: a lane that could pick `RENDERED_ASSET` or `TERMINAL`
    could skip the browser on any ticket. `services.visual_qa_result` holds a
    record whose surface differs from its stage's.

    Each member carries its own answer to "does this surface drive an instance?"
    beside its value, because that question decides whether the lane's holds owe
    it a launchable instance template, and a member that inherited the answer
    from a default branch is exactly how a terminal review came to be held with
    no record it could honestly write (lg-carry-product-3292).
    """

    def __new__(cls, value: str, drives_an_instance: bool) -> VisualReviewSurface:
        member = str.__new__(cls, value)
        member._value_ = value
        member._drives_an_instance = drives_an_instance
        return member

    @property
    def drives_an_instance(self) -> bool:
        """Whether reviewing this surface launches an instance of the workspace.

        Asked by `visual_qa_result._surface_fault` (is the instance template it
        names one that resolves?) and by `visual_qa_result.visual_qa_environment_fault`
        (can a missing declaration be why nothing was looked at?). Asked HERE,
        once, rather than by comparing against one named member at each site: a
        comparison exempts every member nobody enumerated, and the exempted
        member gets a hold with no honest way out.
        """
        return self._drives_an_instance

    #: An instance of the ticket's workspace, driven in a browser at a desktop
    #: and a phone width. The default, and what every stage authored before this
    #: field existed decodes to.
    WEB_PAGE = ("web_page", True)
    #: Images the change produces (sprite sheets, their contact sheets, loops
    #: and in-scene previews), reviewed as rendered. No instance runs and no
    #: viewport applies; the record names what it compared and stores the
    #: captures it looked at.
    RENDERED_ASSET = ("rendered_asset", False)
    #: A terminal: a command, its exit code, and the bytes it wrote on stdout and
    #: stderr. No instance runs, no viewport applies and no screenshot exists; the
    #: record states the command, the exit code, each stream's byte count and the
    #: literal copy compared against the design output's decided text.
    TERMINAL = ("terminal", False)
