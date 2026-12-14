#!/usr/bin/env python3
import re
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "script" / "phonecam.sh"
README = ROOT / "README.md"
README_ES = ROOT / "README-es.md"

def shell_words_after(src, pos):
    """Count the shell words of a command starting at pos, up to the first unquoted terminator."""
    n, count, in_word = len(src), 0, False
    while pos < n:
        c = src[pos]
        if c in " \t":
            in_word = False; pos += 1; continue
        if c in "\n;|&<>)":
            break
        if not in_word:
            fd = re.match(r"\d+(?=[<>])", src[pos:pos + 8])
            if fd:  # "2>file": the digits name a file descriptor, they are not an argument
                pos += fd.end(); continue
            count += 1; in_word = True
        if c == "\\":
            pos += 2
        elif c == "'":
            pos = src.find("'", pos + 1) + 1 or n
        elif c == '"':
            pos = skip_double_quotes(src, pos + 1)
        elif src.startswith("$(", pos):
            pos = skip_parens(src, pos + 2)
        elif src.startswith("${", pos):
            pos = src.find("}", pos + 2) + 1 or n
        else:
            pos += 1
    return count


def skip_double_quotes(src, pos):
    n = len(src)
    while pos < n and src[pos] != '"':
        if src[pos] == "\\":
            pos += 2
        elif src.startswith("$(", pos):
            pos = skip_parens(src, pos + 2)
        else:
            pos += 1
    return pos + 1


def skip_parens(src, pos):
    n, depth = len(src), 1
    while pos < n and depth:
        c = src[pos]
        if c == "\\":
            pos += 2; continue
        if c == "'":
            pos = src.find("'", pos + 1) + 1 or n; continue
        if c == '"':
            pos = skip_double_quotes(src, pos + 1); continue
        depth += (c == "(") - (c == ")")
        pos += 1
    return pos


text = SCRIPT.read_text(encoding="utf-8")
errors = []

marker = "done <<'EOF'"
start = text.find(marker)
if start == -1:
    errors.append("message catalog heredoc not found")
