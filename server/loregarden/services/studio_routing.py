"""Classify-stage routing: pick the agent (and, with U5b, the branch) for a ticket."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

from loregarden.agents.registry import ORCHESTRATOR_PINNED_AGENTS, get_agent
from loregarden.core.stage_groups import (  # noqa: F401 — re-exported for existing import sites
    emptied_groups,
    group_members,
    group_would_be_emptied,
)
from loregarden.core.workflow_terminal import (  # noqa: F401 — re-exported for existing import sites
    TERMINAL_STAGE_KEY,
    find_terminal_stage,
    is_terminal_stage,
)
from loregarden.models.domain import (
    Artifact,
    ArtifactKind,
    ClassifyRoute,
    StageType,
    Ticket,
    WorkflowStageDef,
)
from loregarden.models.domain.enums import ClassifyBasis
from loregarden.services.workflow_service import resolve_ticket_stages
from sqlalchemy.orm import object_session
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

_SPECIALTY_SYNONYMS: dict[str, list[str]] = {
    # Deliberately narrow. Generic structural verbs — move, split, simplify,
    # clean — appear just as often in feature work, and a route that fires on
    # them would relabel new features as refactors. These words are the ones
    # that rarely describe anything else.
    "refactor": [
        "refactoring",
        "rename",
        "extract",
        "restructure",
        "consolidate",
        "deduplicate",
        "untangle",
    ],
    "frontend": [
        "ui",
        "component",
        "modal",
        "button",
        "page",
        "screen",
        "css",
        "style",
        "styling",
        "react",
        "client",
        "dialog",
        "tooltip",
        "layout",
        "render",
        "dom",
        "browser",
        "form",
        "dropdown",
        "menu",
        "tab",
        "widget",
    ],
    "backend": [
        "api",
        "endpoint",
        "server",
        "database",
        "db",
        "schema",
        "migration",
        "service",
        "route",
        "controller",
        "query",
        "auth",
        "middleware",
        "sql",
        "orm",
        "cron",
        "worker",
        "queue",
    ],
}


#: The source root a specialty's code lives under. A path the ticket names there
#: is direct evidence of where the work lands, and better evidence than any word:
#: a synonym counts once however often it appears, so a server-only ticket whose
#: criteria name eleven `server/` files but describe the toast they produce ("a
#: button", "rendered", "the client") was sent to the frontend implementer.
_SPECIALTY_PATH_ROOTS: dict[str, str] = {"backend": "server", "frontend": "client"}


def _source_paths(root: str, haystack: str) -> set[str]:
    """Distinct paths under `root/` that name source, not tooling.

    The segment after the root must start like a name: a dotfile
    (`server/.self-improve-restart`), `node_modules` or a glob (`client/**`, as
    in "no client/** change") says nothing about which specialist does the work.
    """
    pattern = r"(?<![\w/.-])" + re.escape(root) + r"/(?!node_modules\b)[a-z0-9_](?:[\w./-]*[\w/])?"
    return set(re.findall(pattern, haystack))


#: A directory segment that names a specialty at ANY depth. `backend`/`frontend`
#: are unambiguous wherever they sit (`asset_generation/web/backend/app.py` is
#: backend code), unlike `server`/`client`, which only mean the specialty as the
#: repo root: `vendor/client/src/a.ts` is a library's client module.
_SPECIALTY_PATH_SEGMENTS: dict[str, str] = {"backend": "backend", "frontend": "frontend"}

#: A whitespace-delimited run that could be a path, before it is judged one.
_PATH_CANDIDATE = re.compile(r"[^\s,;:()\[\]\"'`]*/[^\s,;:()\[\]\"'`]*")
_FILE_SEGMENT = re.compile(r"[\w-]+\.[a-z0-9]+")


def _path_tokens(haystack: str) -> list[str]:
    """Tokens in *haystack* that name a file or directory rather than prose.

    A slash alone does not make a path: "api/cli" and "page/component/route" are
    prose shorthand for a list of words, and those words are evidence. A token is
    a path when its last segment is a file (`style.png`, `app.py`), it ends with
    `/`, a segment is a code identifier (contains `_`), or it starts at a
    specialty root (`server/…`). Globs and `node_modules` are tooling, never paths.
    """
    tokens = []
    for raw in _PATH_CANDIDATE.findall(haystack):
        token = raw.rstrip(".")
        if "*" in token or "node_modules" in token or not token.strip("/"):
            continue
        segments = token.strip("/").split("/")
        if (
            _FILE_SEGMENT.fullmatch(segments[-1])
            or token.endswith("/")
            or any("_" in segment for segment in segments)
            or segments[0] in _SPECIALTY_PATH_ROOTS.values()
        ):
            tokens.append(token)
    return tokens


def _segment_paths(segment: str, haystack: str) -> set[str]:
    """Distinct path tokens with a directory segment named *segment*."""
    found = set()
    for token in _path_tokens(haystack):
        segments = token.strip("/").split("/")
        directories = segments[:-1] if _FILE_SEGMENT.fullmatch(segments[-1]) else segments
        if segment in directories:
            found.add(token)
    return found


def _specialty_paths(specialty: str, haystack: str) -> set[str]:
    """Distinct paths in *haystack* that are direct evidence for *specialty*."""
    paths: set[str] = set()
    root = _SPECIALTY_PATH_ROOTS.get(specialty)
    if root:
        paths |= _source_paths(root, haystack)
    segment = _SPECIALTY_PATH_SEGMENTS.get(specialty)
    if segment:
        paths |= _segment_paths(segment, haystack)
    return paths


def _prose(haystack: str) -> str:
    """*haystack* with every path that credits a specialty blanked out.

    A word inside such a path is the path's evidence, not prose: `web` in
    `asset_generation/web/backend/app.py` must not vote for a frontend lane that
    declares `web` while the path itself credits backend. A path that credits
    nothing (`api/client.ts`, relative to the client tree) keeps its words, since
    they are then the only evidence it carries.
    """
    specialties = _SPECIALTY_PATH_ROOTS.keys() | _SPECIALTY_PATH_SEGMENTS.keys()
    crediting = {path for spec in specialties for path in _specialty_paths(spec, haystack)}
    # Longest first, so a path is blanked whole before any path it contains.
    for path in sorted(crediting, key=len, reverse=True):
        haystack = re.sub(r"(?<![\w/.-])" + re.escape(path) + r"(?![\w/-])", " ", haystack)
    return haystack


def _scored_words(haystack: str) -> str:
    """The part of *haystack* whose words are routing evidence."""
    return _drop_negated_clauses(_prose(haystack))


def _path_hits(route: ClassifyRoute, haystack: str) -> int:
    paths: set[str] = set()
    for spec in route.specialties:
        paths |= _specialty_paths(spec.lower(), haystack)
    return len(paths)


#: A clause that opens on a negation excludes what it names: "No asset editor
#: page is added", "Never touch the client", "Do not alter the editor". An
#: optional criterion label ("ac-ui-39-00:") may precede it. `no-op` is a noun.
_EXCLUDING_CLAUSE = re.compile(
    r"\s*(?:[a-z][\w-]*:\s*)?"
    r"(?:no(?!-)|never|without|nothing|none|neither|nor|cannot|\w+n't"
    r"|(?:do|does|did|must|should|shall|will|may|can)\s+not)\b"
)
#: A clause that declares itself out of scope, wherever the words sit.
_OUT_OF_SCOPE = re.compile(r"\bout of (?:scope|this ticket)\b")
#: Where a clause ends: sentence punctuation before whitespace (so `app.py` and
#: `0.90` stay whole), a semicolon, a line break (each criterion is its own
#: line), or " but ", which turns a negation around ("no X but Y" is about Y).
_CLAUSE_END = re.compile(r"[.!?](?=\s|$)|;|\n|\bbut\b")


def _drop_negated_clauses(text: str) -> str:
    """Blank every clause that excludes work, so it scores for no route.

    "No asset-editor browser page or component is added" excludes frontend work;
    counting its words as frontend evidence is what sent the API/CLI-only
    blob-sprite-studio-227 to `implementation_frontend`. The rule: a clause (see
    `_CLAUSE_END`) is dropped whole when it OPENS on a negation or says it is out
    of scope.

    A negation in mid-clause is deliberately kept. There it qualifies the work
    rather than excluding it: "updating without page reload", "a continuous morph,
    not a hard show/hide", "a workspace view (not only a per-ticket tab)". Dropping
    from any negation onward moved 124 of 2,513 open tickets from
    `frontend_implementer` to `backend_implementer` on `studio-loregarden-tdd-v3`'s
    implement stage, Hive and omnibar work among them (live database, 2026-12-04).
    """
    kept: list[str] = []
    start = 0
    for end in [m.end() for m in _CLAUSE_END.finditer(text)] + [len(text)]:
        clause = text[start:end]
        if _EXCLUDING_CLAUSE.match(clause) or _OUT_OF_SCOPE.search(clause):
            clause = " " * len(clause)
        kept.append(clause)
        start = end
    return "".join(kept)


def _word_in_haystack(word: str, haystack: str) -> bool:
    pattern = r"\b" + re.escape(word.lower()) + r"\b"
    return re.search(pattern, haystack) is not None


#: Specialties whose synonyms are as good as the word itself.
#:
#: `refactor`'s list is curated to exactly that standard — see the comment on
#: `_SPECIALTY_SYNONYMS`, which left out every generic structural verb for this
#: reason. Nobody titles a refactor "Refactor…"; they title it "Extract the
#: retry loop out of the orchestration service", and that verb is the whole
#: signal. The `frontend`/`backend` lists are the opposite: broad by necessity,
#: because tickets say "button" and not "frontend", and breadth is where an
#: incidental hit comes from.
_PRECISE_SYNONYMS = frozenset({"refactor"})

#: A word the route itself declares is direct evidence about the domain. A
#: synonym from a broad list is weaker: weighting the two the same is what let
#: ONE incidental synonym decide a stage.
_DIRECT_HIT = 2
_SYNONYM_HIT = 1
#: What a route must score to take the choice away from the template's declared
#: default. One direct hit clears it; one synonym on its own does not.
_OVERRIDE_DEFAULT_SCORE = 2
#: Matching terms an unowned specialty needs before the stage refuses to
#: dispatch at all. Refusing is the stronger claim of the two, so it takes at
#: least as much evidence as overriding a default: a single domain word in a
#: title ("Needs a server change") is a passing mention, not a specialty.
_UNROUTEABLE_MIN_HITS = 2


@dataclass(frozen=True)
class _RouteMatch:
    """Weighted evidence for one route, and how much of it was direct."""

    score: int
    direct: int


def _route_match_score(route: ClassifyRoute, haystack: str) -> _RouteMatch | None:
    """Returns the route's weighted evidence if it is eligible, else None.

    Specialty is the hard gate: tickets rarely spell out an implementation
    language, but they do describe the domain (buttons, endpoints, etc.), so
    a specialty match is required whenever the route declares one. Language
    only contributes bonus score to break ties between otherwise-eligible
    routes — requiring it outright meant tickets that never mention
    "typescript"/"python"/etc. could never match any language-scoped route.

    Direct and synonym hits are counted separately because they are not equally
    good evidence — see `_DIRECT_HIT` and `ClassifyBasis`. Each distinct source
    path under the specialty's root (`_SPECIALTY_PATH_ROOTS`), or with a
    specialty-named directory segment (`_SPECIALTY_PATH_SEGMENTS`), is a direct
    hit. Words are read from `_scored_words`; paths from the whole text, since a
    criterion that names a file ("No literal remains in frontend/src/x.ts") puts
    the work there even when it is phrased as a negation.
    """
    path_hits = _path_hits(route, haystack)
    haystack = _scored_words(haystack)
    direct_specs = [spec for spec in route.specialties if _word_in_haystack(spec, haystack)]
    precise_specs = [
        word
        for spec in route.specialties
        if spec.lower() in _PRECISE_SYNONYMS
        for word in _SPECIALTY_SYNONYMS.get(spec.lower(), [])
        if _word_in_haystack(word, haystack)
    ]
    broad_specs = [
        word
        for spec in route.specialties
        if spec.lower() not in _PRECISE_SYNONYMS
        for word in _SPECIALTY_SYNONYMS.get(spec.lower(), [])
        if _word_in_haystack(word, haystack)
    ]
    if route.specialties and not (direct_specs or precise_specs or broad_specs or path_hits):
        return None

    lang_hits = [lang for lang in route.languages if _word_in_haystack(lang, haystack)]
    direct = len(direct_specs) + len(precise_specs) + len(lang_hits) + path_hits
    return _RouteMatch(
        score=_DIRECT_HIT * direct + _SYNONYM_HIT * len(broad_specs),
        direct=direct,
    )


def _specialty_evidence(haystack: str) -> dict[str, int]:
    """Hits in *haystack* for each specialty vocabulary this module knows.

    Roster-independent on purpose: it answers "what is this ticket about",
    which is the question a stage whose routes all miss cannot answer for
    itself.
    """
    haystack = _scored_words(haystack)
    evidence: dict[str, int] = {}
    for spec, synonyms in _SPECIALTY_SYNONYMS.items():
        words = [spec, *synonyms]
        evidence[spec] = sum(1 for word in words if _word_in_haystack(word, haystack))
    return evidence


def _routes_by_specialist(stage: WorkflowStageDef) -> bool:
    """Whether this stage's routes partition work between different specialists.

    `studio-loregarden-tdd-v3`'s `triage` does not: both its routes name
    `ticket_scoper`, and they split on ticket *size* (typo/docs work jumps
    ahead) rather than on domain. A stage like that has no specialty to be
    missing, and treating one as unowned would have called 217 live tickets
    unrouteable for wanting a backend specialist from a stage that never
    dispatches one.
    """
    return len({route.agent_id for route in stage.classify_routes if not route.default}) > 1


def _specialty_is_owned(stage: WorkflowStageDef, specialty: str) -> bool:
    """Whether any route here covers *specialty*.

    Declared specialties are the real answer. The agent id is the fallback for
    the route that declares none — which is every `default` route in the live
    templates, and `spike`'s default is `backend_implementer`, an agent that
    plainly owns backend work while saying nothing about it in routing data.
    Reading the id is a heuristic, and it is the conservative direction: it can
    only ever suppress an unrouteable verdict, never invent one.
    """
    for route in stage.classify_routes:
        if any(spec.lower() == specialty for spec in route.specialties):
            return True
        if specialty in (route.agent_id or "").lower():
            return True
    return False


def _unowned_specialty(stage: WorkflowStageDef, haystack: str) -> tuple[str, int]:
    """The specialty this ticket argues for that no route here covers.

    Returns ("", 0) whenever the stage has a candidate — including when the
    evidence is silent, which is ambiguity rather than a template defect and is
    what the declared default exists for. A specialty only counts as unowned if
    it outscores every specialty the roster does cover: a tie means the stage
    can field someone.
    """
    if not _routes_by_specialist(stage):
        return "", 0
    evidence = {spec: hits for spec, hits in _specialty_evidence(haystack).items() if hits}
    if not evidence:
        return "", 0
    owned = {spec for spec in evidence if _specialty_is_owned(stage, spec)}
    top, top_hits = max(evidence.items(), key=lambda item: item[1])
    if top in owned:
        return "", 0
    if top_hits < _UNROUTEABLE_MIN_HITS:
        return "", 0
    if any(hits >= top_hits for spec, hits in evidence.items() if spec in owned):
        return "", 0
    return top, top_hits


def _classify_haystack(ticket: Ticket) -> str:
    """Text used to score classify routes.

    Description is deliberately excluded: stage specs and rework notes accumulate
    both frontend and backend path mentions, which drowned title/AC signal and
    stuck server-only tickets on frontend_implementer (ticket 327).

    Each part is its own line, so a criterion without closing punctuation still
    ends its clause (`_CLAUSE_END`).
    """
    acceptance_criteria = ""
    try:
        acceptance_criteria = "\n".join(json.loads(ticket.acceptance_criteria_json or "[]"))
    except (TypeError, ValueError):
        # Routing still runs on title alone, but it runs on less signal than the
        # ticket actually carries — that has misrouted tickets before.
        logger.warning(
            "Unreadable acceptance_criteria_json on ticket %s; routing on title alone",
            ticket.id,
            exc_info=True,
        )

    return "\n".join([ticket.title or "", ticket.external_id or "", acceptance_criteria]).lower()


@dataclass(frozen=True)
class ClassifyDecision:
    """Which route a classify stage picked for a ticket, and on what evidence.

    `route` is None only for `UNROUTEABLE`, where the honest answer is that the
    stage has nobody to send this to. Every other basis names a route the stage
    can actually dispatch — `detail` says why it won, for the reader who has to
    trust it.
    """

    route: ClassifyRoute | None
    basis: ClassifyBasis
    detail: str = ""


def classify_decision(ticket: Ticket, stage: WorkflowStageDef) -> ClassifyDecision | None:
    """Resolve `stage`'s route for `ticket`, or None when it isn't classify-routed.

    Shared by the agent and branch resolvers so a stage's agent and its branch
    always come from the same route.
    """
    if stage.stage_type != "classify" or not stage.classify_routes:
        return None

    haystack = _classify_haystack(ticket)

    default_route: ClassifyRoute | None = None
    best_route: ClassifyRoute | None = None
    best_match: _RouteMatch | None = None
    for route in stage.classify_routes:
        if route.default:
            default_route = route
        match = _route_match_score(route, haystack)
        if match is not None and (best_match is None or match.score > best_match.score):
            best_route = route
            best_match = match

    # Content classification wins whenever the ticket's current text gives a
    # real keyword signal. Only fall back to the sticky next_agent hint when the
    # text is ambiguous — otherwise a stale hint left over from an earlier,
    # unrelated stage (e.g. next_agent stuck on "frontend_implementer" from a
    # prior route) permanently overrides a ticket that has since been correctly
    # reclassified to a different specialist. See loregarden #164 /
    # stale-next_agent classify loop.
    #
    # "Real" is the part that was missing. A lone synonym used to clear this bar
    # and beat a route the template had declared `default` — see ClassifyBasis.
    # A stage with no declared default has nothing better than its best match,
    # so one hit still decides there.
    threshold = _OVERRIDE_DEFAULT_SCORE if default_route is not None else 1
    if best_route is not None and best_match is not None and best_match.score >= threshold:
        return ClassifyDecision(
            best_route,
            ClassifyBasis.CONTENT,
            f"matched on {best_match.direct} declared term(s), score {best_match.score}",
        )

    # Checked before the pin, deliberately. The pin is written from the previous
    # dispatch, so on a ticket no route owns it is the wrong answer replaying
    # itself — which is how blob-procedural-sdf-25 ran five identical times.
    unowned, unowned_hits = _unowned_specialty(stage, haystack)
    if unowned:
        declared = sorted({spec for route in stage.classify_routes for spec in route.specialties})
        return ClassifyDecision(
            None,
            ClassifyBasis.UNROUTEABLE,
            f"this ticket reads as {unowned!r} work ({unowned_hits} matching terms) and no "
            f"route on stage {stage.key!r} covers that specialty — the routes cover "
            f"{', '.join(declared) or '(nothing)'} across agents "
            f"{', '.join(sorted({r.agent_id for r in stage.classify_routes if r.agent_id}))}. "
            f"Add a route for {unowned!r} to the workflow template, "
            f"or re-scope the ticket",
        )

    # The pin steers only when it names exactly ONE route. It carries an agent,
    # and an agent does not identify a route: `studio-loregarden-tdd-v3`'s triage
    # stage names `ticket_scoper` on both of its routes, one jumping to
    # `test-design` for typo/docs work and one running the full pipeline. Matching
    # on the agent returned whichever came first, so a pin meaning "the scoper
    # handles this" was read as "skip plan, plan-synthesis, ui-design and spec".
    #
    # Measured over 488 non-terminal tickets sitting on a classify stage: this
    # branch decided 471 of them (96%) and overrode the route the template marked
    # `default` in every single one. It was not breaking ties, it was the router.
    #
    # A pin that matches several routes expresses an opinion about the agent and
    # none about the branch, so it is not a routing decision and the fallback
    # below — content, then the declared default — answers instead. Where the
    # routes name distinct agents, which is every other classify stage in the
    # live templates, the pin is unambiguous and still steers: that is the rework
    # reroute (`apply_stage_route` on reject) sending work back to the specialist
    # who should redo it.
    next_agent = (ticket.next_agent or "").strip()
    if next_agent and get_agent(next_agent):
        matches = [route for route in stage.classify_routes if route.agent_id == next_agent]
        if len(matches) == 1:
            return ClassifyDecision(matches[0], ClassifyBasis.PIN, f"next_agent {next_agent!r}")

    # `default_route` first: a best match that failed the threshold above is
    # evidence too weak to override the default, and must not win by falling
    # through here instead.
    fallback = default_route or best_route or stage.classify_routes[0]
    return ClassifyDecision(fallback, ClassifyBasis.DEFAULT, "no route earned the choice")


def resolve_classify_route(ticket: Ticket, stage: WorkflowStageDef) -> tuple[str, str]:
    """The agent and skill `stage` dispatches for `ticket`.

    ("", "") when no route owns the work. Readers render that as a gap
    (`resolve_display_agent`); dispatch refuses it with the reason
    (`unrouteable_classify_detail`), rather than sending the ticket to an agent
    that will decline it and exit `succeeded`.
    """
    decision = classify_decision(ticket, stage)
    if decision is None:
        return stage.agent_id, stage.skill_name
    if decision.route is None:
        logger.warning(
            "Classify stage %r cannot route ticket %s: %s",
            stage.key,
            ticket.external_id or ticket.id,
            decision.detail,
        )
        return "", ""
    return decision.route.agent_id, decision.route.skill_name or stage.skill_name


def unrouteable_classify_detail(ticket: Ticket, stage: WorkflowStageDef) -> str:
    """Why `stage` has no route for `ticket`, or "" when it has one."""
    decision = classify_decision(ticket, stage)
    if decision is None or decision.basis is not ClassifyBasis.UNROUTEABLE:
        return ""
    return decision.detail


def resolve_classify_branch(ticket: Ticket, stage: WorkflowStageDef) -> str:
    """Stage key this ticket's classify route branches to, or "" for linear flow."""
    decision = classify_decision(ticket, stage)
    if decision is None or decision.route is None:
        return ""
    return decision.route.to_stage


