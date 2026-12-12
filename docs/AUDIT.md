# Z.E.N.O audit: Phases 1–4 (architecture, config, memory/orchestration, tool security)

Audited tree: `main` @ `8e6ee69` plus the archive `Z.E.N.O.zip` committed in that same commit.

## What the repository actually contains

| Part | State |
|------|-------|
| Top-level scaffold (`actions/` … `ai_models/`, `main.py`, `smart_orchestrator.py`) | 353 generated modules, **all stubs** returning `{"status": "stub"}`. Produced by `build_structure.py`. Now packaged as `zeno/`. |
| `paperclip/` | A second, separate generated project (117 capability packages, also stubs; `pytest` collects 0 tests). Left untouched and **not** part of the `zeno` distribution. |
| `Z.E.N.O.zip` → `BrahmaAI-Modified-main/` | The only hand-written code: a Windows PyQt6 desktop assistant forked from "Brahma AI Lite" (`ui.py` 8.8k lines, `chat_page.py`, `dashboard/` FastAPI remote control, `smart_home/`, `agent/` planner/executor, `discord_bot.py`). Incomplete: `main.py`, `chatbot.py`, `SpeechToText.py`, `TextToSpeech.py`, `screenrecognition.py` are 0 bytes, and every `actions.*` module plus `or_client` that it imports is missing. It cannot run as shipped. |
| 10 remote branches (`feat/vision-ai-system`, `feat/screen-recognition-ai`, …) | Unmerged, mostly unrelated generated apps (chemistry, physics, biology, maths, hologram OS). Not touched. |

"REA" does not appear anywhere in `main`, the archive or any branch (case-sensitive and -insensitive searches). MCP is also absent.

## Committed secrets (critical)

`Z.E.N.O.zip` (commit `8e6ee69`, public repo) contains:

* `config/api_keys.json`: Google Gemini API key (`AIzaSy…`, 39 chars) and OpenRouter key (`sk-or-…`, 73 chars)
* `config/firebase_config.json`: Firebase web config (`brahma…` project)
* `config/smart_home.key`: Fernet key, committed together with the `smart_home.sqlite3` / `workspace_store.sqlite3` databases it encrypts

This PR deletes the archive from the tree, but **the keys stay in git history and in every clone. Rotate them.** Purging history (`git filter-repo` + force-push) is the owner's decision and has not been done.

## Findings and status

Severity: C = critical, H = high, M = medium, L = low.

### Phase 1: architecture / packaging
| Sev | Finding | Status |
|-----|---------|--------|
| H | No packaging metadata; `setup.py` was a script that pip-installed at runtime (and shadowed setuptools' `setup.py`) | Fixed: `pyproject.toml`, `pip install .`, console script `zeno` |
| H | 8 top-level packages named `actions`, `security`, `memory`… would collide in site-packages | Fixed: everything under `zeno.*` |
| H | `ai_models/*` referenced undefined `class_name` → `NameError` on every call | Fixed |
| M | `3d_model_generator` invalid identifier/class `_3dModelGenerator` → never loaded | Fixed (`model_3d_generator`) |
| M | 8 copy-pasted autodiscovery `__init__`s, `from . import *` no-op, all import errors silently swallowed | Fixed: `zeno.registry` (thread-safe, records errors; `zeno doctor`) |
| L | Dead scaffolder `build_structure.py` hard-coding `/workspace/project/candy` | Removed |
| L | Runtime state committed (`memory/*.db`, `config/api_keys.json`) | Removed + `.gitignore` |
| — | Circular imports | None found (fresh-interpreter import test) |

### Phase 2: configuration / credentials
| Sev | Finding | Status |
|-----|---------|--------|
| C | Live API keys committed (above) | Removed from tree; **rotation required** |
| H | Three competing secret stores (`config/api_keys.json`, legacy `.env` with `Gmailpassword`, per-module `os.getenv`) | Fixed: `zeno.config` (env > .env > keyring), legacy JSON ignored with warning |
| M | Secrets printable via repr/logs | Fixed: `Secret` type masks itself |
| M | Legacy `.env` asks for a raw Gmail password | Not supported by the new layer; use OAuth/app passwords when email is implemented |

### Phase 3: memory / orchestration
| Sev | Finding | Status |
|-----|---------|--------|
| H | `ai_model_router` stub lacks `reason()` → `AttributeError` for any unroutable task (verified before the fix: `python main.py --task "hello there"` crashed) | Fixed: `zeno.llm` router protocol + offline fallback |
| H | Daemons: `getattr(dict, "poll_all")` → no-op lambdas in infinite loops, no shutdown | Fixed: stop-event loops calling per-module `tick()` |
| M | Planner requested JSON but only parsed numbered lines; unbounded steps | Fixed: JSON parsing, type coercion, `ZENO_MAX_PLAN_STEPS` |
| M | No per-step timeout or isolation | Fixed: bounded pool + timeout (timed-out threads cannot be killed in Python; real tools must honour timeouts themselves) |
| M | Substring keyword routing (`program` → `ram` → system monitor) | Fixed: word boundaries |
| M | Memory: six empty SQLite files in the repo, no code used them | Replaced by `zeno.memory.MemoryStore` (per-user dir, WAL, lock, bounded history, entry truncation) |
| M (legacy) | `dashboard/api_server.py`: session tokens kept in a set forever (unbounded growth) | Not fixed (code lives only in the archive) |

### Phase 4: tool registration / execution security
| Sev | Finding | Status |
|-----|---------|--------|
| C (legacy) | `agent/executor.py` asks Gemini to write Python and runs it with `subprocess.run([python, tmp.py])` in `$HOME`: arbitrary code execution driven by prompt injection | Not ported. `zeno` deliberately has no generated-code executor |
| C (legacy) | `dashboard/api_server.py` + `server.py` bind `0.0.0.0` over plain HTTP; a 6-char PIN with no rate limiting grants `/api/command` and `/api/action/{name}`, i.e. remote control of the PC from the LAN; also auto-opens the Windows firewall via a `shell=True` batch file | Not ported; must be redesigned (localhost only, TLS, rate limiting, token expiry) before reuse |
| H | Any capability could be chosen by the LLM planner (`capability` hint) with no allowlist or confirmation, including `terminal_manager`, `registry_cleaner`, `payment_gateway`, `door_lock_manager`, `keystroke_analyzer`, `network_sniffer` | Fixed: `zeno.policy` (safe/sensitive/dangerous, deny list, confirmation, deny-by-default when unattended, audit log with redaction) |
| H | No safe primitives for path or command handling | Added `zeno.sandbox.resolve_within` (traversal/symlink escape) and `run_command` (no shell, allowlist, metachar rejection, timeout, secret-scrubbed env) |
| M | Surveillance sensors (`keystroke_analyzer`, `network_sniffer`) present as normal capabilities | Classified dangerous; never run by daemons |

Tool implementations are still stubs. The policy and sandbox guard the call sites; each real implementation must use `zeno.sandbox` for any file or process access.
