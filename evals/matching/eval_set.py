"""The matching eval set: profiles to run matches for, and a person's marks on
the companies those matches returned. Committed profiles are synthetic;
`private/` (gitignored) holds copies of real profiles and their marks.

Design: inroad-docs docs/proposals/matching-v2-2026-10-31.md section 5.2."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.profile import ProfileUpsert, RegionOption, WorkPreferenceOption
from app.schemas.resume import ProjectEntry, WorkHistoryEntry

ROOT = Path(__file__).parent
PRIVATE = ROOT / "private"
LABELS_FILE = "labels.json"

LABEL_FIELDS = ("domain_correct", "role_relevant", "location_fits", "seniority_fits")


class EvalProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9-]+$")
    case: str = Field(min_length=1)
    location: str
    work_preference: list[WorkPreferenceOption] = Field(min_length=1)
    regions: list[RegionOption] = Field(default_factory=list)
    target_roles: list[str] = Field(min_length=1)
    skills: list[str] = Field(min_length=1)
    work_history: list[WorkHistoryEntry] = Field(default_factory=list)
    projects: list[ProjectEntry] = Field(default_factory=list)
    summary: str | None = None

    def to_upsert(self) -> ProfileUpsert:
        """Identity fields are placeholders: matching never reads them."""
        return ProfileUpsert(
            first_name="Eval",
            last_name=self.id,
            email=f"eval+{self.id}@example.com",
            phone="0",
            **self.model_dump(exclude={"id", "case"}),
        )

    def location_rule(self) -> str:
        """What "location fits" means for this profile, for the person marking."""
        country = self.location.rsplit(",", 1)[-1].strip()
        rules = []
        if {"onsite", "hybrid"} & set(self.work_preference):
            where = (
                country
                if self.location == country
                else f"{self.location} or elsewhere in {country}"
            )
            rules.append(f"onsite/hybrid in {where}")
        if "remote" in self.work_preference:
            rules.append(f"remote and open to candidates in {country}")
        if "relocation" in self.work_preference:
            where = ", ".join(self.regions) or "any region"
            rules.append(f"in {where}, with a stated visa or relocation offer")
        return "; or ".join(rules)


class CompanyLabel(BaseModel):
    """None is "not marked yet". The marks are for the posting named by
    `role_title`: when a later run matches the same company through another
    posting, they no longer apply and the company counts as unmarked."""

    model_config = ConfigDict(extra="forbid")

    role_title: str | None = None
    domain_correct: bool | None = None
    role_relevant: bool | None = None
    location_fits: bool | None = None
    seniority_fits: bool | None = None
    note: str = ""

    @property
    def complete(self) -> bool:
        return all(getattr(self, field) is not None for field in LABEL_FIELDS)

    def applies_to(self, role_title: str | None) -> bool:
        return self.role_title is None or self.role_title == role_title

    @property
    def good(self) -> bool:
        return all(getattr(self, field) is True for field in LABEL_FIELDS)


# profile id -> company domain -> label
Labels = dict[str, dict[str, CompanyLabel]]


def load_profiles(root: Path = ROOT) -> list[EvalProfile]:
    profiles = [
        _profile(path)
        for directory in (root / "profiles", root / "private")
        for path in sorted(directory.glob("*.json"))
        if path.name != LABELS_FILE
    ]
    ids = [p.id for p in profiles]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        raise ValueError(f"duplicate eval profile ids: {sorted(duplicates)}")
    return profiles


def is_private(profile_id: str, root: Path = ROOT) -> bool:
    return (root / "private" / f"{profile_id}.json").exists()


def load_labels(root: Path = ROOT) -> Labels:
    labels: Labels = {}
    for path in (root / LABELS_FILE, root / "private" / LABELS_FILE):
        if path.exists():
            for profile_id, companies in json.loads(path.read_text()).items():
                labels.setdefault(profile_id, {}).update(
                    {d: CompanyLabel.model_validate(v) for d, v in companies.items()}
                )
    return labels


def save_labels(labels: Labels, root: Path = ROOT) -> None:
    """Private profiles' marks go to private/, so the committed file never
    names the companies a real person was matched with."""
    split: dict[Path, dict[str, dict[str, dict]]] = {}
    for profile_id, companies in sorted(labels.items()):
        target = root / ("private" if is_private(profile_id, root) else "") / LABELS_FILE
        split.setdefault(target, {})[profile_id] = {
            domain: label.model_dump() for domain, label in sorted(companies.items())
        }
    for path, data in split.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n")


def _profile(path: Path) -> EvalProfile:
    profile = EvalProfile.model_validate_json(path.read_text())
    if profile.id != path.stem:
        raise ValueError(f"{path.name}: id {profile.id!r} must match the file name")
    return profile
