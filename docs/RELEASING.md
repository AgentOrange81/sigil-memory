# Releasing sigil

A release is three things that must agree: the version string, the CHANGELOG section, and the tag.
CI builds the artifacts from the tag; everything below is what a person does before and after that.

## The version lives in three places

| file | what it holds | who reads it |
|---|---|---|
| `pyproject.toml` | `version = "0.11.0"` | the wheel and sdist filenames, and pip |
| `sigil/__init__.py` | `__version__ = "0.11.0"` | `sigil --version`, the MCP `serverInfo.version` |
| `sigil/plugin.yaml` | `version: 0.11.0` | `hermes plugins list`, per profile — the number agents believe |

All three must move together, in the same commit. A mismatch is not a build error: the wheel installs
and `sigil --version` prints a string the artifact does not carry, so the published version and
the reported version disagree with no signal that anything is wrong. The manifest is the one that
rots quietly — nothing in the build reads it, so it keeps advertising the previous release in every
profile until someone looks. `tests/test_release_metadata.py` fails on all three.

## CHANGELOG first

`## Unreleased` becomes the release heading, and the release heading goes at the top — newest
section first:

```markdown
## 0.11.0 — 2026-12-13
```

The heading must begin with `## 0.11.0`; the release workflow finds the section by that prefix and
uses it verbatim as the GitHub Release body. A released section is never edited afterwards — a fix
that lands later goes in the next version's section, because a release body that changes after
publication is a body nobody can trust.

## Build and verify locally before tagging

```bash
python -m build
python -m venv /tmp/relcheck && /tmp/relcheck/bin/pip install dist/sigil_memory-0.11.0-py3-none-any.whl
/tmp/relcheck/bin/sigil --version
/tmp/relcheck/bin/sigil --vault /tmp/relcheck-vault init
/tmp/relcheck/bin/sigil mcp --help
```

`python -m build` needs the `build` package; it writes `dist/sigil_memory-0.11.0.tar.gz` and
`dist/sigil_memory-0.11.0-py3-none-any.whl` (the distribution is `sigil-memory`, whose normalized
file form uses an underscore). The install is the point: a wheel that installs but whose
console script cannot import itself is the failure this catches, and only running the installed
binary finds it. `sigil --version` must print the version you just set, and `init` must make a
vault that the same binary can use.

## Tag, then let CI build

```console
git tag -a v0.11.0 -m "sigil 0.11.0"
git push origin v0.11.0
```

The `release.yml` workflow runs on the tag: it builds the sdist and the wheel, checks that the
wheel's version matches the tag, installs the wheel into a clean venv on Python 3.10, 3.12 and
3.13, and only then creates the GitHub Release with both artifacts attached and the CHANGELOG
section as its body. A failed matrix means no release exists yet, so fix and re-tag first.

The same workflow carries a `pypi` job that publishes the built artifacts to PyPI with OIDC trusted
publishing (`environment: pypi`, no token stored).

**That job is best effort, and it runs last.** `gh release create` has already succeeded by the time it
starts, so a red `pypi` is a red badge on a release that shipped — the GitHub Release with both artifacts
is the install path, and it is the one this document tells people to use. Do not re-tag because of it, and
do not describe a release as failed on that job's account.

It succeeds only when the trusted publisher configured on PyPI matches **every** claim the workflow
presents: owner `AgentOrange81`, repository `sigil-memory`, workflow `release.yml`, and environment
`pypi`. A mismatch is loud and harmless — `invalid-publisher: valid token, but no corresponding publisher`,
with the submitted claims printed in the job log. Two states produce it, and they need opposite edits:

- the publisher exists but its Environment field is blank or different → set it to `pypi` on
  <https://pypi.org/manage/project/sigil-memory/settings/publishing/>;
- no publisher exists at all → add one with the four values above.

Re-running the failed job alone is enough after either fix — `gh run rerun <run id> --failed` — because a
release job does not need a new tag. Confirm with the JSON API rather than the badge:

```bash
python3 -c 'import json,urllib.request as u;d=json.load(u.urlopen("https://pypi.org/pypi/sigil-memory/json"));print(d["info"]["version"], sorted(d["releases"]))'
```

**A stale version on PyPI is worse than no PyPI presence at all.** `pip install sigil-memory` resolves to
whatever is published there, so a version older than the release silently gives an installer code from
before every fix in the changelog, with nothing on their machine to say so. If the publisher cannot be
fixed, delete the stale release rather than leaving the name serving an old build.

## After the tag

`main` keeps the released number. A fix that lands after the tag goes under a `## Unreleased` heading
**above** the released section, and the next release folds that section into its own heading:

```markdown
## Unreleased

**The fix, in one sentence.** Why it was wrong, what it does now, and the measurement that settled it.

## 0.11.0 — 2026-12-13
```

The version string is never bumped to a development marker between releases.
`tests/test_release_metadata.py` rejects anything that is not a plain `X.Y.Z`, and requires a `## X.Y.Z`
heading for whatever that version is — so `main` is always a tree a tag could be cut from directly. If
an unreleased fix matters, cut the next patch release; do not let `main` advertise a number no artifact
carries.

## Rollback

Before anyone installs, a tag can be deleted and re-pointed — delete it locally and on the
remote, fix the commit, tag again. The release workflow does not run for a deleted tag, so no
artifact survives the mistake. After a wheel is in someone's hands, do not move `0.11.0`: cut
`0.11.1` with the fix and leave `0.11.0` as what it was.
