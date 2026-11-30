import json

import pytest

from evals.matching.eval_set import (
    ROOT,
    CompanyLabel,
    EvalProfile,
    load_labels,
    load_profiles,
    save_labels,
)


def _profile(**overrides) -> dict:
    return {
        "id": "p",
        "case": "c",
        "location": "Lahore, Pakistan",
        "work_preference": ["remote"],
        "target_roles": ["Backend Engineer"],
        "skills": ["Python"],
        **overrides,
    }


def _write(directory, data: dict) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{data['id']}.json").write_text(json.dumps(data))


def test_committed_profiles_are_valid_and_save_as_real_profiles():
    committed = [p for p in load_profiles(ROOT) if (ROOT / "profiles" / f"{p.id}.json").exists()]
    assert len(committed) == 5
    for profile in committed:
        upsert = profile.to_upsert()
        assert upsert.target_roles == profile.target_roles
        assert upsert.email.endswith("@example.com")
        if "relocation" in profile.work_preference:
            assert profile.regions, f"{profile.id}: relocation needs regions"


def test_committed_labels_name_known_profiles():
    ids = {p.id for p in load_profiles(ROOT)}
    assert set(load_labels(ROOT)) <= ids


def test_file_name_must_match_the_id(tmp_path):
    (tmp_path / "profiles").mkdir()
    (tmp_path / "profiles" / "other.json").write_text(json.dumps(_profile()))
    with pytest.raises(ValueError, match="must match the file name"):
        load_profiles(tmp_path)


def test_unknown_fields_and_regions_are_refused():
    with pytest.raises(ValueError):
        EvalProfile.model_validate(_profile(email="real@person.com"))
    with pytest.raises(ValueError):
        EvalProfile.model_validate(_profile(regions=["mars"]))


def test_location_rule_follows_the_work_preference():
    remote = EvalProfile.model_validate(_profile())
    assert remote.location_rule() == "remote and open to candidates in Pakistan"
    country_only = EvalProfile.model_validate(
        _profile(location="Pakistan", work_preference=["onsite"])
    )
    assert country_only.location_rule() == "onsite/hybrid in Pakistan"
    moving = EvalProfile.model_validate(
        _profile(work_preference=["onsite", "relocation"], regions=["uk", "canada"])
    )
    assert moving.location_rule() == (
        "onsite/hybrid in Lahore, Pakistan or elsewhere in Pakistan; "
        "or in uk, canada, with a stated visa or relocation offer"
    )


def test_private_marks_never_reach_the_committed_labels_file(tmp_path):
    _write(tmp_path / "profiles", _profile(id="synthetic"))
    _write(tmp_path / "private", _profile(id="real"))
    good = CompanyLabel(
        domain_correct=True, role_relevant=True, location_fits=True, seniority_fits=True
    )
    save_labels({"synthetic": {"acme.com": good}, "real": {"beta.com": CompanyLabel()}}, tmp_path)

    committed = json.loads((tmp_path / "labels.json").read_text())
    private = json.loads((tmp_path / "private" / "labels.json").read_text())
    assert set(committed) == {"synthetic"} and set(private) == {"real"}
    assert [p.id for p in load_profiles(tmp_path)] == ["synthetic", "real"]

    labels = load_labels(tmp_path)
    assert labels["synthetic"]["acme.com"].good
    assert not labels["real"]["beta.com"].complete
