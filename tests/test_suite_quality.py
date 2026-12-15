#!/usr/bin/env python3
from pathlib import Path
import os
import re
import shutil
import subprocess
import tempfile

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

# CI hardening: a checkout must not leave the job token in .git/config, where every later step could reuse it.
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
assert checkouts >= 2, f"checkout scan found only {checkouts} steps in the workflows"   # ci.yml: one per job

# Issue templates: GitHub's "Custom issue template" placeholder (placeholder description, empty body) must not ship: describe it or delete it.
def template_problems(text):
    """Problems of one issue template: front matter, an `about:` description that is not GitHub's placeholder, a body."""
    front = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S)
    if not front:
        return ["has no front matter"]
    problems = []
    about = re.search(r"^about:\s*(.+)$", front.group(1), re.M)
    if not about:
        problems.append("has no about: description")
    elif "purpose here" in about.group(1):
        problems.append("keeps GitHub's placeholder description")
    if not front.group(2).strip():
        problems.append("has an empty body")
    return problems

filled = "---\nname: N\nabout: A real description\n---\n\n## Body\n"
placeholder = "---\nname: Custom issue template\nabout: Describe this issue template's purpose here.\ntitle: ''\nlabels: ''\nassignees: ''\n\n---\n\n"
assert template_problems(filled) == [], "template scan flags a filled-in template"
for case, sample, expected in (
    ("GitHub's placeholder template", placeholder, "placeholder description"),
    ("GitHub's placeholder template, empty body included", placeholder, "empty body"),
    ("a placeholder description with a body", placeholder + "## Body\n", "placeholder description"),
    ("an empty body", filled.replace("\n## Body\n", ""), "empty body"),
    ("a missing about", filled.replace("about: A real description\n", ""), "no about"),
    ("no front matter", "## Body\n", "no front matter"),
):
    assert any(expected in p for p in template_problems(sample)), f"template scan misses {case}"

templates = sorted((ROOT / ".github" / "ISSUE_TEMPLATE").glob("*.md"))
assert templates, "no issue templates found"
for template in templates:
    problems = template_problems(template.read_text(encoding="utf-8"))
    assert not problems, f".github/ISSUE_TEMPLATE/{template.name} " + " and ".join(problems) + ": write a real description and body, or delete the file"

# Scriptya lists phonecam.sh from the metadata block right after the shebang: one `# KEY: value` line each for MENU, DESCRIPTION, ORDER and
# ICON (a path relative to the script). Nothing else would notice a lost key, a non-numeric ORDER or an icon that does not exist: the entry
# would only lose its place in the menu or its picture. CONFIRM, TERMINAL and SUDO stay off (the README says so): PhoneCam opens its own
# menu, and install/uninstall refuse to run as root, so a `SUDO: true` would make Scriptya launch a script that exits at once.
HEADER_KEYS = ("MENU", "DESCRIPTION", "ORDER", "ICON")
OFF_KEYS = ("CONFIRM", "TERMINAL", "SUDO")
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

def scriptya_header(text, script_dir, root):
    """Return (fields, problems) for the `# KEY: value` block right after the shebang; the ICON must be a PNG inside `root`."""
    lines = text.splitlines()
    fields, problems = {}, []
    if not lines or lines[0] != "#!/usr/bin/env bash":
        problems.append("line 1 must be #!/usr/bin/env bash")
    for line in lines[1:]:
        m = re.match(r"^# ([A-Z]+): (\S.*)$", line)
        if not m:
            break   # the block ends at the first line that is not `# KEY: value`
        if m.group(1) in fields:
            problems.append(f"{m.group(1)} appears twice")
        fields[m.group(1)] = m.group(2).rstrip()
    problems += [f"{key} is missing from the block right after the shebang" for key in HEADER_KEYS if key not in fields]
    if "ORDER" in fields and not re.fullmatch(r"[0-9]+", fields["ORDER"]):
        problems.append(f"ORDER must be a whole number, not {fields['ORDER']!r}")
    problems += [f"{key} must not be true: PhoneCam opens its own menu and asks for sudo itself" for key in OFF_KEYS if fields.get(key, "").lower() == "true"]
    if "ICON" in fields:
        icon = (script_dir / fields["ICON"]).resolve()
        if not icon.is_relative_to(root.resolve()) or not icon.is_file():
            problems.append(f"ICON {fields['ICON']} is not a file inside the repository")
        elif icon.read_bytes()[:8] != PNG_SIGNATURE:
            problems.append(f"ICON {fields['ICON']} is not a PNG")
    return fields, problems

