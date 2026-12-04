"""harness-doctor en/ko parity: the two variants may differ in text, never in code.

Same rule and same normalizers as test_session_retro_parity.py (imported, not copied): every string constant is
blanked, and each f-string is reduced to its formatted values, sorted, because a translation may reorder them.
"""
import ast
from pathlib import Path

import pytest

from test_session_retro_parity import BlankUnordered, first_divergence

SKILLS = Path(__file__).resolve().parents[1] / "skills"
EN, KO = SKILLS / "harness-doctor", SKILLS / "harness-doctor-ko"


@pytest.mark.parametrize("rel", ["scripts/harness_doctor.py", "scripts/relay.py", "tests/test_doctor.py", "tests/mutate.py"])
def test_differs_only_in_text(rel):
    en_src, ko_src = ((d / rel).read_text(encoding="utf-8") for d in (EN, KO))
    assert en_src != ko_src, f"{rel}: both variants have identical text, so the Korean one is not translated"
    en, ko = (BlankUnordered().visit(ast.parse(s)) for s in (en_src, ko_src))
    if ast.dump(en) != ast.dump(ko):
        en_line, ko_line = first_divergence(en, ko)
        pytest.fail(f"{rel}: code differs between variants at en line {en_line}, ko line {ko_line}")
