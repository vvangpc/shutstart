"""Release hygiene: version numbers agree everywhere and the changelog has an entry."""
import importlib.util
import re
from pathlib import Path

from shutstart import __version__

ROOT = Path(__file__).resolve().parent.parent


def _load_release_notes():
    spec = importlib.util.spec_from_file_location("release_notes", ROOT / "tools" / "release_notes.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_version_numbers_agree():
    version_txt = (ROOT / "version.txt").read_text(encoding="utf-8")
    dotted = __version__ + ".0"
    tupled = "(" + ", ".join(dotted.split(".")) + ")"
    assert f"filevers={tupled}" in version_txt
    assert f"prodvers={tupled}" in version_txt
    assert f"u'FileVersion', u'{dotted}'" in version_txt
    assert f"u'ProductVersion', u'{dotted}'" in version_txt

    iss = (ROOT / "installer" / "setup.iss").read_text(encoding="utf-8")
    assert f'#define MyAppVersion "{__version__}"' in iss


def test_changelog_has_current_version():
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(rf"^## \[{re.escape(__version__)}\] - \d{{4}}-\d{{2}}-\d{{2}}$", text, re.M)
    assert f"[{__version__}]: https://github.com/" in text


def test_release_notes_extracts_only_that_section():
    rn = _load_release_notes()
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    body = rn.section(text, "v" + __version__)
    assert body.startswith("### ")
    assert "## [" not in body
    assert "https://github.com/vvangpc/shutstart/compare" not in body
    assert rn.section(text, "v0.0.0") == ""