def _resolve_next_agent_from_routes(
    ticket: Ticket,
    stage: WorkflowStageDef,
) -> tuple[str, str] | None:
    next_agent = (ticket.next_agent or "").strip()
    if not next_agent:
        return None

    if not get_agent(next_agent):
        return None

    if stage.classify_routes:
        for route in stage.classify_routes:
            if route.agent_id == next_agent:
                return next_agent, route.skill_name or stage.skill_name
        return None

    return next_agent, stage.skill_name or ""


def _resolve_next_agent_override(ticket: Ticket, stage: WorkflowStageDef) -> tuple[str, str] | None:
    if not (stage.agent_id or "").strip() and stage.stage_type not in {
        "classify",
        "gate",
        "parallel",
    }:
        return None

    next_agent = (ticket.next_agent or "").strip()
    if not next_agent or stage.stage_type in {"parallel", "gate"}:
        return None

    if not get_agent(next_agent):
        return None

    if stage.classify_routes:
        return _resolve_next_agent_from_routes(ticket, stage)

    if stage.stage_type == "classify":
        return _resolve_next_agent_from_routes(ticket, stage)

    if agent_is_overridable(stage):
        return next_agent, stage.skill_name or ""

    # A stage that names its own agent in the template keeps it. `next_agent` is a
    # sticky routing hint (specialist selection / reject-rework); on a standalone
    # stage start there is no advance/reconcile to refresh it, so it still holds
    # the *previous* stage's agent. Letting it override a fully-specified linear
    # stage silently ran the `learning` stage under `ac_gatekeeper` (run_43ea0c).
    # Only agentless/dynamic stages resolve their agent from the hint.
    if not stage.agent_id:
        return next_agent, stage.skill_name or ""

    return None


