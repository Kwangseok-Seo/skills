"""topic-routine en/ko parity: the two variants may differ in text, never in code.

Same rule and normalizers as test_session_retro_parity.py (imported, not copied). One addition: the watcher keeps
every message in class T, and a template's {placeholders} are inside its string — blanked by the normalizer — so a
translation that drops or renames one would pass the code check and fail only when that message is sent. The
placeholder sets are compared per template.
"""
import ast
import importlib.util
import string
from pathlib import Path

import pytest

from test_session_retro_parity import Blank, BlankUnordered, first_divergence

SKILLS = Path(__file__).resolve().parents[1] / "skills"
EN, KO = SKILLS / "topic-routine", SKILLS / "topic-routine-ko"


@pytest.mark.parametrize("rel, normalizer", [("scripts/topic_watch.py", BlankUnordered),
                                             ("tests/test_topic_watch.py", Blank),
                                             ("tests/mutate.py", BlankUnordered)])
def test_differs_only_in_text(rel, normalizer):
    en_src, ko_src = ((d / rel).read_text(encoding="utf-8") for d in (EN, KO))
    assert en_src != ko_src, f"{rel}: both variants have identical text, so the Korean one is not translated"
    en, ko = (normalizer().visit(ast.parse(s)) for s in (en_src, ko_src))
    if ast.dump(en) != ast.dump(ko):
        en_line, ko_line = first_divergence(en, ko)
        pytest.fail(f"{rel}: code differs between variants at en line {en_line}, ko line {ko_line}")


def load(skill):
    spec = importlib.util.spec_from_file_location(f"tw_{skill.name.replace('-', '_')}", skill / "scripts/topic_watch.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.T


def fields(template):
    return sorted((name, conv, spec) for _lit, name, spec, conv in string.Formatter().parse(template) if name is not None)


def test_every_template_keeps_its_placeholders():
    en, ko = load(EN), load(KO)
    names = [k for k in vars(en) if not k.startswith("_")]
    assert names == [k for k in vars(ko) if not k.startswith("_")]
    for k in names:
        assert fields(getattr(en, k)) == fields(getattr(ko, k)), f"T.{k}: placeholders differ"


def test_messages_to_sessions_carry_no_master_prefix_of_their_own():
    """send() adds `[master] ` to every message; a template that also had it would send it twice."""
    for t in (load(EN), load(KO)):
        for k in ("msg_conflict", "msg_relay", "msg_final"):
            assert not getattr(t, k).startswith("[master]")