with tempfile.TemporaryDirectory() as tmp:
    repo = Path(tmp) / "repo"
    (repo / "script").mkdir(parents=True)
    (repo / "assets").mkdir()
    (repo / "assets" / "i.png").write_bytes(PNG_SIGNATURE)
    (repo / "assets" / "not-png.png").write_bytes(b"text")
    (Path(tmp) / "outside.png").write_bytes(PNG_SIGNATURE)
    good = "#!/usr/bin/env bash\n# MENU: M\n# DESCRIPTION: D\n# ORDER: 7\n# ICON: ../assets/i.png\n# free text: not a key\nset -u\n"
    assert scriptya_header(good, repo / "script", repo) == ({"MENU": "M", "DESCRIPTION": "D", "ORDER": "7", "ICON": "../assets/i.png"}, []), "header scan flags a valid block"
    for case, sample, expected in (
        ("a missing shebang", good.replace("#!/usr/bin/env bash\n", "", 1), "line 1"),
        ("a missing MENU", good.replace("# MENU: M\n", ""), "MENU is missing"),
        ("a missing DESCRIPTION", good.replace("# DESCRIPTION: D\n", ""), "DESCRIPTION is missing"),
        ("an empty DESCRIPTION", good.replace("# DESCRIPTION: D\n", "# DESCRIPTION: \n"), "DESCRIPTION is missing"),
        ("a non-numeric ORDER", good.replace("ORDER: 7", "ORDER: first"), "ORDER must"),
        ("a missing icon file", good.replace("i.png", "gone.png"), "ICON"),
        ("an icon outside the repository", good.replace("../assets/i.png", "../../outside.png"), "ICON"),
        ("an icon that is not a PNG", good.replace("i.png", "not-png.png"), "not a PNG"),
        ("a repeated key", good.replace("# ORDER: 7\n", "# ORDER: 7\n# ORDER: 8\n"), "twice"),
        ("the block pushed down by a comment", good.replace("# MENU: M\n", "# free text\n# MENU: M\n"), "MENU is missing"),
        ("SUDO: true", good.replace("# ORDER: 7\n", "# ORDER: 7\n# SUDO: true\n"), "SUDO must not be true"),
        ("TERMINAL: TRUE (Scriptya lowercases the value)", good.replace("# ORDER: 7\n", "# ORDER: 7\n# TERMINAL: TRUE\n"), "TERMINAL must not be true"),
        ("CONFIRM: true", good.replace("# ORDER: 7\n", "# ORDER: 7\n# CONFIRM: true\n"), "CONFIRM must not be true"),
    ):
        assert any(expected in p for p in scriptya_header(sample, repo / "script", repo)[1]), f"header scan misses {case}"
    off = good.replace("# ORDER: 7\n", "# ORDER: 7\n# CONFIRM: false\n# TERMINAL: false\n# SUDO: false\n")
    assert scriptya_header(off, repo / "script", repo)[1] == [], "header scan flags CONFIRM, TERMINAL and SUDO set to false"

header, problems = scriptya_header((ROOT / "script" / "phonecam.sh").read_text(encoding="utf-8"), ROOT / "script", ROOT)
assert not problems, "script/phonecam.sh, Scriptya metadata block: " + "; ".join(problems)

# The repository carries no ShellCheck settings file: the options are on the command line of the CI and of CONTRIBUTING. `-x -P SCRIPTDIR`
# lets ShellCheck follow `# shellcheck source=../script/phonecam.sh`; without them every variable a test sets for the script is reported
# as unused (SC2034).
rc_files = sorted(p.relative_to(ROOT).as_posix() for name in ("shellcheckrc", ".shellcheckrc", "_.shellcheckrc") for p in ROOT.rglob(name))
assert not rc_files, f"ShellCheck settings must stay out of the repository: {rc_files}"