VERIFY_STAGE_TYPE = "verify"
PARALLEL_STAGE_TYPE = "parallel"

# The agent a verify stage runs when the template names none. Kept separate from
# the reviewers: a reviewer reads the change, a verifier has to exercise it.
DEFAULT_VERIFIER_AGENT = "verifier"


def is_parallel_stage(stage: WorkflowStageDef) -> bool:
    """Whether this stage fans out to ``parallel_agents`` instead of one agent.

    Every driver has to ask this before checking a stage out: a parallel stage
    has no single agent to resolve, so the members in ``stage.parallel_agents``
    are the unit of work. See ``services.parallel_stage``.
    """
    return stage.stage_type == PARALLEL_STAGE_TYPE


def is_agentless_stage(stage: WorkflowStageDef) -> bool:
    """Stages with no CLI agent (human gates, terminal markers)."""
    if stage.stage_type in {"classify", "gate", "parallel", VERIFY_STAGE_TYPE}:
        return False
    return not (stage.agent_id or "").strip()


def is_prunable_stage(stage: WorkflowStageDef) -> bool:
    """Whether a run may declare this stage won't-do while the workflow is live.

    The template stays static; what a run gets to decide is whether a stage the
    template already marked `optional` applies to *this* ticket. That is the
    whole of "pseudo-dynamic": pruning is offered per stage by the author, not
    claimed per run by the agent. A required stage is not prunable — otherwise
    an implementer could mark its own downstream review won't-do and the ticket
    would derive DONE, because `_derive_ticket_state` counts WONT_DO as
    resolved. To make a stage prunable, mark it optional in the template.

    The terminal stage is never prunable: pruning it removes the only stage that
    ends the workflow.
    """
    return bool(stage.optional) and not is_terminal_stage(stage)


