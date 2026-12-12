import json
import re
import subprocess
from pathlib import Path

from zeno.config import Secret, load_settings, parse_dotenv

REPO = Path(__file__).resolve().parents[1]


def test_env_beats_dotenv_and_placeholders_ignored(tmp_path):
    home = tmp_path / "h"
    home.mkdir()
    (home / ".env").write_text('GEMINI_API_KEY="from-dotenv"\nOPENROUTER_API_KEY=enter your key\n')
    s = load_settings(env={"ZENO_HOME": str(home), "ZENO_DISABLE_KEYRING": "1"}, cwd=tmp_path)
    assert s.secret("GEMINI_API_KEY").get() == "from-dotenv"
    assert not s.secret("OPENROUTER_API_KEY")  # placeholder rejected
    s2 = load_settings(env={"ZENO_HOME": str(home), "GEMINI_API_KEY": "from-env", "ZENO_DISABLE_KEYRING": "1"}, cwd=tmp_path)
    assert s2.secret("GEMINI_API_KEY").get() == "from-env"


def test_legacy_aliases(tmp_path):
    s = load_settings(env={"ZENO_HOME": str(tmp_path), "GeminiAPIKey": "abc123456789", "ZENO_DISABLE_KEYRING": "1"}, cwd=tmp_path)
    assert s.secret("GEMINI_API_KEY").get() == "abc123456789"


def test_legacy_json_is_ignored_with_warning(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "api_keys.json").write_text(json.dumps({"GEMINI_API_KEY": "leaky"}))
    s = load_settings(env={"ZENO_HOME": str(tmp_path / "h"), "ZENO_DISABLE_KEYRING": "1"}, cwd=tmp_path)
    assert not s.secret("GEMINI_API_KEY")
    assert any("api_keys.json" in w for w in s.warnings)


def test_secret_never_prints():
    sec = Secret("sk-very-secret-value")
    assert "very" not in repr(sec) and "very" not in str(sec) and "very" not in f"{sec}"
    assert sec.masked().startswith("sk-v") and "secret" not in sec.masked()


def test_settings_describe_masks(tmp_path):
    s = load_settings(env={"ZENO_HOME": str(tmp_path), "GEMINI_API_KEY": "AIzaSyTOPSECRET1234567", "ZENO_DISABLE_KEYRING": "1"}, cwd=tmp_path)
    assert "TOPSECRET" not in json.dumps(s.describe())


def test_bad_int_setting_falls_back(tmp_path):
    s = load_settings(env={"ZENO_HOME": str(tmp_path), "ZENO_MAX_PLAN_STEPS": "lots", "ZENO_DISABLE_KEYRING": "1"}, cwd=tmp_path)
    assert s.max_plan_steps == 12 and s.warnings


def test_parse_dotenv_variants():
    d = parse_dotenv("export A=1\nB='two words'\nC=3 # comment\n# x=y\nbad line\n")
    assert d == {"A": "1", "B": "two words", "C": "3"}


SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z_\-]{35}"),
    re.compile(r"sk-or-v1-[0-9a-f]{32,}"),
    re.compile(r"sk-(?:proj-)?[A-Za-z0-9]{32,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{36}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
]


def test_no_secrets_in_tracked_files():
    try:
        files = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True).stdout.split()
    except (OSError, subprocess.CalledProcessError):
        files = [str(p.relative_to(REPO)) for p in REPO.rglob("*") if p.is_file() and ".git" not in p.parts]
    hits = []
    for f in files:
        p = REPO / f
        if not p.is_file() or p.stat().st_size > 2_000_000:
            continue
        text = p.read_bytes().decode("utf-8", "ignore")
        for pat in SECRET_PATTERNS:
            if pat.search(text):
                hits.append(f"{f}: {pat.pattern}")
    assert not hits, hits
