"""Router-layer re-export of :func:`lemely.db.xp_awards.award_xp_safely`.

The helper itself lives under :mod:`lemely.db` — it has zero FastAPI/web
dependency, the same layer :class:`~lemely.db.quest_repo.QuestService`
lives in — but every existing router call site imports it from here, so
this module keeps that import path working unchanged.
"""

from __future__ import annotations

from lemely.db.xp_awards import award_xp_safely

__all__ = ["award_xp_safely"]