def prunable_stage_keys(stages: list[WorkflowStageDef]) -> list[str]:
    """Keys of every prunable stage, in template order."""
    return [s.key for s in sorted(stages, key=lambda s: s.order) if is_prunable_stage(s)]


# Conditions a stage may declare via `skip_when`. Deliberately a closed, named
# vocabulary rather than an expression language: these are checked structurally
# against ticket fields, which the classify keyword matcher cannot express.
SKIP_CONDITIONS = (
    "has_description",
    "has_acceptance_criteria",
    "routed_as_light_work",
    "no_ui_work",
)

#: Path fragments that mark a plan as touching UI code. Measured 2026-10-09 over
#: 59 tickets that ran ui-design: all 4 that changed `client/` had a plan naming
#: one of these, and 53 never changed `client/` at all.
UI_PATH_MARKERS = ("client/", ".tsx")


def took_light_route(ticket: Ticket, stages: list[WorkflowStageDef]) -> bool:
    """Whether triage routed this ticket down a shortened path.

    Read off the classify route that actually made the decision rather than
    re-testing the ticket text: the keywords live in the template and are
    editable in Studio, so a second copy in code would drift from the routing it
    is meant to describe. A route naming a `to_stage` is one that branches past
    stages, which is what "light" means here.
    """
    for stage in stages:
        if stage.stage_type != "classify":
            continue
        decision = classify_decision(ticket, stage)
        route = decision.route if decision else None
        if route is not None and (route.to_stage or "").strip():
            return True
    return False