else:
    start = text.find("\n", start) + 1
    end = text.find("\nEOF\n", start)
    rows = text[start:end].splitlines() if end != -1 else []
    keys = set()
    catalog = {}
    for n, row in enumerate(rows, 1):
        parts = row.split("\t")
        if len(parts) != 3:
            errors.append(f"catalog row {n}: expected 3 tab-separated fields")
            continue
        key, en, es = parts
        if key in keys:
            errors.append(f"duplicate catalog key: {key}")
        keys.add(key)
        catalog[key] = (en, es)
        if not en or not es:
            errors.append(f"empty translation: {key}")
        # Both languages must preserve the same printf placeholders and escaped line breaks.
        if re.findall(r"%[a-zA-Z]", en) != re.findall(r"%[a-zA-Z]", es):
            errors.append(f"placeholder mismatch: {key}")
        if en.count(r"\n") != es.count(r"\n"):
            errors.append(f"escaped newline mismatch: {key}")
        # Single-line messages keep the same closing punctuation across languages.
        if r"\n" not in en and r"\n" not in es and en[-1:] in '.!?…' and es[-1:] != en[-1:]:
            errors.append(f"closing punctuation mismatch: {key}")

    # Every translation key used by the script must exist; unused catalog entries are rejected.
    calls = set(re.findall(r"\bt\s+(?:[\"\'])?([A-Z][A-Z0-9_]*)(?:[\"\'])?\b", text))
    missing = sorted(calls - keys)
    unused = sorted(keys - calls)
    if missing:
        errors.append("missing catalog keys: " + ", ".join(missing))
    if unused:
        errors.append("unused catalog keys: " + ", ".join(unused))

    # A sentence lives in one key: KEY next to KEY2 (or KEY1, KEY2) is one message cut in pieces, which cannot be reordered in translation.
    def split_keys(names):
        stems = {}
        for name in names:
            stems.setdefault(name.rstrip("0123456789"), []).append(name)
        return sorted(n for group in stems.values() if len(group) > 1 for n in group)

    if split_keys({"A_B", "A_B2", "C_D"}) != ["A_B", "A_B2"] or split_keys({"A_B1", "A_B2"}) != ["A_B1", "A_B2"] or split_keys({"A_B", "C_D"}):
        errors.append("split-key check does not behave as intended")
    if split_keys(keys):
        errors.append("sentence split across catalog keys: " + ", ".join(split_keys(keys)))

    # Each t call must pass exactly as many arguments as its message has printf placeholders:
    # printf pads missing ones with blanks and silently repeats the format for extra ones.
    def placeholders(message):
        return len(re.findall(r"%[-0-9.]*[a-zA-Z]", message.replace("%%", "")))

    # The key may be quoted ($(t "KEY")). The guard is deliberately looser than the scan, so any call
    # shape the scan cannot parse is reported instead of silently skipped.
    T_CALL = r"(?<![\w$-])t[ \t]+([\"']?)([A-Z][A-Z0-9_]*)\1(?=[\s)\"';|&]|$)"
    T_LOOKALIKE = r"(?<![\w$-])t(?:[ \t]|\\\n)+[\"']?[A-Z]"

    def arity_scan(script):
        """(errors, calls checked) for the t calls in a script text."""
        head = script.find("\nEOF\n", script.find(marker))
        body, found, checked = script[head:], [], 0
        for call in re.finditer(T_CALL, body):
            key = call.group(2)
            if key not in catalog:
                continue
            line_no = script.count("\n", 0, head) + body.count("\n", 0, call.start()) + 1
            given = shell_words_after(body, call.end())
            checked += 1
            for lang, message in zip(("EN", "ES"), catalog[key]):
                if placeholders(message) != given:
                    found.append(f"t {key} at line {line_no}: {given} argument(s) for {placeholders(message)} placeholder(s) in {lang}")
        if checked < len(re.findall(T_LOOKALIKE, body)):
            found.append("argument-count scan skipped some t calls")
        return found, checked

    scan_errors, arity_checked = arity_scan(text)
    errors.extend(scan_errors)

    # Mutations: the scan must flag each of these, or a green run proves nothing.
    for name, old, new in (
        ("quoted key given an argument", '$(t "DESKTOP_GENERIC")', '$(t "DESKTOP_GENERIC" extra)'),
        ("unquoted key missing its argument", 't V4L2_MISSING "$V4L2_DEVICE"', "t V4L2_MISSING"),
        ("call shape the scan cannot parse", '$(t "DESKTOP_COMMENT")', '$(t "DESKTOP_COMMENT"x)'),
        ("file-descriptor redirection hiding a missing argument", 't V4L2_MISSING "$V4L2_DEVICE"', "t V4L2_MISSING 2>/dev/null"),
        ("call split from its key by a line continuation", '$(t "DESKTOP_COMMENT")', '$(t \\\n "DESKTOP_COMMENT")'),
    ):
        mutant = text.replace(old, new, 1)
        if mutant == text or not arity_scan(mutant)[0]:
            errors.append(f"arity scan does not catch: {name}")

    if arity_scan(text.replace('t V4L2_MISSING "$V4L2_DEVICE"', 't V4L2_MISSING "$V4L2_DEVICE" 2>/dev/null', 1))[0]:
        errors.append("arity scan rejects a correct call followed by a redirection")

    # Prevent accidental printf expansion in a translation with no argument.
    if re.search(r"(?<!\w)printf \"\$text\"", text):
        errors.append("translation helper passes catalog text directly as an unsafe printf format")
    if "printf '%b' \"$text\"" not in text:
        errors.append("translation helper does not preserve escaped newlines for messages without arguments")

    # These are technical command/config values and must remain identical where translated text mentions them.
    required_literals = ["scrcpy", "v4l2loopback", "PipeWire", "PulseAudio", "PHONECAM_LANG", "AUTO_MODE", "CAMERA_FACING"]
    for key, (en, es) in catalog.items():
        for literal in required_literals:
            if literal in en and literal not in es:
                errors.append(f"technical literal lost in Spanish translation: {key}: {literal}")

    expected_buttons = {"BTN_OK": ("OK", "Aceptar"), "BTN_CANCEL": ("Cancel", "Cancelar"), "BTN_YES": ("Yes", "Sí"), "BTN_NO": ("No", "No")}
    if {k: catalog.get(k) for k in expected_buttons} != expected_buttons:
        errors.append("button labels BTN_OK/BTN_CANCEL/BTN_YES/BTN_NO are missing or changed")
    else:
        for lang, i in (("EN", 0), ("ES", 1)):   # a text that names a button must name the one its dialog shows
            if catalog["BTN_OK"][i] not in catalog["ADV_TEXT"][i]:
                errors.append(f"ADV_TEXT ({lang}) does not name the '{catalog['BTN_OK'][i]}' button of its dialog")

    def dialog_problems(script):
        """Dialogs that would open with the desktop's button texts: a raw zenity call, or a yad dialog without --button."""
        body = script[script.find("\nEOF\n", script.find(marker)):]
        code = "\n".join(l for l in body.splitlines() if not l.lstrip().startswith("#")).replace("\\\n", " ")
        found = [f"zenity called around zenity_dialog: {m.group(0)}" for m in re.finditer(r"(?<![\w-])zenity\s+--[a-z-]+", code)]
        for m in re.finditer(r"(?<![\w-])yad\s+--(?!notification)[a-z-]+[^\n]*", code):
            if '--button="$(t BTN_CANCEL):1"' not in m.group(0) or '--button="$(t BTN_OK):0"' not in m.group(0):
                found.append(f"yad dialog without PhoneCam's own buttons: {m.group(0)[:70]}")
        return found

    accented = [k for k, (en, _) in catalog.items() if re.search("[áéíóúñ¿¡]", en, re.I)]
    if accented:
        errors.append("Spanish characters in the English column: " + ", ".join(accented))

    # The "remember this PC" checkbox of Android's USB debugging prompt, quoted exactly as the phone shows it.
    android_label = ("Always allow from this computer", "Permitir siempre desde este ordenador")
    for key in ("ADB_ACCEPT", "CONNECTION_HELP"):
        if any(label not in value for label, value in zip(android_label, catalog[key])):
            errors.append(f"{key} does not quote Android's checkbox label")
    for path, label in zip((README, README_ES), android_label):
        if label not in path.read_text(encoding="utf-8"):
            errors.append(f"{path.name} does not quote Android's checkbox label")
    old_label = re.compile("remember this computer|recordar en este equipo", re.I)
    if any(old_label.search(t) for t in (text, README.read_text(encoding="utf-8"), README_ES.read_text(encoding="utf-8"))):
        errors.append("a label Android does not show is still quoted")
    # A validation message names its form field with the same words as the field's label, so the error maps to the field.
    for label_key, message_key in (("ADV_FPS", "VALIDATE_FPS"), ("ADV_BITRATE", "VALIDATE_BITRATE")):
        for lang, label, message in zip(("English", "Spanish"), catalog[label_key], catalog[message_key]):
            if label.split(" (")[0] != message.split(":")[0]:
                errors.append(f"{message_key} ({lang}) does not name the field as {label_key} does")
    # `config` opens a zenity form when one is available, so its help line must not describe only the editor.
    for lang, value in zip(("English", "Spanish"), catalog["USAGE_CONFIG"]):
        if "zenity" not in value:
            errors.append(f"USAGE_CONFIG ({lang}) does not mention the zenity form")
    # Spanish menu names follow AOSP's `es` strings, not the es-US or manufacturer variants; the help and the README must still use the AOSP name.
    readme_es = README_ES.read_text(encoding="utf-8")
    for variant, aosp in (("Opciones de desarrollador", "Opciones para desarrolladores"), ("Acerca del teléfono", "Información del teléfono")):
        if variant.lower() in (text + readme_es).lower():
            errors.append(f"Spanish text names the menu '{variant}'; AOSP's es strings call it '{aosp}'")
        if aosp not in catalog["CONNECTION_HELP"][1] or aosp not in readme_es:
            errors.append(f"CONNECTION_HELP (Spanish) and README-es.md must name the menu '{aosp}'")

    # shim's blue screen is never translated: the help and both READMEs name its title and the entries to pick, in the order
    # of the screens (rhboot/shim, MokManager.c: the "Enroll MOK" menu entry, "Continue", then the "Yes"/"No" question), and say that
    # the password asked for is the one chosen during the installation (Ubuntu's update-secureboot-policy asks for it through apt).
    mok_screen = ("Perform MOK management", "Enroll MOK", "Continue", "Yes")
    readme_en = README.read_text(encoding="utf-8")
    secure_boot_line = lambda doc: next((l for l in doc.splitlines() if "Perform MOK management" in l), "")   # "Yes" also appears elsewhere in a README
    for source, value, password in (("MOK_WARN (English)", catalog["MOK_WARN"][0], "password"), ("MOK_WARN (Spanish)", catalog["MOK_WARN"][1], "contraseña"),
                                    ("README.md", secure_boot_line(readme_en), "password"), ("README-es.md", secure_boot_line(readme_es), "contraseña")):
        errors.extend(f"{source} does not quote the MOK screen text '{shown}'" for shown in mok_screen if shown not in value)
        positions = [value.find(shown) for shown in mok_screen]
        if -1 not in positions and positions != sorted(positions):
            errors.append(f"{source} names the MOK screen entries out of order; the screens show {' > '.join(mok_screen)}")
        if password not in value.lower():
            errors.append(f"{source} does not mention the '{password}' that the MOK screen asks for")
    if "MOK Management" in text + readme_es + readme_en:
        errors.append("'MOK Management' is not what the blue screen shows; it says 'Perform MOK management'")

    errors.extend(dialog_problems(text))
    for name, old, new in (   # mutations: the scan must flag each of these
        ("zenity called around the wrapper", "zenity_dialog --info", "zenity --info"),
        ("yad dialog without its buttons", '--button="$(t BTN_CANCEL):1" --button="$(t BTN_OK):0"', ""),
    ):
        mutant = text.replace(old, new, 1)
        if mutant == text or not dialog_problems(mutant):
            errors.append(f"dialog-button scan does not catch: {name}")

