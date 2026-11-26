import warnings

from paybrake import env as env_mod


def test_new_name_wins(monkeypatch):
    monkeypatch.setenv("PAYBRAKE_ZZ_TEST", "new")
    monkeypatch.setenv("AGENTGUARD_ZZ_TEST", "old")
    assert env_mod.env("ZZ_TEST") == "new"


def test_old_name_still_works_with_one_warning(monkeypatch, capsys):
    monkeypatch.delenv("PAYBRAKE_ZZ_OLD", raising=False)
    monkeypatch.setenv("AGENTGUARD_ZZ_OLD", "old")
    monkeypatch.setattr(env_mod, "_warned", set())
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert env_mod.env("ZZ_OLD") == "old"
        assert env_mod.env("ZZ_OLD") == "old"
    assert len(caught) == 1 and "PAYBRAKE_ZZ_OLD" in str(caught[0].message)
    assert capsys.readouterr().out.count("deprecated") == 1


def test_empty_means_default(monkeypatch):
    monkeypatch.setenv("PAYBRAKE_ZZ_EMPTY", "")
    monkeypatch.delenv("AGENTGUARD_ZZ_EMPTY", raising=False)
    assert env_mod.env("ZZ_EMPTY", "dflt") == "dflt"