def plan_names_no_ui_paths(ticket: Ticket) -> bool:
    """Whether the ticket has a plan and none of its plans names a UI path.

    No plan means no evidence, so the answer is False and the stage runs.
    """
    session = object_session(ticket)
    if session is None:
        logger.warning(
            "Ticket %s is detached; cannot read its plans, so not skipping on no_ui_work",
            ticket.external_id,
        )
        return False
    plans = session.exec(
        select(Artifact.content_json).where(
            Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.PLAN
        )
    ).all()
    if not plans:
        return False
    return not any(marker in plan for plan in plans for marker in UI_PATH_MARKERS)


def should_skip_stage(
    ticket: Ticket,
    stage: WorkflowStageDef,
    stages: list[WorkflowStageDef] | None = None,
) -> bool:
    """Whether `stage` declares a skip condition this ticket already satisfies.

    Motivating case: a ticket that arrived already scoped skips plan/spec rather
    than paying for work its ticket plan has done.
    """
    condition = (stage.skip_when or "").strip()
    if not condition:
        return False
    if condition == "has_description":
        return bool((ticket.description or "").strip())
    if condition == "has_acceptance_criteria":
        try:
            criteria = json.loads(ticket.acceptance_criteria_json or "[]")
        except (TypeError, ValueError):
            # Cannot prove the criteria exist, so the stage runs. Safe, but the
            # unreadable column is a defect and must not stay invisible.
            logger.warning(
                "Unreadable acceptance_criteria_json on ticket %s; not skipping stage %s",
                ticket.id,
                stage.key,
                exc_info=True,
            )
            return False
        return bool(criteria)
    if condition == "routed_as_light_work":
        return took_light_route(ticket, stages or [])
    if condition == "no_ui_work":
        return took_light_route(ticket, stages or []) or plan_names_no_ui_paths(ticket)
    return False


