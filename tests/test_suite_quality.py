#!/usr/bin/env python3
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
TEST_DIR = ROOT / "tests"
RUNNER = TEST_DIR / "run_all.sh"

# Literal test labels identify logical cases. A pass/fail pair on one source line
# represents one case, so collect each label once per source location.
seen = {}
patterns = [
    re.compile(r"\b(?:check|check_eq|expect_fail|pass_case|fail_case)\s+'([^']+)'"),
    re.compile(r'\b(?:check|check_eq|expect_fail|pass_case|fail_case)\s+"([^\"]+)"'),
    re.compile(r"\bassert_(?:eq|contains)\s+'([^']+)'"),
    re.compile(r'\bassert_(?:eq|contains)\s+"([^\"]+)"'),
]
for path in sorted(TEST_DIR.glob("test_*.sh")):
    for line_no, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
        if line.lstrip().startswith('#'):
            continue
        labels = []
        for pattern in patterns:
            labels.extend(m.group(1).strip() for m in pattern.finditer(line))
        for label in set(labels):
            if label and not label.startswith('$'):
                seen.setdefault(label, []).append(f"{path.name}:{line_no}")

duplicates = {label: locations for label, locations in seen.items() if len(locations) > 1}
assert not duplicates, "Duplicate logical test labels: " + "; ".join(f"{k}: {v}" for k, v in sorted(duplicates.items()))

runner = RUNNER.read_text(encoding="utf-8")
assert "test_full_regression.sh" not in runner, "Obsolete duplicated regression suite remains in run_all.sh"
assert "test_phonecam.sh" not in runner, "Obsolete duplicated phonecam suite remains in run_all.sh"
assert 'PYTHONDONTWRITEBYTECODE=1' in runner, "Python tests must not create repository bytecode"

for path in sorted(TEST_DIR.glob("test_*.sh")):
    text = path.read_text(encoding="utf-8", errors="ignore")
    assert re.search(r"^set -euo pipefail$", text, re.M), f"{path.name} must use set -euo pipefail"
    if "mktemp -d" in text:
        assert "trap " in text and "EXIT" in text, f"{path.name} creates temp state without an EXIT cleanup trap"
    for line_no, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if "|| true" in stripped:
            allowed = ("kill ", "wait ", "rm ", "tr '")
            assert any(token in stripped for token in allowed) or stripped.startswith("trap "), f"{path.name}:{line_no} contains an unguarded '|| true': {stripped}"
        assert "eval \"$(" not in stripped, f"{path.name}:{line_no} uses eval with command substitution"

for path in sorted(TEST_DIR.glob("test_*.sh")):
    text = path.read_text(encoding="utf-8", errors="ignore")
    assert "/tmp/phonecam-cli-" not in text, f"{path.name} writes fixed temporary files outside its own temp directory"

# Literal success labels in user-driven tests must also be unique. Helper definitions
# using "%s" are ignored because they emit dynamic labels already checked above.
literal_ok = {}
for path in sorted(TEST_DIR.glob("test_*.sh")):
    for line_no, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
        for match in re.finditer(r"(?:printf|echo).*?['\"]ok - ([^'\"]+)['\"]", line):
            label = match.group(1).strip()
            if "%s" in label or not label or label.startswith("$"):
                continue
            literal_ok.setdefault(label, []).append(f"{path.name}:{line_no}")
literal_duplicates = {k: v for k, v in literal_ok.items() if len(v) > 1}
assert not literal_duplicates, "Duplicate literal success labels: " + "; ".join(f"{k}: {v}" for k, v in sorted(literal_duplicates.items()))

# The same normalized check command in two suites is a likely duplicate test.
commands = {}
for path in sorted(TEST_DIR.glob("test_*.sh")):
    for line_no, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
        m = re.search(r"\bcheck(?:_eq)?\s+(['\"])(.*?)\1\s+(.*)$", line)
        if not m:
            continue
        command = re.sub(r"\s+", " ", m.group(3).strip())
        if command.startswith("grep ") and "<<<" in command:
            command = re.sub(r"<<<.*$", "<<<", command)
        commands.setdefault(command, []).append(f"{path.name}:{line_no}")
command_duplicates = {k: v for k, v in commands.items() if len({item.split(':',1)[0] for item in v}) > 1}
assert not command_duplicates, "Likely duplicate check commands across suites: " + "; ".join(f"{k}: {v}" for k, v in sorted(command_duplicates.items()))

