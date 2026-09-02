"""Skill discovery endpoint — powers the frontend '/' menu."""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.models import SkillInfo

router = APIRouter()


@router.get("/skills", response_model=list[SkillInfo])
async def list_skills(request: Request) -> list[SkillInfo]:
    registry = request.app.state.runtime.skills
    return [
        SkillInfo(
            name=s.name, display_name=s.display_name, description=s.description
        )
        for s in registry.all()
    ]