def resolve_scope_reroute_pin(ticket: Ticket, stage: WorkflowStageDef) -> tuple[str, str] | None:
    """The scope-denial reroute pin, when it names a valid agent for this stage.

    Set when a scoped implementer changed files a sibling owns
    (``runs.run_scope_settlement``), by a reject naming an agent, or by a person. It is *authoritative*:
    it outranks classify keyword-scoring so a frontend-keyword-heavy ticket that
    actually needs backend work reaches the backend implementer instead of being
    re-scored straight back to frontend. The pin is honored only on the stage
    whose route table (or static agent) actually offers the pinned agent, so a
    stale pin can never divert an unrelated later stage — and it is cleared the
    moment it is consumed at dispatch, so it steers exactly one re-run.
    """
    pinned = (ticket.scope_reroute_agent or "").strip()
    if not pinned or not get_agent(pinned):
        return None
    return stage_offers_agent(stage, pinned)


def stage_offers_agent(stage: WorkflowStageDef, agent_id: str) -> tuple[str, str] | None:
    """``(agent_id, skill)`` when ``stage`` can run ``agent_id``, else None."""
    for route in stage.classify_routes:
        if route.agent_id == agent_id:
            return agent_id, route.skill_name or stage.skill_name
    # Checked even when the route table missed: a classify stage can also name
    # a static `agent_id` that is not repeated as a route, and that agent can
    # still run the stage. Returning None on a route-table miss dropped a
    # valid pin for exactly that shape, sending the stage back to keyword
    # scoring — which is what pinned it to the wrong specialist to begin with.
    if (stage.agent_id or "").strip() == agent_id:
        return agent_id, stage.skill_name or ""
    return None