# The CI checks the program with this repository's own suites and nothing else: ShellCheck on the script and on the tests, then the whole
# battery, under a read-only token and a time limit on every job (a hung step would otherwise hold the runner for six hours).
CI_COMMANDS = ("shellcheck script/phonecam.sh", "shellcheck -S warning -x -P SCRIPTDIR tests/*.sh", "bash tests/run_all.sh")
workflow_files = sorted(p.name for p in (ROOT / ".github" / "workflows").iterdir())
assert workflow_files == ["ci.yml"], f"ci.yml must be the only workflow, found {workflow_files} (git rm the others)"
assert not (ROOT / ".github" / "dependabot.yml").exists(), "dependabot.yml must not ship (git rm .github/dependabot.yml)"
ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
for command in CI_COMMANDS:
    assert re.search(rf"^\s*run:\s*{re.escape(command)}\s*$", ci, re.M), f"ci.yml must run: {command}"
for doc in ("CONTRIBUTING.md", "PULL_REQUEST_TEMPLATE.md"):
    doc_text = (ROOT / ".github" / doc).read_text(encoding="utf-8")
    for command in CI_COMMANDS:
        assert command in doc_text, f"{doc} must name the CI command: {command}"
assert re.search(r"^permissions:\n  contents: read\s*$", ci, re.M), "ci.yml must set permissions: contents: read for the whole workflow"

def write_permissions(text):
    """Line numbers where a `permissions:` block grants write access (`write-all`, or `<scope>: write`)."""
    lines, found = text.splitlines(), []
    for i, line in enumerate(lines):
        block = re.match(r"^(\s*)permissions:\s*([^#]*?)\s*(?:#.*)?$", line)
        if not block:
            continue
        if block.group(2):   # inline form: permissions: write-all
            if block.group(2) == "write-all":
                found.append(i + 1)
            continue
        for j in range(i + 1, len(lines)):
            if lines[j].strip() and len(lines[j]) - len(lines[j].lstrip()) <= len(block.group(1)):
                break   # the block ended
            if re.match(r"^\s*[\w-]+:\s*write\s*(?:#.*)?$", lines[j]):
                found.append(j + 1)
    return found

def jobs_without_timeout(text):
    """(jobs found, those that set no `timeout-minutes`)."""
    found, current, limited, in_jobs = [], None, set(), False
    for line in text.splitlines():
        if re.match(r"^jobs:\s*$", line):
            in_jobs = True
        elif in_jobs and line.strip() and not line.startswith((" ", "#")):
            in_jobs = False   # another top-level key
        elif in_jobs:
            job = re.match(r"^  ([\w-]+):\s*$", line)
            if job:
                current = job.group(1)
                found.append(current)
            elif current and re.match(r"^    timeout-minutes:\s*[1-9]\d*\s*(?:#.*)?$", line):
                limited.add(current)
    return found, [job for job in found if job not in limited]

assert write_permissions("permissions:\n  contents: read\n") == [], "permission scan flags a read-only token"
assert write_permissions("permissions:\n  contents: read\njobs:\n  a:\n    permissions:\n      contents: write\n") == [6], "permission scan misses a job-level write"
assert write_permissions("permissions: write-all\n") == [1], "permission scan misses write-all"
assert write_permissions("    steps:\n      - name: write notes\n") == [], "permission scan flags a step name"
sample = "jobs:\n  a:\n    timeout-minutes: 5\n    steps: []\n  b:\n    steps: []\n"
assert jobs_without_timeout(sample) == (["a", "b"], ["b"]), "timeout scan misses a job without a limit"
assert jobs_without_timeout(sample.replace("  b:\n", "  b:\n    timeout-minutes: 20   # x\n")) == (["a", "b"], []), "timeout scan flags a job that has one"

for workflow in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
    text = workflow.read_text(encoding="utf-8")
    granted = write_permissions(text)
    assert not granted, f"{workflow.name} lines {granted}: the CI only reads the repository, it must not ask for write access"
    jobs, unlimited = jobs_without_timeout(text)
    assert jobs, f"{workflow.name}: the timeout scan found no jobs"
    assert not unlimited, f"{workflow.name}: jobs without timeout-minutes: {unlimited}"

