## Description

Explain what this PR changes and why.

## Type of change

- [ ] Bug fix
- [ ] New feature
- [ ] Documentation change (README, templates, etc.)
- [ ] Refactor / internal cleanup with no behavior change

## How did you test it?

Describe which distro/environment you tested on and which cases you verified.

- Distro and version:
- Session: X11 / Wayland

## Checklist

- [ ] I tested the script manually after my changes and it still works
- [ ] I ran `shellcheck script/phonecam.sh` and `shellcheck -S warning -x -P SCRIPTDIR tests/*.sh` and introduced no new warnings
- [ ] I ran `bash tests/run_all.sh` and it passes
- [ ] Comments I added explain the *why*, not the obvious *what*
- [ ] New user-facing messages have both English and Spanish entries
- [ ] I updated the README if the change affects usage or requirements
- [ ] I did not include generated files, temporary files, or credentials