def resolve_display_agent(ticket: Ticket, stage: WorkflowStageDef) -> str:
    """The agent this ticket's `stage` would dispatch, for a reader to show.

    `ticket.next_agent` used to answer this, and nine readers asked it. It is a
    pin — written once, honoured where the stage offers it, cleared at dispatch
    (lg-workflow-integrity-441) — so it is empty for most of a ticket's life and
    reading it as a standing fact produces a plausible answer computed from
    nothing. Derive instead.

    Falls back to `stage.agent_id` where `resolve_stage_execution` answers an
    empty pair. That is not a guess: the three seed writes that populate
    `next_agent` (ticket_service, workflow_service, orchestration) all assign
    `stage.agent_id`, so this is the value the stored field has always carried.
    It matters for parallel stages, where the resolver deliberately returns ""
    because the members live in `parallel_agents` and only a driver can fan them
    out — a reader still wants the stage's declared agent to show.

    An agentless stage answers "" because its `agent_id` is empty, which is the
    honest answer. Callers that need "this stage runs no agent" as a decision
    rather than a display string want `is_agentless_stage`.

    This is for READERS. Dispatch resolves through `_resolve_run_agent`, which
    must keep raising on a stage that resolves no agent rather than showing one.
    """
    agent_id, _ = resolve_stage_execution(ticket, stage)
    if agent_id:
        return agent_id
    if is_parallel_stage(stage):
        # A parallel stage's agents live in `parallel_agents`; `stage.agent_id`
        # is whatever the stage carried before it was fanned out, and is not
        # kept in step. Three of the five parallel stages in the live templates
        # have it EMPTY, so falling through to it showed nothing for a stage
        # with two or three real lanes; a stage converted from single-agent
        # could equally leave behind an agent no lane will ever dispatch.
        # Answer with a member, so a displayed agent is always one that can run.
        members = [member.agent_id for member in stage.parallel_agents if member.agent_id]
        if members:
            return members[0]
    return stage.agent_id


#: Stage keys that behaved as `agent_is_default` before that flag existed.
#:
#: A FALLBACK, not the rule. The flag is authoritative; these keys keep working
#: for templates authored before it — including version-pinned instances, which
#: resolve their stages from a snapshot that will never grow the field. 16 open
#: tickets were pinned to `loregarden-tdd` when this landed, all sitting on
#: `planning` and yet to reach `implementation`; without this they would have
#: lost the override on the way through. Exactly the reasoning behind
#: `is_terminal_stage`'s `key == "done"` fallback, for exactly the same reason.
#:
#: `backend-impl` and `frontend-impl` are deliberately absent. They look like
#: they belong — they are implementation stages this set misses — but they have
#: already made the specialist choice, and letting a stale hint override them is
#: how a frontend hint would run the backend stage (lg-workflow-integrity-102).
LEGACY_DEFAULT_AGENT_STAGES = frozenset({"implementation", "implement"})