if not README.exists() or not README_ES.exists():
    errors.append("bilingual README files are incomplete")
else:
    en = README.read_text(encoding="utf-8")
    es = README_ES.read_text(encoding="utf-8")
    if "[Español](README-es.md)" not in en:
        errors.append("English README does not link to Spanish README")
    if "[English version](README.md)" not in es:
        errors.append("Spanish README does not link to English README")
    for name, data in (("English", en), ("Spanish", es)):
        if "PHONECAM_LANG" not in data:
            errors.append(f"{name} README does not document PHONECAM_LANG")
        if "phonecam l" not in data:
            errors.append(f"{name} README does not document the quick language switch")
    # A version bump must reach the badge and the newest "what's new" heading of both READMEs, and the tag example of release.yml.
    version = (re.search(r'^PHONECAM_VERSION="([^"]+)"', text, re.M) or [None, None])[1]
    release_yml = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    for name, data, badge, heading in (("English", en, f"badge/version-{version}-blue", f"## What's new in {version}"),
                                       ("Spanish", es, f"badge/versi%C3%B3n-{version}-blue", f"## Novedades de la {version}")):
        if not version or badge not in data:
            errors.append(f"{name} README badge does not show PHONECAM_VERSION {version}")
        first = re.search(r"^## (?:What's new in|Novedades de la) .+$", data, re.M)
        if not first or first.group(0) != heading:
            errors.append(f"{name} README: newest what's-new heading is {first.group(0) if first else None!r}, expected {heading!r}")
    if not version or f"git tag v{version} && git push origin v{version}" not in release_yml:
        errors.append(f"release.yml does not show the tag example for PHONECAM_VERSION {version}")
    # Every PHONECAM_* variable the script reads from the environment (${NAME:-default}) is documented in both READMEs;
    # the two internal ones (language of the caller, uninstall re-exec handshake) are not settings.
    internal = {"PHONECAM_LANG_ENV", "PHONECAM_UNINSTALL_TMP"}
    tunables = sorted(set(re.findall(r"\$\{(PHONECAM_[A-Z0-9_]+):-", text)) - internal)
    if not {"PHONECAM_LANG", "PHONECAM_START_GRACE", "PHONECAM_DISPLAY_WAIT"} <= set(tunables):
        errors.append(f"environment-variable scan found {tunables}, expected at least LANG, START_GRACE and DISPLAY_WAIT")
    for name, data in (("English", en), ("Spanish", es)):
        errors.extend(f"{name} README does not document {var}" for var in tunables if var not in data)
    # Both command tables must list the same commands (a prose mention elsewhere does not make up for a missing row).
    cmds = lambda data: sorted(re.findall(r"^\| `(phonecam[^`]*)`", data, re.M))
    if cmds(en) != cmds(es):
        errors.append(f"README command tables differ: only English {sorted(set(cmds(en)) - set(cmds(es)))}, only Spanish {sorted(set(cmds(es)) - set(cmds(en)))}")
    # Each README shows screenshots in its own language, from files in the repo (one hosted image shared by both cannot).
    for name, data, lang in (("English", en, "en"), ("Spanish", es, "es")):
        shots = [s for s in re.findall(r'<img[^>]*\bsrc="([^"]+)"', data) if not s.endswith("phonecam-icon.png")]
        if not shots or not all(re.fullmatch(rf"assets/screenshots/[\w-]+-{lang}\.png", s) and (ROOT / s).is_file() for s in shots):
            errors.append(f"{name} README screenshots must be existing assets/screenshots/*-{lang}.png files: {shots}")
        # width= is the PNG's own pixel width (IHDR), so the README shows each screenshot unscaled.
        for tag in re.findall(r"<img\b[^>]*>", data):
            src, width = re.search(r'\bsrc="(assets/screenshots/[^"]+)"', tag), re.search(r'\bwidth="(\d+)"', tag)
            if src and (ROOT / src.group(1)).is_file():
                head = (ROOT / src.group(1)).read_bytes()[:24]
                real = struct.unpack(">I", head[16:20])[0] if head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR" else None
                if real is None or not width or int(width.group(1)) != real:
                    errors.append(f"{name} README: {src.group(1)} is {real} px wide, its width is {width.group(1) if width else None}")
    # Internal links must resolve to real local sections/files.
    for name, data in (("English", en), ("Spanish", es)):
        headings = set()
        for h in re.findall(r"^#{2,6} +(.+)$", data, re.M):
            slug = re.sub(r"[^\w -]", "", h.lower(), flags=re.UNICODE).replace(" ", "-")
            headings.add(slug)
        for target in re.findall(r"\]\((#[^)]+)\)", data):
            if target[1:] not in headings:
                errors.append(f"{name} README has unresolved internal link: {target}")
        for target in re.findall(r"\]\(([^)#][^)]*)\)", data):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            target_path = (ROOT / target.split("#", 1)[0]).resolve()
            if not target_path.exists():
                errors.append(f"{name} README has unresolved local link: {target}")
    # The main README is English: obvious Spanish-only markers should not remain in prose.
    for forbidden in ["## Qué es", "## Ventajas", "## Compatibilidad", "## Instalación", "## Idioma y roadmap"]:
        if forbidden in en:
            errors.append(f"English README still contains Spanish heading: {forbidden}")

if errors:
    for error in errors:
        print(f"not ok - {error}")
    sys.exit(1)

print(f"ok - localization catalog, placeholders, technical literals, {arity_checked} t-call argument counts and bilingual README integrity")