# CI hardening: a checkout must not leave the job token in .git/config, where every later step (the one holding
# contents: write in release.yml included) could reuse it, and gh must name its repository instead of reading the git remote.
def unsafe_checkouts(text):
    """Return (checkout steps found, line numbers of those without `persist-credentials: false` in their own step)."""
    lines = text.splitlines()
    total, unsafe = 0, []
    for i, line in enumerate(lines):
        m = re.match(r"^(\s*)(- )?uses:\s*actions/checkout@\S+", line)
        if not m:
            continue
        total += 1
        key_indent = len(m.group(1)) + (2 if m.group(2) else 0)
        step = []
        for nxt in lines[i + 1:]:
            if nxt.strip() and len(nxt) - len(nxt.lstrip()) < key_indent:
                break   # the next step (or the end of the job) starts here
            step.append(nxt)
        if not re.search(r"^\s*persist-credentials:\s*false\s*(?:#.*)?$", "\n".join(step), re.M):
            unsafe.append(i + 1)
    return total, unsafe

sample = "    steps:\n      - name: x\n        uses: actions/checkout@v6\n"
assert unsafe_checkouts(sample + "        with:\n          persist-credentials: false\n      - run: true\n") == (1, []), "checkout scan flags a safe step"
assert unsafe_checkouts(sample + "      - run: true\n")[1] == [3], "checkout scan misses a checkout without with:"
assert unsafe_checkouts(sample + "        with:\n          persist-credentials: true\n")[1] == [3], "checkout scan misses persist-credentials: true"
assert unsafe_checkouts(sample + "      - run: true\n        with:\n          persist-credentials: false\n")[1] == [3], "checkout scan credits the setting of the next step"

checkouts = 0
for workflow in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
    total, unsafe = unsafe_checkouts(workflow.read_text(encoding="utf-8"))
    checkouts += total
    assert not unsafe, f"{workflow.name} lines {unsafe}: actions/checkout must set persist-credentials: false"
assert checkouts >= 4, f"checkout scan found only {checkouts} steps in the workflows"

release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
assert "gh release create" in release, "release.yml no longer publishes with gh release create"
assert re.search(r"^\s*GH_REPO:\s*\$\{\{\s*github\.repository\s*\}\}", release, re.M), "gh release create must run with GH_REPO: ${{ github.repository }}"

# Issue templates: GitHub's "Custom issue template" placeholder (placeholder description, empty body) must not ship.
templates = sorted((ROOT / ".github" / "ISSUE_TEMPLATE").glob("*.md"))
assert templates, "no issue templates found"
for template in templates:
    front = re.match(r"---\n(.*?)\n---\n(.*)", template.read_text(encoding="utf-8"), re.S)
    assert front, f"{template.name} has no front matter"
    about = re.search(r"^about:\s*(.+)$", front.group(1), re.M)
    assert about and "purpose here" not in about.group(1), f"{template.name} keeps GitHub's placeholder description"
    assert front.group(2).strip(), f"{template.name} has an empty body"

# ShellCheck on the tests: without tests/.shellcheckrc (a hidden file, easy to lose when copying) ShellCheck cannot follow
# `# shellcheck source=../script/phonecam.sh` and reports every variable a test sets for the script as unused (SC2034).
rc = TEST_DIR / ".shellcheckrc"
assert rc.is_file(), "tests/.shellcheckrc is missing (hidden file: it must keep exactly that name)"
rc_settings = {line.strip() for line in rc.read_text(encoding="utf-8").splitlines() if line.strip() and not line.lstrip().startswith("#")}
assert {"external-sources=true", "source-path=SCRIPTDIR"} <= rc_settings, "tests/.shellcheckrc must set external-sources=true and source-path=SCRIPTDIR"
ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
assert re.search(r"^\s*run:\s*shellcheck -S warning tests/\*\.sh\s*$", ci, re.M), "ci.yml must run: shellcheck -S warning tests/*.sh"

print(f"ok - suite quality: {len(seen)} labelled cases + {len(literal_ok)} literal success labels; no duplicates; {checkouts} workflow checkouts keep no token; {len(templates)} issue templates filled in; ShellCheck configured and run on the tests")
