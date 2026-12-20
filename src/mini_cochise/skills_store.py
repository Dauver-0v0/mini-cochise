"""Skill storage and skill-context helpers (0.6.2 §5).

Skills are instruction-only context (checklists, review guides, reporting
notes). They never add executable tools and never change permissions or
approval rules.

Data file: ``<data_dir>/skills.json`` (same data dir as settings/secrets).
"""

from __future__ import annotations

import threading
import uuid
from pathlib import Path
from typing import Any, Iterable, Sequence

from .storage import atomic_write_json, read_json, utc_now_iso

SKILL_NAME_MAX = 120
SKILL_DESCRIPTION_MAX = 2000
SKILL_INSTRUCTIONS_MAX = 20000
SKILL_TAGS_MAX = 20
SKILL_TAG_MAX = 40
SKILL_INSTRUCTION_CONTEXT_LIMIT = 4000
SKILL_CONTEXT_TOTAL_LIMIT = 8000

_SKILL_FIELDS = (
    "id",
    "name",
    "description",
    "instructions",
    "tags",
    "enabled",
    "builtin",
    "created_at",
    "updated_at",
)


class SkillError(ValueError):
    """Invalid skill payload / operation (mapped to HTTP 400)."""


class SkillSelectionError(ValueError):
    """Invalid session skill selection (carries an HTTP status code)."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = int(status_code)


def _clean_text(value: Any, field: str, *, required: bool, max_len: int) -> str:
    if value is None:
        if required:
            raise SkillError(f"{field} is required")
        return ""
    if not isinstance(value, str):
        raise SkillError(f"{field} must be a string")
    text = value.strip()
    if required and not text:
        raise SkillError(f"{field} must not be empty")
    if len(text) > max_len:
        raise SkillError(f"{field} must be at most {max_len} characters")
    return text


def _clean_tags(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise SkillError("tags must be a list of strings")
    tags: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise SkillError("tags items must be strings")
        tag = item.strip()
        if not tag:
            continue
        if len(tag) > SKILL_TAG_MAX:
            raise SkillError(f"tag must be at most {SKILL_TAG_MAX} characters")
        if tag not in tags:
            tags.append(tag)
    if len(tags) > SKILL_TAGS_MAX:
        raise SkillError(f"tags must contain at most {SKILL_TAGS_MAX} items")
    return tags


def _builtin_skills(now: str) -> list[dict[str, Any]]:
    return [
        {
            "id": "skill-web-recon",
            "name": "Web 侦察清单",
            "description": "授权 Web 目标的基础侦察检查清单：先确认范围，再逐步枚举入口、技术栈与可验证证据。",
            "instructions": (
                "按以下顺序开展只读侦察，每一步记录对应证据事件 ID：\n"
                "1. 先确认目标入口与允许范围（scope），不要访问范围外的域名、IP 或端口。\n"
                "2. 获取首页与关键路径的响应：状态码、Server / X-Powered-By / Location 等响应头、页面标题与表单。\n"
                "3. 识别技术栈与登录入口，记录版本线索但不要把猜测当作事实。\n"
                "4. 逐步枚举常见目录、静态资源与接口（robots.txt、sitemap、常见管理路径），控制请求速率，避免高频轰炸。\n"
                "5. 对每个新发现记录：URL、方法、状态码、关键响应片段、证据事件 ID。\n"
                "6. 发现可疑点先提出可验证假设，再用最小请求确认；证据不足时明确标注“未验证”。\n"
                "7. 收尾时汇总：已确认资产/端点、未验证假设、范围外或失败项。"
            ),
            "tags": ["builtin", "recon", "web"],
            "enabled": True,
            "builtin": True,
            "created_at": now,
            "updated_at": now,
        },
        {
            "id": "skill-evidence-review",
            "name": "证据复核清单",
            "description": "复核发现与证据链是否成立：区分已证实事实、推断与未验证假设。",
            "instructions": (
                "复核每条发现时逐项自检：\n"
                "1. 结论是否直接由工具输出或事件日志支撑？引用具体事件 ID 或 KB 事实编号。\n"
                "2. 是否把推断写成了事实？将推断明确降级为“假设/待验证”，并给出验证方法。\n"
                "3. 证据是否来自授权范围内的目标？标注来源 URL / 主机 / 端口。\n"
                "4. 状态码、响应体片段、命令输出是否被完整且准确地引用？不要改写关键证据。\n"
                "5. 是否存在矛盾证据或失败尝试？列出矛盾点并说明取舍理由。\n"
                "6. 敏感信息（口令、Token、Cookie）必须脱敏后再写入报告。\n"
                "7. 最终给出复核结论：已确认 / 误报 / 需复测，并写明依据。"
            ),
            "tags": ["builtin", "review", "evidence"],
            "enabled": True,
            "builtin": True,
            "created_at": now,
            "updated_at": now,
        },
        {
            "id": "skill-report-summary",
            "name": "报告摘要要点",
            "description": "撰写最终摘要与报告时的结构要点：结论先行、证据可追溯、限制说明清楚。",
            "instructions": (
                "输出最终摘要或报告时遵循以下要点：\n"
                "1. 结论先行：用 2-3 句话说明目标是谁、做了什么、发现了什么。\n"
                "2. 按目标/服务分节列出已确认的资产、端点、状态码与技术栈线索。\n"
                "3. 每条发现附证据事件 ID 或 KB 事实引用，确保证据可回放复核。\n"
                "4. 单独列出未验证假设、失败尝试与测试限制（范围、时间、权限）。\n"
                "5. 不要编造未观察到的服务、文件或漏洞；缺失信息写明“未观察到/未验证”。\n"
                "6. 敏感信息脱敏，不输出口令、Token 或 Cookie 原文。\n"
                "7. 给出后续建议（复核、复测或补采证据），保持简洁可执行。"
            ),
            "tags": ["builtin", "report", "summary"],
            "enabled": True,
            "builtin": True,
            "created_at": now,
            "updated_at": now,
        },
    ]


def normalize_skill_context(
    skills: Iterable[dict[str, Any]] | None,
    *,
    per_instruction_limit: int = SKILL_INSTRUCTION_CONTEXT_LIMIT,
    total_limit: int = SKILL_CONTEXT_TOTAL_LIMIT,
) -> list[dict[str, str]]:
    """Bounded ``[{name, description, instructions}]`` view for LLM contexts."""

    if not skills:
        return []
    result: list[dict[str, str]] = []
    used = 0
    for skill in skills:
        if not isinstance(skill, dict):
            continue
        name = str(skill.get("name") or "").strip()
        description = str(skill.get("description") or "").strip()
        instructions = str(skill.get("instructions") or "").strip()
        if not name and not instructions:
            continue
        remaining = total_limit - used
        if remaining <= 0:
            break
        limit = min(per_instruction_limit, remaining)
        text = instructions[:limit]
        used += len(text)
        result.append(
            {
                "name": name,
                "description": description[:500],
                "instructions": text,
            }
        )
    return result


class SkillsStore:
    """JSON-backed skill registry (builtin + custom skills)."""

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "skills.json"
        self._lock = threading.RLock()
        self._ensure_seeded()

    # ------------------------------------------------------------------ storage
    def _read_raw(self) -> list[dict[str, Any]] | None:
        if not self.path.is_file():
            return None
        raw = read_json(self.path, None)
        if isinstance(raw, dict) and isinstance(raw.get("skills"), list):
            raw = raw["skills"]
        if not isinstance(raw, list):
            return None
        skills: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            skill = self._normalize_stored(item)
            if skill is None or skill["id"] in seen:
                continue
            seen.add(skill["id"])
            skills.append(skill)
        return skills

    @staticmethod
    def _normalize_stored(item: dict[str, Any]) -> dict[str, Any] | None:
        skill_id = item.get("id")
        if not isinstance(skill_id, str) or not skill_id.strip():
            return None
        name = str(item.get("name") or "").strip()
        instructions = str(item.get("instructions") or "")
        if not name:
            return None
        now = utc_now_iso()
        tags = item.get("tags")
        cleaned_tags: list[str] = []
        if isinstance(tags, list):
            for tag in tags:
                text = str(tag).strip()
                if text and text not in cleaned_tags:
                    cleaned_tags.append(text)
        return {
            "id": skill_id.strip(),
            "name": name[:SKILL_NAME_MAX],
            "description": str(item.get("description") or "")[:SKILL_DESCRIPTION_MAX],
            "instructions": instructions[:SKILL_INSTRUCTIONS_MAX],
            "tags": cleaned_tags[:SKILL_TAGS_MAX],
            "enabled": bool(item.get("enabled", True)),
            "builtin": bool(item.get("builtin", False)),
            "created_at": str(item.get("created_at") or now),
            "updated_at": str(item.get("updated_at") or item.get("created_at") or now),
        }

    def _save(self, skills: Sequence[dict[str, Any]]) -> None:
        payload = [
            {key: skill.get(key) for key in _SKILL_FIELDS} for skill in skills
        ]
        atomic_write_json(self.path, {"skills": payload})

    def _ensure_seeded(self) -> None:
        with self._lock:
            skills = self._read_raw()
            if skills is None:
                self._save(_builtin_skills(utc_now_iso()))
                return
            # Make sure the three builtin skills always exist (missing builtins
            # are re-added without touching user edits or custom skills).
            existing_ids = {skill["id"] for skill in skills}
            missing = [
                builtin
                for builtin in _builtin_skills(utc_now_iso())
                if builtin["id"] not in existing_ids
            ]
            if missing:
                self._save(skills + missing)

    def _load(self) -> list[dict[str, Any]]:
        skills = self._read_raw()
        if skills is None:
            skills = _builtin_skills(utc_now_iso())
            self._save(skills)
            return skills
        existing_ids = {skill["id"] for skill in skills}
        missing = [
            builtin
            for builtin in _builtin_skills(utc_now_iso())
            if builtin["id"] not in existing_ids
        ]
        if missing:
            skills = skills + missing
            self._save(skills)
        return skills

    # ------------------------------------------------------------------ queries
    def list_skills(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(skill) for skill in self._load()]

    def get_skill(self, skill_id: str) -> dict[str, Any]:
        if not isinstance(skill_id, str) or not skill_id.strip():
            raise KeyError(skill_id)
        with self._lock:
            for skill in self._load():
                if skill["id"] == skill_id:
                    return dict(skill)
        raise KeyError(skill_id)

    def resolve(self, skill_ids: Iterable[str] | None) -> list[dict[str, Any]]:
        """Existing+enabled skills in the given order (unknown/disabled skipped)."""

        if not skill_ids:
            return []
        with self._lock:
            by_id = {skill["id"]: skill for skill in self._load()}
        result: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in skill_ids:
            if not isinstance(raw, str):
                continue
            skill_id = raw.strip()
            if not skill_id or skill_id in seen:
                continue
            seen.add(skill_id)
            skill = by_id.get(skill_id)
            if skill is not None and skill.get("enabled", True):
                result.append(dict(skill))
        return result

    def resolve_enabled(self, skill_ids: Iterable[str] | None) -> list[dict[str, Any]]:
        """Alias of :meth:`resolve` kept for callers that read explicitly."""

        return self.resolve(skill_ids)

    def validate_selection(self, skill_ids: Any) -> list[str]:
        """Validate session ``skill_ids``; returns de-duplicated ids."""

        if skill_ids is None:
            return []
        if not isinstance(skill_ids, (list, tuple)):
            raise SkillSelectionError("skill_ids must be a list of strings")
        ordered: list[str] = []
        for item in skill_ids:
            if not isinstance(item, str) or not item.strip():
                raise SkillSelectionError("skill_ids items must be non-empty strings")
            skill_id = item.strip()
            if skill_id not in ordered:
                ordered.append(skill_id)
        if not ordered:
            return []
        with self._lock:
            by_id = {skill["id"]: skill for skill in self._load()}
        for skill_id in ordered:
            skill = by_id.get(skill_id)
            if skill is None:
                raise SkillSelectionError(f"unknown skill: {skill_id}", status_code=400)
            if not skill.get("enabled", True):
                raise SkillSelectionError(
                    f"skill is disabled: {skill_id}", status_code=409
                )
        return ordered

    def filter_inherited(self, skill_ids: Iterable[str] | None) -> list[str]:
        """Inherited ids: keep only skills that still exist and are enabled."""

        return [skill["id"] for skill in self.resolve(skill_ids) if skill.get("id")]

    # ------------------------------------------------------------------ mutations
    def create_skill(
        self,
        *,
        name: Any,
        instructions: Any,
        description: Any = "",
        tags: Any = None,
    ) -> dict[str, Any]:
        clean_name = _clean_text(name, "name", required=True, max_len=SKILL_NAME_MAX)
        clean_instructions = _clean_text(
            instructions, "instructions", required=True, max_len=SKILL_INSTRUCTIONS_MAX
        )
        clean_description = _clean_text(
            description, "description", required=False, max_len=SKILL_DESCRIPTION_MAX
        )
        clean_tags = _clean_tags(tags)
        now = utc_now_iso()
        skill = {
            "id": f"skill-{uuid.uuid4().hex[:10]}",
            "name": clean_name,
            "description": clean_description,
            "instructions": clean_instructions,
            "tags": clean_tags,
            "enabled": True,
            "builtin": False,
            "created_at": now,
            "updated_at": now,
        }
        with self._lock:
            skills = self._load()
            skills.append(skill)
            self._save(skills)
        return dict(skill)

    def update_skill(
        self,
        skill_id: str,
        *,
        name: Any = None,
        description: Any = None,
        instructions: Any = None,
        tags: Any = None,
        fields_set: set[str] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(skill_id, str) or not skill_id.strip():
            raise KeyError(skill_id)
        with self._lock:
            skills = self._load()
            target = next((item for item in skills if item["id"] == skill_id), None)
            if target is None:
                raise KeyError(skill_id)
            provided = set(fields_set or ())
            if name is not None or "name" in provided:
                target["name"] = _clean_text(
                    name, "name", required=True, max_len=SKILL_NAME_MAX
                )
            if description is not None or "description" in provided:
                target["description"] = _clean_text(
                    description,
                    "description",
                    required=False,
                    max_len=SKILL_DESCRIPTION_MAX,
                )
            if instructions is not None or "instructions" in provided:
                target["instructions"] = _clean_text(
                    instructions,
                    "instructions",
                    required=True,
                    max_len=SKILL_INSTRUCTIONS_MAX,
                )
            if tags is not None or "tags" in provided:
                target["tags"] = _clean_tags(tags)
            target["updated_at"] = utc_now_iso()
            self._save(skills)
            return dict(target)

    def set_enabled(self, skill_id: str, enabled: Any) -> dict[str, Any]:
        if not isinstance(enabled, bool):
            raise SkillError("enabled must be a boolean")
        with self._lock:
            skills = self._load()
            target = next((item for item in skills if item["id"] == skill_id), None)
            if target is None:
                raise KeyError(skill_id)
            target["enabled"] = enabled
            target["updated_at"] = utc_now_iso()
            self._save(skills)
            return dict(target)

    def delete_skill(self, skill_id: str) -> bool:
        with self._lock:
            skills = self._load()
            target = next((item for item in skills if item["id"] == skill_id), None)
            if target is None:
                raise KeyError(skill_id)
            if target.get("builtin"):
                raise SkillError("builtin skills cannot be deleted")
            remaining = [item for item in skills if item["id"] != skill_id]
            self._save(remaining)
            return True