def agent_is_overridable(stage: WorkflowStageDef) -> bool:
    """Whether a routing hint may replace this stage's declared agent.

    The template's own `agent_is_default` is authoritative. The key fallback
    exists so a snapshot written before the flag keeps the behaviour it had, and
    should be deleted once no live instance predates the flag.

    Naming three keys was the old rule, and it encoded one workspace's naming
    into routing every workspace runs: a new template keyed `implementation`
    inherited the override by accident, and a template wanting it under any
    other name could not have it (lg-workflow-integrity-648).
    """
    return bool(stage.agent_is_default) or stage.key in LEGACY_DEFAULT_AGENT_STAGES


def repair_pin_applies(stage: WorkflowStageDef) -> bool:
    """Whether a repair turn can take this stage over.

    A parallel stage has no single agent of its own, which is why 750 excluded
    it — but that exclusion made the fan-out the one shape a repair could never
    reach, and a fan-out is where a lost stage report is *most* likely: N
    lenses, N chances to drop the envelope. The repair turn does not need the
    members; it needs one agent to reproduce the block and finish the stage's
    work. So the pin applies, and the driver dispatches a repair-pinned
    parallel stage as a single sequential run under the repair agent (802).

    A gate still runs its own checker, and `gate_recovery` is its equivalent."""
    return stage.stage_type != StageType.GATE


def resolve_orchestrator_pin(ticket: Ticket, stage: WorkflowStageDef) -> tuple[str, str] | None:
    """An agent the orchestrator pinned (750): its own decision, not an agent's hint.

    The repair turn, and the debugger a failing-test gate hands over to. Neither
    is declared by any stage, so classify routing and `agent_is_overridable`
    would re-pick the stage's own agent, leave the pin unconsumed, and re-arm
    the stage on the next failure — twelve dispatches in a minute on a classify
    `implement` stage before the budget caught it. The debugger was never
    dispatched at all until it was resolved here (0 runs in the live database
    on 2026-11-10).
    """
    pinned = (ticket.next_agent or "").strip()
    if pinned not in ORCHESTRATOR_PINNED_AGENTS:
        return None
    if not repair_pin_applies(stage) or not get_agent(pinned):
        return None
    return pinned, ""


def resolve_stage_execution(ticket: Ticket, stage: WorkflowStageDef) -> tuple[str, str]:
    pinned = resolve_scope_reroute_pin(ticket, stage)
    if pinned:
        return pinned
    orchestrator_pin = resolve_orchestrator_pin(ticket, stage)
    if orchestrator_pin:
        return orchestrator_pin
    if stage.stage_type == "classify":
        return resolve_classify_route(ticket, stage)
    if stage.stage_type == "gate":
        return stage.agent_id or "gatekeeper", stage.skill_name or ""
    if is_parallel_stage(stage):
        # No single agent to resolve — the members live in `parallel_agents`,
        # and fanning them out is the driver's job (services.parallel_stage).
        return "", ""
    if stage.stage_type == VERIFY_STAGE_TYPE:
        return stage.agent_id or DEFAULT_VERIFIER_AGENT, stage.skill_name or ""
    routed = _resolve_next_agent_override(ticket, stage)
    if routed:
        return routed
    return stage.agent_id, stage.skill_name


def ticket_stage_definition(
    session: Session, ticket: Ticket, stage_key: str = ""
) -> WorkflowStageDef | None:
    """`ticket`'s definition of `stage_key`, defaulting to its current stage.

    `stage_key` is explicit for the callers that must not use the cursor: a
    queue entry is priced against the stage IT will run, which is not
    necessarily the stage the ticket is parked on now.
    """
    key = stage_key or ticket.workflow_stage_key
    if not key:
        return None
    _, stages = resolve_ticket_stages(session, ticket)
    if not stages:
        return None
    return next((stage for stage in stages if stage.key == key), None)


def ticket_stage_agent(session: Session, ticket: Ticket, stage_key: str = "") -> str:
    """The agent `ticket` would dispatch for `stage_key`, or "" if none resolves.

    The seam every reader calls. An empty answer means "nothing to show" and
    callers must render it as a gap, not as an agent named "". A ticket with no
    workflow, no stage map, or a stage key its template does not define all
    answer "" — those are the cases the stored field used to paper over.
    """
    stage = ticket_stage_definition(session, ticket, stage_key)
    if stage is None:
        return ""
    return resolve_display_agent(ticket, stage)