# run_all.sh stops at the first failing suite and names it, says so when the time limit was what stopped it, and fails a suite that leaves files
# in its TMPDIR, HOME or XDG_RUNTIME_DIR (the last two are paths of that TMPDIR, so a suite that does not set its own never touches the real ones):
# the last lines of a CI log are the ones read. A copy of the runner over a stub first suite stands in for the real battery.
def run_battery(stub, limit="30", github_actions=False):
    """Run a copy of run_all.sh whose first suite (localization) is `stub`; return (exit code, stdout, stderr)."""
    with tempfile.TemporaryDirectory() as tmp:
        tests = Path(tmp) / "tests"
        tests.mkdir()
        shutil.copy(RUNNER, tests / "run_all.sh")
        (tests / "test_localization.py").write_text(stub, encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_ACTIONS", "SUITE_TIMEOUT")}
        env["SUITE_TIMEOUT"] = limit
        if github_actions:
            env["GITHUB_ACTIONS"] = "true"
        done = subprocess.run(["bash", str(tests / "run_all.sh")], capture_output=True, text=True, env=env, timeout=60)
        return done.returncode, done.stdout, done.stderr

rc_, out, err = run_battery("raise SystemExit(3)\n")
assert rc_ == 3 and "SUITE FAILED: localization failed (exit 3)" in err and "::error" not in out, f"run_all.sh does not name a failing suite and keep its exit code: {(rc_, out, err)}"
rc_, out, err = run_battery("import time\ntime.sleep(30)\n", limit="1")
assert rc_ == 124 and "SUITE FAILED: localization timed out after 1 s" in err, f"run_all.sh does not say that a hung suite timed out: {(rc_, out, err)}"
rc_, out, err = run_battery("raise SystemExit(3)\n", github_actions=True)
assert "::error title=Test suite::localization failed (exit 3)" in out.splitlines(), f"run_all.sh does not annotate a failure in GitHub Actions: {out!r}"
rc_, out, err = run_battery("import os, tempfile\nopen(os.path.join(tempfile.gettempdir(), '.leftover'), 'w').close()\n")
assert rc_ == 1 and "SUITE FAILED: localization left files in TMPDIR: .leftover" in err, f"run_all.sh does not fail a suite that leaves files in TMPDIR: {(rc_, out, err)}"
for var in ("HOME", "XDG_RUNTIME_DIR"):   # a suite that forgets to set its own lands in a throwaway path of its TMPDIR and is told so
    rc_, out, err = run_battery(f"import os\nos.makedirs(os.path.join(os.environ['{var}'], 'phonecam'))\n")
    assert rc_ == 1 and f"SUITE FAILED: localization left files in TMPDIR: {var}" in err, f"run_all.sh does not fail a suite that writes into {var}: {(rc_, out, err)}"
rc_, out, err = run_battery("import os, tempfile\ntmp = tempfile.gettempdir()\nfor var in ('HOME', 'XDG_RUNTIME_DIR'):\n    assert os.environ[var].startswith(tmp + '/') and not os.path.exists(os.environ[var]), var\n")   # passes; the next suite does not exist in the copy
assert rc_ == 2 and "SUITE FAILED: ui-aesthetics failed (exit 2)" in err, f"run_all.sh does not give each suite a HOME and an XDG_RUNTIME_DIR of its own inside its TMPDIR, not created yet: {(rc_, out, err)}"
rc_, out, err = run_battery("import tempfile\nwith tempfile.TemporaryDirectory():\n    pass\n")   # cleans up after itself; the next suite does not exist in the copy: the run must go on to it and name it
assert rc_ == 2 and "== ui-aesthetics ==" in out and "SUITE FAILED: ui-aesthetics failed (exit 2)" in err, f"run_all.sh does not go on after a passing suite: {(rc_, out, err)}"

print(f"ok - suite quality: {len(seen)} labelled cases + {len(literal_ok)} literal success labels; no duplicates; {checkouts} workflow checkouts keep no token; CI read-only, every job time-limited, ShellCheck on script and tests plus the battery; run_all.sh names the failing suite and the one that leaves files in TMPDIR, HOME or XDG_RUNTIME_DIR; {len(templates)} issue templates filled in; Scriptya header ({', '.join(header)}) with an existing icon and CONFIRM, TERMINAL and SUDO off; ci.yml is the only workflow; no ShellCheck settings file")
