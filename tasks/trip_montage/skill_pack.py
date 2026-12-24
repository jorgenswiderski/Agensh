"""The montage task's skill pack: the worker's role with this task's parts, reminders before the deadline, and
nudges for a worker who has gone quiet. How the team makes the film is the team's own business."""

from __future__ import annotations

from skills.infra.config import SkillConfig, minutes
from skills.infra.host import ROOT
from skills.library import register_deadline, register_idle_watchdog, register_publish_nudge, register_worker

config = SkillConfig('trip_montage', prompt_dirs=[ROOT / 'tasks/trip_montage/prompts'])
register_worker(config)


@config.prompt_transform('agents')
def _crew(text: str, _values, _config) -> str:
    """The skill's role is written for software teams."""
    return text.replace('You are a coder on', 'You are a filmmaker on').replace('The coders are', 'The filmmakers are')


register_deadline(config, landing_left=minutes(20), final_left=minutes(7))
register_publish_nudge(config)
register_idle_watchdog(config, check_every=minutes(3), after=minutes(8), repeat_after=None, dm_kind='idle',
                       dm_prompt=True, log_pending=False)
