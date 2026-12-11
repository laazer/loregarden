from pathlib import Path

from loregarden.config import settings
from loregarden.db import session as db_session
from loregarden.services.skill_service import SkillService, seed_builtin_skills
from loregarden.services.thresholds.interpolate import UnresolvedThreshold, resolve_into

#: How much of a skill reaches an agent. Storage and lookup return full bodies;
#: prompt rendering is the only place this cap may be applied.
SKILL_PROMPT_CAP = 3000


class SkillNotFoundError(ValueError):
    """A declared skill name resolved nowhere in the search chain."""

    def __init__(
        self,
        skill_name: str,
        searched_dirs: list[Path],
        *,
        agent_id: str = "",
    ) -> None:
        self.skill_name = skill_name
        self.searched_dirs = [Path(path) for path in searched_dirs]
        self.agent_id = agent_id
        dirs = ", ".join(str(path) for path in self.searched_dirs)
        if agent_id:
            message = (
                f"Agent '{agent_id}' declares default skill '{skill_name}', "
                f"which is not registered (searched: {dirs})"
            )
        else:
            message = f"Skill '{skill_name}' is not registered (searched: {dirs})"
        super().__init__(message)


def skill_search_dirs(agent_context_dir: Path | None = None) -> list[Path]:
    """Legacy diagnostic paths; DB lookup no longer reads these directories."""
    default = (settings.agent_context_dir / "skills").resolve()
    if agent_context_dir is None:
        return [default]
    workspace = (Path(agent_context_dir) / "skills").resolve()
    if workspace == default:
        return [default]
    return [workspace, default]


def get_skill(name: str, *, agent_context_dir: Path | None = None) -> str | None:
    del agent_context_dir
    if not name:
        return None
    with db_session.Session(db_session.engine) as session:
        service = SkillService(session)
        skill = service.get_skill(name)
        if skill is None:
            seed_builtin_skills(session)
            skill = service.get_skill(name)
        return skill.body if skill else None


def list_skills() -> list[str]:
    """The registered skill slugs. A read: an empty table answers empty.

    Every entry point seeds the built-in skills when it opens the database
    (`seed_database`), so an empty table here is one nobody seeded, and saying
    so beats seeding it from `GET /agents/skills`.
    """
    with db_session.Session(db_session.engine) as session:
        return SkillService(session).list_skill_slugs()


def skill_prompt_block(
    skill_name: str, body: str, *, unresolved: list[UnresolvedThreshold] | None = None
) -> list[str]:
    """Render a skill body as prompt lines, capped at ``SKILL_PROMPT_CAP``.

    Shared by every caller that puts a skill in front of an agent — stage runs
    and the chat composer's `/` menu alike — so a skill reads the same either
    way, truncation notice included.

    Threshold placeholders resolve BEFORE the cap, and the notice counts the
    resolved length, because the notice is a measurement of what the agent
    received. ``SKILL_PROMPT_CAP`` is itself a registered row applied at this
    site, and resolution does not recurse, so the cap's own value cannot be
    re-expanded out of the body it is capping.
    """
    if not body:
        return []
    body = resolve_into(body, unresolved)
    rendered = body[:SKILL_PROMPT_CAP]
    if len(rendered) == len(body):
        return ["", "## Skill", body]
    notice = (
        f"[Skill '{skill_name}' truncated for prompt rendering: "
        f"original body length: {len(body)}, rendered body length: {len(rendered)}]"
    )
    return ["", "## Skill", notice, rendered]
